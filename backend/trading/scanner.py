"""Universe scanner — self-updating universe with momentum & volume discovery."""
import asyncio
import logging
import math
import re
import threading
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests
import yfinance as yf

logger = logging.getLogger("moonshotx.scanner")
_ET = ZoneInfo("America/New_York")

# ── Seed universe: always-included liquid mega-caps (never removed) ───────────
SEED_UNIVERSE = [
    "AAPL", "MSFT", "NVDA", "GOOGL", "META", "AMZN", "TSLA", "AVGO",
    "AMD", "NFLX", "CRM", "COIN", "PLTR",
]

# ── Broad watchlist: scanned for momentum/volume spikes during discovery ──────
BROAD_WATCHLIST = [
    "AAPL", "MSFT", "NVDA", "GOOGL", "META", "AMZN", "TSLA", "AVGO",
    "AMD", "QCOM", "INTC", "MU", "AMAT", "LRCX", "MRVL", "ON", "KLAC", "ASML",
    "CRM", "NOW", "ORCL", "ADBE", "WDAY", "TEAM", "HUBS", "VEEV",
    "NFLX", "SPOT", "UBER", "ABNB", "DASH", "RBLX",
    "COIN", "PYPL", "SOFI", "HOOD", "MSTR",
    "PANW", "CRWD", "DDOG", "NET", "SNOW", "ZS", "FTNT", "S",
    "PLTR", "SHOP", "SMCI", "ARM", "AI", "PATH", "IONQ",
    "MRNA", "REGN", "VRTX", "ISRG",
    "XOM", "CVX", "OXY", "SLB",
    "GS", "JPM", "MS", "SCHW",
    "BA", "CAT", "DE", "LMT", "RTX",
    "ENPH", "FSLR", "CEG", "VST",
    "LLY", "UNH", "ABBV", "PFE",
    "V", "MA", "AXP",
    "COST", "WMT", "TGT", "HD",
    "DIS", "CMCSA", "T", "TMUS",
]

# ── Quality filters for discovered tickers ────────────────────────────────────
_MIN_PRICE = 10.0                # skip penny/microcap stocks (sub-$10 = high quick-reversal loss rate)
_MIN_AVG_DOLLAR_VOL = 10_000_000 # $10M avg daily dollar volume minimum
_MAX_MOM_5D = 1.00               # reject >100% 5d moves (pump-and-dump filter)
_SKIP_SUFFIXES = ("W", "WS", "U", "R", "Z")  # warrants, units, rights
# ── Known-bad tickers (delisted, no data, yfinance errors) ─────────────────
_BLOCKED_TICKERS = {
    "SQ",     # delisted / renamed to XYZ — yfinance returns no data
    "NVD",    # invalid symbol — 404 on yfinance
    "FB",     # renamed to META
}

_LEVERAGED_ETFS = {
    "SOXL", "SOXS", "TQQQ", "SQQQ", "SPXU", "SPXS", "UPRO", "TZA", "TNA",
    "LABU", "LABD", "FNGU", "FNGD", "TSLL", "TSLS", "TSLQ", "SPDN", "UVXY", "SVXY",
    "NUGT", "DUST", "JNUG", "JDST", "TECL", "TECS", "FAS", "FAZ",
    "ERX", "ERY", "NAIL", "DRV", "CURE", "DPST", "BITO",
    "UVIX", "VXX", "VIXY", "SVOL",  # volatility products
    # Single-stock leveraged/inverse ETFs & spot crypto ETFs
    "NVDL", "NVDX", "NVDS", "NVDQ", "CONL", "MSTU", "MSTX", "MSTZ", "MSTL",
    "TSLT", "TSLZ", "AMDL", "AMDD", "AAPU", "AAPD", "MSFU", "GGLL",
    "METU", "PLTU", "PLTZ", "ASTX", "IONX", "IONL", "IONZ", "RKLX",
    "SOFX", "SMCX", "SMCL", "IBIT", "FBTC", "ETHA", "ARKB", "GBTC", "ETHE",
}

def _is_tradeable_ticker(sym: str) -> bool:
    """Filter out warrants, units, rights, leveraged/crypto ETFs, and malformed tickers."""
    if not isinstance(sym, str):
        return False
    sym = sym.strip().upper()
    if not sym or len(sym) > 5:
        return False
    if sym in _BLOCKED_TICKERS:
        return False
    if sym in _LEVERAGED_ETFS:
        return False
    # Nasdaq warrant/unit/right suffixes apply to 5-char tickers (e.g. SPACW) or WS suffix,
    # never 2-4 char common stocks like PLTR, UBER, FSLR, SNOW, MSTR, MU, NOW.
    if sym.endswith("WS") and len(sym) > 2:
        return False
    if len(sym) == 5 and sym.endswith(("W", "U", "R", "Z")):
        return False
    if any(c.isdigit() for c in sym):
        return False
    return True

# ── Cache & refresh config ────────────────────────────────────────────────────
_SCORE_CACHE: Dict = {}
_SCORE_CACHE_TTL = 600           # rank cache: 10 min (per-cycle scan results)
_DISCOVERY_CACHE: Dict = {}
_DISCOVERY_TTL = 900             # universe discovery refresh: 15 min
_NASDAQ_UNIVERSE_CACHE: Dict = {}
_NASDAQ_UNIVERSE_TTL = 86400     # Nasdaq Trader directory cache: 24h
_SPY_BENCHMARK_CACHE: Dict = {}
_SPY_BENCHMARK_TTL = 600         # SPY benchmark return cache: 10 min
_SPY_BENCHMARK_ERR_TTL = 60      # brief cooldown when offline/error
_SPY_LOCK = threading.Lock()

