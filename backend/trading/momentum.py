"""Intraday momentum confirmation — gate entries on real-time price action.

Uses 5-min bars for entry timing and optional 15-min trend context.
Reversal-day mode relaxes gates to catch V-shaped recoveries.
"""
import logging

logger = logging.getLogger("moonshotx.momentum")

_STRICT_REGIMES = frozenset({"fear", "choppy", "bear_mode", "extreme_fear"})


def _is_strict_regime(regime: str) -> bool:
    return regime in _STRICT_REGIMES


async def _confirm_15m_trend(
    alpaca,
    symbol: str,
    regime: str,
    conviction: float = 0.7,
    reversal_day: bool = False,
) -> tuple[bool, str]:
    """Higher-timeframe filter — advisory in neutral/bull, relaxed in chop, off on reversal days."""
    if reversal_day:
        return True, "15m_skipped_reversal_day"

    if conviction >= 0.75:
        return True, "15m_skipped_high_conviction"

    # Neutral/bull: 15m is too slow for intraday entries — skip entirely
    if regime in ("bull", "neutral"):
        return True, "15m_skipped_risk_on_regime"

    try:
        bars = await alpaca.get_bars(symbol, timeframe="15Min", limit=8)
    except Exception as e:
        logger.warning(f"[MOMENTUM-15M] {symbol}: bars fetch failed: {e}")
        if _is_strict_regime(regime):
            return False, "15m_bars_unavailable"
        return True, "15m_bars_unavailable_allow"

    if not bars or len(bars) < 4:
        if _is_strict_regime(regime):
            return False, f"15m_insufficient_bars:{len(bars) if bars else 0}"
        return True, "15m_insufficient_bars_allow"

    closes = [float(b.get("c", b.get("close", 0))) for b in bars]
    if not all(closes) or len(closes) < 4:
        if _is_strict_regime(regime):
            return False, "15m_bad_bar_data"
        return True, "15m_bad_bar_data_allow"

    completed = closes[:-1] if len(closes) >= 5 else closes
    avg_window = completed[-4:]
    avg_15m = sum(avg_window) / len(avg_window)
    current = closes[-1]

    # Relaxed threshold: only block clear 15m downtrends (>0.4% below avg)
    if avg_15m > 0 and current < avg_15m * 0.996:
        return False, f"15m_downtrend: price ${current:.2f} below 15m avg ${avg_15m:.2f}"

    # Require 3 consecutive declining completed bars (not 2)
    if len(completed) >= 4:
        c1, c2, c3, c4 = completed[-4], completed[-3], completed[-2], completed[-1]
        if c2 < c1 and c3 < c2 and c4 < c3:
            return False, f"15m_weak: 3 declining 15m bars ({[round(c1, 2), round(c2, 2), round(c3, 2), round(c4, 2)]})"

    logger.info(f"[MOMENTUM-15M] {symbol}: OK (price ${current:.2f} vs 15m avg ${avg_15m:.2f})")
    return True, "15m_confirmed"


