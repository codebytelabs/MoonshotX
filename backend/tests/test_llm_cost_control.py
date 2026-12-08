"""Unit tests for OpenRouter model routing, fallback, reasoning cap, Swarm caching & batch gating."""
import asyncio
import json
import os
import tempfile
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agent.providers import OpenRouterChatLLM, StubChatLLM, _estimate_cost
from agent.skills import SkillLoader
from agent.tools import ToolRegistry
from swarm.engine import SwarmEngine
from swarm.preset_loader import PresetLoader
from trading.loop import TradingLoop


def test_openrouter_cost_table_accurate():
    c_m4 = _estimate_cost("minimax/minimax-m4", 1000, 1000)
    c_k31 = _estimate_cost("moonshotai/kimi-k3.1-pro", 1000, 1000)
    assert c_m4 == pytest.approx(0.00080 + 0.00310, rel=1e-4)
    assert c_k31 == pytest.approx(0.000253 + 0.00810, rel=1e-4)


@pytest.mark.asyncio
async def test_openrouter_fallback_and_reasoning_effort():
    calls = []

    class FakeResp:
        def __init__(self, payload, status_err=None):
            self._payload = payload
            self._err = status_err

        def raise_for_status(self):
            if self._err:
                raise self._err

        def json(self):
            return self._payload

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, headers=None):
            calls.append(json)
            if json["model"] == "minimax/minimax-m4":
                return FakeResp({}, status_err=RuntimeError("429 rate limited"))
            return FakeResp({
                "choices": [{"message": {"content": '{"verdict":"proceed"}'}}],
                "usage": {"prompt_tokens": 200, "completion_tokens": 120},
            })

    llm = OpenRouterChatLLM(
        api_key="test-key",
        model="minimax/minimax-m4",
        fallback_model="moonshotai/kimi-k3.1-pro",
        reasoning_effort="low",
    )
    with patch("agent.providers.httpx.AsyncClient", return_value=FakeClient()):
        resp = await llm.chat([{"role": "user", "content": "test"}], max_tokens=512)

    assert len(calls) == 2
    assert calls[0]["model"] == "minimax/minimax-m4"
    assert calls[0]["reasoning"] == {"effort": "low"}
    assert calls[0]["max_tokens"] == 2048  # safety floor prevents blank CoT truncation
    assert calls[1]["model"] == "moonshotai/kimi-k3.1-pro"
    assert resp.model == "moonshotai/kimi-k3.1-pro"
    assert resp.text == '{"verdict":"proceed"}'


@pytest.mark.asyncio
async def test_compact_pretrade_timeout_fails_open():
    class SlowLLM(StubChatLLM):
        async def chat(self, *a, **kw):
            await asyncio.sleep(2.0)
            return await super().chat(*a, **kw)

    preset = PresetLoader().get("pretrade_committee_compact")
    preset.tasks[0].timeout_ms = 500
    with tempfile.TemporaryDirectory() as tmpdir:
        engine = SwarmEngine(chat=SlowLLM(), registry=ToolRegistry(), skill_loader=SkillLoader(), base_trace_dir=tmpdir)
        advice = await engine.run(
            preset=preset,
            inputs={
                "ticker": "MOD", "direction": "SHORT", "setup_type": "short_breakdown",
                "price": 100.0, "regime": "choppy", "regime_confidence": 0.8,
                "conviction": 0.72, "atr_pct": 2.0, "sector": "industrials", "days_to_earnings": 30,
            },
            timeout_seconds=1,
        )
    assert advice.verdict == "proceed"
    assert "swarm_api_unavailable" in advice.risk_gates_triggered


