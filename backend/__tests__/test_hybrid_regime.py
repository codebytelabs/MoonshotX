"""Tests for hybrid regime detection (sentiment + technical ensemble).

Validates:
1. Technical indicator computations (SMA, ATR, RSI)
2. Technical regime classification logic
3. Ensemble voting rules (agreement, disagreement, safety overrides)
4. Graceful fallback when data sources fail
"""
import asyncio
import os
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from trading.hybrid_regime import (
    HybridRegimeManager,
    _compute_atr,
    _compute_rsi,
    _compute_sma,
    _ensemble_regime,
    REGIME_SEVERITY,
)


# ── Unit tests for indicator helpers ─────────────────────────────────────────

class TestIndicators:
    def test_sma_basic(self):
        series = pd.Series([10, 20, 30, 40, 50])
        sma = _compute_sma(series, 3)
        assert np.isnan(sma.iloc[0])
        assert np.isnan(sma.iloc[1])
        assert sma.iloc[2] == pytest.approx(20.0)
        assert sma.iloc[3] == pytest.approx(30.0)
        assert sma.iloc[4] == pytest.approx(40.0)

    def test_sma_insufficient_data(self):
        series = pd.Series([10, 20])
        sma = _compute_sma(series, 5)
        assert sma.isna().all()

    def test_rsi_overbought(self):
        # Monotonically rising prices → RSI near 100
        prices = pd.Series(list(range(100, 200)))
        rsi = _compute_rsi(prices, 14)
        last_rsi = rsi.iloc[-1]
        assert last_rsi > 80, f"Expected RSI > 80 for uptrend, got {last_rsi}"

    def test_rsi_oversold(self):
        # Monotonically falling prices → RSI near 0
        prices = pd.Series(list(range(200, 100, -1)))
        rsi = _compute_rsi(prices, 14)
        last_rsi = rsi.iloc[-1]
        assert last_rsi < 20, f"Expected RSI < 20 for downtrend, got {last_rsi}"

    def test_atr_positive(self):
        np.random.seed(42)
        n = 50
        df = pd.DataFrame({
            "High": np.random.uniform(101, 105, n),
            "Low": np.random.uniform(95, 99, n),
            "Close": np.random.uniform(98, 103, n),
        })
        atr = _compute_atr(df, 14)
        assert atr.iloc[-1] > 0, "ATR should be positive"


# ── Unit tests for ensemble logic ────────────────────────────────────────────

class TestEnsemble:
    def test_agreement_bull(self):
        regime, conf = _ensemble_regime("bull", "bull")
        assert regime == "bull"
        assert conf == 0.95

    def test_agreement_fear(self):
        regime, conf = _ensemble_regime("fear", "fear")
        assert regime == "fear"
        assert conf == 0.95

    def test_one_level_apart_uses_cautious(self):
        # bull(0) vs neutral(1) → neutral (more cautious)
        regime, conf = _ensemble_regime("bull", "neutral")
        assert regime == "neutral"
        assert conf == 0.80

    def test_one_level_apart_fear_choppy(self):
        # fear(2) vs choppy(3) → choppy (more cautious)
        regime, conf = _ensemble_regime("fear", "choppy")
        assert regime == "choppy"
        assert conf == 0.80

    def test_two_levels_apart_weighted_average(self):
        # bull(0) vs fear(2) → weighted avg: 0*0.6 + 2*0.4 = 0.8 → round to 1 = neutral
        regime, conf = _ensemble_regime("bull", "fear")
        assert regime == "neutral"
        assert conf >= 0.50

    def test_extreme_fear_override_from_sentiment(self):
        regime, conf = _ensemble_regime("extreme_fear", "bull")
        assert regime == "extreme_fear"
        assert conf >= 0.85

    def test_extreme_fear_override_from_technical(self):
        regime, conf = _ensemble_regime("neutral", "extreme_fear")
        assert regime == "extreme_fear"
        assert conf >= 0.85

    def test_bear_mode_override(self):
        # If either says bear_mode, result should be at least fear-level
        regime, conf = _ensemble_regime("bull", "bear_mode")
        sev = REGIME_SEVERITY[regime]
        assert sev >= REGIME_SEVERITY["fear"], f"Expected fear+ severity, got {regime}"

    def test_all_regimes_have_severity(self):
        for regime in ["bull", "neutral", "fear", "choppy", "bear_mode", "extreme_fear"]:
            assert regime in REGIME_SEVERITY


# ── Integration test for HybridRegimeManager ─────────────────────────────────

class TestHybridRegimeManager:
    @pytest.mark.asyncio
    async def test_get_current_both_sources_available(self):
        """Both sentiment and technical sources return valid data."""
        mgr = HybridRegimeManager()

        mock_sentiment = {"regime": "neutral", "vix": 18.5, "fear_greed": 52}
        mock_tech = {"tech_regime": "neutral", "spy_close": 520.0, "sma_200": 510.0, "pct_from_sma": 1.96}

        with patch.object(mgr._sentiment_mgr, "get_current", new_callable=AsyncMock, return_value=mock_sentiment), \
             patch.object(mgr, "_fetch_technical", new_callable=AsyncMock, return_value=mock_tech):
            result = await mgr.get_current()

        assert result["regime"] == "neutral"
        assert result["sentiment_regime"] == "neutral"
        assert result["tech_regime"] == "neutral"
        assert result["ensemble_confidence"] == 0.95

    @pytest.mark.asyncio
    async def test_get_current_technical_fails_gracefully(self):
        """Technical source fails — falls back to sentiment only."""
        mgr = HybridRegimeManager()

        mock_sentiment = {"regime": "fear", "vix": 28, "fear_greed": 30}
        mock_tech = {"tech_regime": "neutral", "error": "unavailable"}

        with patch.object(mgr._sentiment_mgr, "get_current", new_callable=AsyncMock, return_value=mock_sentiment), \
             patch.object(mgr, "_fetch_technical", new_callable=AsyncMock, return_value=mock_tech):
            result = await mgr.get_current()

        # With sentiment=fear, tech=neutral (default fallback), ensemble should be cautious
        assert result["sentiment_regime"] == "fear"
        assert "regime" in result

    @pytest.mark.asyncio
    async def test_get_current_sentiment_fails_gracefully(self):
        """Sentiment source fails — falls back to technical only."""
        mgr = HybridRegimeManager()

        mock_tech = {"tech_regime": "bull", "spy_close": 550.0, "sma_200": 510.0}

        with patch.object(mgr._sentiment_mgr, "get_current", new_callable=AsyncMock, side_effect=Exception("API down")), \
             patch.object(mgr, "_fetch_technical", new_callable=AsyncMock, return_value=mock_tech):
            result = await mgr.get_current()

        # Sentiment defaults to neutral, tech says bull → ensemble neutral or bull
        assert result["tech_regime"] == "bull"
        assert result["sentiment_regime"] == "neutral"

    def test_regime_allows_longs(self):
        mgr = HybridRegimeManager()
        assert mgr.regime_allows_longs("bull") is True
        assert mgr.regime_allows_longs("neutral") is True
        assert mgr.regime_allows_longs("fear") is True
        assert mgr.regime_allows_longs("choppy") is False
        assert mgr.regime_allows_longs("bear_mode") is False
        assert mgr.regime_allows_longs("extreme_fear") is False

    def test_max_positions(self):
        mgr = HybridRegimeManager()
        assert mgr.max_positions("bull") == 5
        assert mgr.max_positions("neutral") == 4
        assert mgr.max_positions("bear_mode") == 0
        assert mgr.max_positions("extreme_fear") == 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