_NASDAQ_SYMDIR_BASE = "https://www.nasdaqtrader.com/dynamic/SymDir"
_COMMON_SYMBOL_RE = re.compile(r"^[A-Z]{1,5}(?:\.[A-Z])?$")
_REJECT_DOT_SUFFIXES = {"U", "W", "R"}
_REJECT_5CHAR_SUFFIXES = ("W", "U", "R")
_REJECT_NAME_RE = re.compile(
    r"\b(?:warrants?|rights?|units?|notes?|etns?|debentures?|nextshares|preferred|test\s+issue)\b",
    re.IGNORECASE,
)
_ETF_NAME_RE = re.compile(r"\b(?:etf|exchange[\s-]+traded\s+fund)\b", re.IGNORECASE)


def filter_nasdaq_symbol(
    sym: str,
    name: str = "",
    is_etf: bool = False,
    is_test: bool = False,
) -> bool:
    """6-rule Nasdaq Trader common-stock hygiene filter."""
    if not isinstance(sym, str):
        return False
    raw_sym = sym.strip().upper()
    if not raw_sym:
        return False
    name_str = name or ""

    # 1. Reject test issues
    if is_test or "test issue" in name_str.lower():
        return False

    # 2. Reject ETFs
    if is_etf or raw_sym in _LEVERAGED_ETFS or _ETF_NAME_RE.search(name_str):
        return False

    # 3. Reject NextShares
    if "nextshares" in name_str.lower():
        return False

    # 4. Reject preferreds ($), .U/.W/.R dot suffixes, and 5-char W/U/R suffixes
    if "$" in raw_sym:
        return False
    if "." in raw_sym:
        parts = raw_sym.split(".")
        if len(parts) != 2 or parts[1] in _REJECT_DOT_SUFFIXES:
            return False
    elif len(raw_sym) == 5 and raw_sym.endswith(_REJECT_5CHAR_SUFFIXES):
        return False

    # 5. Reject warrants, SPAC units, notes, ETNs, debentures, preferreds in name
    if name_str and _REJECT_NAME_RE.search(name_str):
        return False

    # 6. Keep clean US common stocks / ADRs (1-5 letters or class dot e.g. BRK.B)
    if raw_sym in _BLOCKED_TICKERS:
        return False
    return bool(_COMMON_SYMBOL_RE.match(raw_sym))


def _parse_nasdaq_symdir(text: str) -> List[str]:
    """Parse pipe-delimited nasdaqlisted.txt / otherlisted.txt text into clean symbols."""
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.startswith("File Creation Time:")]
    if len(lines) < 2:
        return []
    headers = [h.strip() for h in lines[0].split("|")]
    idx = {h: i for i, h in enumerate(headers)}
    sym_idx = idx.get("Symbol", idx.get("ACT Symbol", 0))
    name_idx = idx.get("Security Name")
    etf_idx = idx.get("ETF")
    test_idx = idx.get("Test Issue")
    next_idx = idx.get("NextShares")

    symbols: List[str] = []
    for line in lines[1:]:
        cols = line.split("|")
        if len(cols) <= sym_idx:
            continue
        sym = cols[sym_idx].strip().upper()
        name = cols[name_idx].strip() if name_idx is not None and name_idx < len(cols) else ""
        is_etf = etf_idx is not None and etf_idx < len(cols) and cols[etf_idx].strip().upper() == "Y"
        is_test = test_idx is not None and test_idx < len(cols) and cols[test_idx].strip().upper() == "Y"
        is_next = next_idx is not None and next_idx < len(cols) and cols[next_idx].strip().upper() == "Y"
        if is_next:
            continue
        if filter_nasdaq_symbol(sym, name=name, is_etf=is_etf, is_test=is_test):
            symbols.append(sym)
    return symbols


def fetch_nasdaq_clean_universe(timeout: float = 5.0) -> list[str]:
    """Fetch & cache (24h) clean US common-stock universe from Nasdaq Trader SymDir."""
    now = datetime.now(timezone.utc)
    cached = _NASDAQ_UNIVERSE_CACHE.get("data")
    updated_at = _NASDAQ_UNIVERSE_CACHE.get("updated_at")
    if cached and updated_at and (now - updated_at).total_seconds() < _NASDAQ_UNIVERSE_TTL:
        return list(cached)

    try:
        nasdaq_resp = requests.get(f"{_NASDAQ_SYMDIR_BASE}/nasdaqlisted.txt", timeout=timeout)
        nasdaq_resp.raise_for_status()
        other_resp = requests.get(f"{_NASDAQ_SYMDIR_BASE}/otherlisted.txt", timeout=timeout)
        other_resp.raise_for_status()

        combined = set(_parse_nasdaq_symdir(nasdaq_resp.text))
        combined.update(_parse_nasdaq_symdir(other_resp.text))
        if not combined:
            return list(BROAD_WATCHLIST)

        clean = sorted(combined)
        _NASDAQ_UNIVERSE_CACHE["data"] = clean
        _NASDAQ_UNIVERSE_CACHE["updated_at"] = now
        return list(clean)
    except Exception as e:
        logger.warning(f"Nasdaq SymDir fetch failed, falling back to BROAD_WATCHLIST: {e}")
        return list(BROAD_WATCHLIST)


