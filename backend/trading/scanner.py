"""Universe scanner — self-updating universe with momentum & volume discovery."""
import asyncio
import logging
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

import numpy as np
import pandas as pd
import requests
import yfinance as yf

logger = logging.getLogger("moonshotx.scanner")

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
}

def _is_tradeable_ticker(sym: str) -> bool:
    """Filter out warrants, units, rights, leveraged ETFs, and malformed tickers."""
    if not sym or len(sym) > 5:
        return False
    if sym in _BLOCKED_TICKERS:
        return False
    if sym in _LEVERAGED_ETFS:
        return False
    for sfx in _SKIP_SUFFIXES:
        if sym.endswith(sfx) and len(sym) > len(sfx):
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


def _fetch_stock_data(ticker: str, regime: str = "neutral") -> dict:
    try:
        t = yf.Ticker(ticker)
        hist = t.history(period="1mo", interval="1d")
        if hist is None or len(hist) < 5:
            return {"ticker": ticker, "error": "insufficient data"}

        close = hist["Close"]
        volume = hist["Volume"]

        price = float(close.iloc[-1])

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

        gap_pct = float((close.iloc[-1] - close.iloc[-2]) / close.iloc[-2]) if len(close) >= 2 else 0.0

        # Sanitize NaN/Inf
        def _safe(v, default=0.0):
            return default if (isinstance(v, float) and (math.isnan(v) or math.isinf(v))) else v

        price = _safe(price, 0.0)
        mom_5d = _safe(mom_5d, 0.0)
        mom_20d = _safe(mom_20d, 0.0)
        vol_ratio = _safe(vol_ratio, 1.0)
        rsi = _safe(rsi, 50.0)
        atr = _safe(atr, 0.0)
        atr_pct = _safe(atr_pct, 0.0)
        gap_pct = _safe(gap_pct, 0.0)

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

        bayesian_score = round(0.3 * rsi_score + 0.25 * vol_score + 0.25 * mom_score + 0.20 * trend_score, 3)
        composite = round(
            0.25 * mom_score + 0.25 * vol_score + 0.20 * gap_contrib + 0.30 * rsi_score, 3
        )
        
        # prefer ETFs in defensive strategies
        if regime in ("fear", "extreme_fear", "bear_mode") and ticker in ("XLP", "XLV", "GLD", "TLT"):
            bayesian_score += 0.2
            composite += 0.2

        return {
            "ticker": ticker,
            "price": round(price, 2),
            "momentum_5d": round(mom_5d * 100, 2),
            "momentum_20d": round(mom_20d * 100, 2),
            "volume_ratio": round(vol_ratio, 2),
            "rsi": round(rsi, 1),
            "ema_bullish": ema_bullish,
            "atr": round(atr, 2),
            "atr_pct": round(atr_pct * 100, 2),
            "atr_ok": atr_ok,
            "bayesian_score": bayesian_score,
            "composite_score": composite,
            "daily_setup": classify_daily_setup(hist),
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

        # ── Source 2: Broad watchlist quick-scan for volume/momentum ───────
        # Fetch data for all broad watchlist stocks, keep those with
        # volume_ratio > 1.3 OR positive 5d momentum
        watchlist_hot = await self._quick_scan_watchlist(regime)
        discovered.update(watchlist_hot)

        self._dynamic_universe = sorted(discovered)
        self._last_discovery = now
        self._discovery_stats = {
            "total": len(self._dynamic_universe),
            "from_seed": len(SEED_UNIVERSE),
            "from_alpaca_active": len(alpaca_actives[:30]),
            "from_alpaca_movers": len(alpaca_movers[:20]),
            "from_watchlist_scan": len(watchlist_hot),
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

    async def get_ranked(self, n: int = 50, regime: str = "neutral") -> List[dict]:
        """Discover universe, fetch data, rank by composite score."""
        now = datetime.now(timezone.utc)
        cache_key = f"full_scan_{regime}"
        cached = _SCORE_CACHE.get(cache_key)
        if cached and (now - cached["updated_at"]).total_seconds() < _SCORE_CACHE_TTL:
            return cached["data"][:n]

        universe = await self._discover_universe(regime)
        logger.info(f"Scanning {len(universe)} stocks...")

        results = await asyncio.gather(
            *[asyncio.to_thread(_fetch_stock_data, t, regime) for t in universe],
            return_exceptions=True,
        )
        valid = [r for r in results if isinstance(r, dict) and r.get("error") is None]
        ranked = sorted(valid, key=lambda x: x["composite_score"], reverse=True)
        _SCORE_CACHE[cache_key] = {"data": ranked, "updated_at": now}
        return ranked[:n]

    async def get_top_candidates(self, n: int = 10, min_bayesian: float = 0.45, regime: str = "neutral") -> List[str]:
        """Return top n tickers that pass the Bayesian pre-gate."""
        ranked = await self.get_ranked(max(n * 2, 50), regime=regime)
        viable = [r["ticker"] for r in ranked if r["bayesian_score"] >= min_bayesian]
        return viable[:n]

    async def get_ticker_data(self, ticker: str) -> dict:
        return await asyncio.to_thread(_fetch_stock_data, ticker)

    def get_discovery_stats(self) -> dict:
        return self._discovery_stats
