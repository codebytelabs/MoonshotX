"""Earnings blackout & PEAD intelligence — skip pre-earnings binary events, unlock post-earnings drift."""
import asyncio
import datetime as dt_module
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional
import yfinance as yf

logger = logging.getLogger("moonshotx.earnings")

# ── Config ────────────────────────────────────────────────────────────────────
BLACKOUT_DAYS_BEFORE = 2         # don't enter N days before earnings
BLACKOUT_DAYS_AFTER = 1          # don't enter N days after earnings unless beat unlocks PEAD
PEAD_WINDOW_DAYS = 3             # days after a confirmed beat considered active PEAD
CACHE_TTL_SECONDS = 3600         # cache earnings intel for 1 hour

# ── Caches ────────────────────────────────────────────────────────────────────
_earnings_cache: Dict[str, dict] = {}
_earnings_intel_cache: Dict[str, dict] = {}


def _to_utc_datetime(val: Any) -> Optional[datetime]:
    """Normalize date / datetime / pandas Timestamp to UTC datetime."""
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.astimezone(timezone.utc) if val.tzinfo else val.replace(tzinfo=timezone.utc)
    if hasattr(val, "to_pydatetime"):
        py_dt = val.to_pydatetime()
        return py_dt.astimezone(timezone.utc) if py_dt.tzinfo else py_dt.replace(tzinfo=timezone.utc)
    if isinstance(val, dt_module.date):
        return datetime(val.year, val.month, val.day, tzinfo=timezone.utc)
    if isinstance(val, str):
        try:
            parsed = datetime.fromisoformat(val.replace("Z", "+00:00"))
            return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _safe_float(val: Any) -> Optional[float]:
    """Convert scalar/NaN to float or None."""
    if val is None:
        return None
    try:
        f = float(val)
        if f != f:  # NaN check
            return None
        return f
    except (TypeError, ValueError):
        return None


def _extract_calendar_date(cal: Any) -> Optional[datetime]:
    """Extract earnings date from yfinance calendar dict or DataFrame."""
    if cal is None:
        return None
    if isinstance(cal, dict):
        dates = cal.get("Earnings Date", [])
        if isinstance(dates, (list, tuple)) and len(dates) > 0:
            return _to_utc_datetime(dates[0])
        return _to_utc_datetime(dates)
    if hasattr(cal, "columns") and hasattr(cal, "index"):
        if "Earnings Date" in cal.index:
            return _to_utc_datetime(cal.loc["Earnings Date"].iloc[0])
    return None


def _fetch_earnings_date(ticker: str) -> Optional[datetime]:
    """Fetch next earnings date from yfinance. Returns None if unavailable."""
    try:
        t = yf.Ticker(ticker)
        return _extract_calendar_date(getattr(t, "calendar", None))
    except Exception as e:
        logger.debug(f"Earnings fetch error {ticker}: {e}")
        return None


def _extract_earnings_dates_info(
    ed_df: Any,
    now: datetime,
) -> tuple[Optional[datetime], Optional[datetime], Optional[float]]:
    """
    Parse yfinance `earnings_dates` DataFrame.
    Returns (recent_report_dt, next_upcoming_dt, recent_eps_surprise_pct).
    """
    if ed_df is None or not hasattr(ed_df, "iterrows") or getattr(ed_df, "empty", False):
        return None, None, None

    today = now.date()
    recent_dt: Optional[datetime] = None
    recent_surprise: Optional[float] = None
    recent_diff = -999
    next_dt: Optional[datetime] = None

    for idx, row in ed_df.iterrows():
        dt = _to_utc_datetime(idx)
        if dt is None:
            continue
        diff = (dt.date() - today).days

        if diff >= 0:
            if next_dt is None or dt < next_dt:
                next_dt = dt

        if -PEAD_WINDOW_DAYS <= diff <= 0:
            surprise = _safe_float(row.get("Surprise(%)") if hasattr(row, "get") else None)
            if surprise is None and hasattr(row, "get"):
                rep = _safe_float(row.get("Reported EPS"))
                est = _safe_float(row.get("EPS Estimate"))
                if rep is not None and est is not None and abs(est) > 1e-9:
                    surprise = ((rep - est) / abs(est)) * 100.0
            if surprise is not None and diff >= recent_diff:
                recent_diff = diff
                recent_dt = dt
                recent_surprise = round(surprise, 2)

    return recent_dt, next_dt, recent_surprise


def _build_intel_dict(
    earnings_date: Optional[datetime],
    eps_surprise_pct: Optional[float],
    now: Optional[datetime] = None,
    has_recent_beat: bool = False,
) -> dict:
    now = now or datetime.now(timezone.utc)
    days_until = (earnings_date.date() - now.date()).days if earnings_date is not None else 99
    earnings_beat = bool(
        has_recent_beat or (eps_surprise_pct is not None and eps_surprise_pct > 0)
    )
    pead_catalyst = bool(
        earnings_beat and (has_recent_beat or -PEAD_WINDOW_DAYS <= days_until <= 0)
    )
    return {
        "earnings_date": earnings_date,
        "days_until": days_until,
        "eps_surprise_pct": eps_surprise_pct,
        "earnings_beat": earnings_beat,
        "pead_catalyst": pead_catalyst,
    }


