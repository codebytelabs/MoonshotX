"""Session VWAP reclaim — long only, 10:00–14:30 ET, Phase 1."""
from __future__ import annotations

from datetime import datetime, timezone, timedelta

from .base import StrategySignal

_ET = timezone(timedelta(hours=-4))  # EDT in July


def _in_vwap_window() -> bool:
    et = datetime.now(_ET)
    if et.hour < 10 or et.hour > 14:
        return False
    if et.hour == 14 and et.minute > 30:
        return False
    return True


def _session_vwap(bars: list[dict]) -> float | None:
    num = den = 0.0
    for b in bars:
        h, l, c = float(b.get("h") or 0), float(b.get("l") or 0), float(b.get("c") or 0)
        v = float(b.get("v") or 0)
        if h <= 0 or l <= 0 or c <= 0 or v <= 0:
            continue
        num += ((h + l + c) / 3) * v
        den += v
    if den <= 0:
        return None
    return num / den


class VwapReclaimStrategy:
    """Long when price reclaims session VWAP after a brief dip below."""

    async def analyze(self, ticker: str, data_broker, md: dict | None = None) -> StrategySignal | None:
        if not _in_vwap_window():
            return None

        md = md or {}
        try:
            bars = await data_broker.get_bars(ticker, "5Min", 78)
        except Exception:
            return None
        if not bars or len(bars) < 4:
            return None

        vwap = _session_vwap(bars)
        if vwap is None or vwap <= 0:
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
        tp = entry + 2 * risk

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