async def confirm_intraday_momentum(
    alpaca,
    symbol: str,
    regime: str = "neutral",
    conviction: float = 0.7,
    reversal_day: bool = False,
) -> tuple[bool, str]:
    """Check real-time intraday momentum before entering a position."""
    high_conviction = conviction >= 0.75
    reversal_relax = reversal_day or (high_conviction and regime in ("choppy", "fear"))

    try:
        bars = await alpaca.get_bars(symbol, timeframe="5Min", limit=6)
    except Exception as e:
        logger.warning(f"[MOMENTUM] {symbol}: bars fetch failed: {e}")
        if _is_strict_regime(regime) and not reversal_day:
            return False, "bars_unavailable"
        return True, "bars_unavailable"

    if not bars or len(bars) < 3:
        logger.info(f"[MOMENTUM] {symbol}: insufficient bars ({len(bars) if bars else 0})")
        if _is_strict_regime(regime) and not reversal_day:
            return False, f"insufficient_bars:{len(bars) if bars else 0}"
        return True, "insufficient_bars"

    closes = [float(b.get("c", b.get("close", 0))) for b in bars]
    volumes = [float(b.get("v", b.get("volume", 0))) for b in bars]

    if not all(closes) or len(closes) < 3:
        if _is_strict_regime(regime) and not reversal_day:
            return False, "bad_bar_data"
        return True, "bad_bar_data"

    recent = closes[-3:]
    up_bars = sum(1 for i in range(1, len(recent)) if recent[i] > recent[i - 1])

    if regime in ("fear", "choppy", "bear_mode", "extreme_fear"):
        if reversal_day:
            min_up = 1
        else:
            min_up = 1 if high_conviction else 2
        if up_bars < min_up:
            return False, f"weak_trend_in_{regime}: only {up_bars}/{min_up} up bars ({[round(c, 2) for c in recent]}) conv={conviction:.2f}"
    else:
        if up_bars == 0 and not reversal_day:
            return False, f"downtrend: last 3 bars all declining ({[round(c, 2) for c in recent]})"

    avg_close = sum(closes) / len(closes)
    current = closes[-1]
    pct_above_avg = (current - avg_close) / avg_close if avg_close > 0 else 0

    min_above_avg = {
        "bull": -0.003, "neutral": -0.001, "fear": 0.001,
        "choppy": 0.001, "bear_mode": 0.002, "extreme_fear": 0.005,
    }.get(regime, -0.001)

    if reversal_day:
        min_above_avg = min(min_above_avg, -0.002)
    elif high_conviction:
        min_above_avg = min_above_avg / 2

    if pct_above_avg < min_above_avg:
        return False, f"below_avg: price ${current:.2f} is {pct_above_avg*100:.2f}% vs avg ${avg_close:.2f} (need >{min_above_avg*100:.1f}% in {regime}, conv={conviction:.2f})"

    if len(volumes) >= 4 and all(v > 0 for v in volumes[:-1]):
        completed_vols = volumes[:-1]
        avg_vol = sum(completed_vols[:-1]) / max(1, len(completed_vols[:-1]))
        recent_vol = completed_vols[-1]
        if avg_vol > 0 and recent_vol < avg_vol * 0.1:
            return False, f"volume_collapse: last completed bar vol {recent_vol:.0f} < 10% of avg {avg_vol:.0f}"

    latest_open = float(bars[-1].get("o", bars[-1].get("open", 0)))
    latest_close = closes[-1]
    if latest_open > 0 and latest_close < latest_open * 0.998:
        if regime in ("fear", "choppy", "bear_mode") and not reversal_relax:
            return False, f"red_candle_fear: latest bar O=${latest_open:.2f} C=${latest_close:.2f} (red in {regime})"

    bar_high = max(float(b.get("h", b.get("high", 0))) for b in bars)
    if bar_high > 0 and current >= bar_high * 0.999:
        if regime in ("fear", "choppy") and not reversal_relax:
            last_high = float(bars[-1].get("h", bars[-1].get("high", 0)))
            if last_high >= bar_high * 0.999 and current >= last_high * 0.998:
                return False, f"local_top_fear: at 30min high ${bar_high:.2f} in {regime} — wait for pullback"

    ok_15m, reason_15m = await _confirm_15m_trend(alpaca, symbol, regime, conviction, reversal_day)
    if not ok_15m:
        return False, reason_15m

    trend = "UP" if up_bars >= 2 else "FLAT"
    tag = "reversal" if reversal_day else trend
    logger.info(f"[MOMENTUM] {symbol}: CONFIRMED ({tag}, {pct_above_avg*100:+.2f}% vs avg, bars={[round(c,2) for c in recent]})")
    return True, f"confirmed:{tag}"


