"""Regression tests for MoonshotX-Pulse v2.3.2 ORB unblocking fixes.

Covers Dec 23-24 live VM7 log findings:
1. TimeMachine bypass for 5m ORB setups when PULSE_ORB_ONLY=true.
2. Morning Brief avoid_picks bypass for ORB breakout/short_breakdown when PULSE_ORB_ONLY=true.
3. BayesianDecisionEngineUS.decide(..., mechanical=True) treats Swarm verdict="wait"
   as a soft penalty (-0.25 log-odds) instead of a hard post=0.00 block, while keeping
   verdict="veto" as a hard reject and preserving legacy behavior when mechanical=False.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from swarm.advice import SwarmAdvice
from trading.bayesian_engine import BayesianDecisionEngineUS
from trading.loop import TradingLoop
from trading.risk import RiskManager
from trading.timemachine import TimeMachineResult

_ET = ZoneInfo("America/New_York")


class _FakeCollection:
    def __init__(self, docs: list[dict] | None = None):
        self.docs = list(docs or [])

    async def insert_one(self, doc: dict):
        self.docs.append(dict(doc))
        return SimpleNamespace(inserted_id=f"id-{len(self.docs)}")

    async def update_one(self, flt: dict, upd: dict, upsert: bool = False):
        return SimpleNamespace(matched_count=0, modified_count=0)

    async def find_one(self, flt: dict | None = None, proj: dict | None = None, sort=None):
        if not self.docs:
            return None
        return dict(self.docs[-1])

    def find(self, flt: dict | None = None, proj: dict | None = None):
        docs = list(self.docs)

        class _Cur:
            def sort(self, *a, **kw):
                return self

            async def to_list(self, length=None):
                return docs

        return _Cur()


def _make_minimal_db():
    return SimpleNamespace(
        positions=_FakeCollection(),
        agent_logs=_FakeCollection(),
        regime_history=_FakeCollection(),
        nav_snapshots=_FakeCollection(),
        morning_briefs=_FakeCollection(),
        cooldowns=_FakeCollection(),
        bayesian_priors=_FakeCollection(),
        daily_comparisons=_FakeCollection(),
    )


def _make_state(regime: str = "neutral"):
    return SimpleNamespace(
        is_running=True,
        is_halted=False,
        regime=regime,
        raw_regime=regime,
        confirmation_steps=3,
        loop_count=0,
    )


def _make_advice(verdict: str, adjust: float = 0.0) -> SwarmAdvice:
    return SwarmAdvice(
        preset="pretrade_committee_v2",
        run_id=f"run-{verdict}",
        verdict=verdict,
        confidence_adjust=adjust,
        conviction="medium",
        thesis_long="bull case",
        thesis_short="bear case",
        risk_gates_triggered=[],
        monitor_keys=[],
        cost_usd=0.0,
        latency_ms=5,
    )


def _negative_tm(ticker: str = "SMCI", direction: str = "long") -> TimeMachineResult:
    return TimeMachineResult(
        ok=True,
        passed=False,
        ticker=ticker,
        direction=direction,
        n_sessions=30,
        n_replays=5000,
        target_prob=0.18,
        stop_prob=0.72,
        neither_prob=0.10,
        target_share=0.20,
        breakeven_share=0.33,
        edge_pp=-0.22,
        expected_r=-0.46,
        p10_close=95.0,
        p50_close=98.0,
        p90_close=101.0,
        hist_fires=30,
        hist_wins=5,
        hist_losses=22,
        verdict="reject",
        reason="negative random-minute edge",
        latency_ms=10,
    )


def _make_loop(
    ticker: str = "NVDA",
    brief_avoid: set[str] | None = None,
    regime: str = "neutral",
    can_short_return: bool = True,
    with_swarm: bool = True,
):
    db = _make_minimal_db()
    broker = MagicMock()
    broker.get_clock = AsyncMock(return_value={
        "is_open": True,
        "next_close": (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat(),
    })
    broker.get_account = AsyncMock(return_value={
        "portfolio_value": "100000",
        "equity": "100000",
        "last_equity": "100000",
    })
    broker.get_positions = AsyncMock(return_value=[])
    broker.get_orders = AsyncMock(return_value=[])
    broker.get_orders_for_symbol = AsyncMock(return_value=[])
    broker.cancel_order = AsyncMock(return_value=True)
    broker.submit_limit_order = AsyncMock(return_value={"id": "ord-1"})
    broker.submit_stop_order = AsyncMock(return_value={"id": "stp-1"})
    broker.is_asset_shortable = AsyncMock(return_value=True)

    regime_mgr = MagicMock()
    regime_mgr.get_current = AsyncMock(return_value={
        "regime": regime,
        "raw_regime": regime,
        "confirmation_steps": 3,
        "confidence": 0.85,
        "vix": 17.0,
        "fear_greed": 52,
    })

    scanner = MagicMock()
    scanner.get_top_candidates = AsyncMock(return_value=[ticker])
    scanner.get_ticker_data = AsyncMock(return_value={
        "ticker": ticker,
        "price": 120.0,
        "atr": 1.5,
        "atr_pct": 1.25,
        "daily_atr_pct": 0.03,
        "bar0_rvol": 1.8,
        "rs_vs_spy_1d": 0.9,
        "sector": "Technology",
        "composite_score": 0.78,
        "bayesian_score": 0.72,
    })

    risk = RiskManager(db)
    risk.can_short = MagicMock(return_value=(can_short_return, "ok" if can_short_return else "short_disabled"))

    swarm_engine = MagicMock() if with_swarm else None
    loop = TradingLoop(
        db=db,
        broker=broker,
        data_broker=broker,
        pipeline=MagicMock(llm_cost_today=0.0),
        regime_manager=regime_mgr,
        scanner=scanner,
        risk_manager=risk,
        swarm_engine=swarm_engine,
        bayesian_engine=BayesianDecisionEngineUS(mode="normal"),
        broadcast_fn=MagicMock(),
    )
    loop._last_chiron = datetime.now(timezone.utc)
    today_utc = datetime.now(timezone.utc).date()
    loop._brief_avoid = set(brief_avoid or ())
    loop._brief_avoid_date = today_utc
    loop._brief_top_picks = set()
    if with_swarm:
        loop.preset_loader = SimpleNamespace(_presets={"pretrade_committee_v2": object()})
    return loop, broker, db


def _make_mech(setup_type: str = "breakout", direction: str = "long", ta_score: int = 75):
    return SimpleNamespace(
        setup_type=setup_type,
        direction=direction,
        entry_price=120.0,
        stop_loss=116.0 if direction == "long" else 124.0,
        take_profit=128.0 if direction == "long" else 112.0,
        confidence=0.80,
        ta_score=ta_score,
    )


async def _run_cycle(loop: TradingLoop, mech, tm_mock, swarm_advice=None, regime: str = "neutral"):
    open_et = datetime(2026, 12, 23, 9, 45, tzinfo=_ET)
    with patch("trading.timezone_calendar.now_et", return_value=open_et), \
         patch("trading.timezone_calendar.is_macro_freeze", return_value=(False, "")), \
         patch("trading.loop.is_in_blackout", new_callable=AsyncMock, return_value=(False, "ok")), \
         patch("trading.loop.update_reversal_state", new_callable=AsyncMock, return_value={"active": False}), \
         patch("trading.loop.find_mechanical_signal", new_callable=AsyncMock, return_value=mech), \
         patch("trading.timemachine.evaluate_signal_timemachine", new=tm_mock), \
         patch.object(loop, "_run_swarm", new_callable=AsyncMock, return_value=swarm_advice) as swarm_mock:
        await loop._cycle(_make_state(regime=regime))
    return swarm_mock


# ── 1. BayesianDecisionEngineUS mechanical=True wait vs veto ─────────────────

def test_bayesian_mechanical_wait_is_soft_penalty_and_veto_stays_hard():
    eng = BayesianDecisionEngineUS()
    setup = {
        "setup_type": "breakout",
        "regime": "neutral",
        "time_bucket": "morning",
        "ta_score": 75,
    }

    dec_proceed = eng.decide(setup, swarm_advice=_make_advice("proceed"), mechanical=True)
    dec_wait_mech = eng.decide(setup, swarm_advice=_make_advice("wait"), mechanical=True)
    assert dec_wait_mech["action"] == "proceed"
    assert dec_wait_mech["posterior"] > 0.55
    assert dec_wait_mech["posterior"] < dec_proceed["posterior"]

    # Hard CRO veto stays intact even when mechanical=True
    dec_veto_mech = eng.decide(setup, swarm_advice=_make_advice("veto"), mechanical=True)
    assert dec_veto_mech == {"action": "reject", "posterior": 0.0, "prior": dec_proceed["prior"]}

    # Legacy behavior preserved when mechanical=False (default)
    dec_wait_legacy = eng.decide(setup, swarm_advice=_make_advice("wait"))
    assert dec_wait_legacy == {"action": "wait", "posterior": 0.0, "prior": dec_proceed["prior"]}


def test_bayesian_decide_wrapper_handles_legacy_signature_without_mechanical_kwarg():
    class _LegacyBayesian:
        def decide(self, setup, swarm_advice=None, timemachine=None):
            return {"action": "proceed", "posterior": 0.71, "prior": 0.62}

    loop, _, _ = _make_loop()
    loop.bayesian = _LegacyBayesian()
    res = loop._bayesian_decide({"setup_type": "breakout"}, swarm_advice=None, timemachine_res=None, mechanical=True)
    assert res == {"action": "proceed", "posterior": 0.71, "prior": 0.62}


# ── 2. PULSE_ORB_ONLY=true unblocks brief_avoid, TimeMachine, and Swarm wait ─

@pytest.mark.asyncio
@pytest.mark.parametrize("can_short_return", [False, True])
async def test_orb_only_bypasses_brief_avoid_for_breakout(monkeypatch, can_short_return):
    monkeypatch.setenv("PULSE_ORB_ONLY", "true")
    loop, broker, db = _make_loop(
        ticker="NVDA",
        brief_avoid={"NVDA"},
        can_short_return=can_short_return,
        with_swarm=False,
    )
    tm_mock = AsyncMock(return_value=_negative_tm("NVDA"))

    await _run_cycle(loop, _make_mech("breakout", "long", ta_score=75), tm_mock)

    tm_mock.assert_not_called()
    assert len(db.agent_logs.docs) == 1
    log = db.agent_logs.docs[0]
    assert log["ticker"] == "NVDA"
    assert log["decision"] == "APPROVE"
    assert log["timemachine"] == {"ok": False, "skipped": True, "reason": "orb_only_bypass"}
    broker.submit_limit_order.assert_awaited_once()


@pytest.mark.asyncio
async def test_orb_only_bypasses_timemachine_negative_edge_for_long_and_short(monkeypatch):
    monkeypatch.setenv("PULSE_ORB_ONLY", "true")

    for setup_type, direction in (("breakout", "long"), ("short_breakdown", "short")):
        loop, broker, db = _make_loop(ticker="SMCI", with_swarm=False)
        tm_mock = AsyncMock(return_value=_negative_tm("SMCI", direction=direction))

        await _run_cycle(loop, _make_mech(setup_type, direction, ta_score=75), tm_mock)

        tm_mock.assert_not_called()
        assert len(db.agent_logs.docs) == 1
        assert db.agent_logs.docs[0]["decision"] == "APPROVE"
        assert db.agent_logs.docs[0]["timemachine"] == {
            "ok": False,
            "skipped": True,
            "reason": "orb_only_bypass",
        }
        broker.submit_limit_order.assert_awaited_once()


@pytest.mark.asyncio
async def test_orb_only_swarm_wait_proceeds_but_swarm_veto_blocks(monkeypatch):
    monkeypatch.setenv("PULSE_ORB_ONLY", "true")

    # Swarm verdict="wait" must NOT hard-kill mechanical ORB
    loop_wait, broker_wait, db_wait = _make_loop(ticker="CMCSA", with_swarm=True)
    tm_mock_wait = AsyncMock(return_value=_negative_tm("CMCSA"))
    swarm_wait_mock = await _run_cycle(
        loop_wait,
        _make_mech("breakout", "long", ta_score=75),
        tm_mock_wait,
        swarm_advice=_make_advice("wait"),
    )
    tm_mock_wait.assert_not_called()
    swarm_wait_mock.assert_awaited_once()
    assert len(db_wait.agent_logs.docs) == 1
    assert db_wait.agent_logs.docs[0]["decision"] == "APPROVE"
    assert db_wait.agent_logs.docs[0]["bayesian_score"] > 0.55
    broker_wait.submit_limit_order.assert_awaited_once()

    # Swarm verdict="veto" MUST still block mechanical ORB
    loop_veto, broker_veto, db_veto = _make_loop(ticker="CMCSA", with_swarm=True)
    tm_mock_veto = AsyncMock(return_value=_negative_tm("CMCSA"))
    swarm_veto_mock = await _run_cycle(
        loop_veto,
        _make_mech("breakout", "long", ta_score=75),
        tm_mock_veto,
        swarm_advice=_make_advice("veto"),
    )
    tm_mock_veto.assert_not_called()
    swarm_veto_mock.assert_awaited_once()
    assert len(db_veto.agent_logs.docs) == 0
    broker_veto.submit_limit_order.assert_not_called()


# ── 3. Backward compatibility: PULSE_ORB_ONLY=false ──────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("can_short_return", [False, True])
async def test_non_orb_only_still_blocks_brief_avoid(monkeypatch, can_short_return):
    monkeypatch.setenv("PULSE_ORB_ONLY", "false")
    loop, broker, db = _make_loop(
        ticker="NVDA",
        brief_avoid={"NVDA"},
        can_short_return=can_short_return,
        with_swarm=False,
    )
    tm_mock = AsyncMock(return_value=_negative_tm("NVDA"))

    await _run_cycle(loop, _make_mech("breakout", "long", ta_score=75), tm_mock)

    tm_mock.assert_not_called()
    assert len(db.agent_logs.docs) == 0
    broker.submit_limit_order.assert_not_called()


@pytest.mark.asyncio
async def test_non_orb_only_still_calls_and_blocks_on_timemachine_reject(monkeypatch):
    monkeypatch.setenv("PULSE_ORB_ONLY", "false")
    loop, broker, db = _make_loop(ticker="SMCI", with_swarm=False)
    tm_mock = AsyncMock(return_value=_negative_tm("SMCI"))

    await _run_cycle(loop, _make_mech("breakout", "long", ta_score=75), tm_mock)

    tm_mock.assert_awaited_once()
    assert len(db.agent_logs.docs) == 0
    broker.submit_limit_order.assert_not_called()


@pytest.mark.asyncio
async def test_non_orb_only_mechanical_path_still_softens_swarm_wait(monkeypatch):
    monkeypatch.setenv("PULSE_ORB_ONLY", "false")
    tm_pass = TimeMachineResult(
        ok=True,
        passed=True,
        ticker="AAPL",
        direction="long",
        n_sessions=30,
        n_replays=5000,
        target_prob=0.60,
        stop_prob=0.30,
        neither_prob=0.10,
        target_share=0.67,
        breakeven_share=0.33,
        edge_pp=0.34,
        expected_r=0.90,
        p10_close=99.0,
        p50_close=102.0,
        p90_close=105.0,
        hist_fires=30,
        hist_wins=18,
        hist_losses=9,
        verdict="pass",
        reason="pass",
        latency_ms=10,
    )
    loop, broker, db = _make_loop(ticker="AAPL", with_swarm=True)
    tm_mock = AsyncMock(return_value=tm_pass)

    await _run_cycle(
        loop,
        _make_mech("breakout", "long", ta_score=75),
        tm_mock,
        swarm_advice=_make_advice("wait"),
    )

    tm_mock.assert_awaited_once()
    assert len(db.agent_logs.docs) == 1
    assert db.agent_logs.docs[0]["decision"] == "APPROVE"
    assert db.agent_logs.docs[0]["bayesian_score"] > 0.55
    broker.submit_limit_order.assert_awaited_once()
