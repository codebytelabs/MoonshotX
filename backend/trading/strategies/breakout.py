"""5-minute Opening Range Breakout (ORB) — long only, Phase 1."""
from __future__ import annotations

from datetime import datetime, timezone, timedelta

from .base import StrategySignal

# July = EDT (UTC-4). Good enough for Phase 1 session math.
_ET = timezone(timedelta(hours=-4))


def _parse_ts(t) -> datetime | None:
    if t is None:
        return None
    if isinstance(t, (int, float)):
        # Alpaca sometimes returns epoch ns/ms/s
        v = float(t)
        if v > 1e14:
            v /= 1e9
        elif v > 1e11:
            v /= 1e3
        return datetime.fromtimestamp(v, tz=timezone.utc)
    s = str(t).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _sort_bars(bars: list[dict]) -> list[dict]:
    return sorted(bars, key=lambda b: _parse_ts(b.get("t")) or datetime.min.replace(tzinfo=timezone.utc))


def _session_open_idx(bars: list[dict]) -> int:
    """First bar at/after 09:30 ET on the latest session date in the series."""
    if not bars:
        return 0
    dates = []
    for b in bars:
        dt = _parse_ts(b.get("t"))
        if dt is not None:
            dates.append(dt.astimezone(_ET).date())
    session_day = max(dates) if dates else datetime.now(_ET).date()
    open_et = datetime(session_day.year, session_day.month, session_day.day, 9, 30, tzinfo=_ET)
    best = 0
    for i, b in enumerate(bars):
        dt = _parse_ts(b.get("t"))
        if dt is None:
            continue
        if dt.astimezone(_ET).date() == session_day and dt >= open_et:
            return i
        if dt.astimezone(_ET).date() == session_day:
            best = i
    return best


def _minutes_since_open(dt: datetime | None) -> float:
    if dt is None:
        return 999.0
    et = dt.astimezone(_ET)
    open_et = et.replace(hour=9, minute=30, second=0, microsecond=0)
    return (et - open_et).total_seconds() / 60.0


class BreakoutStrategy:
    """5-min ORB for stocks-in-play. Long only Phase 1."""

    async def analyze(self, ticker: str, data_broker, md: dict | None = None) -> StrategySignal | None:
        md = md or {}
        try:
            bars = await data_broker.get_bars(ticker, "5Min", 78)
        except Exception:
            return None
        if not bars or len(bars) < 4:
            return None

        bars = _sort_bars(bars)
        or_i = _session_open_idx(bars)
        if len(bars) - or_i - 1 < 3:
            return None

        or_bar = bars[or_i]
        or_high = float(or_bar.get("h") or 0)
        or_low = float(or_bar.get("l") or 0)
        if or_high <= 0 or or_low <= 0:
            return None

        last = bars[-1]
        prev = bars[-2]
        last_c = float(last.get("c") or 0)
        prev_c = float(prev.get("c") or 0)
        price = float(md.get("price") or last_c)
        if price < 10 or last_c <= 0:
            return None

        # Relative volume filter
        vols = [float(b.get("v") or 0) for b in bars[or_i:-1] if float(b.get("v") or 0) > 0]
        last_v = float(last.get("v") or 0)
        avg_v = sum(vols) / len(vols) if vols else 0.0
        if avg_v > 0 and last_v < 1.5 * avg_v:
            return None

        fresh = last_c > or_high and prev_c <= or_high
        mins = _minutes_since_open(_parse_ts(last.get("t")))
        # VWAP-ish: typical price of session bars after OR
        sess = bars[or_i:]
        num = sum(((float(b["h"]) + float(b["l"]) + float(b["c"])) / 3) * float(b.get("v") or 0) for b in sess)
        den = sum(float(b.get("v") or 0) for b in sess)
        vwap = num / den if den > 0 else last_c
        continuation = last_c > or_high and last_c > vwap and mins <= 90

        if not (fresh or continuation):
            return None

        atr = float(md.get("atr") or 0)
        entry = price
        stop = or_low
        if atr > 0:
            atr_stop = entry - 0.5 * atr
            if atr_stop < stop:  # wider stop
                stop = atr_stop
        if stop >= entry:
            return None
        risk = entry - stop
        tp = entry + 2 * risk

        conf = 0.72
        if avg_v > 0 and last_v > 2.0 * avg_v:
            conf += 0.05
        conf = min(conf, 0.95)

        strength = (last_c - or_high) / or_high if or_high else 0
        ta = 70 + min(15, int(strength * 500))
        if avg_v > 0 and last_v > 2.0 * avg_v:
            ta = min(85, ta + 5)

        return StrategySignal(
            ticker=ticker,
            direction="long",
            setup_type="breakout",
            entry_price=round(entry, 4),
            stop_loss=round(stop, 4),
            take_profit=round(tp, 4),
            ta_score=ta,
            confidence=round(conf, 3),
        )