def classify_daily_setup(hist: pd.DataFrame) -> str:
    """Classify daily price-action setup into one of 5 setup types."""
    if hist is None or not isinstance(hist, pd.DataFrame) or hist.empty or "Close" not in hist.columns:
        return "none"
    if len(hist) < 20:
        return "none"

    close = hist["Close"].astype(float)
    high = hist["High"].astype(float) if "High" in hist.columns else close

    c_now = float(close.iloc[-1])
    c_prev = float(close.iloc[-2])
    if any(math.isnan(v) or math.isinf(v) for v in (c_now, c_prev)) or c_prev <= 0:
        return "none"

    prior_high_20 = float(high.iloc[-20:-1].max())
    ma20 = float(close.iloc[-20:].mean())
    prev_ma20 = float(close.iloc[-21:-1].mean()) if len(close) >= 21 else ma20

    # 1. 20-day breakout
    if not math.isnan(prior_high_20) and c_now > prior_high_20 and c_now > c_prev:
        return "breakout_20d"

    # 2. Reclaim of 20-day moving average
    if not math.isnan(ma20) and not math.isnan(prev_ma20) and c_prev <= prev_ma20 and c_now > ma20:
        return "reclaim_ma20"

    # 3. Bull flag: strong prior impulse + tight shallow pullback holding above MA20
    recent_peak = float(high.iloc[-8:-1].max())
    base_low = float(close.iloc[-20:-5].min())
    if base_low > 0 and recent_peak > 0 and not math.isnan(ma20):
        impulse = (recent_peak - base_low) / base_low
        pullback = (c_now - recent_peak) / recent_peak
        daily_chg = abs(c_now - c_prev) / c_prev
        if impulse >= 0.08 and -0.06 <= pullback <= 0.0 and c_now >= ma20 and daily_chg < 0.03:
            return "bull_flag"

    # 4. Oversold bounce: RSI <= 38 (or prev <= 32) turning up while below MA20
    delta = close.diff()
    gain = delta.clip(lower=0.0).rolling(14).mean()
    loss = (-delta.clip(upper=0.0)).rolling(14).mean()
    rs = gain / (loss + 1e-9)
    rsi_series = 100.0 - (100.0 / (1.0 + rs))
    rsi_now = float(rsi_series.iloc[-1])
    rsi_prev = float(rsi_series.iloc[-2])
    if (
        not math.isnan(rsi_now)
        and not math.isnan(rsi_prev)
        and (rsi_now <= 38.0 or rsi_prev <= 32.0)
        and c_now > c_prev
        and (math.isnan(ma20) or c_now < ma20)
    ):
        return "oversold_bounce"

    return "none"


def _safe_float(v, default: float = 0.0) -> float:
    try:
        fv = float(v)
        return default if (math.isnan(fv) or math.isinf(fv)) else fv
    except (TypeError, ValueError):
        return default


def _parse_bar_ts_et(raw_ts) -> Optional[datetime]:
    """Parse ISO string or unix timestamp into America/New_York datetime."""
    if raw_ts is None:
        return None
    if isinstance(raw_ts, datetime):
        dt = raw_ts if raw_ts.tzinfo is not None else raw_ts.replace(tzinfo=timezone.utc)
        return dt.astimezone(_ET)
    if isinstance(raw_ts, (int, float)):
        val = float(raw_ts)
        if val > 1e14:
            val /= 1e9
        elif val > 1e11:
            val /= 1e3
        return datetime.fromtimestamp(val, tz=timezone.utc).astimezone(_ET)
    try:
        dt = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(_ET)


def compute_daily_atr(hist: pd.DataFrame, price: float = 0.0) -> tuple[float, float]:
    """Return (14d_daily_atr_dollars, daily_atr_pct) from daily OHLC DataFrame."""
    if hist is None or not isinstance(hist, pd.DataFrame) or hist.empty:
        return 0.0, 0.0
    if not all(col in hist.columns for col in ("High", "Low", "Close")) or len(hist) < 14:
        return 0.0, 0.0

    high = hist["High"].astype(float)
    low = hist["Low"].astype(float)
    close = hist["Close"].astype(float)
    tr = pd.concat(
        [high - low, (high - close.shift()).abs(), (low - close.shift()).abs()],
        axis=1,
    ).max(axis=1)
    daily_atr = max(0.0, _safe_float(tr.rolling(14).mean().iloc[-1], 0.0))
    ref_price = price if price > 0 else _safe_float(close.iloc[-1], 0.0)
    daily_atr_pct = (daily_atr / ref_price) if (daily_atr > 0 and ref_price > 0) else 0.0
    return round(daily_atr, 4), round(daily_atr_pct, 6)


def compute_parkinson_vol(hist: pd.DataFrame) -> tuple[float, float]:
    """Strictly causal Parkinson range volatility (completed prior days only).

    Returns (parkinson_vol_pct, parkinson_vol_ratio) where:
      - parkinson_vol_pct = 1.55 * (0.45 * ewm_5d(pk) + 0.55 * ewm_22d(pk)) in ATR-equiv decimal units
      - parkinson_vol_ratio = ewm_5d(pk) / ewm_22d(pk) (> 1.30 signals short-term vol expansion)
    Uses hist.iloc[:-1] so intraday incomplete bars never leak into today's sizing/regime throttle.
    """
    if hist is None or not isinstance(hist, pd.DataFrame) or len(hist) < 6:
        return 0.0, 1.0
    if not all(col in hist.columns for col in ("High", "Low")):
        return 0.0, 1.0

    past = hist.iloc[:-1]
    h = np.asarray(past["High"], dtype=np.float64)
    l = np.asarray(past["Low"], dtype=np.float64)
    valid = np.isfinite(h) & np.isfinite(l) & (h > 0) & (l > 0) & (h >= l)
    if int(valid.sum()) < 5:
        return 0.0, 1.0

    pk = np.log(h[valid] / l[valid]) / math.sqrt(4.0 * math.log(2.0))
    lam5 = 1.0 - 2.0 / 6.0
    lam22 = 1.0 - 2.0 / 23.0
    e5 = float(pk[0])
    e22 = float(pk[0])
    for x in pk[1:]:
        xv = float(x)
        e5 = lam5 * e5 + (1.0 - lam5) * xv
        e22 = lam22 * e22 + (1.0 - lam22) * xv

    pk_sigma = max(0.005, 0.45 * e5 + 0.55 * e22)
    pk_atr_equiv_pct = 1.55 * pk_sigma
    pk_ratio = (e5 / e22) if e22 > 1e-6 else 1.0
    return round(_safe_float(pk_atr_equiv_pct, 0.0), 6), round(_safe_float(pk_ratio, 1.0), 4)


