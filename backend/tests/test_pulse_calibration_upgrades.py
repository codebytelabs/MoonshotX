"""Regression tests for Pulse v2.1 regime calibration, Swarm context enrichment, and Morning Brief flow."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pandas as pd
import pytest

from swarm.advice import SwarmAdvice
from trading.hybrid_regime import _fetch_technical_data
from trading.loop import TradingLoop
from trading.regime_engine import REGIME_WEIGHTS_US, RegimeEngineUS
from trading.risk import RiskManager
from trading.strategies.base import StrategySignal
from trading.timemachine import TimeMachineResult


def _mock_spy_history(drop_pct: float, vol_spike: float = 2.0) -> pd.DataFrame:
    """Create 260 days of SPY history ending drop_pct below its 200-SMA."""
    n = 260
    closes = np.full(n, 730.0)
    # Mild volatility for first 245 days
    highs = closes + 2.0
    lows = closes - 2.0
    # Final 15 days slide down with higher range
    target = 730.0 * (1.0 + drop_pct)
    closes[-15:] = np.linspace(725.0, target, 15)
    highs[-15:] = closes[-15:] + 2.0 * vol_spike
    lows[-15:] = closes[-15:] - 2.0 * vol_spike
    return pd.DataFrame({"High": highs, "Low": lows, "Close": closes})


def test_moderate_pullback_below_200sma_is_bear_mode_not_extreme_fear():
    """SPY -3.5% below 200-SMA with elevated ATR (like Dec 11-17) should be bear_mode, not extreme_fear."""
    df = _mock_spy_history(drop_pct=-0.035, vol_spike=3.5)
    fake_ticker = MagicMock()
    fake_ticker.history.return_value = df
    with patch("trading.hybrid_regime.yf.Ticker", return_value=fake_ticker):
        res = _fetch_technical_data()
    assert res["trend"] == "bearish"
    assert res["tech_regime"] == "bear_mode"


def test_deep_crash_below_200sma_with_extreme_vol_is_extreme_fear():
    """SPY -8% below 200-SMA with extreme 92nd+ pct ATR and RSI < 35 triggers extreme_fear."""
    df = _mock_spy_history(drop_pct=-0.08, vol_spike=6.0)
    fake_ticker = MagicMock()
    fake_ticker.history.return_value = df
    with patch("trading.hybrid_regime.yf.Ticker", return_value=fake_ticker):
        res = _fetch_technical_data()
    assert res["trend"] == "bearish"
    assert res["vol_state"] == "extreme"
    assert res["tech_regime"] == "extreme_fear"


def test_regime_engine_runtime_weight_overrides_from_env(monkeypatch):
    ov = {"choppy": {"vwap_reclaim": 0.25, "short_breakdown": 0.30, "mean_reversion": 0.35, "earnings_drift": 0.10}}
    monkeypatch.setenv("REGIME_WEIGHT_OVERRIDES_JSON", json.dumps(ov))
    eng = RegimeEngineUS()
    assert eng.get_effective_weights("choppy") == ov["choppy"]
    assert REGIME_WEIGHTS_US["choppy"]["mean_reversion"] == 0.65  # default intact


def test_small_account_choppy_scans_12_candidates_and_extreme_fear_scans_0():
    rm = RiskManager(MagicMock())
    assert rm.candidates_to_scan("choppy", 10_000) == 12
    assert rm.candidates_to_scan("extreme_fear", 10_000) == 0


def test_build_swarm_inputs_populates_full_quant_and_timemachine_context():
    loop = TradingLoop(
        db=MagicMock(), broker=MagicMock(), data_broker=MagicMock(),
        pipeline=MagicMock(llm_cost_today=0.0), regime_manager=MagicMock(),
        scanner=MagicMock(), risk_manager=MagicMock(), swarm_engine=MagicMock(),
        bayesian_engine=MagicMock(), broadcast_fn=MagicMock(),
    )
    loop._brief_top_picks = {"NVDA"}
    sig = StrategySignal(
        ticker="NVDA", direction="long", setup_type="breakout",
        entry_price=142.0, stop_loss=139.5, take_profit=147.0, ta_score=84, confidence=0.78,
    )
    tm = TimeMachineResult(
        ok=True, passed=True, ticker="NVDA", direction="long", n_sessions=25, n_replays=10000,
        target_prob=0.45, stop_prob=0.25, neither_prob=0.30, target_share=0.64,
        breakeven_share=0.33, edge_pp=0.31, expected_r=0.42,
        p10_close=138.0, p50_close=144.0, p90_close=150.0,
        hist_fires=10, hist_wins=7, hist_losses=3, verdict="pass", reason="ok", latency_ms=12,
    )
    inputs = loop._build_swarm_inputs(
        ticker="NVDA",
        md={"price": 142.0, "atr_pct": 2.4, "rsi": 58.5, "ema_bullish": True, "volume_ratio": 2.3, "momentum_5d": 4.2, "ta_score": 84},
        regime="choppy",
        regime_data={"ensemble_confidence": 0.80, "vix": 20.4, "fear_greed": 34.0},
        conviction=0.78,
        direction="LONG",
        setup_type="breakout",
        mech=sig,
        tm=tm,
    )
    assert inputs["regime_confidence"] == 0.80
    assert inputs["sector"] == "semis"
    assert inputs["rr_ratio"] == "2.00R"
    assert inputs["brief_bias"] == "top_pick"
    assert "E[R]=+0.42" in inputs["timemachine_summary"]
    assert inputs["rsi"] == 58.5
    assert inputs["vol_ratio"] == 2.3


@pytest.mark.asyncio
async def test_premarket_still_runs_morning_brief_when_zero_slots():
    db = MagicMock()
    db.morning_briefs.insert_one = AsyncMock()
    broker = MagicMock()
    broker.get_positions = AsyncMock(return_value=[])
    risk = MagicMock()
    risk.max_positions.return_value = 0  # e.g., extreme_fear or full slots
    scanner = MagicMock()
    scanner.get_top_candidates = AsyncMock(return_value=[])

    loop = TradingLoop(
        db=db, broker=broker, data_broker=broker,
        pipeline=MagicMock(llm_cost_today=0.0), regime_manager=MagicMock(),
        scanner=scanner, risk_manager=risk, swarm_engine=MagicMock(),
        bayesian_engine=MagicMock(), broadcast_fn=MagicMock(),
    )
    fake_brief = {
        "trading_stance": "cautious",
        "expected_regime": "bear_mode",
        "top_picks": ["XLE"],
        "avoid_picks": ["TSLA"],
        "hot_sectors": ["energy"],
        "brief_summary": "Defensive session.",
        "raw_intel": {"us_futures": {}, "headlines": ["Fed holds"], "pre_market_movers": []},
    }
    with patch("trading.loop.run_morning_brief", new_callable=AsyncMock, return_value=fake_brief) as mock_mb:
        await loop._pre_market_scan("extreme_fear", {"vix": 34.0}, 10_000.0)

    mock_mb.assert_awaited_once()
    db.morning_briefs.insert_one.assert_awaited_once()
    scanner.get_top_candidates.assert_not_called()  # still skipped queueing when 0 slots


def test_swarm_advice_parses_bare_nested_json_without_markdown_fences():
    bare_json = json.dumps({
        "verdict": "proceed_reduced",
        "confidence_adjust": -0.05,
        "conviction": "medium",
        "thesis_long": "VWAP reclaim supported by 2.4x RVOL and +0.38R TimeMachine.",
        "thesis_short": "Choppy regime increases whipsaw risk.",
        "risk_gates_triggered": [],
        "scenarios": [
            {"label": "base", "probability": 0.6, "outcome": "Grinds to 1.5R"},
            {"label": "bull", "probability": 0.25, "outcome": "Hits 2.0R"},
            {"label": "bear", "probability": 0.15, "outcome": "Stops out"},
        ],
        "citations": [],
    }, indent=2)
    adv = SwarmAdvice.from_text(bare_json, preset="pretrade_committee_compact", run_id="t1", cost_usd=0.0028, latency_ms=3000)
    assert adv.verdict == "proceed_reduced"
    assert adv.conviction == "medium"
    assert adv.confidence_adjust == pytest.approx(-0.05)
    assert len(adv.scenarios) == 3
