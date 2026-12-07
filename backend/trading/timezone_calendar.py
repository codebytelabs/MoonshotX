"""Eastern-time market calendar, macro freeze windows, and closed-bar filtering."""
from __future__ import annotations

import math
import os
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
_UTC = timezone.utc

# ── NYSE Full-Day Holidays (2026–2027) ────────────────────────────────────────
NYSE_HOLIDAYS: dict[str, str] = {
    # 2026
    "2026-01-01": "New Year's Day",
    "2026-01-19": "Martin Luther King Jr. Day",
    "2026-02-16": "Presidents' Day",
    "2026-04-03": "Good Friday",
    "2026-05-25": "Memorial Day",
    "2026-06-19": "Juneteenth National Independence Day",
    "2026-07-03": "Independence Day (Observed)",
    "2026-09-07": "Labor Day",
    "2026-11-26": "Thanksgiving Day",
    "2026-12-25": "Christmas Day",
    # 2027
    "2027-01-01": "New Year's Day",
    "2027-01-18": "Martin Luther King Jr. Day",
    "2027-02-15": "Presidents' Day",
    "2027-03-26": "Good Friday",
    "2027-05-31": "Memorial Day",
    "2027-06-18": "Juneteenth National Independence Day (Observed)",
    "2027-07-05": "Independence Day (Observed)",
    "2027-09-06": "Labor Day",
    "2027-11-25": "Thanksgiving Day",
    "2027-12-24": "Christmas Day (Observed)",
}

# ── NYSE 1:00 PM ET Early-Close Sessions (2026–2027) ─────────────────────────
NYSE_EARLY_CLOSE: dict[str, str] = {
    "2026-11-27": "day after Thanksgiving",
    "2026-12-24": "Christmas Eve",
    "2027-11-26": "day after Thanksgiving",
}

# ── Scheduled FOMC Decision Dates (14:00 ET release, 2026–2027) ───────────────
FOMC_DECISION_DATES: set[str] = {
    # 2026
    "2026-01-28",
    "2026-03-18",
    "2026-04-29",
    "2026-06-17",
    "2026-07-29",
    "2026-09-16",
    "2026-10-28",
    "2026-12-09",
    # 2027
    "2027-01-27",
    "2027-03-17",
    "2027-04-28",
    "2027-06-09",
    "2027-07-28",
    "2027-09-15",
    "2027-10-27",
    "2027-11-17",
}

# ── Scheduled BLS CPI & NFP Release Dates (08:30 ET release, 2026–2027) ───────
CPI_NFP_DATES: set[str] = {
    # 2026 NFP
    "2026-01-09",
    "2026-02-11",
    "2026-03-06",
    "2026-04-03",
    "2026-05-08",
    "2026-06-05",
    "2026-07-02",
    "2026-08-07",
    "2026-09-04",
    "2026-10-02",
    "2026-11-06",
    "2026-12-04",
    # 2026 CPI
    "2026-01-13",
    "2026-02-13",
    "2026-03-11",
    "2026-04-10",
    "2026-05-12",
    "2026-06-10",
    "2026-07-14",
    "2026-08-12",
    "2026-09-11",
    "2026-10-14",
    "2026-11-10",
    "2026-12-10",
    # 2027 NFP
    "2027-01-08",
    "2027-02-05",
    "2027-03-05",
    "2027-04-02",
    "2027-05-07",
    "2027-06-04",
    "2027-07-02",
    "2027-08-06",
    "2027-09-03",
    "2027-10-08",
    "2027-11-05",
    "2027-12-03",
    # 2027 CPI
    "2027-01-13",
    "2027-02-11",
    "2027-03-10",
    "2027-04-13",
    "2027-05-12",
    "2027-06-10",
    "2027-07-14",
    "2027-08-11",
    "2027-09-14",
    "2027-10-14",
    "2027-11-10",
    "2027-12-10",
}


def _coerce_date(d: date) -> date:
    """Normalize a date or datetime to an ET calendar date."""
    if isinstance(d, datetime):
        return to_et(d).date()
    return d


def now_et() -> datetime:
    """Return current timezone-aware datetime in US/Eastern."""
    return datetime.now(ET)