def compute_bar0_rvol(bars_5m, avg_daily_vol: float = 0.0) -> float:
    """Compute opening 5m bar (09:30-09:35 ET) volume vs 10d average opening 5m volume."""
    if bars_5m is None:
        return 1.0

    records: list[tuple[datetime, float]] = []
    if isinstance(bars_5m, pd.DataFrame):
        if bars_5m.empty or "Volume" not in bars_5m.columns:
            return 1.0
        for idx, row in bars_5m.iterrows():
            dt_et = _parse_bar_ts_et(idx)
            vol = _safe_float(row.get("Volume"), 0.0)
            if dt_et is not None and vol > 0:
                records.append((dt_et, vol))
    elif isinstance(bars_5m, list):
        for b in bars_5m:
            if not isinstance(b, dict):
                continue
            dt_et = _parse_bar_ts_et(b.get("t") or b.get("timestamp"))
            vol = _safe_float(b.get("v") if b.get("v") is not None else b.get("volume"), 0.0)
            if dt_et is not None and vol > 0:
                records.append((dt_et, vol))
    else:
        return 1.0

    if not records:
        return 1.0

    bar0_by_day: Dict = {}
    for dt_et, vol in sorted(records, key=lambda x: x[0]):
        mins = dt_et.hour * 60 + dt_et.minute
        if mins < 9 * 60 + 30 or mins >= 16 * 60:
            continue
        day = dt_et.date()
        # First regular-session bar of each day (09:30 ET or earliest >= 09:30 ET)
        if day not in bar0_by_day:
            bar0_by_day[day] = vol

    if not bar0_by_day:
        return 1.0

    days = sorted(bar0_by_day.keys())
    today_vol = bar0_by_day[days[-1]]
    if today_vol <= 0:
        return 1.0

    prior_vols = [bar0_by_day[d] for d in days[:-1][-10:] if bar0_by_day[d] > 0]
    if prior_vols:
        baseline = sum(prior_vols) / len(prior_vols)
        return round(today_vol / baseline, 3) if baseline > 0 else 1.0

    if avg_daily_vol > 0:
        baseline = avg_daily_vol / 78.0
        return round(today_vol / baseline, 3) if baseline > 0 else 1.0

    return 1.0


def passes_rvol_rs_gate(md: dict, direction: str) -> tuple[bool, str]:
    """Empirically validated E1 Stocks-in-Play gate (bar0_rvol/gap + RS vs SPY).

    - Requires bar0_rvol >= 1.25 OR abs(gap_pct) >= 1.5 (falls back to rvol >= 1.25
      if bar0_rvol is missing; passes neutrally if none of bar0_rvol/rvol/gap_pct exist).
    - When rs_vs_spy (or rs_vs_spy_1d) is present, requires >= 0.2 for long/buy and
      <= -0.2 for short/sell.
    """
    md = md or {}

    has_bar0_rvol = md.get("bar0_rvol") is not None
    has_rvol = md.get("rvol") is not None
    has_gap = md.get("gap_pct") is not None

    if has_bar0_rvol or has_rvol or has_gap:
        if has_bar0_rvol:
            rvol_val = _safe_float(md.get("bar0_rvol"), 0.0)
        elif has_rvol:
            rvol_val = _safe_float(md.get("rvol"), 0.0)
        else:
            rvol_val = 0.0
        gap_val = abs(_safe_float(md.get("gap_pct"), 0.0)) if has_gap else 0.0
        if not (rvol_val >= 1.25 or gap_val >= 1.5):
            return False, f"low_rvol_and_gap(rvol={rvol_val:.2f},gap={gap_val:.2f})"

    rs_raw = md.get("rs_vs_spy")
    if rs_raw is None:
        rs_raw = md.get("rs_vs_spy_1d")
    if rs_raw is not None:
        rs_val = _safe_float(rs_raw, 0.0)
        d = (direction or "").strip().lower()
        if d in ("long", "buy") and rs_val < 0.2:
            return False, f"rs_vs_spy_too_low({rs_val:.2f}<0.20)"
        if d in ("short", "sell") and rs_val > -0.2:
            return False, f"rs_vs_spy_too_high({rs_val:.2f}>-0.20)"

    return True, "ok"


