"""Hybrid Regime Detection — ensemble of sentiment + technical signals.

Combines MoonshotX's existing sentiment-based regime (VIX + Fear & Greed + breadth)
with a technical overlay (SPY vs 200-SMA, ATR percentile) for more robust classification.

The ensemble reduces false signals by requiring agreement from both approaches,
or strong conviction from one. Falls back gracefully if either data source fails.
"""
import asyncio
import logging
import math
from datetime import datetime, timezone
from typing import Dict, Optional

import numpy as np
import yfinance as yf

from trading.regime import RegimeManager, _fetch_regime_data

logger = logging.getLogger("moonshotx.hybrid_regime")

def _sanitize_json_numbers(obj):
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else 0.0
    if isinstance(obj, dict):
        return {k: _sanitize_json_numbers(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_json_numbers(v) for v in obj]
    return obj


# Cache for technical regime data (separate from sentiment cache)
_TECH_CACHE: Dict = {"regime": "neutral", "updated_at": None, "data": {}}
_TECH_TTL_SECONDS = 600  # 10 minutes (200-SMA changes slowly)

_BREADTH_CACHE: Dict = {"updated_at": None, "data": {}}
_BREADTH_TTL_SECONDS = 600
_BREADTH_NEUTRAL = {"rsp_vs_spy_pct": 0.0, "sector_advance_ratio": 0.5}

# ── Regime severity ordering (shared across sentiment + technical) ────────────
REGIME_SEVERITY = {
    "bull": 0,
    "neutral": 1,
    "fear": 2,
    "choppy": 3,
    "bear_mode": 4,
    "extreme_fear": 5,
}

# ── Technical indicator helpers ──────────────────────────────────────────────

def _compute_sma(series, window: int):
    """Simple moving average."""
    return series.rolling(window=window, min_periods=window).mean()


def _compute_atr(df, window: int = 14):
    """Average True Range."""
    high = df["High"]
    low = df["Low"]
    close = df["Close"]
    prev_close = close.shift(1)
    tr = np.maximum(
        high - low,
        np.maximum(abs(high - prev_close), abs(low - prev_close)),
    )
    return tr.rolling(window=window, min_periods=window).mean()


def _compute_rsi(series, window: int = 14):
    """Relative Strength Index."""
    delta = series.diff()
    gain = delta.where(delta > 0, 0.0)
    loss = -delta.where(delta < 0, 0.0)
    avg_gain = gain.ewm(alpha=1 / window, min_periods=window).mean()
    avg_loss = loss.ewm(alpha=1 / window, min_periods=window).mean()
    rs = avg_gain / avg_loss.replace(0, 1e-10)
    return 100.0 - (100.0 / (1.0 + rs))


def _fetch_technical_data() -> dict:
    """Synchronous fetch of SPY technical regime data (run in thread)."""
    try:
        spy = yf.Ticker("SPY")
        hist = spy.history(period="2y", interval="1d")
        if hist.empty or len(hist) < 200:
            return {"error": "insufficient_data"}
    except Exception as e:
        logger.warning(f"SPY data fetch failed: {e}")
        return {"error": str(e)}

    close = hist["Close"]
    sma_200 = _compute_sma(close, 200)
    atr_14 = _compute_atr(hist, 14)
    rsi_14 = _compute_rsi(close, 14)

    current_close = float(close.iloc[-1])
    current_sma = float(sma_200.iloc[-1])
    current_atr = float(atr_14.iloc[-1])
    current_rsi = float(rsi_14.iloc[-1])

    pct_from_sma = ((current_close - current_sma) / current_sma) * 100

    # ATR percentile over last 252 trading days
    atr_window = atr_14.iloc[-252:].dropna()
    if len(atr_window) > 20:
        atr_percentile = float((atr_window < current_atr).mean() * 100)
    else:
        atr_percentile = 50.0

    # Trend classification
    if pct_from_sma > 2.0:
        trend = "bullish"
    elif pct_from_sma < -2.0:
        trend = "bearish"
    else:
        trend = "neutral"

    # Volatility state (92nd+ percentile = true crash-level vol)
    if atr_percentile >= 92:
        vol_state = "extreme"
    elif atr_percentile >= 65:
        vol_state = "high"
    elif atr_percentile >= 40:
        vol_state = "normal"
    else:
        vol_state = "low"

    # Technical regime classification
    if trend == "bullish" and vol_state in ("low", "normal"):
        tech_regime = "bull"
    elif trend == "bullish" and vol_state in ("high", "extreme"):
        tech_regime = "neutral"  # bull but volatile = caution
    elif trend == "neutral":
        if vol_state == "extreme":
            tech_regime = "choppy"
        elif vol_state == "high" and current_rsi < 50.0:
            tech_regime = "choppy"
        else:
            tech_regime = "neutral"
    elif trend == "bearish" and vol_state in ("low", "normal"):
        tech_regime = "fear"
    elif trend == "bearish" and pct_from_sma < -6.0 and vol_state == "extreme" and current_rsi < 35.0:
        tech_regime = "extreme_fear"
    elif trend == "bearish" and vol_state in ("high", "extreme"):
        tech_regime = "bear_mode"
    else:
        tech_regime = "neutral"

    return {
        "tech_regime": tech_regime,
        "spy_close": round(current_close, 2),
        "sma_200": round(current_sma, 2),
        "pct_from_sma": round(pct_from_sma, 2),
        "trend": trend,
        "atr": round(current_atr, 2),
        "atr_percentile": round(atr_percentile, 1),
        "vol_state": vol_state,
        "rsi_14": round(current_rsi, 1),
    }


def _fetch_breadth_overlay() -> dict:
    """Compute RSP-vs-SPY relative return (%) and sector advance ratio over 1mo daily bars."""
    returns: Dict[str, float] = {}
    for sym in ("RSP", "SPY", "XLF", "XLK", "XLE", "XLP"):
        try:
            hist = yf.Ticker(sym).history(period="1mo", interval="1d")
            if hist is not None and not hist.empty and len(hist) >= 2:
                start_px = float(hist["Close"].iloc[0])
                end_px = float(hist["Close"].iloc[-1])
                if start_px > 0:
                    returns[sym] = ((end_px - start_px) / start_px) * 100.0
        except Exception as e:
            logger.debug(f"Breadth overlay fetch failed for {sym}: {e}")

    if "RSP" in returns and "SPY" in returns:
        rsp_vs_spy_pct = round(returns["RSP"] - returns["SPY"], 2)
    else:
        rsp_vs_spy_pct = 0.0

    sector_rets = [returns[s] for s in ("XLF", "XLK", "XLE", "XLP") if s in returns]
    if sector_rets:
        advancing = sum(1 for r in sector_rets if r > 0)
        sector_advance_ratio = round(advancing / len(sector_rets), 2)
    else:
        sector_advance_ratio = 0.5

    return {
        "rsp_vs_spy_pct": float(rsp_vs_spy_pct),
        "sector_advance_ratio": float(sector_advance_ratio),
    }


# ── Ensemble logic ──────────────────────────────────────────────────────────

def _ensemble_regime(sentiment_regime: str, tech_regime: str) -> tuple[str, float]:
    """Combine sentiment and technical regimes into a single classification.

    Rules:
    1. If both agree → use that regime, high confidence
    2. If they differ by 1 severity level → use the more cautious one
    3. If they differ by 2+ levels → use weighted average, moderate confidence
    4. Extreme regimes from either source override (safety-first)

    Returns: (regime, confidence)
    """
    sent_sev = REGIME_SEVERITY.get(sentiment_regime, 1)
    tech_sev = REGIME_SEVERITY.get(tech_regime, 1)
    diff = abs(sent_sev - tech_sev)

    # Safety override: if EITHER says extreme_fear → extreme_fear
    if sentiment_regime == "extreme_fear" or tech_regime == "extreme_fear":
        return "extreme_fear", 0.90

    # Safety override: if EITHER says bear_mode → at least fear
    if sentiment_regime == "bear_mode" or tech_regime == "bear_mode":
        worse = max(sent_sev, tech_sev)
        regime = [k for k, v in REGIME_SEVERITY.items() if v == worse][0]
        return regime, 0.80

    # Agreement
    if sentiment_regime == tech_regime:
        return sentiment_regime, 0.95

    # Close agreement (1 level apart) → use the more cautious (higher severity)
    if diff == 1:
        cautious_sev = max(sent_sev, tech_sev)
        regime = [k for k, v in REGIME_SEVERITY.items() if v == cautious_sev][0]
        return regime, 0.80

    # Moderate disagreement (2 levels) → weighted average, sentiment gets 60% weight
    avg_sev = int(round(sent_sev * 0.6 + tech_sev * 0.4))
    avg_sev = max(0, min(avg_sev, 5))
    regime = [k for k, v in REGIME_SEVERITY.items() if v == avg_sev][0]
    confidence = max(0.50, 1.0 - diff * 0.15)
    return regime, round(confidence, 2)


# ── Main interface ───────────────────────────────────────────────────────────

class HybridRegimeManager:
    """Enhanced regime manager combining sentiment + technical signals."""

    def __init__(self):
        import os
        self._sentiment_mgr = RegimeManager()
        self._raw_history: list[str] = []
        self._confirmed_regime: str = "neutral"
        self._confirmation_steps = int(os.environ.get("REGIME_CONFIRMATION_STEPS", 3))

    async def get_current(self) -> dict:
        """Get hybrid regime classification.

        Returns dict compatible with existing RegimeManager output, plus:
        - hybrid_regime: the ensemble result
        - sentiment_regime: VIX/F&G-based regime
        - tech_regime: 200-SMA/ATR-based regime
        - ensemble_confidence: how much the two sources agree
        - tech_data: full technical indicator snapshot
        """
        # Fetch all in parallel
        sentiment_task = self._sentiment_mgr.get_current()
        tech_task = self._fetch_technical()
        breadth_task = self._fetch_breadth()

        sentiment_data, tech_data, breadth_data = await asyncio.gather(
            sentiment_task, tech_task, breadth_task, return_exceptions=True,
        )

        # Handle failures gracefully
        if isinstance(sentiment_data, Exception) or not sentiment_data:
            sentiment_data = {"regime": "neutral"}
        if isinstance(tech_data, Exception) or not tech_data or tech_data.get("error"):
            tech_data = {"tech_regime": "neutral", "error": "unavailable"}
        if isinstance(breadth_data, Exception) or not isinstance(breadth_data, dict):
            breadth_data = dict(_BREADTH_NEUTRAL)

        sentiment_regime = sentiment_data.get("regime", "neutral")
        tech_regime = tech_data.get("tech_regime", "neutral")

        # Ensemble
        hybrid_regime, confidence = _ensemble_regime(sentiment_regime, tech_regime)

        raw_label = hybrid_regime
        
        # Apply hysteresis
        self._raw_history.append(raw_label)
        if len(self._raw_history) > 10:
            self._raw_history = self._raw_history[-10:]
        recent = self._raw_history[-self._confirmation_steps:]
        if len(recent) >= self._confirmation_steps and len(set(recent)) == 1 and recent[0] != self._confirmed_regime:
            logger.info(f"[REGIME] Confirmed flip {self._confirmed_regime} → {recent[0]} after {self._confirmation_steps} consecutive readings")
            self._confirmed_regime = recent[0]

        result = {
            **sentiment_data,
            "raw_regime": raw_label,
            "regime": self._confirmed_regime,
            "confirmation_steps": self._confirmation_steps,
            "sentiment_regime": sentiment_regime,
            "tech_regime": tech_regime,
            "ensemble_confidence": confidence,
            "tech_data": tech_data,
            "breadth_data": breadth_data,
        }

        if sentiment_regime != tech_regime:
            logger.info(
                f"[HYBRID REGIME] Sentiment={sentiment_regime}, Technical={tech_regime} "
                f"→ Ensemble={hybrid_regime} (confidence={confidence:.0%})"
            )
        else:
            logger.info(f"[HYBRID REGIME] Both agree: {hybrid_regime} (confidence={confidence:.0%})")

        return _sanitize_json_numbers(result)

    async def _fetch_technical(self) -> dict:
        """Fetch technical regime data with caching."""
        now = datetime.now(timezone.utc)
        if (
            _TECH_CACHE["updated_at"] is not None
            and (now - _TECH_CACHE["updated_at"]).total_seconds() < _TECH_TTL_SECONDS
        ):
            return dict(_TECH_CACHE["data"])

        try:
            data = await asyncio.to_thread(_fetch_technical_data)
            if not data.get("error"):
                _TECH_CACHE["data"] = data
                _TECH_CACHE["regime"] = data.get("tech_regime", "neutral")
                _TECH_CACHE["updated_at"] = now
            return data
        except Exception as e:
            logger.error(f"Technical regime fetch error: {e}")
            return _TECH_CACHE.get("data", {"tech_regime": "neutral", "error": str(e)})

    async def _fetch_breadth(self) -> dict:
        """Fetch breadth overlay with caching and neutral fallback."""
        now = datetime.now(timezone.utc)
        if (
            _BREADTH_CACHE["updated_at"] is not None
            and (now - _BREADTH_CACHE["updated_at"]).total_seconds() < _BREADTH_TTL_SECONDS
            and _BREADTH_CACHE["data"]
        ):
            return dict(_BREADTH_CACHE["data"])

        try:
            data = await asyncio.wait_for(asyncio.to_thread(_fetch_breadth_overlay), timeout=4.0)
            if isinstance(data, dict) and "rsp_vs_spy_pct" in data and "sector_advance_ratio" in data:
                _BREADTH_CACHE["data"] = dict(data)
                _BREADTH_CACHE["updated_at"] = now
                return data
        except Exception as e:
            logger.warning(f"Breadth overlay fetch error: {e}")

        return dict(_BREADTH_NEUTRAL)

    def regime_allows_longs(self, regime: str) -> bool:
        return regime in ("bull", "neutral", "fear")

    def max_positions(self, regime: str) -> int:
        return {
            "bull": 5, "neutral": 4, "fear": 3,
            "choppy": 0, "bear_mode": 0, "extreme_fear": 0,
        }.get(regime, 0)
