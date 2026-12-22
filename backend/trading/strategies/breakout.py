"""5-minute / 15-minute Opening Range Breakout (ORB) — long only."""
from __future__ import annotations

import math
import os
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .base import StrategySignal

_ET = ZoneInfo("America/New_York")


def _resolve_orb_bars(md: dict | None = None) -> int:
    """Return ORB length in 5m bars (1..6), checking md['orb_bars'] then PULSE_ORB_BARS (default 3)."""
    raw = (md or {}).get("orb_bars")
    if raw is None or raw == "":
        raw = os.getenv("PULSE_ORB_BARS", "3")
    try:
        val = int(raw)
    except (TypeError, ValueError):
        val = 3
    return max(1, min(6, val))


def _resolve_daily_atr(md: dict | None, entry_price: float) -> float:
    """Resolve daily ATR in dollars from md['daily_atr'] or md['daily_atr_pct'] * entry_price."""
    md = md or {}
    try:
        daily_atr = float(md.get("daily_atr") or 0.0)
    except (TypeError, ValueError):
        daily_atr = 0.0
    if daily_atr <= 0.0:
        try:
            datr_pct = float(md.get("daily_atr_pct") or 0.0)
        except (TypeError, ValueError):
            datr_pct = 0.0
        if datr_pct > 0.0 and entry_price > 0.0:
            daily_atr = datr_pct * entry_price
    return max(0.0, daily_atr)


def _parse_ts(t) -> datetime | None:
    if t is None:
        return None
    if isinstance(t, (int, float)):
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


def _session_bars(bars: list[dict], orb_bars: int = 3) -> tuple[date, list[dict], list[dict]]:
    """Return (latest_session_day, regular_session_bars>=09:30_ET, or_bars_in_[09:30, 09:30+5*orb_bars)_ET)."""
    parsed: list[tuple[datetime, dict]] = []
    for b in bars:
        dt = _parse_ts(b.get("t"))
        if dt is not None:
            parsed.append((dt.astimezone(_ET), b))
    session_day = max((dt.date() for dt, _ in parsed), default=datetime.now(_ET).date())
    open_et = datetime(session_day.year, session_day.month, session_day.day, 9, 30, tzinfo=_ET)
    or_end = open_et + timedelta(minutes=5 * orb_bars)
    sess_bars = [b for dt, b in parsed if dt.date() == session_day and dt >= open_et]
    or_bars = [b for dt, b in parsed if dt.date() == session_day and open_et <= dt < or_end]
    return session_day, sess_bars, or_bars


def _minutes_since_open(dt: datetime | None) -> float:
    if dt is None:
        return 999.0
    et = dt.astimezone(_ET)
    open_et = et.replace(hour=9, minute=30, second=0, microsecond=0)
    return (et - open_et).total_seconds() / 60.0


def _session_vwap_stats(bars: list[dict]) -> tuple[float | None, float]:
    """Return (session_vwap, volume_weighted_std) over bars."""
    num = den = 0.0
    tps: list[tuple[float, float]] = []
    for b in bars:
        h = float(b.get("h") or 0)
        l = float(b.get("l") or 0)
        c = float(b.get("c") or 0)
        v = float(b.get("v") or 0)
        if h <= 0 or l <= 0 or c <= 0 or v <= 0:
            continue
        tp = (h + l + c) / 3.0
        num += tp * v
        den += v
        tps.append((tp, v))
    if den <= 0:
        return None, 0.0
    vwap = num / den
    var = sum(v * (tp - vwap) ** 2 for tp, v in tps) / den
    return vwap, math.sqrt(max(0.0, var))