def _get_spy_benchmark_returns() -> tuple[float, float]:
    """Return cached (spy_1d_ret, spy_5d_ret) as decimal returns, fetching SPY once per 10m."""
    now = datetime.now(timezone.utc)
    with _SPY_LOCK:
        updated_at = _SPY_BENCHMARK_CACHE.get("updated_at")
        ttl = _SPY_BENCHMARK_ERR_TTL if _SPY_BENCHMARK_CACHE.get("is_error") else _SPY_BENCHMARK_TTL
        if isinstance(updated_at, datetime) and (now - updated_at).total_seconds() < ttl:
            return (
                float(_SPY_BENCHMARK_CACHE.get("spy_1d_ret", 0.0)),
                float(_SPY_BENCHMARK_CACHE.get("spy_5d_ret", 0.0)),
            )

        spy_1d = 0.0
        spy_5d = 0.0
        spy_pk_ratio = 1.0
        is_error = False
        try:
            hist = yf.Ticker("SPY").history(period="2mo", interval="1d")
            if hist is not None and not hist.empty and "Close" in hist.columns and len(hist) >= 2:
                close = hist["Close"]
                c_now = _safe_float(close.iloc[-1], 0.0)
                c_prev = _safe_float(close.iloc[-2], 0.0)
                if c_prev > 0 and c_now > 0:
                    spy_1d = _safe_float((c_now - c_prev) / c_prev, 0.0)
                if len(close) >= 5:
                    c_5 = _safe_float(close.iloc[-5], 0.0)
                    if c_5 > 0 and c_now > 0:
                        spy_5d = _safe_float((c_now - c_5) / c_5, 0.0)
                _, spy_pk_ratio = compute_parkinson_vol(hist)
            else:
                is_error = True
        except Exception as e:
            logger.debug(f"SPY benchmark fetch failed (fallback 0.0): {e}")
            is_error = True

        _SPY_BENCHMARK_CACHE["spy_1d_ret"] = spy_1d
        _SPY_BENCHMARK_CACHE["spy_5d_ret"] = spy_5d
        _SPY_BENCHMARK_CACHE["spy_pk_vol_ratio"] = spy_pk_ratio
        _SPY_BENCHMARK_CACHE["is_error"] = is_error
        _SPY_BENCHMARK_CACHE["updated_at"] = now
        return spy_1d, spy_5d


def get_spy_parkinson_vol_ratio() -> float:
    """Return cached SPY causal Parkinson fast/slow vol ratio (pk_5d / pk_22d)."""
    _get_spy_benchmark_returns()
    return _safe_float(_SPY_BENCHMARK_CACHE.get("spy_pk_vol_ratio"), 1.0)