async def confirm_short_momentum(
    alpaca,
    symbol: str,
    regime: str = "neutral",
    conviction: float = 0.7,
    reversal_day: bool = False,
) -> tuple[bool, str]:
    """Check real-time intraday momentum before entering a SHORT position."""
    if reversal_day:
        return False, "shorts_blocked_reversal_day"

    high_conviction = conviction >= 0.75
    try:
        bars = await alpaca.get_bars(symbol, timeframe="5Min", limit=6)
    except Exception as e:
        logger.warning(f"[SHORT-MOMENTUM] {symbol}: bars fetch failed: {e}")
        if _is_strict_regime(regime):
            return False, "bars_unavailable"
        return True, "bars_unavailable"

    if not bars or len(bars) < 3:
        if _is_strict_regime(regime):
            return False, f"insufficient_bars:{len(bars) if bars else 0}"
        return True, "insufficient_bars"

    closes = [float(b.get("c", b.get("close", 0))) for b in bars]
    opens  = [float(b.get("o", b.get("open", 0)))  for b in bars]
    volumes = [float(b.get("v", b.get("volume", 0))) for b in bars]

    if not all(closes) or len(closes) < 3:
        if _is_strict_regime(regime):
            return False, "bad_bar_data"
        return True, "bad_bar_data"

    day_open = opens[0]
    current = closes[-1]
    if day_open > 0:
        intraday_drop = (day_open - current) / day_open
        if intraday_drop > 0.09:
            return False, f"ssr_guard: {symbol} already down {intraday_drop*100:.1f}% from open — SSR likely active"

    recent = closes[-3:]
    down_bars = sum(1 for i in range(1, len(recent)) if recent[i] < recent[i - 1])

    if regime in ("fear", "choppy", "bear_mode"):
        min_down = 1 if high_conviction else 2
        if down_bars < min_down:
            return False, f"no_downtrend_in_{regime}: only {down_bars}/{min_down} down bars ({[round(c, 2) for c in recent]}) conv={conviction:.2f}"
    else:
        if down_bars == 0:
            return False, f"no_downtrend: last 3 bars not declining ({[round(c, 2) for c in recent]})"

    avg_close = sum(closes) / len(closes)
    pct_below_avg = (avg_close - current) / avg_close

    min_below_avg = {
        "bull": 0.005, "neutral": 0.001, "fear": 0.001,
        "choppy": 0.001, "bear_mode": -0.001, "extreme_fear": 0.003,
    }.get(regime, 0.001)

    if high_conviction:
        min_below_avg = min_below_avg / 2

    if pct_below_avg < min_below_avg:
        return False, f"above_avg: price ${current:.2f} is {pct_below_avg*100:.2f}% below avg ${avg_close:.2f} (need >{min_below_avg*100:.1f}% below in {regime}, conv={conviction:.2f})"

    if len(volumes) >= 4 and all(v > 0 for v in volumes[:-1]):
        completed_vols = volumes[:-1]
        avg_vol = sum(completed_vols[:-1]) / max(1, len(completed_vols[:-1]))
        recent_vol = completed_vols[-1]
        if avg_vol > 0 and recent_vol < avg_vol * 0.1:
            return False, f"volume_collapse: last completed bar vol {recent_vol:.0f} < 10% of avg {avg_vol:.0f} — no sellers"

    latest_open = opens[-1]
    latest_close = closes[-1]
    if latest_open > 0 and latest_close > latest_open * 1.002:
        if regime in ("fear", "choppy", "bear_mode") and not high_conviction:
            return False, f"green_candle_rejection: latest bar O=${latest_open:.2f} C=${latest_close:.2f} (bouncing in {regime})"

    bar_low = min(float(b.get("l", b.get("low", 0))) for b in bars if b.get("l", b.get("low", 0)) > 0)
    if bar_low > 0 and current <= bar_low * 1.001:
        if regime in ("fear", "choppy") and not high_conviction:
            last_low = float(bars[-1].get("l", bars[-1].get("low", 0)))
            if last_low <= bar_low * 1.001 and current <= last_low * 1.001:
                return False, f"at_intraday_low: at 30min low ${bar_low:.2f} in {regime} — risk of reversal"

    trend = "DOWN" if down_bars >= 2 else "WEAK_DOWN"
    logger.info(f"[SHORT-MOMENTUM] {symbol}: CONFIRMED ({trend}, {pct_below_avg*100:+.2f}% below avg)")
    return True, f"confirmed:{trend}"
