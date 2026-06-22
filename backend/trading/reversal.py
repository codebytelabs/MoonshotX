"""Reversal-day detection — relax entry gates when the market is ripping off lows.

Triggers when SPY bounces sharply from intraday low, indexes are up big,
or regime upgrades from defensive (choppy/fear) to risk-on (neutral/bull).
"""
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

logger = logging.getLogger("moonshotx.reversal")

# SPY up this much from session low → reversal day
BOUNCE_FROM_LOW_PCT = 0.008   # 0.8%
# SPY up this much from first bar open → strong reversal
DAY_GAIN_PCT = 0.010          # 1.0%
# How long reversal mode stays active once triggered
REVERSAL_DURATION_HOURS = 2.0
# Hard caps — reversal relaxes gates but must not flood the book
REVERSAL_MAX_POSITIONS = 4
REVERSAL_MAX_DAILY_ENTRIES = 4
MIN_REVERSAL_CONVICTION = 0.65

_REGIME_SEVERITY = {
    "bull": 0,
    "neutral": 1,
    "fear": 2,
    "choppy": 3,
    "bear_mode": 4,
    "extreme_fear": 5,
}


async def _spy_intraday_stats(data_broker) -> tuple[float, float, float]:
    """Return (bounce_from_low_pct, day_gain_pct, current_price) or zeros."""
    try:
        bars = await data_broker.get_bars("SPY", timeframe="5Min", limit=48)
    except Exception as e:
        logger.warning(f"[REVERSAL] SPY bars failed: {e}")
        return 0.0, 0.0, 0.0

    if not bars or len(bars) < 3:
        return 0.0, 0.0, 0.0

    lows = [float(b.get("l", b.get("low", 0))) for b in bars]
    closes = [float(b.get("c", b.get("close", 0))) for b in bars]
    opens = [float(b.get("o", b.get("open", 0))) for b in bars]
    valid_lows = [x for x in lows if x > 0]
    if not valid_lows or not closes[-1]:
        return 0.0, 0.0, 0.0

    day_low = min(valid_lows)
    current = closes[-1]
    day_open = opens[0] if opens[0] > 0 else closes[0]
    bounce = (current - day_low) / day_low if day_low > 0 else 0.0
    day_gain = (current - day_open) / day_open if day_open > 0 else 0.0
    return bounce, day_gain, current


async def update_reversal_state(
    data_broker,
    regime: str,
    prior_regime: Optional[str],
    active_until: Optional[datetime] = None,
) -> dict:
    """Evaluate reversal signals and return state dict with `active` flag."""
    now = datetime.now(timezone.utc)
    reasons: list[str] = []

    if active_until and now < active_until:
        return {
            "active": True,
            "reason": "duration_active",
            "active_until": active_until.isoformat(),
            "bounce_pct": 0.0,
            "day_gain_pct": 0.0,
        }

    bounce, day_gain, _ = await _spy_intraday_stats(data_broker)

    if bounce >= BOUNCE_FROM_LOW_PCT:
        reasons.append(f"spy_bounce:{bounce * 100:.1f}%")
    if day_gain >= DAY_GAIN_PCT:
        reasons.append(f"spy_day_gain:{day_gain * 100:.1f}%")

    if prior_regime:
        cur_sev = _REGIME_SEVERITY.get(regime, 1)
        pri_sev = _REGIME_SEVERITY.get(prior_regime, 1)
        if cur_sev <= 1 and pri_sev >= 3:
            reasons.append(f"regime_upgrade:{prior_regime}->{regime}")
        elif pri_sev - cur_sev >= 2:
            reasons.append(f"regime_easing:{prior_regime}->{regime}")

    if reasons:
        until = now + timedelta(hours=REVERSAL_DURATION_HOURS)
        logger.info(f"[REVERSAL] ACTIVATED — {', '.join(reasons)} (until {until.strftime('%H:%M')} UTC)")
        return {
            "active": True,
            "reason": ", ".join(reasons),
            "active_until": until.isoformat(),
            "bounce_pct": round(bounce * 100, 2),
            "day_gain_pct": round(day_gain * 100, 2),
        }

    return {
        "active": False,
        "reason": "",
        "active_until": None,
        "bounce_pct": round(bounce * 100, 2),
        "day_gain_pct": round(day_gain * 100, 2),
    }