def _fetch_stock_data(ticker: str, regime: str = "neutral", bars_5m=None) -> dict:
    try:
        t = yf.Ticker(ticker)
        hist = t.history(period="1mo", interval="1d")
        if hist is None or len(hist) < 5:
            return {"ticker": ticker, "error": "insufficient data"}

        close = hist["Close"]
        volume = hist["Volume"]

        price = float(close.iloc[-1])
        prev_close = float(close.iloc[-2]) if len(close) >= 2 else float(close.iloc[-1])
        open_today = float(hist["Open"].iloc[-1]) if "Open" in hist else float(close.iloc[-1])

        mom_5d = float((close.iloc[-1] - close.iloc[-5]) / close.iloc[-5]) if len(close) >= 5 else 0.0
        mom_20d = float((close.iloc[-1] - close.iloc[0]) / close.iloc[0]) if len(close) >= 20 else 0.0

        avg_vol = float(volume.iloc[-20:].mean()) if len(volume) >= 20 else float(volume.mean())
        vol_ratio = float(volume.iloc[-1] / avg_vol) if avg_vol > 0 else 1.0

        delta = close.diff()
        gain = delta.clip(lower=0)
        loss = -delta.clip(upper=0)
        avg_gain = gain.rolling(14).mean()
        avg_loss = loss.rolling(14).mean()
        rs = avg_gain / (avg_loss + 1e-9)
        rsi = float(100 - (100 / (1 + rs.iloc[-1]))) if len(close) >= 14 else 50.0

        ema9 = float(close.ewm(span=9).mean().iloc[-1])
        ema21 = float(close.ewm(span=21).mean().iloc[-1])
        ema_bullish = ema9 > ema21

        high = hist["High"]
        low = hist["Low"]
        tr = pd.concat([high - low, (high - close.shift()).abs(), (low - close.shift()).abs()], axis=1).max(axis=1)
        atr = float(tr.rolling(14).mean().iloc[-1]) if len(tr) >= 14 else float(tr.mean())
        atr_pct = atr / price if price > 0 else 0.0
        daily_atr, daily_atr_pct = compute_daily_atr(hist, price=price)
        parkinson_vol_pct, parkinson_vol_ratio = compute_parkinson_vol(hist)
        bar0_rvol = compute_bar0_rvol(bars_5m, avg_daily_vol=avg_vol)

        gap_pct = float((open_today - prev_close) / prev_close) if (len(close) >= 2 and prev_close > 0) else 0.0
        stock_1d_ret = float((price - prev_close) / prev_close) if (len(close) >= 2 and prev_close > 0) else 0.0

        # Sanitize NaN/Inf
        price = _safe_float(price, 0.0)
        prev_close = _safe_float(prev_close, price)
        open_today = _safe_float(open_today, price)
        mom_5d = _safe_float(mom_5d, 0.0)
        mom_20d = _safe_float(mom_20d, 0.0)
        vol_ratio = _safe_float(vol_ratio, 1.0)
        rsi = _safe_float(rsi, 50.0)
        atr = _safe_float(atr, 0.0)
        atr_pct = _safe_float(atr_pct, 0.0)
        gap_pct = _safe_float(gap_pct, 0.0)
        stock_1d_ret = _safe_float(stock_1d_ret, 0.0)

        if price <= 0 or price < _MIN_PRICE:
            return {"ticker": ticker, "error": f"price ${price:.2f} below minimum ${_MIN_PRICE}"}

        # min dollar volume override per regime
        min_vol = _MIN_AVG_DOLLAR_VOL
        if regime in ("fear", "extreme_fear", "bear_mode"):
            min_vol = 20_000_000
        elif regime == "bull":
            min_vol = 5_000_000

        avg_dollar_vol = avg_vol * price
        if avg_dollar_vol < min_vol:
            return {"ticker": ticker, "error": f"avg dollar vol ${avg_dollar_vol/1e6:.1f}M below ${min_vol/1e6:.0f}M min for regime {regime}"}

        if abs(mom_5d) > _MAX_MOM_5D:
            return {"ticker": ticker, "error": f"5d momentum {mom_5d*100:.0f}% exceeds ±{_MAX_MOM_5D*100:.0f}% cap"}

        # Relative strength vs SPY (cached 10m; neutral 0.0 if SPY benchmark unavailable)
        if ticker.upper() == "SPY":
            spy_1d_ret, spy_5d_ret = stock_1d_ret, mom_5d
            rs_vs_spy_1d = 0.0
            rs_vs_spy_5d = 0.0
            rs_5d_dec = 0.0
        else:
            spy_1d_ret, spy_5d_ret = _get_spy_benchmark_returns()
            if _SPY_BENCHMARK_CACHE.get("is_error"):
                rs_vs_spy_1d = 0.0
                rs_vs_spy_5d = 0.0
                rs_5d_dec = 0.0
            else:
                rs_vs_spy_1d = round((stock_1d_ret - spy_1d_ret) * 100, 2)
                rs_vs_spy_5d = round((mom_5d - spy_5d_ret) * 100, 2)
                rs_5d_dec = mom_5d - spy_5d_ret

        is_bear_regime = regime in ("fear", "extreme_fear", "bear_mode")

        if is_bear_regime:
            # Bear regime: reward bearish momentum and bearish trends
            rsi_score = 1.0 if 35 <= rsi <= 60 else (0.6 if 30 <= rsi <= 65 else 0.2)
            mom_score = 1.0 if mom_5d < -0.02 else (0.6 if mom_5d < 0.0 else 0.2)
            trend_score = 1.0 if not ema_bullish else 0.3
        else:
            # Bull/Neutral regime: reward bullish momentum and bullish trends
            rsi_score = 1.0 if 40 <= rsi <= 65 else (0.6 if 35 <= rsi <= 70 else 0.2)
            mom_score = 1.0 if mom_5d > 0.02 else (0.6 if mom_5d > 0.0 else 0.2)
            trend_score = 1.0 if ema_bullish else 0.3

        vol_score = min(1.0, vol_ratio / 2.0)
        # Cap gap contribution to prevent pump-and-dump outliers
        gap_contrib = min(2.0, abs(gap_pct * 10))
        atr_ok = atr_pct >= 0.005

        rs_adj = max(-0.08, min(0.08, -rs_5d_dec if is_bear_regime else rs_5d_dec))

        bayesian_score = round(
            max(0.0, min(1.0, 0.3 * rsi_score + 0.25 * vol_score + 0.25 * mom_score + 0.20 * trend_score + rs_adj)),
            3,
        )
        composite = round(
            max(0.0, 0.25 * mom_score + 0.25 * vol_score + 0.20 * gap_contrib + 0.30 * rsi_score + rs_adj),
            3,
        )

        # prefer ETFs in defensive strategies
        if regime in ("fear", "extreme_fear", "bear_mode") and ticker in ("XLP", "XLV", "GLD", "TLT"):
            bayesian_score += 0.2
            composite += 0.2

        # O(1) merge of cached SEC catalysts and social buzz (non-blocking, safe if absent)
        catalyst_info: dict = {}
        try:
            from trading.catalysts import get_ticker_catalyst
            cat = get_ticker_catalyst(ticker)
            if isinstance(cat, dict):
                catalyst_info = cat
        except Exception:
            pass

        buzz_info: dict = {}
        try:
            from trading.buzz import get_ticker_buzz
            bz = get_ticker_buzz(ticker)
            if isinstance(bz, dict):
                buzz_info = bz
        except Exception:
            pass

        has_8k = bool(catalyst_info.get("has_8k", False))
        has_13d = bool(catalyst_info.get("has_13d", False))
        pead_catalyst = bool(catalyst_info.get("pead_catalyst") or catalyst_info.get("has_pead", False))
        negative_8k = bool(catalyst_info.get("negative_8k", False))
        has_sec_catalyst = pead_catalyst or has_8k or has_13d
        if has_sec_catalyst and (not negative_8k or is_bear_regime):
            composite = round(composite + 0.08, 3)

        return {
            "ticker": ticker,
            "price": round(price, 2),
            "prev_close": round(prev_close, 2),
            "open_price": round(open_today, 2),
            "gap_pct": round(gap_pct * 100, 2),
            "momentum_5d": round(mom_5d * 100, 2),
            "momentum_20d": round(mom_20d * 100, 2),
            "rs_vs_spy_1d": rs_vs_spy_1d,
            "rs_vs_spy_5d": rs_vs_spy_5d,
            "volume_ratio": round(vol_ratio, 2),
            "rsi": round(rsi, 1),
            "ema_bullish": ema_bullish,
            "atr": round(atr, 2),
            "atr_pct": round(atr_pct * 100, 2),
            "daily_atr": daily_atr,
            "daily_atr_pct": daily_atr_pct,
            "parkinson_vol_pct": parkinson_vol_pct,
            "parkinson_vol_ratio": parkinson_vol_ratio,
            "spy_pk_vol_ratio": _safe_float(_SPY_BENCHMARK_CACHE.get("spy_pk_vol_ratio"), 1.0),
            "bar0_rvol": bar0_rvol,
            "avg_daily_vol": round(_safe_float(avg_vol, 0.0), 2),
            "atr_ok": atr_ok,
            "bayesian_score": bayesian_score,
            "composite_score": composite,
            "daily_setup": classify_daily_setup(hist),
            "has_8k": has_8k,
            "has_13d": has_13d,
            "pead_catalyst": pead_catalyst,
            "negative_8k": negative_8k,
            "catalyst_tags": list(catalyst_info.get("catalyst_tags") or []),
            "buzz_z": float(buzz_info.get("buzz_z", 0.0) or 0.0),
            "buzz_mentions": int(buzz_info.get("mentions", 0) or 0),
            "buzz_rank": buzz_info.get("rank"),
            "buzz_tag": str(buzz_info.get("buzz_tag") or "quiet"),
            "source": "scan",
            "error": None,
        }
    except Exception as e:
        logger.debug(f"Scanner error {ticker}: {e}")
        return {"ticker": ticker, "error": str(e), "bayesian_score": 0.0, "composite_score": 0.0}


