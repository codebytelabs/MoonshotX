"""Session VWAP reclaim — long only, 10:00–14:30 ET."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from .base import StrategySignal
from .breakout import _ema_series, _session_bars, _session_vwap_stats, _sort_bars

_ET = ZoneInfo("America/New_York")


def _in_vwap_window(now_et: datetime | None = None) -> bool:
    if now_et is None:
        et = datetime.now(_ET)
    elif now_et.tzinfo is None:
        et = now_et.replace(tzinfo=_ET)
    else:
        et = now_et.astimezone(_ET)
    return (10, 0) <= (et.hour, et.minute) <= (14, 30)


class VwapReclaimStrategy:
    """Long when price reclaims session VWAP after a brief dip below."""

    async def analyze(
        self,
        ticker: str,
        data_broker,
        md: dict | None = None,
        now_et: datetime | None = None,
    ) -> StrategySignal | None:
        if not _in_vwap_window(now_et):
            return None

        md = md or {}
        try:
            bars = await data_broker.get_bars(ticker, "5Min", 78)
        except Exception:
            return None
        if not bars or len(bars) < 4:
            return None

        bars = _sort_bars(bars)
        _, sess_bars, _ = _session_bars(bars)
        vwap, _ = _session_vwap_stats(sess_bars if sess_bars else bars)
        if vwap is None or vwap <= 0:
            return None

        if len(bars) >= 20:
            closes = [float(b.get("c") or 0) for b in bars]
            ema9 = _ema_series(closes, 9)[-1]
            ema20 = _ema_series(closes, 20)[-1]
            if ema9 < ema20 * 0.999:
                return None

        last = bars[-1]
        last_o = float(last.get("o") or 0)
        last_c = float(last.get("c") or 0)
        price = float(md.get("price") or last_c)
        if price < 10 or last_c <= 0 or last_o <= 0:
            return None

        # Was below VWAP within last 3 bars; now close > VWAP and green bar
        last3 = bars[-3:]
        was_below = any(float(b.get("c") or 0) < vwap for b in last3)
        if not (was_below and last_c > vwap and last_c > last_o):
            return None

        recent3_low = min(float(b.get("l") or price) for b in last3)
        stop = min(recent3_low, vwap * 0.998)
        entry = price
        if stop >= entry:
            return None
        risk = entry - stop
        if risk < 0.0005 * entry:
            return None
        tp = entry + 2.0 * risk

        reclaim_pct = (last_c - vwap) / vwap
        conf = 0.68 + min(0.07, reclaim_pct * 20)
        ta = 65 + min(15, int(reclaim_pct * 800))

        return StrategySignal(
            ticker=ticker,
            direction="long",
            setup_type="pullback",
            entry_price=round(entry, 4),
            stop_loss=round(stop, 4),
            take_profit=round(tp, 4),
            ta_score=min(85, ta),
            confidence=round(min(0.75, conf), 3),
        )
