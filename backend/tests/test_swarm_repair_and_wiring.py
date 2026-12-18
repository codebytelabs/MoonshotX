"""Tests for Swarm 1-shot JSON repair, compact preset catalyst/buzz fields, and loop wiring."""
from __future__ import annotations

import asyncio
import json
import tempfile
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agent.providers import ChatResponse, StubChatLLM
from agent.skills import SkillLoader
from agent.tools import ToolRegistry
from swarm.advice import SwarmAdvice
from swarm.engine import SwarmEngine
from swarm.preset_loader import PresetLoader
from trading.loop import TradingLoop


def _make_minimal_loop(swarm=None, db=None, broker=None, bayesian=None):
    return TradingLoop(
        db=db or MagicMock(),
        broker=broker or MagicMock(),
        data_broker=broker or MagicMock(),
        pipeline=MagicMock(llm_cost_today=0.0),
        regime_manager=MagicMock(),
        scanner=MagicMock(),
        risk_manager=MagicMock(),
        swarm_engine=swarm or MagicMock(),
        bayesian_engine=bayesian or MagicMock(),
        broadcast_fn=MagicMock(),
    )


class TestSwarmAdviceParseStatus:
    def test_malformed_text_sets_parse_ok_false_and_error_gate(self):
        adv = SwarmAdvice.from_text(
            text="I think NVDA looks interesting, probably wait for confirmation.",
            preset="pretrade_committee_compact",
            run_id="r-bad",
            cost_usd=0.002,
            latency_ms=420,
        )
        assert adv.parse_ok is False
        assert adv.verdict == "wait"
        assert "swarm_parse_error" in adv.risk_gates_triggered
        assert adv.to_dict()["parse_ok"] is False

    def test_valid_wait_json_sets_parse_ok_true_without_error_gate(self):
        payload = json.dumps({
            "verdict": "wait",
            "confidence_adjust": -0.1,
            "conviction": "low",
            "thesis_long": "Good setup but wait for pullback.",
            "thesis_short": "Chasing extended move.",
            "risk_gates_triggered": ["rsi_extended"],
            "scenarios": [],
            "citations": ["5m_orb"],
        })
        adv = SwarmAdvice.from_text(
            text=payload,
            preset="pretrade_committee_compact",
            run_id="r-wait",
            cost_usd=0.002,
            latency_ms=300,
        )
        assert adv.parse_ok is True
        assert adv.verdict == "wait"
        assert "swarm_parse_error" not in adv.risk_gates_triggered
        assert adv.risk_gates_triggered == ["rsi_extended"]