@pytest.mark.asyncio
async def test_compact_pretrade_preset_single_call():
    preset = PresetLoader().get("pretrade_committee_compact")
    assert preset is not None
    assert len(preset.tasks) == 1
    assert preset.tasks[0].timeout_ms == 25000

    cro_json = json.dumps({
        "verdict": "proceed_reduced",
        "confidence_adjust": -0.05,
        "conviction": "medium",
        "thesis_long": "ORB hold above VWAP on 2.4x RVOL.",
        "thesis_short": "VIX elevated above 22.",
        "risk_gates_triggered": [],
        "scenarios": [],
        "citations": [],
    })
    stub = StubChatLLM(responses=[cro_json])
    with tempfile.TemporaryDirectory() as tmpdir:
        engine = SwarmEngine(chat=stub, registry=ToolRegistry(), skill_loader=SkillLoader(), base_trace_dir=tmpdir)
        advice = await engine.run(
            preset=preset,
            inputs={
                "ticker": "NVDA", "direction": "LONG", "setup_type": "orb",
                "price": 142.1, "regime": "choppy", "regime_confidence": 0.8,
                "conviction": 0.72, "atr_pct": 2.1, "sector": "semiconductors",
                "days_to_earnings": 30,
            },
        )
    assert stub._idx == 1
    assert advice.verdict == "proceed_reduced"
    assert advice.conviction == "medium"


@pytest.mark.asyncio
async def test_loop_swarm_cache_budget_and_batch_gate(monkeypatch):
    mock_advice = MagicMock(verdict="proceed", cost_usd=0.002, run_id="r1", risk_gates_triggered=[])
    swarm = MagicMock()
    swarm.run = AsyncMock(return_value=mock_advice)
    pipeline = MagicMock(llm_cost_today=0.0)
    pipeline._compact_ticker_data = MagicMock(side_effect=lambda t, md: {"sym": t, "px": md["price"]})
    pipeline._batch_screen = AsyncMock(return_value=[{"sym": "TSLA", "conf": 0.84}])

    loop = TradingLoop(
        db=MagicMock(), broker=MagicMock(), data_broker=MagicMock(),
        pipeline=pipeline, regime_manager=MagicMock(), scanner=MagicMock(),
        risk_manager=MagicMock(), swarm_engine=swarm, bayesian_engine=MagicMock(),
        broadcast_fn=MagicMock(),
    )
    preset = PresetLoader().get("pretrade_committee_compact")

    monkeypatch.setenv("SWARM_ENABLED", "true")
    monkeypatch.setenv("SWARM_DAILY_BUDGET_USD", "0.003")
    monkeypatch.setenv("SWARM_CACHE_TTL_SECONDS", "900")
    monkeypatch.setenv("BATCH_PREFILTER_SCREEN", "true")

    # 1. First call runs Swarm
    inp1 = {"ticker": "NVDA", "direction": "LONG", "setup_type": "orb", "regime": "choppy", "price": 100.0}
    await loop._run_swarm(preset, inp1)
    assert swarm.run.await_count == 1

    # 2. Second call within TTL & <0.75% drift hits cache ($0 LLM call)
    inp2 = {"ticker": "NVDA", "direction": "LONG", "setup_type": "orb", "regime": "choppy", "price": 100.2}
    await loop._run_swarm(preset, inp2)
    assert swarm.run.await_count == 1

    # 3. Price drift >= 0.75% bypasses cache and runs Swarm; cost reaches $0.004 >= $0.003 cap
    inp3 = {"ticker": "NVDA", "direction": "LONG", "setup_type": "orb", "regime": "choppy", "price": 102.0}
    await loop._run_swarm(preset, inp3)
    assert swarm.run.await_count == 2

    # 4. Next different ticker is gated by daily budget cap -> fail-open without calling Swarm
    inp4 = {"ticker": "AMD", "direction": "LONG", "setup_type": "vwap", "regime": "choppy", "price": 160.0}
    capped = await loop._run_swarm(preset, inp4)
    assert swarm.run.await_count == 2
    assert capped.run_id == "budget_cap"

    # 5. Batch filter uses 1 batched _batch_screen call to pick shortlist
    payload = [
        {"ticker": "AAPL", "md": {"price": 220.0}, "bayesian_score": 0.75},
        {"ticker": "TSLA", "md": {"price": 240.0}, "bayesian_score": 0.70},
        {"ticker": "MSFT", "md": {"price": 410.0}, "bayesian_score": 0.65},
    ]
    filtered = await loop._batch_filter_candidates(payload, "choppy", {"vix": 22.0}, max_keep=2)
    assert [c["ticker"] for c in filtered] == ["TSLA"]
    pipeline._batch_screen.assert_awaited_once()
