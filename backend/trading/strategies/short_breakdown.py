"""Short Breakdown Pod — 15m OR breakdown or failed VWAP rejection (short only)."""
from __future__ import annotations

from .base import StrategySignal
from .breakout import _atr_wilder, _session_bars, _session_vwap_stats, _sort_bars


class ShortBreakdownStrategy:
    """Short on 15m opening-range breakdown or failed VWAP rejection when VIX < 35."""

    async def analyze(self, ticker: str, data_broker, md: dict | None = None) -> StrategySignal | None:
        md = md or {}
        if float(md.get("vix") or 20) >= 35.0:
            return None

        try:
            bars = await data_broker.get_bars(ticker, "5Min", 78)
        except Exception:
            return None
        if not bars or len(bars) < 4:
            return None

        bars = _sort_bars(bars)
        _, sess_bars, or_bars = _session_bars(bars)
        active_sess = sess_bars if sess_bars else bars

        vwap, _ = _session_vwap_stats(active_sess)
        if vwap is None or vwap <= 0:
            return None

        last = active_sess[-1]
        last_o = float(last.get("o") or 0)
        last_c = float(last.get("c") or 0)
        last_v = float(last.get("v") or 0)
        price = float(md.get("price") or last_c)
        if price <= 0 or last_c <= 0 or last_o <= 0:
            return None

        or_high: float | None = None
        or_mid: float | None = None
        or_breakdown = False
        rvol = 1.0

        if 1 <= len(or_bars) <= 3 and len(active_sess) > len(or_bars):
            or_high = max(float(b.get("h") or 0) for b in or_bars)
            or_low_vals = [float(b.get("l") or 0) for b in or_bars if float(b.get("l") or 0) > 0]
            or_low = min(or_low_vals) if or_low_vals else 0.0
            if or_high > 0 and or_low > 0:
                or_mid = (or_high + or_low) / 2.0
                or_vols = [float(b.get("v") or 0) for b in or_bars if float(b.get("v") or 0) > 0]
                or_avg_v = sum(or_vols) / len(or_vols) if or_vols else 0.0
                if or_avg_v > 0:
                    rvol = last_v / or_avg_v
                    if last_c < or_low and rvol >= 1.5 and last_c < vwap:
                        or_breakdown = True

        last3 = active_sess[-3:] if len(active_sess) >= 3 else active_sess
        was_above_vwap = any(float(b.get("c") or 0) > vwap for b in last3)
        vwap_reject = was_above_vwap and last_c < last_o and last_c < vwap

        if not (or_breakdown or vwap_reject):
            return None

        entry = price
        if or_mid is not None and or_mid > entry:
            or_mid_or_high = or_mid
        elif or_high is not None and or_high > entry:
            or_mid_or_high = or_high
        else:
            or_mid_or_high = max(float(b.get("h") or 0) for b in last3)

        atr_5m = _atr_wilder(bars, 14)
        if atr_5m <= 0:
            atr_5m = float(md.get("atr") or 0)
        if atr_5m > 0:
            stop = min(or_mid_or_high, entry + 1.2 * atr_5m)
        else:
            stop = or_mid_or_high

        if stop <= entry:
            return None
        risk = stop - entry
        if risk < 0.0005 * entry:
            return None
        tp = entry - 1.8 * risk
        if tp <= 0:
            return None

        conf = 0.74 if or_breakdown else 0.69
        if or_breakdown and rvol >= 2.0:
            conf = min(0.88, conf + 0.06)
        ta = 74 if or_breakdown else 69
        if rvol >= 2.0:
            ta = min(88, ta + 6)

        return StrategySignal(
            ticker=ticker,
            direction="short",
            setup_type="short_breakdown",
            entry_price=round(entry, 4),
            stop_loss=round(stop, 4),
            take_profit=round(tp, 4),
            ta_score=ta,
            confidence=round(conf, 3),
        )