def to_et(dt: datetime) -> datetime:
    """Convert a datetime (naive assumed UTC) to US/Eastern."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_UTC)
    return dt.astimezone(ET)


def parse_ts(t) -> datetime | None:
    """Parse an ISO timestamp or epoch (s/ms/ns) into a UTC-aware datetime."""
    if t is None or isinstance(t, bool):
        return None
    if isinstance(t, datetime):
        return t.replace(tzinfo=_UTC) if t.tzinfo is None else t.astimezone(_UTC)
    if isinstance(t, (int, float)):
        val = float(t)
        if math.isnan(val) or math.isinf(val):
            return None
        abs_val = abs(val)
        if abs_val >= 1e16:
            val /= 1e9
        elif abs_val >= 1e12:
            val /= 1e3
        try:
            return datetime.fromtimestamp(val, tz=_UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(t, str):
        s = t.strip()
        if not s:
            return None
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return None
        return dt.replace(tzinfo=_UTC) if dt.tzinfo is None else dt.astimezone(_UTC)
    return None


def is_trading_day(d: date) -> bool:
    """Return True if d is an NYSE trading day (weekday and not a holiday)."""
    day = _coerce_date(d)
    return day.weekday() < 5 and day.isoformat() not in NYSE_HOLIDAYS


def session_open_et(d: date) -> datetime:
    """Return regular NYSE open (09:30 ET) for date d."""
    day = _coerce_date(d)
    return datetime(day.year, day.month, day.day, 9, 30, tzinfo=ET)


def session_close_et(d: date) -> datetime:
    """Return NYSE close (13:00 ET on early close, else 16:00 ET) for date d."""
    day = _coerce_date(d)
    close_hour = 13 if day.isoformat() in NYSE_EARLY_CLOSE else 16
    return datetime(day.year, day.month, day.day, close_hour, 0, tzinfo=ET)


def eod_no_entry_et(d: date) -> datetime:
    """Return the EOD no-new-entry cutoff (30 minutes before close)."""
    return session_close_et(d) - timedelta(minutes=30)


def eod_force_close_et(d: date) -> datetime:
    """Return the EOD force-liquidation cutoff (15 minutes before close)."""
    return session_close_et(d) - timedelta(minutes=15)


def market_close_utc(d: date | None = None) -> datetime:
    """Return NYSE session close in UTC for date d (defaults to today ET)."""
    day = now_et().date() if d is None else _coerce_date(d)
    return session_close_et(day).astimezone(_UTC)


def is_macro_freeze(now: datetime | None = None) -> tuple[bool, str]:
    """Return (True, reason) during CPI/NFP 08:25-08:45 ET or FOMC 13:55-14:45 ET."""
    if os.getenv("MACRO_FREEZE_ENABLED", "true").strip().lower() in ("0", "false", "no", "off"):
        return False, ""

    ref = now_et() if now is None else to_et(now)
    day_str = ref.date().isoformat()
    t_et = ref.timetz().replace(tzinfo=None)

    if day_str in CPI_NFP_DATES and time(8, 25) <= t_et <= time(8, 45):
        return True, f"CPI/NFP macro freeze ({day_str} 08:25-08:45 ET)"

    if day_str in FOMC_DECISION_DATES and time(13, 55) <= t_et <= time(14, 45):
        return True, f"FOMC decision freeze ({day_str} 13:55-14:45 ET)"

    return False, ""


def filter_closed_bars(
    bars: list[dict],
    interval_sec: int = 300,
    now: datetime | None = None,
) -> list[dict]:
    """Drop bars missing OHLC (o,h,l,c) or whose bar window has not yet closed."""
    if not bars:
        return []

    ref_now = datetime.now(_UTC) if now is None else (
        now.replace(tzinfo=_UTC) if now.tzinfo is None else now.astimezone(_UTC)
    )
    duration = timedelta(seconds=interval_sec)
    closed: list[dict] = []

    for bar in bars:
        if not isinstance(bar, dict):
            continue
        valid_ohlc = True
        for key in ("o", "h", "l", "c"):
            val = bar.get(key)
            if val is None:
                valid_ohlc = False
                break
            try:
                fval = float(val)
            except (TypeError, ValueError):
                valid_ohlc = False
                break
            if math.isnan(fval) or math.isinf(fval):
                valid_ohlc = False
                break
        if not valid_ohlc:
            continue

        ts_raw = bar.get("t") if bar.get("t") is not None else bar.get("timestamp")
        bar_start = parse_ts(ts_raw)
        if bar_start is None:
            continue
        if bar_start + duration > ref_now:
            continue
        closed.append(bar)

    return closed
