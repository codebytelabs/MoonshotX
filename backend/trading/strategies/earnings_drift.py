"""Earnings Drift (PEAD) Pod — gap >= 2% post-earnings holding OR low & VWAP."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from .base import StrategySignal
from .breakout import _parse_ts, _session_bars, _session_vwap_stats, _sort_bars

_ET = ZoneInfo("America/New_York")


class EarningsDriftStrategy:
    """Post-earnings announcement drift continuation after 09:50 ET."""

    async def analyze(
        self,
        ticker: str,
        data_broker,
        md: dict | None = None,
        now_et: datetime | None = None,
    ) -> StrategySignal | None:
        md = md or {}
        if not (md.get("pead_catalyst") or md.get("earnings_beat")):
            return None

        try:
            bars = await data_broker.get_bars(ticker, "5Min", 78)
        except Exception:
            return None
        if not bars or len(bars) < 4:
            return None

        bars = _sort_bars(bars)
        session_day, sess_bars, or_bars = _session_bars(bars)
        if not sess_bars:
            return None

        last_dt = _parse_ts(sess_bars[-1].get("t"))
        if now_et is not None:
            et = now_et.astimezone(_ET) if now_et.tzinfo else now_et.replace(tzinfo=_ET)
        elif last_dt is not None:
            et = last_dt.astimezone(_ET)
        else:
            et = datetime.now(_ET)
        if (et.hour, et.minute) < (9, 50):
            return None

        prev_close = float(md.get("prev_close") or 0)
        if prev_close <= 0:
            prior_bars = [
                b for b in bars
                if (dt := _parse_ts(b.get("t"))) is not None and dt.astimezone(_ET).date() < session_day
            ]
            if prior_bars:
                prev_close = float(prior_bars[-1].get("c") or 0)
        if prev_close <= 0:
            return None

        first_open = float(sess_bars[0].get("o") or sess_bars[0].get("c") or 0)
        if first_open <= 0:
            return None
        gap_pct = (first_open - prev_close) / prev_close
        surprise_raw = md.get("eps_surprise_pct")
        try:
            surprise_pct = float(surprise_raw) if surprise_raw is not None else None
        except (TypeError, ValueError):
            surprise_pct = None
        min_gap = (
            0.015
            if (md.get("pead_catalyst") and surprise_pct is not None and surprise_pct >= 2.0)
            else 0.02
        )
        if gap_pct < min_gap:
            return None

        if not or_bars:
            if len(sess_bars) < 4:
                return None
            or_bars = sess_bars[:3]
        or_low_vals = [float(b.get("l") or 0) for b in or_bars if float(b.get("l") or 0) > 0]
        if not or_low_vals:
            return None
        or_low = min(or_low_vals)

        vwap, _ = _session_vwap_stats(sess_bars)
        if vwap is None or vwap <= 0:
            return None

        last_c = float(sess_bars[-1].get("c") or 0)
        price = float(md.get("price") or last_c)
        if price <= 0 or price <= or_low or price <= vwap:
            return None

        entry = price
        stop = or_low
        if stop >= entry:
            return None
        risk = entry - stop
        if risk < 0.0005 * entry:
            return None
        tp = entry + 2.0 * risk

        conf = min(0.90, 0.72 + min(0.15, max(0.0, gap_pct - 0.02) * 2.0))
        ta = min(90, 72 + int(min(18, max(0.0, gap_pct) * 250)))

        return StrategySignal(
            ticker=ticker,
            direction="long",
            setup_type="earnings_drift",
            entry_price=round(entry, 4),
            stop_loss=round(stop, 4),
            take_profit=round(tp, 4),
            ta_score=ta,
            confidence=round(conf, 3),
        )