class UniverseScanner:
    """Self-updating universe scanner.

    Every 15 min it discovers new hot stocks via:
      1. Alpaca screener — most-active by volume + top gainers
      2. Broad watchlist momentum scan — volume spike + uptrend filter
    Then merges with the seed universe for the active scanning pool.
    """

    def __init__(self, data_broker=None):
        self.data_broker = data_broker
        self._dynamic_universe: List[str] = list(SEED_UNIVERSE)
        self._last_discovery: Optional[datetime] = None
        self._discovery_stats: Dict = {}

    async def _discover_universe(self, regime: str = "neutral") -> List[str]:
        """Build the active universe from multiple discovery sources."""
        now = datetime.now(timezone.utc)

        # Check if discovery cache is still fresh
        if self._last_discovery and (now - self._last_discovery).total_seconds() < _DISCOVERY_TTL:
            return self._dynamic_universe

        logger.info("Universe discovery starting...")
        discovered: set = set(SEED_UNIVERSE)

        # ── Source 1: Alpaca screener (real-time most-active + top movers) ─
        alpaca_actives = []
        alpaca_movers = []
        if self.data_broker:
            try:
                raw_actives, raw_movers = await asyncio.gather(
                    self.data_broker.get_most_active(top=50),
                    self.data_broker.get_top_movers(top=50),
                )
                alpaca_actives = [s for s in raw_actives if _is_tradeable_ticker(s)]
                alpaca_movers = [s for s in raw_movers if _is_tradeable_ticker(s)]
                discovered.update(alpaca_actives[:30])
                discovered.update(alpaca_movers[:20])
            except Exception as e:
                logger.warning(f"Alpaca screener discovery failed: {e}")

        # Pre-warm SPY benchmark once before parallel per-stock scans
        await asyncio.to_thread(_get_spy_benchmark_returns)

        # ── Source 2: Broad watchlist quick-scan for volume/momentum ───────
        # Fetch data for all broad watchlist stocks, keep those with
        # volume_ratio > 1.3 OR positive 5d momentum
        watchlist_hot = await self._quick_scan_watchlist(regime)
        discovered.update(watchlist_hot)

        # ── Source 3: Cached SEC 8-K / 13D / PEAD catalyst tickers ─────────
        catalyst_hot: List[str] = []
        try:
            from trading.catalysts import get_all_cached_catalysts
            raw_cats = get_all_cached_catalysts()
            cat_items = (
                [({"ticker": k, **v} if isinstance(v, dict) else {"ticker": k}) for k, v in raw_cats.items()]
                if isinstance(raw_cats, dict)
                else (list(raw_cats) if isinstance(raw_cats, list) else [])
            )
            candidate_syms: List[str] = []
            for item in cat_items:
                if not isinstance(item, dict):
                    continue
                sym = str(item.get("ticker") or item.get("symbol") or "").strip().upper()
                if not sym or sym in discovered or not _is_tradeable_ticker(sym):
                    continue
                if item.get("has_8k") or item.get("has_13d") or item.get("pead_catalyst") or item.get("has_pead"):
                    candidate_syms.append(sym)
            if candidate_syms:
                cat_checks = await asyncio.gather(
                    *[asyncio.to_thread(_fetch_stock_data, sym, regime) for sym in candidate_syms[:30]],
                    return_exceptions=True,
                )
                for res in cat_checks:
                    if isinstance(res, dict) and res.get("error") is None:
                        catalyst_hot.append(res["ticker"])
                        discovered.add(res["ticker"])
        except Exception as e:
            logger.debug(f"Catalyst universe discovery skipped: {e}")

        self._dynamic_universe = sorted(discovered)
        self._last_discovery = now
        self._discovery_stats = {
            "total": len(self._dynamic_universe),
            "from_seed": len(SEED_UNIVERSE),
            "from_alpaca_active": len(alpaca_actives[:30]),
            "from_alpaca_movers": len(alpaca_movers[:20]),
            "from_watchlist_scan": len(watchlist_hot),
            "from_sec_catalysts": len(catalyst_hot),
            "updated_at": now.isoformat(),
        }
        logger.info(
            f"Universe discovery complete: {len(self._dynamic_universe)} stocks "
            f"(seed={len(SEED_UNIVERSE)}, alpaca_active={len(alpaca_actives[:30])}, "
            f"movers={len(alpaca_movers[:20])}, watchlist_hot={len(watchlist_hot)})"
        )
        return self._dynamic_universe

    async def _quick_scan_watchlist(self, regime: str = "neutral") -> List[str]:
        """Quick parallel scan of broad watchlist — return tickers with volume spike or uptrend."""
        try:
            results = await asyncio.gather(
                *[asyncio.to_thread(_fetch_stock_data, t, regime) for t in BROAD_WATCHLIST],
                return_exceptions=True,
            )
            hot = []
            is_bear = regime in ("fear", "extreme_fear", "bear_mode")
            for r in results:
                if isinstance(r, Exception) or not isinstance(r, dict) or r.get("error"):
                    continue
                vol = r.get("volume_ratio", 0)
                mom = r.get("momentum_5d", 0)
                ema_bull = r.get("ema_bullish", False)
                # Volume spike (>1.3x average) OR strong momentum with trend (or downtrend in bear market)
                if is_bear:
                    if vol > 1.3 or (mom < -1.0 and not ema_bull):
                        hot.append(r["ticker"])
                else:
                    if vol > 1.3 or (mom > 1.0 and ema_bull):
                        hot.append(r["ticker"])
            return hot
        except Exception as e:
            logger.warning(f"Watchlist quick-scan failed: {e}")
            return []

    async def _enrich_bar0_rvol(self, payloads: List[dict]) -> None:
        """Enrich scanned payloads with same-feed opening 5m bar RVOL from data_broker."""
        if not self.data_broker or not payloads:
            return
        syms = [p["ticker"] for p in payloads if isinstance(p, dict) and p.get("ticker")]
        if not syms:
            return

        now_utc = datetime.now(timezone.utc)
        start_iso = (now_utc - timedelta(days=18)).strftime("%Y-%m-%dT%H:%M:%SZ")
        end_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

        bars_by_sym: Dict[str, list[dict]] = {}
        if hasattr(self.data_broker, "get_market_bars_range"):
            for i in range(0, len(syms), 10):
                chunk = syms[i:i + 10]
                try:
                    raw = await self.data_broker.get_market_bars_range(chunk, "5Min", start_iso, end_iso)
                    if isinstance(raw, dict):
                        bars_by_sym.update(raw)
                except Exception as e:
                    logger.debug(f"bar0_rvol batch fetch failed: {e}")

        if len(syms) == 1 and not bars_by_sym.get(syms[0]) and hasattr(self.data_broker, "get_bars"):
            try:
                single_bars = await self.data_broker.get_bars(syms[0], "5Min", 78)
                if isinstance(single_bars, list):
                    bars_by_sym[syms[0]] = single_bars
            except Exception as e:
                logger.debug(f"bar0_rvol single fetch failed for {syms[0]}: {e}")

        is_iex_feed = str(getattr(self.data_broker, "data_feed", "") or "").strip().lower() == "iex"
        for p in payloads:
            sym = p.get("ticker")
            bars = bars_by_sym.get(sym) if sym else None
            if bars:
                # Never divide Alpaca IEX 5m bar volume (~2-5% of market) by yfinance SIP avg_daily_vol.
                # Only use same-feed prior 09:30 bars on IEX; fall back cleanly to SIP volume_ratio if <2 days.
                fallback_daily_vol = 0.0 if is_iex_feed else _safe_float(p.get("avg_daily_vol"), 0.0)
                rvol_val = compute_bar0_rvol(bars, avg_daily_vol=fallback_daily_vol)
                if is_iex_feed and rvol_val == 1.0:
                    sip_vol_ratio = _safe_float(p.get("volume_ratio"), 1.0)
                    if sip_vol_ratio > 0:
                        rvol_val = round(sip_vol_ratio, 3)
                p["bar0_rvol"] = rvol_val

    async def get_ranked(self, n: int = 50, regime: str = "neutral") -> List[dict]:
        """Discover universe, fetch data, rank by composite score."""
        now = datetime.now(timezone.utc)
        cache_key = f"full_scan_{regime}"
        cached = _SCORE_CACHE.get(cache_key)
        if cached and (now - cached["updated_at"]).total_seconds() < _SCORE_CACHE_TTL:
            return cached["data"][:n]

        universe = await self._discover_universe(regime)
        await asyncio.to_thread(_get_spy_benchmark_returns)
        logger.info(f"Scanning {len(universe)} stocks...")

        results = await asyncio.gather(
            *[asyncio.to_thread(_fetch_stock_data, t, regime) for t in universe],
            return_exceptions=True,
        )
        valid = [r for r in results if isinstance(r, dict) and r.get("error") is None]
        await self._enrich_bar0_rvol(valid)
        ranked = sorted(valid, key=lambda x: x["composite_score"], reverse=True)
        _SCORE_CACHE[cache_key] = {"data": ranked, "updated_at": now}
        return ranked[:n]

    async def get_top_candidates(self, n: int = 10, min_bayesian: float = 0.45, regime: str = "neutral") -> List[str]:
        """Return top n tickers that pass the Bayesian pre-gate."""
        ranked = await self.get_ranked(max(n * 2, 50), regime=regime)
        viable = [r["ticker"] for r in ranked if r["bayesian_score"] >= min_bayesian]
        return viable[:n]

    async def get_ticker_data(self, ticker: str, max_cache_age_sec: float = 120.0) -> dict:
        """Return ticker scan payload, reusing fresh ranked scan cache to eliminate serial Open-Drive lag."""
        sym = str(ticker or "").strip().upper()
        if sym and max_cache_age_sec > 0:
            now = datetime.now(timezone.utc)
            for cached in _SCORE_CACHE.values():
                updated_at = cached.get("updated_at")
                if isinstance(updated_at, datetime) and (now - updated_at).total_seconds() < max_cache_age_sec:
                    for item in (cached.get("data") or []):
                        if isinstance(item, dict) and item.get("ticker") == sym and item.get("error") is None:
                            return dict(item)
        md = await asyncio.to_thread(_fetch_stock_data, ticker)
        if isinstance(md, dict) and md.get("error") is None:
            await self._enrich_bar0_rvol([md])
        return md

    def get_discovery_stats(self) -> dict:
        return self._discovery_stats
