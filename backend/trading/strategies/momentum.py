"""Intraday Momentum Pod — EMA9 > EMA21, Wilder RSI(14), VWAP, 15m trend, RVOL."""
from __future__ import annotations

from .base import StrategySignal
from .breakout import (
    _atr_wilder,
    _ema_series,
    _session_bars,
    _session_vwap_stats,
    _sort_bars,
    _wilder_rsi_series,
)


class MomentumStrategy:
    """5m momentum continuation with 15m EMA10 alignment and volume confirmation."""

    async def analyze(self, ticker: str, data_broker, md: dict | None = None) -> StrategySignal | None:
        md = md or {}
        try:
            bars = await data_broker.get_bars(ticker, "5Min", 78)
        except Exception:
            return None
        if not bars or len(bars) < 22:
            return None

        bars = _sort_bars(bars)
        closes = [float(b.get("c") or 0) for b in bars]
        last = bars[-1]
        last_c = closes[-1]
        price = float(md.get("price") or last_c)
        if price <= 0 or last_c <= 0 or any(c <= 0 for c in closes):
            return None

        ema9 = _ema_series(closes, 9)[-1]
        ema21 = _ema_series(closes, 21)[-1]
        if ema9 <= ema21:
            return None

        rsi_series = _wilder_rsi_series(closes, 14)
        if not rsi_series or not (42.0 <= rsi_series[-1] <= 73.0):
            return None

        _, sess_bars, _ = _session_bars(bars)
        vwap, _ = _session_vwap_stats(sess_bars if sess_bars else bars)
        if vwap is None or last_c <= vwap:
            return None

        # Compare current 5m bar against recent prior 10 bars (50m rolling baseline)
        # rather than all 77 prior bars, which include yesterday's opening/closing spikes.
        vols = [float(b.get("v") or 0) for b in bars[:-1] if float(b.get("v") or 0) > 0]
        recent_vols = vols[-10:] if len(vols) >= 10 else vols
        avg_v = sum(recent_vols) / len(recent_vols) if recent_vols else 0.0
        last_v = float(last.get("v") or 0)
        if avg_v <= 0 or last_v < 1.2 * avg_v:
            return None

        # 15m trend proxy: every 3rd bar ending at the latest bar
        closes_15m = closes[::-3][::-1]
        ema10_15m = _ema_series(closes_15m, 10)
        if len(ema10_15m) < 2 or ema10_15m[-1] <= ema10_15m[-2] or last_c <= ema10_15m[-1]:
            return None

        atr_5m = _atr_wilder(bars, 14)
        if atr_5m <= 0:
            atr_5m = float(md.get("atr") or 0)
        if atr_5m <= 0:
            return None

        entry = price
        stop = entry - 1.2 * atr_5m
        risk = entry - stop
        if risk < 0.0005 * entry:
            return None
        tp = entry + 2.0 * risk

        vol_ratio = last_v / avg_v
        ema_spread = (ema9 - ema21) / ema21
        conf = min(0.88, 0.70 + min(0.10, (vol_ratio - 1.3) * 0.08) + min(0.08, ema_spread * 10))
        ta = min(90, 70 + int(min(10, ema_spread * 1000)) + int(min(10, (vol_ratio - 1.3) * 5)))

        return StrategySignal(
            ticker=ticker,
            direction="long",
            setup_type="momentum",
            entry_price=round(entry, 4),
            stop_loss=round(stop, 4),
            take_profit=round(tp, 4),
            ta_score=ta,
            confidence=round(conf, 3),
        )
