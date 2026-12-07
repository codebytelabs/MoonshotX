"""Daily market comparison logger — records system performance vs major indices.

Runs automatically after EOD force-close. Appends a markdown table row to
PERFORMANCE_LOG.md at the project root so performance can be tracked over time.
"""
import asyncio
import logging
import os
from datetime import datetime, timezone, date
from pathlib import Path
from typing import Dict, Optional

import yfinance as yf

logger = logging.getLogger("moonshotx.market_compare")

# Project root — PERFORMANCE_LOG.md lives here
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def _resolve_log_file() -> Path:
    """Resolve performance log path: explicit env > per-account > default."""
    explicit = os.environ.get("PERFORMANCE_LOG_PATH")
    if explicit:
        return Path(explicit)
    account_label = os.environ.get("ACCOUNT_LABEL")
    if account_label:
        return _PROJECT_ROOT / f"PERFORMANCE_LOG_{account_label}.md"
    return _PROJECT_ROOT / "PERFORMANCE_LOG.md"

# Indices + sector ETFs to compare against
_BENCHMARKS = {
    "SPY": "S&P 500",
    "QQQ": "Nasdaq 100",
    "DIA": "Dow Jones",
    "IWM": "Russell 2000",
    "SMH": "Semiconductors",
    "XLK": "Technology",
    "XLE": "Energy",
    "ARKK": "ARK Innovation",
}

_HEADER = """# MoonshotX — Daily Performance Log

> Auto-generated after each market close. Compares MoonshotX portfolio returns against major indices.

---

## Daily Comparison

| Date | MoonshotX | SPY | QQQ | DIA | IWM | SMH | XLK | XLE | ARKK | Regime | Notes |
|------|-----------|-----|-----|-----|-----|-----|-----|-----|------|--------|-------|
"""


def _fetch_index_returns() -> Dict[str, Optional[float]]:
    """Fetch today's return for each benchmark index."""
    results = {}
    for sym in _BENCHMARKS:
        try:
            t = yf.Ticker(sym)
            hist = t.history(period="5d", interval="1d")
            if hist is None or len(hist) < 2:
                results[sym] = None
                continue
            last_close = float(hist["Close"].iloc[-1])
            prev_close = float(hist["Close"].iloc[-2])
            ret = (last_close / prev_close - 1) * 100
            results[sym] = round(ret, 2)
        except Exception as e:
            logger.warning(f"[MARKET_COMPARE] Failed to fetch {sym}: {e}")
            results[sym] = None
    return results


def _calc_portfolio_return(start_equity: float, end_equity: float) -> float:
    """Calculate portfolio daily return percentage."""
    if start_equity <= 0:
        return 0.0
    return round((end_equity / start_equity - 1) * 100, 2)


def _fmt_ret(val: Optional[float]) -> str:
    """Format return value for markdown table."""
    if val is None:
        return "N/A"
    sign = "+" if val >= 0 else ""
    return f"{sign}{val:.2f}%"


def _ensure_log_file():
    """Create the log file with header if it doesn't exist."""
    log_file = _resolve_log_file()
    log_file.parent.mkdir(parents=True, exist_ok=True)
    if not log_file.exists():
        log_file.write_text(_HEADER)
        logger.info(f"[MARKET_COMPARE] Created {log_file}")


def _trading_date_str() -> str:
    """US/Eastern trading session date (YYYY-MM-DD)."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    except ImportError:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _date_already_logged(today_str: str) -> bool:
    """Return True if today's row already exists in PERFORMANCE_LOG.md."""
    log_file = _resolve_log_file()
    if not log_file.exists():
        return False
    try:
        content = log_file.read_text()
        return f"| {today_str} |" in content
    except OSError:
        return False


async def log_daily_comparison(
    start_equity: float,
    end_equity: float,
    regime: str,
    notes: str = "",
) -> dict:
    """Fetch index returns, calculate portfolio return, append to PERFORMANCE_LOG.md.

    Args:
        start_equity: Portfolio value at start of day (previous close equity).
        end_equity: Portfolio value at end of day.
        regime: Market regime for the day.
        notes: Optional notes (e.g., "Day 1", "new sizing logic").

    Returns:
        dict with all return values for broadcasting/DB storage.
    """
    today_str = _trading_date_str()
    if _date_already_logged(today_str):
        logger.info(f"[MARKET_COMPARE] Skipping — {today_str} already logged")
        return {
            "date": today_str,
            "portfolio_return_pct": _calc_portfolio_return(start_equity, end_equity),
            "start_equity": start_equity,
            "end_equity": end_equity,
            "regime": regime,
            "index_returns": {},
            "notes": "duplicate_skip",
            "logged_at": datetime.now(timezone.utc).isoformat(),
        }

    logger.info(f"[MARKET_COMPARE] Generating daily comparison for {today_str}")

    # Fetch index returns in a thread to avoid blocking
    index_returns = await asyncio.to_thread(_fetch_index_returns)

    portfolio_ret = _calc_portfolio_return(start_equity, end_equity)

    # Build the markdown table row
    row_parts = [
        today_str,
        f"**{_fmt_ret(portfolio_ret)}**",
    ]
    for sym in _BENCHMARKS:
        row_parts.append(_fmt_ret(index_returns.get(sym)))
    row_parts.append(regime)
    row_parts.append(notes)

    row = "| " + " | ".join(row_parts) + " |"

    # Append to log file
    _ensure_log_file()
    log_file = _resolve_log_file()
    with open(log_file, "a") as f:
        f.write(row + "\n")

    logger.info(f"[MARKET_COMPARE] Logged: MoonshotX={_fmt_ret(portfolio_ret)} vs SPY={_fmt_ret(index_returns.get('SPY'))} QQQ={_fmt_ret(index_returns.get('QQQ'))}")

    # Return summary for DB/broadcast
    summary = {
        "date": today_str,
        "portfolio_return_pct": portfolio_ret,
        "start_equity": start_equity,
        "end_equity": end_equity,
        "regime": regime,
        "index_returns": index_returns,
        "notes": notes,
        "logged_at": datetime.now(timezone.utc).isoformat(),
    }
    return summary