class TestSwarmEngineJsonRepair:
    @pytest.mark.asyncio
    async def test_repair_retry_succeeds_and_accumulates_cost(self):
        preset = PresetLoader().get("pretrade_committee_compact")
        assert preset is not None

        repaired_json = json.dumps({
            "verdict": "proceed",
            "confidence_adjust": 0.05,
            "conviction": "high",
            "thesis_long": "PEAD beat with 2.4x RVOL.",
            "thesis_short": "Elevated beta.",
            "risk_gates_triggered": [],
            "scenarios": [
                {"label": "base", "probability": 0.6, "outcome": "Trends to 2R"},
                {"label": "bull", "probability": 0.25, "outcome": "Trends to 3R"},
                {"label": "bear", "probability": 0.15, "outcome": "Stops at 1R"},
            ],
            "citations": ["pead"],
        })

        calls = []

        class RepairChatLLM(StubChatLLM):
            async def chat(self, messages, tools=None, temperature=0.2, max_tokens=4096):
                calls.append({"messages": messages, "max_tokens": max_tokens})
                if len(calls) == 1:
                    return ChatResponse(
                        text="Unstructured prose response without JSON braces",
                        cost_usd=0.0018,
                        model="stub",
                        latency_ms=10,
                    )
                return ChatResponse(
                    text=repaired_json,
                    cost_usd=0.0004,
                    model="stub",
                    latency_ms=5,
                )

        with tempfile.TemporaryDirectory() as tmpdir:
            engine = SwarmEngine(
                chat=RepairChatLLM(),
                registry=ToolRegistry(),
                skill_loader=SkillLoader(),
                base_trace_dir=tmpdir,
            )
            advice = await engine.run(
                preset=preset,
                inputs={
                    "ticker": "NVDA", "direction": "LONG", "setup_type": "pead",
                    "price": 140.0, "entry_price": 140.0, "stop_loss": 138.0,
                    "take_profit": 144.0, "rr_ratio": "2.00R", "regime": "bull",
                    "regime_confidence": 0.9, "vix": 15.0, "fear_greed": 65.0,
                    "conviction": 0.8, "ta_score": 82, "rsi": 58.0,
                    "ema_bullish": True, "vol_ratio": 2.4, "mom5": 3.2,
                    "atr_pct": 2.1, "sector": "Technology", "days_to_earnings": 75,
                    "timemachine_summary": "passed=True, E[R]=+0.35", "brief_bias": "top_pick",
                    "sec_catalysts": "8-K(2.02)", "pead_catalyst": "beat(+12.0%)",
                    "buzz_z": 1.8, "buzz_gate": "catalyst_confirmed",
                    "rs_vs_spy_1d": 2.1, "rs_vs_spy_5d": 4.5,
                },
            )

        assert len(calls) == 2
        assert calls[1]["max_tokens"] == 512
        assert advice.parse_ok is True
        assert advice.verdict == "proceed"
        assert advice.cost_usd == pytest.approx(0.0022)
        assert "swarm_parse_error" not in advice.risk_gates_triggered

    @pytest.mark.asyncio
    async def test_repair_failure_falls_back_gracefully(self):
        preset = PresetLoader().get("pretrade_committee_compact")

        class BrokenRepairLLM(StubChatLLM):
            def __init__(self):
                super().__init__()
                self.n = 0

            async def chat(self, messages, tools=None, temperature=0.2, max_tokens=4096):
                self.n += 1
                if self.n == 1:
                    return ChatResponse(text="Broken prose output", cost_usd=0.001, model="stub")
                raise RuntimeError("Repair upstream 503")

        with tempfile.TemporaryDirectory() as tmpdir:
            engine = SwarmEngine(
                chat=BrokenRepairLLM(),
                registry=ToolRegistry(),
                skill_loader=SkillLoader(),
                base_trace_dir=tmpdir,
            )
            advice = await engine.run(
                preset=preset,
                inputs={
                    "ticker": "AAPL", "direction": "LONG", "setup_type": "orb",
                    "price": 220.0, "regime": "neutral", "regime_confidence": 0.7,
                    "conviction": 0.7, "atr_pct": 1.5, "sector": "Technology",
                    "days_to_earnings": 30,
                },
            )

        assert advice.parse_ok is False
        assert advice.verdict == "wait"
        assert "swarm_parse_error" in advice.risk_gates_triggered