def _fetch_earnings_intel(ticker: str) -> dict:
    """
    Fetch & cache (1h TTL) earnings date + EPS surprise intelligence via yfinance.
    Returns:
      {earnings_date, days_until, eps_surprise_pct, earnings_beat, pead_catalyst}
    """
    sym = ticker.upper().strip()
    now = datetime.now(timezone.utc)
    cached = _earnings_intel_cache.get(sym)
    if cached and (now - cached["fetched_at"]).total_seconds() < CACHE_TTL_SECONDS:
        return dict(cached["intel"])

    cal_date = _fetch_earnings_date(sym)
    recent_dt: Optional[datetime] = None
    next_dt: Optional[datetime] = None
    eps_surprise_pct: Optional[float] = None

    try:
        t = yf.Ticker(sym)
        ed_df = getattr(t, "earnings_dates", None)
        recent_dt, next_dt, eps_surprise_pct = _extract_earnings_dates_info(ed_df, now)
    except Exception as e:
        logger.debug(f"Earnings surprise fetch error {sym}: {e}")

    # Prefer calendar date if available; otherwise recent report in blackout window or next upcoming
    earnings_date = cal_date
    if earnings_date is None:
        if recent_dt is not None and -BLACKOUT_DAYS_AFTER <= (recent_dt.date() - now.date()).days <= 0:
            earnings_date = recent_dt
        else:
            earnings_date = next_dt or recent_dt

    has_recent_beat = bool(
        recent_dt is not None
        and eps_surprise_pct is not None
        and eps_surprise_pct > 0
    )
    intel = _build_intel_dict(
        earnings_date=earnings_date,
        eps_surprise_pct=eps_surprise_pct,
        now=now,
        has_recent_beat=has_recent_beat,
    )
    _earnings_intel_cache[sym] = {"intel": intel, "fetched_at": now}
    _earnings_cache[sym] = {"date": earnings_date, "fetched_at": now}
    return dict(intel)


def get_cached_earnings_intel(ticker: str) -> Optional[dict]:
    """O(1) non-blocking cache lookup for earnings intel. Never hits network."""
    sym = ticker.upper().strip()
    now = datetime.now(timezone.utc)
    cached = _earnings_intel_cache.get(sym)
    if cached and (now - cached["fetched_at"]).total_seconds() < CACHE_TTL_SECONDS:
        return dict(cached["intel"])
    return None


async def get_earnings_date(ticker: str) -> Optional[datetime]:
    """Get cached or fresh earnings date."""
    sym = ticker.upper().strip()
    now = datetime.now(timezone.utc)
    cached = _earnings_cache.get(sym) or _earnings_cache.get(ticker)
    if cached and (now - cached["fetched_at"]).total_seconds() < CACHE_TTL_SECONDS:
        return cached["date"]

    earnings_date = await asyncio.to_thread(_fetch_earnings_date, sym)
    _earnings_cache[sym] = {"date": earnings_date, "fetched_at": now}
    return earnings_date


async def get_post_earnings_status(ticker: str) -> dict:
    """Get cached or fresh earnings surprise & PEAD status for a ticker."""
    sym = ticker.upper().strip()
    now = datetime.now(timezone.utc)
    cached = _earnings_intel_cache.get(sym)
    if cached and (now - cached["fetched_at"]).total_seconds() < CACHE_TTL_SECONDS:
        return dict(cached["intel"])
    return await asyncio.to_thread(_fetch_earnings_intel, sym)


async def get_days_to_earnings(ticker: str) -> int:
    """Return days until next/recent earnings, or 99 if unknown."""
    status = await get_post_earnings_status(ticker)
    return int(status.get("days_until", 99))


async def is_in_blackout(ticker: str) -> tuple[bool, str]:
    """
    Check if ticker is in earnings blackout window.
    - Blocks pre-earnings binary risk: 0 < days_until <= BLACKOUT_DAYS_BEFORE,
      or days_until == 0 when no beat is reported yet.
    - Unlocks PEAD: -BLACKOUT_DAYS_AFTER <= days_until <= 0 AND beat confirmed
      (eps_surprise_pct > 0 or earnings_beat True).
    """
    status = await get_post_earnings_status(ticker)
    earnings_date: Optional[datetime] = status.get("earnings_date")
    if earnings_date is None:
        return False, "no_earnings_data"

    days_until = int(status.get("days_until", 99))
    eps_surprise_pct = status.get("eps_surprise_pct")
    earnings_beat = bool(status.get("earnings_beat"))

    if 0 < days_until <= BLACKOUT_DAYS_BEFORE:
        return True, f"earnings in {days_until}d ({earnings_date.strftime('%Y-%m-%d')})"

    if -BLACKOUT_DAYS_AFTER <= days_until <= 0:
        has_beat = earnings_beat or (eps_surprise_pct is not None and eps_surprise_pct > 0)
        if has_beat:
            if eps_surprise_pct is not None:
                return False, f"post_earnings_pead (beat +{eps_surprise_pct:.1f}%)"
            return False, "post_earnings_pead (beat)"
        return True, f"earnings in {days_until}d ({earnings_date.strftime('%Y-%m-%d')})"

    return False, f"earnings clear ({days_until}d away)"


async def batch_check_blackout(tickers: list[str]) -> Dict[str, tuple[bool, str]]:
    """Check multiple tickers in parallel."""
    results = await asyncio.gather(
        *[is_in_blackout(t) for t in tickers],
        return_exceptions=True,
    )
    out = {}
    for ticker, result in zip(tickers, results):
        if isinstance(result, Exception):
            out[ticker] = (False, f"error: {result}")
        else:
            out[ticker] = result
    return out
