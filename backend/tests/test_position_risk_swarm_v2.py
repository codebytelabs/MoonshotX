"""Verification tests for PositionManager R/ATR exits, Risk FINRA 26-10/collar,
HybridRegime breadth overlay, and Adversarial Swarm v2 preset.
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import date, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from agent.providers import StubChatLLM
from agent.skills import SkillLoader
from agent.tools import ToolRegistry
from swarm.advice import SwarmAdvice
from swarm.engine import SwarmEngine
from swarm.preset_loader import PresetLoader
from trading.hybrid_regime import HybridRegimeManager, _fetch_breadth_overlay
from trading.position_manager import PositionManager
from trading.risk import PDT_GUARD, RiskManager, marketable_limit_price


def _make_broker():
    broker = MagicMock()
    broker.get_positions = AsyncMock(return_value=[])
    broker.get_orders_for_symbol = AsyncMock(return_value=[])
    broker.cancel_order = AsyncMock(return_value=True)
    broker.submit_stop_order = AsyncMock(side_effect=[{"id": f"stop-{i}"} for i in range(1, 20)])
    broker.partial_close = AsyncMock(side_effect=[{"id": f"partial-{i}"} for i in range(1, 20)])
    broker.close_position = AsyncMock(return_value={})
    return broker


def _make_db(pos_doc: dict | None = None):
    db = MagicMock()
    db.positions = MagicMock()
    db.positions.find_one = AsyncMock(return_value=pos_doc)
    db.positions.update_one = AsyncMock()
    db.cooldowns = MagicMock()
    db.cooldowns.update_one = AsyncMock()
    db.cooldowns.find = MagicMock(return_value=MagicMock(to_list=AsyncMock(return_value=[])))
    return db


class TestPositionManagerRAndATR:
    @pytest.mark.asyncio
    async def test_long_r_ladder_breakeven_and_atr_trail(self):
        # Entry=100, stop=98 => initial_risk=2.0, atr_5m=0.80, qty=90
        pos_doc = {
            "ticker": "NVDA",
            "status": "open",
            "regime": "bull",
            "stop_loss": 98.0,
            "take_profit": 106.0,
            "atr_5m": 0.80,
            "setup_type": "breakout",
        }
        broker = _make_broker()
        pm = PositionManager(broker, _make_db(pos_doc), MagicMock())

        # 0.5R -> no partial, no breakeven, no ATR trail yet
        broker.get_positions = AsyncMock(return_value=[{
            "symbol": "NVDA", "side": "long", "qty": "90",
            "avg_entry_price": "100.0", "current_price": "101.0", "unrealized_pl": "90.0",
        }])
        await pm.manage_positions("bull")
        snap = pm.get_tracking_snapshot()["NVDA"]
        assert snap["current_r"] == 0.5
        assert snap["initial_risk"] == 2.0
        assert snap["target_1r"] == 102.0
        assert snap["target_2r"] == 104.0
        assert snap["breakeven_set"] is False
        assert snap["trailing_active"] is False
        assert snap["setup_type"] == "breakout"
        broker.partial_close.assert_not_called()

        # 1.0R (102.0) -> 1/3 off (30 shares), breakeven floor 100.30, ATR trail 102.0 - 1.5*0.8 = 100.80
        broker.get_positions = AsyncMock(return_value=[{
            "symbol": "NVDA", "side": "long", "qty": "90",
            "avg_entry_price": "100.0", "current_price": "102.0", "unrealized_pl": "180.0",
        }])
        await pm.manage_positions("bull")
        broker.partial_close.assert_called_once_with("NVDA", 30, side="sell")
        broker.submit_stop_order.assert_called_once_with("NVDA", 60, 100.8, side="sell")
        snap = pm.get_tracking_snapshot()["NVDA"]
        assert snap["current_r"] == 1.0
        assert snap["breakeven_set"] is True
        assert snap["trailing_active"] is True
        assert snap["stop_loss"] == 100.8

        # 2.0R (104.0) -> another 1/3 of remaining 60 off (20 shares), ATR mult tightens 1.5 -> 1.0: 104.0 - 0.8 = 103.2
        broker.partial_close.reset_mock()
        broker.submit_stop_order.reset_mock()
        broker.get_positions = AsyncMock(return_value=[{
            "symbol": "NVDA", "side": "long", "qty": "60",
            "avg_entry_price": "100.0", "current_price": "104.0", "unrealized_pl": "240.0",
        }])
        await pm.manage_positions("bull")
        broker.partial_close.assert_called_once_with("NVDA", 20, side="sell")
        broker.submit_stop_order.assert_called_once_with("NVDA", 40, 103.2, side="sell")
        snap = pm.get_tracking_snapshot()["NVDA"]
        assert snap["current_r"] == 2.0
        assert snap["stop_loss"] == 103.2

    @pytest.mark.asyncio
    async def test_long_atr_trail_clamped_to_breakeven_plus_015r(self):
        # Large ATR (2.0): hwm - 1.5*2.0 = 99.0 < +0.15R breakeven (100.30) -> clamped to 100.30
        pos_doc = {
            "ticker": "AAPL", "status": "open", "regime": "bull",
            "stop_loss": 98.0, "atr_5m": 2.0, "setup_type": "pullback",
        }
        broker = _make_broker()
        pm = PositionManager(broker, _make_db(pos_doc), MagicMock())
        broker.get_positions = AsyncMock(return_value=[{
            "symbol": "AAPL", "side": "long", "qty": "30",
            "avg_entry_price": "100.0", "current_price": "102.0", "unrealized_pl": "60.0",
        }])
        await pm.manage_positions("bull")
        broker.submit_stop_order.assert_called_once_with("AAPL", 20, 100.3, side="sell")
        assert pm.get_tracking_snapshot()["AAPL"]["stop_loss"] == 100.3

    @pytest.mark.asyncio
    async def test_short_r_ladder_breakeven_and_atr_trail(self):
        # Short Entry=100, stop=102 => initial_risk=2.0, atr_5m=0.80, qty=90
        pos_doc = {
            "ticker": "TSLA", "status": "open", "regime": "bear_mode",
            "stop_loss": 102.0, "take_profit": 94.0, "atr_5m": 0.80, "setup_type": "breakdown",
        }
        broker = _make_broker()
        pm = PositionManager(broker, _make_db(pos_doc), MagicMock())

        # 1.0R (98.0) -> 1/3 off (30 buy-to-cover), breakeven ceiling 99.70, ATR trail 98.0 + 1.5*0.8 = 99.20
        broker.get_positions = AsyncMock(return_value=[{
            "symbol": "TSLA", "side": "short", "qty": "-90",
            "avg_entry_price": "100.0", "current_price": "98.0", "unrealized_pl": "180.0",
        }])
        await pm.manage_positions("bear_mode")
        broker.partial_close.assert_called_once_with("TSLA", 30, side="buy")
        broker.submit_stop_order.assert_called_once_with("TSLA", 60, 99.2, side="buy")
        snap = pm.get_tracking_snapshot()["TSLA"]
        assert snap["current_r"] == 1.0
        assert snap["target_1r"] == 98.0
        assert snap["target_2r"] == 96.0
        assert snap["breakeven_set"] is True
        assert snap["trailing_active"] is True
        assert snap["stop_loss"] == 99.2

        # 2.0R (96.0) -> another 1/3 off (20 buy-to-cover), ATR mult tightens to 1.0: 96.0 + 0.8 = 96.80
        broker.partial_close.reset_mock()
        broker.submit_stop_order.reset_mock()
        broker.get_positions = AsyncMock(return_value=[{
            "symbol": "TSLA", "side": "short", "qty": "-60",
            "avg_entry_price": "100.0", "current_price": "96.0", "unrealized_pl": "240.0",
        }])
        await pm.manage_positions("bear_mode")
        broker.partial_close.assert_called_once_with("TSLA", 20, side="buy")
        broker.submit_stop_order.assert_called_once_with("TSLA", 40, 96.8, side="buy")
        assert pm.get_tracking_snapshot()["TSLA"]["stop_loss"] == 96.8

    @pytest.mark.asyncio
    async def test_short_atr_trail_clamped_to_breakeven_minus_015r(self):
        # Large ATR (2.0): lwm + 1.5*2.0 = 101.0 > -0.15R breakeven (99.70) -> clamped to 99.70
        pos_doc = {
            "ticker": "AMD", "status": "open", "regime": "bear_mode",
            "stop_loss": 102.0, "atr_5m": 2.0, "setup_type": "breakdown",
        }
        broker = _make_broker()
        pm = PositionManager(broker, _make_db(pos_doc), MagicMock())
        broker.get_positions = AsyncMock(return_value=[{
            "symbol": "AMD", "side": "short", "qty": "-30",
            "avg_entry_price": "100.0", "current_price": "98.0", "unrealized_pl": "60.0",
        }])
        await pm.manage_positions("bear_mode")
        broker.submit_stop_order.assert_called_once_with("AMD", 20, 99.7, side="buy")

    @pytest.mark.asyncio
    async def test_legacy_percentage_fallback_when_initial_risk_zero(self):
        broker = _make_broker()
        pm = PositionManager(broker, _make_db(None), MagicMock())
        # +5.5% triggers legacy PARTIAL_THRESHOLDS[0] (+5%) and legacy trail (+3%)
        broker.get_positions = AsyncMock(return_value=[{
            "symbol": "MSFT", "side": "long", "qty": "100",
            "avg_entry_price": "100.0", "current_price": "105.5", "unrealized_pl": "550.0",
        }])
        await pm.manage_positions("bull")
        broker.partial_close.assert_called_once_with("MSFT", 33, side="sell")
        assert pm.get_tracking_snapshot()["MSFT"]["initial_risk"] == 0.0


class TestRiskFinraAndCollar:
    def test_pdt_guard_default_false_allows_day_trades(self):
        assert PDT_GUARD is False
        rm = RiskManager(MagicMock())
        rm.set_capital(10_000, 10_000)
        for _ in range(4):
            rm.record_day_trade()
        ok, reason = rm.can_trade("bull")
        assert ok is True
        assert reason == "ok"

    def test_pdt_guard_true_blocks_under_25k_at_3_day_trades(self):
        rm = RiskManager(MagicMock())
        rm.set_capital(10_000, 10_000)
        today = date.today()
        rm.record_day_trade(today - timedelta(days=2))
        rm.record_day_trade(today - timedelta(days=1))
        rm.record_day_trade(today)

        with patch("trading.risk.PDT_GUARD", True):
            ok, reason = rm.can_trade("bull")
            assert ok is False
            assert reason == "PDT guard: 3 day trades in 5 sessions under $25k"

            # Account >= $25k is exempt
            rm.set_capital(25_000, 25_000)
            ok2, _ = rm.can_trade("bull")
            assert ok2 is True

    def test_pdt_guard_ignores_stale_day_trades_over_7_days(self):
        rm = RiskManager(MagicMock())
        rm.set_capital(10_000, 10_000)
        today = date.today()
        rm.record_day_trade(today - timedelta(days=10))
        rm.record_day_trade(today - timedelta(days=9))
        rm.record_day_trade(today - timedelta(days=1))
        rm.record_day_trade(today)
        with patch("trading.risk.PDT_GUARD", True):
            ok, _ = rm.can_trade("bull")
            assert ok is True

    def test_marketable_limit_price(self):
        assert marketable_limit_price("buy", 100.0, 15) == 100.15
        assert marketable_limit_price("sell", 100.0, 15) == 99.85
        assert RiskManager.marketable_limit_price("buy", 200.0, 25) == 200.5


class TestHybridRegimeBreadth:
    def test_fetch_breadth_overlay_computes_ratios(self):
        bars_map = {
            "RSP": pd.DataFrame({"Close": [100.0, 104.0]}),  # +4%
            "SPY": pd.DataFrame({"Close": [100.0, 102.0]}),  # +2% -> rsp_vs_spy = +2.0
            "XLF": pd.DataFrame({"Close": [100.0, 103.0]}),  # up
            "XLK": pd.DataFrame({"Close": [100.0, 101.0]}),  # up
            "XLE": pd.DataFrame({"Close": [100.0, 99.0]}),   # down
            "XLP": pd.DataFrame({"Close": [100.0, 102.0]}),  # up -> 3/4 = 0.75
        }

        def fake_ticker(sym):
            t = MagicMock()
            t.history.return_value = bars_map[sym]
            return t

        with patch("trading.hybrid_regime.yf.Ticker", side_effect=fake_ticker):
            res = _fetch_breadth_overlay()

        assert res["rsp_vs_spy_pct"] == 2.0
        assert res["sector_advance_ratio"] == 0.75

    def test_fetch_breadth_overlay_fails_gracefully(self):
        with patch("trading.hybrid_regime.yf.Ticker", side_effect=RuntimeError("network down")):
            res = _fetch_breadth_overlay()
        assert res == {"rsp_vs_spy_pct": 0.0, "sector_advance_ratio": 0.5}

    @pytest.mark.asyncio
    async def test_get_current_attaches_breadth_data(self):
        mgr = HybridRegimeManager()
        with patch.object(mgr._sentiment_mgr, "get_current", new_callable=AsyncMock, return_value={"regime": "neutral"}), \
             patch.object(mgr, "_fetch_technical", new_callable=AsyncMock, return_value={"tech_regime": "neutral"}), \
             patch.object(mgr, "_fetch_breadth", new_callable=AsyncMock, return_value={"rsp_vs_spy_pct": 1.25, "sector_advance_ratio": 0.75}):
            res = await mgr.get_current()

        assert res["breadth_data"] == {"rsp_vs_spy_pct": 1.25, "sector_advance_ratio": 0.75}


class TestPretradeCommitteeV2Swarm:
    def test_preset_topology_and_agents(self):
        preset = PresetLoader().get("pretrade_committee_v2")
        assert preset is not None
        assert len(preset.agents) == 4
        assert {a.id for a in preset.agents} == {
            "bull_tape_agent", "bear_trap_agent", "news_sentinel_agent", "cro_synthesizer",
        }
        assert all(a.max_iterations == 2 for a in preset.agents)

        layers = preset.topological_layers()
        assert len(layers) == 2
        assert [t.id for t in layers[0]] == ["bull_tape", "bear_trap", "news_8k"]
        assert all(t.timeout_ms == 2500 for t in layers[0])
        assert [t.id for t in layers[1]] == ["risk_decision"]
        assert layers[1][0].timeout_ms == 1500
        assert layers[1][0].input_from == {
            "bull_case": "bull_tape", "bear_case": "bear_trap", "news_check": "news_8k",
        }

    @pytest.mark.asyncio
    async def test_swarm_engine_executes_v2_with_stub_llm(self):
        preset = PresetLoader().get("pretrade_committee_v2")
        assert preset is not None

        cro_json = json.dumps({
            "verdict": "proceed_reduced",
            "confidence_adjust": -0.05,
            "conviction": "medium",
            "thesis_long": "Strong ORB volume breakout above VWAP.",
            "thesis_short": "Elevated ATR and upcoming sector rotation risk.",
            "risk_gates_triggered": ["atr_elevated"],
            "scenarios": [
                {"label": "base", "probability": 0.6, "outcome": "Grinds higher to 1.5R"},
                {"label": "bull", "probability": 0.25, "outcome": "Trends to 2.5R"},
                {"label": "bear", "probability": 0.15, "outcome": "Reverses to stop"},
            ],
            "citations": ["5m_orb", "spy_regime"],
        })
        stub = StubChatLLM(responses=[
            "Bull tape: breakout confirmed on 2.4x RVOL.",
            "Bear trap: resistance overhead near prior week high.",
            "News 8-K: no earnings within 14 days, no 8-K overhang.",
            f"```json\n{cro_json}\n```",
        ])

        with tempfile.TemporaryDirectory() as tmpdir:
            engine = SwarmEngine(
                chat=stub,
                registry=ToolRegistry(),
                skill_loader=SkillLoader(),
                base_trace_dir=tmpdir,
            )
            advice = await engine.run(
                preset=preset,
                inputs={
                    "ticker": "NVDA",
                    "price": 135.0,
                    "regime": "neutral",
                    "regime_confidence": 0.85,
                    "conviction": 0.78,
                    "atr_pct": 2.1,
                    "sector": "Technology",
                    "days_to_earnings": 24,
                },
            )

        assert isinstance(advice, SwarmAdvice)
        assert advice.verdict == "proceed_reduced"
        assert advice.confidence_adjust == -0.05
        assert advice.conviction == "medium"
        assert "ORB" in advice.thesis_long
        assert "ATR" in advice.thesis_short
        assert advice.risk_gates_triggered == ["atr_elevated"]
        assert len(advice.scenarios) == 3
        assert advice.citations == ["5m_orb", "spy_regime"]