class TestLoopSwarmCacheAndInputs:
    @pytest.mark.asyncio
    async def test_run_swarm_never_caches_parse_error(self, monkeypatch):
        monkeypatch.setenv("SWARM_ENABLED", "true")
        monkeypatch.setenv("SWARM_CACHE_TTL_SECONDS", "900")
        monkeypatch.setenv("SWARM_DAILY_BUDGET_USD", "5.0")

        bad_advice = SwarmAdvice.from_text(
            "not json", preset="pretrade_committee_compact", run_id="bad1", cost_usd=0.002, latency_ms=100,
        )
        good_advice = SwarmAdvice.from_text(
            json.dumps({"verdict": "proceed", "confidence_adjust": 0.05, "conviction": "high"}),
            preset="pretrade_committee_compact",
            run_id="ok1",
            cost_usd=0.002,
            latency_ms=100,
        )
        swarm = MagicMock()
        swarm.run = AsyncMock(side_effect=[bad_advice, good_advice])
        loop = _make_minimal_loop(swarm=swarm)
        preset = PresetLoader().get("pretrade_committee_compact")
        inputs = {"ticker": "NVDA", "direction": "LONG", "setup_type": "orb", "regime": "bull", "price": 100.0}

        res1 = await loop._run_swarm(preset, inputs)
        assert res1.parse_ok is False
        assert len(loop._swarm_verdict_cache) == 0

        res2 = await loop._run_swarm(preset, inputs)
        assert res2.parse_ok is True
        assert swarm.run.await_count == 2
        assert len(loop._swarm_verdict_cache) == 1

    def test_build_swarm_inputs_safe_defaults_and_compact_template_render(self):
        loop = _make_minimal_loop()
        inputs = loop._build_swarm_inputs(
            ticker="NVDA",
            md={},
            regime="neutral",
            regime_data={},
            conviction=0.72,
        )
        for key in (
            "sec_catalysts", "pead_catalyst", "buzz_z", "buzz_gate",
            "rs_vs_spy_1d", "rs_vs_spy_5d", "days_to_earnings",
        ):
            assert key in inputs
        assert inputs["sec_catalysts"] == "none"
        assert inputs["pead_catalyst"] == "none"
        assert inputs["buzz_z"] == 0.0
        assert inputs["buzz_gate"] == "normal"
        assert inputs["rs_vs_spy_1d"] == 0.0
        assert inputs["rs_vs_spy_5d"] == 0.0
        assert inputs["days_to_earnings"] == 99

        preset = PresetLoader().get("pretrade_committee_compact")
        prompt = preset.tasks[0].prompt_template
        for k, v in inputs.items():
            prompt = prompt.replace(f"{{{k}}}", str(v))
        assert "{" not in prompt.split("Output STRICT JSON ONLY")[0]

    def test_build_swarm_inputs_uses_zero_days_to_earnings_and_catalyst_formatting(self):
        loop = _make_minimal_loop()
        inputs = loop._build_swarm_inputs(
            ticker="AAPL",
            md={
                "price": 210.0,
                "days_to_earnings": 0,
                "has_8k": True,
                "items_8k": ["2.02"],
                "has_13d": True,
                "earnings_beat": True,
                "eps_surprise_pct": 14.5,
                "buzz_z": 2.1,
                "buzz_gate": "catalyst_boost",
                "rs_vs_spy_1d": 1.75,
                "rs_vs_spy_5d": 3.4,
            },
            regime="bull",
            regime_data={"confidence": 0.88},
            conviction=0.81,
        )
        assert inputs["days_to_earnings"] == 0
        assert inputs["sec_catalysts"] == "8-K(2.02)+13D"
        assert inputs["pead_catalyst"] == "beat(+14.5%)"
        assert inputs["buzz_z"] == 2.1
        assert inputs["buzz_gate"] == "catalyst_boost"
        assert inputs["rs_vs_spy_1d"] == 1.75
        assert inputs["rs_vs_spy_5d"] == 3.4