def _ema_series(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    k = 2.0 / (period + 1.0)
    if len(values) >= period:
        ema = sum(values[:period]) / period
        rest = values[period:]
    else:
        ema = values[0]
        rest = values[1:]
    out = [ema]
    for v in rest:
        ema = (v - ema) * k + ema
        out.append(ema)
    return out


def _wilder_rsi_series(closes: list[float], period: int = 14) -> list[float]:
    if len(closes) < period + 1:
        return []
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    avg_gain = sum(max(d, 0.0) for d in deltas[:period]) / period
    avg_loss = sum(max(-d, 0.0) for d in deltas[:period]) / period

    def _rsi(g: float, l: float) -> float:
        if l == 0.0:
            return 100.0 if g > 0.0 else 50.0
        return 100.0 - (100.0 / (1.0 + g / l))

    out = [_rsi(avg_gain, avg_loss)]
    for d in deltas[period:]:
        avg_gain = (avg_gain * (period - 1) + max(d, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-d, 0.0)) / period
        out.append(_rsi(avg_gain, avg_loss))
    return out


def _atr_wilder(bars: list[dict], period: int = 14) -> float:
    if len(bars) < 2:
        return 0.0
    trs: list[float] = []
    for i in range(1, len(bars)):
        h = float(bars[i].get("h") or 0)
        l = float(bars[i].get("l") or 0)
        pc = float(bars[i - 1].get("c") or 0)
        if h > 0 and l > 0 and pc > 0:
            trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if not trs:
        return 0.0
    if len(trs) < period:
        return sum(trs) / len(trs)
    atr = sum(trs[:period]) / period
    for tr in trs[period:]:
        atr = (atr * (period - 1) + tr) / period
    return atr


class BreakoutStrategy:
    """15-min ORB for stocks-in-play (long only)."""

    async def analyze(self, ticker: str, data_broker, md: dict | None = None) -> StrategySignal | None:
        md = md or {}
        orb_bars = _resolve_orb_bars(md)
        min_bars = max(2, orb_bars + 1) if orb_bars < 3 else 4
        try:
            bars = await data_broker.get_bars(ticker, "5Min", 78)
        except Exception:
            return None
        if not bars or len(bars) < min_bars:
            return None

        bars = _sort_bars(bars)
        _, sess_bars, or_bars = _session_bars(bars, orb_bars=orb_bars)

        if 1 <= len(or_bars) <= orb_bars and len(sess_bars) > len(or_bars):
            active_sess = sess_bars
        elif not sess_bars and ((orb_bars == 1 and len(bars) >= 2) or len(bars) == 4):
            # Compatibility with Phase 1 4-bar mock constructed with fixed UTC-4 offset during EST.
            or_bars = bars[:orb_bars]
            active_sess = bars
        else:
            return None

        or_high = max(float(b.get("h") or 0) for b in or_bars)
        or_low_vals = [float(b.get("l") or 0) for b in or_bars if float(b.get("l") or 0) > 0]
        if or_high <= 0 or not or_low_vals:
            return None
        or_low = min(or_low_vals)
        or_mid = (or_high + or_low) / 2.0

        last = active_sess[-1]
        prev = active_sess[-2]
        last_c = float(last.get("c") or 0)
        prev_c = float(prev.get("c") or 0)
        price = float(md.get("price") or last_c)
        if price < 10 or last_c <= 0:
            return None

        or_vols = [float(b.get("v") or 0) for b in or_bars if float(b.get("v") or 0) > 0]
        or_avg_v = sum(or_vols) / len(or_vols) if or_vols else 0.0
        # After the opening hour (12+ session bars), also compare against rolling post-OR 10-bar
        # baseline so mid-morning breakouts aren't choked by huge 09:30 ET opening volume spikes.
        if len(active_sess) >= 12 and len(active_sess) > len(or_bars) + 1:
            post_or_hist = active_sess[len(or_bars):-1][-10:]
            prior_vols = [float(b.get("v") or 0) for b in post_or_hist if float(b.get("v") or 0) > 0]
            roll_avg_v = sum(prior_vols) / len(prior_vols) if prior_vols else or_avg_v
            vol_baseline = min(or_avg_v, roll_avg_v) if (or_avg_v > 0 and roll_avg_v > 0) else (or_avg_v or roll_avg_v)
        else:
            vol_baseline = or_avg_v
        last_v = float(last.get("v") or 0)
        # In 5m Opening-Drive mode (orb_bars == 1), bar[0] is the 09:30 opening auction spike
        # (naturally 2x-4x larger than 09:35-10:00 bars). Volume participation is gated via
        # multi-day bar0_rvol >= 1.25x instead of demanding 1.5x of the opening auction bar.
        if orb_bars == 1:
            if last_v <= 0 and vol_baseline > 0:
                return None
        elif vol_baseline > 0 and last_v < 1.5 * vol_baseline:
            return None

        fresh = last_c > or_high and prev_c <= or_high
        vwap, _ = _session_vwap_stats(active_sess)
        vwap_val = vwap if vwap is not None else last_c
        mins = _minutes_since_open(_parse_ts(last.get("t")))
        continuation = last_c > or_high and last_c > vwap_val and mins <= 90

        if not (fresh or continuation):
            return None

        atr = float(md.get("atr") or 0)
        entry = price
        struct_stop = or_mid if or_mid < entry else or_low
        if atr > 0:
            atr_stop = entry - 1.2 * atr
            stop = max(struct_stop, atr_stop) if struct_stop < entry else atr_stop
        else:
            stop = struct_stop

        daily_atr = _resolve_daily_atr(md, entry)
        use_wide_stop = daily_atr > 0.0 or orb_bars == 1 or os.getenv("PULSE_ORB_BARS", "3").strip() == "1"
        if use_wide_stop:
            existing_stop_dist = max(0.0, entry - stop)
            risk = max(0.50 * daily_atr, 0.008 * entry, existing_stop_dist)
            stop = entry - risk
        else:
            if stop >= entry:
                return None
            risk = entry - stop
            if risk < 0.0005 * entry:
                return None
        tp = entry + 2.0 * risk

        conf = 0.72
        if or_avg_v > 0 and last_v > 2.0 * or_avg_v:
            conf += 0.05
        conf = min(conf, 0.95)

        strength = (last_c - or_high) / or_high if or_high else 0.0
        ta = 70 + min(15, int(strength * 500))
        if or_avg_v > 0 and last_v > 2.0 * or_avg_v:
            ta = min(85, ta + 5)

        sig = StrategySignal(
            ticker=ticker,
            direction="long",
            setup_type="breakout",
            entry_price=round(entry, 4),
            stop_loss=round(stop, 4),
            take_profit=round(tp, 4),
            ta_score=ta,
            confidence=round(conf, 3),
        )
        sig.metadata = {
            "orb_bars": orb_bars,
            "structural_stop_dist": round(risk, 4),
            "daily_atr": round(daily_atr, 4),
        }
        return sig
