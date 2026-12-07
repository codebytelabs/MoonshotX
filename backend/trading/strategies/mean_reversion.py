"""Mean Reversion Pod — Wilder RSI(14) oversold bounce + -2sigma VWAP band."""
from __future__ import annotations

from .base import StrategySignal
from .breakout import (
    _atr_wilder,
    _session_bars,
    _session_vwap_stats,
    _sort_bars,
    _wilder_rsi_series,
)


class MeanReversionStrategy:
    """Long on oversold RSI reversal off -2*vwap_std band with volume expansion."""

    async def analyze(self, ticker: str, data_broker, md: dict | None = None) -> StrategySignal | None:
        md = md or {}
        try:
            bars = await data_broker.get_bars(ticker, "5Min", 78)
        except Exception:
            return None
        if not bars or len(bars) < 20:
            return None

        bars = _sort_bars(bars)
        closes = [float(b.get("c") or 0) for b in bars]
        last = bars[-1]
        prev = bars[-2]
        last_o = float(last.get("o") or 0)
        last_c = closes[-1]
        last_l = float(last.get("l") or 0)
        prev_c = float(prev.get("c") or 0)
        price = float(md.get("price") or last_c)
        if price <= 0 or last_c <= 0 or last_o <= 0 or any(c <= 0 for c in closes):
            return None

        rsi_series = _wilder_rsi_series(closes, 14)
        if len(rsi_series) < 3:
            return None
        if not (any(r < 28.0 for r in rsi_series[-3:]) and rsi_series[-1] > 32.0):
            return None

        _, sess_bars, _ = _session_bars(bars)
        vwap, vwap_std = _session_vwap_stats(sess_bars if sess_bars else bars)
        if vwap is None or vwap <= 0 or vwap_std <= 0:
            return None

        lower_band = vwap - 2.0 * vwap_std
        if not (last_l <= lower_band or prev_c <= lower_band):
            return None

        vols = [float(b.get("v") or 0) for b in bars[:-1] if float(b.get("v") or 0) > 0]
        avg_v = sum(vols) / len(vols) if vols else 0.0
        last_v = float(last.get("v") or 0)
        if last_c <= last_o or avg_v <= 0 or last_v < 1.3 * avg_v:
            return None

        recent3_low = min(float(b.get("l") or price) for b in bars[-3:])
        atr_5m = _atr_wilder(bars, 14)
        if atr_5m <= 0:
            atr_5m = float(md.get("atr") or 0)
        entry = price
        stop = recent3_low - 0.5 * atr_5m
        if stop <= 0 or stop >= entry:
            return None
        risk = entry - stop
        if risk < 0.0005 * entry:
            return None
        tp = max(vwap, entry + 1.2 * risk)

        vol_ratio = last_v / avg_v
        dist_sigma = max(0.0, (vwap - min(last_l, prev_c)) / vwap_std)
        conf = min(0.86, 0.68 + min(0.10, (vol_ratio - 1.3) * 0.06) + min(0.08, (dist_sigma - 2.0) * 0.04))
        ta = min(88, 68 + int(min(10, dist_sigma * 3)) + int(min(10, (vol_ratio - 1.3) * 5)))

        return StrategySignal(
            ticker=ticker,
            direction="long",
            setup_type="mean_reversion",
            entry_price=round(entry, 4),
            stop_loss=round(stop, 4),
            take_profit=round(tp, 4),
            ta_score=ta,
            confidence=round(conf, 3),
        )