class TestLoopCatalystBuzzReconcilerWiring:
    @pytest.mark.asyncio
    async def test_intel_refresh_enrich_and_smart_buzz_gate(self):
        loop = _make_minimal_loop()
        fake_cat = SimpleNamespace(
            refresh_intraday_catalysts=AsyncMock(),
            get_ticker_catalyst=MagicMock(return_value={
                "pead_catalyst": "beat(+9.2%)",
                "earnings_beat": True,
                "eps_surprise_pct": 9.2,
                "has_8k": True,
                "items_8k": ["2.02"],
                "has_13d": False,
                "negative_8k": False,
            }),
        )
        fake_buzz = SimpleNamespace(
            refresh_buzz_cache=AsyncMock(),
            get_ticker_buzz=MagicMock(return_value={"buzz_z": 2.8}),
            apply_smart_buzz_gate=MagicMock(side_effect=[
                {"allow_entry": False, "score_delta": 0.0, "reason": "short_squeeze_veto"},
                SimpleNamespace(allow_entry=True, score_delta=0.12, reason="catalyst_confirmed"),
            ]),
        )

        with patch("trading.loop.catalysts", fake_cat), patch("trading.loop.buzz", fake_buzz):
            await loop._maybe_refresh_intel_caches(["GME", "NVDA"], wait=True)
            fake_cat.refresh_intraday_catalysts.assert_awaited_once_with(["GME", "NVDA"])
            fake_buzz.refresh_buzz_cache.assert_awaited_once_with(["GME", "NVDA"])

            md = {"rsi": 62.0}
            await loop._enrich_md_with_intel("NVDA", md)
            assert md["pead_catalyst"] == "beat(+9.2%)"
            assert md["has_8k"] is True
            assert md["buzz_z"] == 2.8

            allow_short, delta_short, reason_short = loop._check_smart_buzz_gate("GME", {"buzz_z": 2.8, "rsi": 60}, "SHORT")
            assert allow_short is False
            assert reason_short == "short_squeeze_veto"

            allow_long, delta_long, reason_long = loop._check_smart_buzz_gate("NVDA", md, "LONG")
            assert allow_long is True
            assert delta_long == pytest.approx(0.06)  # bounded to +/-0.06
            assert reason_long == "catalyst_confirmed"

    @pytest.mark.asyncio
    async def test_sync_and_eod_reconcile_fills_and_prefer_realized_r(self):
        closed_doc = {
            "_id": "pos-1",
            "ticker": "NVDA",
            "status": "open",
            "unrealized_pnl": 150.0,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        eod_closed_doc = {
            "ticker": "NVDA",
            "status": "closed",
            "setup_type": "breakout",
            "regime": "bull",
            "realized_pnl": 200.0,
            "realized_r": 2.35,
            "initial_risk": 2.0,
            "shares": 100,
            "closed_at": datetime.now(timezone.utc).isoformat(),
        }

        def _find(flt=None, proj=None):
            status = (flt or {}).get("status")
            if status == "open":
                return MagicMock(to_list=AsyncMock(return_value=[closed_doc]))
            if status == "closed":
                return MagicMock(to_list=AsyncMock(return_value=[eod_closed_doc]))
            return MagicMock(to_list=AsyncMock(return_value=[]))

        db = MagicMock()
        db.positions = MagicMock()
        db.positions.find = MagicMock(side_effect=_find)
        db.positions.update_one = AsyncMock()
        db.daily_comparisons = MagicMock()
        db.daily_comparisons.insert_one = AsyncMock()

        broker = MagicMock()
        broker.get_positions = AsyncMock(return_value=[])
        broker.get_account = AsyncMock(return_value={"equity": "100200", "last_equity": "100000"})

        bayesian = MagicMock()
        bayesian.record_outcome = MagicMock()
        bayesian.save_prior = AsyncMock()

        reconcile_mock = AsyncMock()
        loop = _make_minimal_loop(swarm=None, db=db, broker=broker, bayesian=bayesian)
        loop.swarm = None

        with patch("trading.loop.reconcile_closed_fills_from_broker", reconcile_mock), \
             patch("trading.loop.log_daily_comparison", new_callable=AsyncMock, return_value={"portfolio_return_pct": 0.2}):
            await loop._sync_positions()
            assert reconcile_mock.await_count == 1

            await loop._run_daily_comparison_if_needed("bull", 100200.0, {"equity": "100200"})
            assert reconcile_mock.await_count == 2

        bayesian.record_outcome.assert_called_once()
        assert bayesian.record_outcome.call_args.kwargs["realized_r"] == pytest.approx(2.35)
