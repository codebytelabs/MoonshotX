"""Scoped unit & performance tests for TimeMachine & Beta-Bayesian engine."""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest

from swarm.advice import SwarmAdvice
from trading.bayesian_engine import (
    SETUP_PRIORS_US,
    BayesianDecisionEngineUS,
    time_bucket_for,
)
from trading.timemachine import (
    _DAY_BARS_CACHE,
    TimeMachineResult,
    evaluate_signal_timemachine,
    run_timemachine,
)

_ET = ZoneInfo("America/New_York")


def _make_sessions(
    n_sessions: int = 25,
    bars_per_session: int = 78,
    base_price: float = 100.0,
    step_fn=None,
    start_day: datetime | None = None,
) -> list[dict]:
    """Generate synthetic 5-min regular-hours ET bars across n_sessions."""
    if start_day is None:
        start_day = datetime(2026, 4, 1, 9, 30, tzinfo=_ET)
    bars: list[dict] = []
    for d in range(n_sessions):
        day_start = start_day + timedelta(days=d)
        prev_c = base_price
        for s in range(bars_per_session):
            ts_et = day_start + timedelta(minutes=5 * s)
            if step_fn is not None:
                o, h, l, c = step_fn(d, s, prev_c)
            else:
                o = prev_c
                h = prev_c * 1.001
                l = prev_c * 0.999
                c = prev_c
            bars.append({
                "t": ts_et.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
                "o": round(o, 6),
                "h": round(h, 6),
                "l": round(l, 6),
                "c": round(c, 6),
                "v": 1000,
            })
            prev_c = c
    return bars


# ── TimeMachine Tests ──────────────────────────────────────────────────────


def test_timemachine_insufficient_history_fail_open():
    bars = _make_sessions(n_sessions=19)
    res = run_timemachine(
        bars_60d=bars,
        direction="long",
        entry_price=100.0,
        stop_price=98.0,
        target_price=104.0,
        ticker="AAPL",
    )
    assert isinstance(res, TimeMachineResult)
    assert res.ok is False
    assert res.passed is True
    assert res.n_sessions == 19
    assert res.verdict == "insufficient_history"


def test_timemachine_normalizes_75_bar_sessions():
    bars = _make_sessions(n_sessions=22, bars_per_session=75)
    res = run_timemachine(
        bars_60d=bars,
        direction="long",
        entry_price=100.0,
        stop_price=99.0,
        target_price=101.0,
        ticker="NVDA",
    )
    assert res.ok is True
    assert res.n_sessions == 22


def test_timemachine_speed_and_deterministic_seed():
    # Oscillating realistic drift bars
    def step(d, s, prev_c):
        drift = 1.0005 if (d + s) % 3 != 0 else 0.9996
        c = prev_c * drift
        return prev_c, max(prev_c, c) * 1.002, min(prev_c, c) * 0.998, c

    bars = _make_sessions(n_sessions=40, step_fn=step)
    res1 = run_timemachine(
        bars_60d=bars,
        direction="long",
        entry_price=100.0,
        stop_price=98.5,
        target_price=102.0,
        n_replays=10000,
        seed=19,
        ticker="SPY",
    )
    res2 = run_timemachine(
        bars_60d=bars,
        direction="long",
        entry_price=100.0,
        stop_price=98.5,
        target_price=102.0,
        n_replays=10000,
        seed=19,
        ticker="SPY",
    )
    assert res1.ok is True
    assert res1.n_replays == 10000
    assert res1.latency_ms < 250, f"Too slow: {res1.latency_ms}ms"
    assert res1.p10_close <= res1.p50_close <= res1.p90_close
    assert math.isclose(res1.target_prob + res1.stop_prob + res1.neither_prob, 1.0, abs_tol=1e-3)

    # Exact deterministic seed repeatability (ignoring wall-clock latency_ms)
    d1 = {k: v for k, v in res1.__dict__.items() if k != "latency_ms"}
    d2 = {k: v for k, v in res2.__dict__.items() if k != "latency_ms"}
    assert d1 == d2


@pytest.mark.parametrize("direction", ["long", "short"])
def test_timemachine_stop_before_target_on_ambiguous_bar(direction: str):
    """If a single bar spans both stop and target, conservative stop-first must record stop (-1R)."""
    def ambiguous_step(d, s, prev_c):
        # Every bar after entry_slot swings +/- 5% so both stop (2%) and target (2%) trigger in same bar
        if s > 9:
            return prev_c, prev_c * 1.05, prev_c * 0.95, prev_c
        return prev_c, prev_c * 1.0005, prev_c * 0.9995, prev_c

    bars = _make_sessions(n_sessions=25, step_fn=ambiguous_step)
    if direction == "long":
        entry, stop, target = 100.0, 98.0, 102.0
    else:
        entry, stop, target = 100.0, 102.0, 98.0

    res = run_timemachine(
        bars_60d=bars,
        direction=direction,
        entry_price=entry,
        stop_price=stop,
        target_price=target,
        n_replays=2000,
        ticker="TSLA",
    )
    assert res.ok is True
    assert res.stop_prob == 1.0
    assert res.target_prob == 0.0
    assert res.expected_r == -1.0
    assert res.hist_fires == 25
    assert res.hist_losses == 25
    assert res.hist_wins == 0
    assert res.passed is False
    assert res.verdict == "reject"


def test_timemachine_coin_flip_rejected_vs_positive_edge_passed():
    # True symmetric zero-drift coin-flip bars (log-symmetric returns, no step quantization bias)
    def coin_flip_step(d, s, prev_c):
        mult = math.exp(0.0015) if (d + s) % 2 == 0 else math.exp(-0.0015)
        c = prev_c * mult
        return prev_c, max(prev_c, c) * 1.0005, min(prev_c, c) * 0.9995, c

    coin_bars = _make_sessions(n_sessions=30, step_fn=coin_flip_step)
    coin_res = run_timemachine(
        bars_60d=coin_bars,
        direction="long",
        entry_price=100.0,
        stop_price=99.0,
        target_price=101.0,
        n_replays=10000,
        ticker="COIN",
    )
    assert coin_res.ok is True
    assert coin_res.passed is False
    assert coin_res.verdict == "reject"
    assert coin_res.edge_pp < 0.05

    # Strong positive-drift bars: +0.12% per 5-min bar
    def bullish_step(d, s, prev_c):
        c = prev_c * 1.0012
        return prev_c, c * 1.0005, prev_c * 0.9998, c

    bull_bars = _make_sessions(n_sessions=30, step_fn=bullish_step)
    bull_res = run_timemachine(
        bars_60d=bull_bars,
        direction="long",
        entry_price=100.0,
        stop_price=99.0,
        target_price=102.0,
        n_replays=5000,
        ticker="MSFT",
    )
    assert bull_res.ok is True
    assert bull_res.passed is True
    assert bull_res.verdict == "pass"
    assert bull_res.expected_r >= 0.15
    assert bull_res.edge_pp >= 0.05
    assert bull_res.hist_wins > bull_res.hist_losses


@pytest.mark.asyncio
async def test_evaluate_signal_timemachine_cache_and_fail_open():
    _DAY_BARS_CACHE.clear()

    def bullish_step(d, s, prev_c):
        c = prev_c * 1.001
        return prev_c, c * 1.0005, prev_c * 0.9995, c

    bars = _make_sessions(n_sessions=25, step_fn=bullish_step)
    broker = MagicMock()
    broker.get_market_bars_range = AsyncMock(return_value={"AAPL": bars})

    signal = {
        "ticker": "AAPL",
        "direction": "long",
        "entry_price": 100.0,
        "stop_price": 99.0,
        "target_price": 102.0,
    }
    now_day1 = datetime(2026, 6, 15, 10, 15, tzinfo=_ET)

    r1 = await evaluate_signal_timemachine(broker, signal, now_et=now_day1, n_replays=2000)
    r2 = await evaluate_signal_timemachine(broker, signal, now_et=now_day1, n_replays=2000)
    assert r1.ok is True
    assert r1.passed is True
    assert r2.ok is True
    assert broker.get_market_bars_range.await_count == 1  # per-day cache hit

    # Different ET day triggers a new fetch
    now_day2 = datetime(2026, 6, 16, 10, 15, tzinfo=_ET)
    await evaluate_signal_timemachine(broker, signal, now_et=now_day2, n_replays=2000)
    assert broker.get_market_bars_range.await_count == 2

    # Empty response -> fail-open
    _DAY_BARS_CACHE.clear()
    broker_empty = MagicMock()
    broker_empty.get_market_bars_range = AsyncMock(return_value={})
    r_empty = await evaluate_signal_timemachine(broker_empty, signal, now_et=now_day1, n_replays=1000)
    assert r_empty.ok is False
    assert r_empty.passed is True

    # Broker exception -> fail-open
    broker_err = MagicMock()
    broker_err.get_market_bars_range = AsyncMock(side_effect=RuntimeError("timeout"))
    r_err = await evaluate_signal_timemachine(broker_err, signal, now_et=now_day1, n_replays=1000)
    assert r_err.ok is False
    assert r_err.passed is True


# ── Beta-Bayesian Engine Tests ─────────────────────────────────────────────


def test_time_bucket_for_et_windows():
    assert time_bucket_for(datetime(2026, 6, 15, 9, 30, tzinfo=_ET)) == "morning"
    assert time_bucket_for(datetime(2026, 6, 15, 11, 29, tzinfo=_ET)) == "morning"
    assert time_bucket_for(datetime(2026, 6, 15, 11, 30, tzinfo=_ET)) == "midday"
    assert time_bucket_for(datetime(2026, 6, 15, 13, 59, tzinfo=_ET)) == "midday"
    assert time_bucket_for(datetime(2026, 6, 15, 14, 0, tzinfo=_ET)) == "power_hour"
    assert time_bucket_for(datetime(2026, 6, 15, 15, 55, tzinfo=_ET)) == "power_hour"


def test_bayesian_beta_log_odds_ta_timemachine_and_swarm():
    eng = BayesianDecisionEngineUS()
    setup = {
        "setup_type": "breakout",
        "regime": "neutral",
        "time_bucket": "morning",
        "ta_score": 50,
    }
    p0 = SETUP_PRIORS_US["breakout"]

    # Neutral TA (50) recovers prior exactly
    d_base = eng.decide(setup)
    assert math.isclose(d_base["prior"], p0, abs_tol=1e-4)
    assert math.isclose(d_base["posterior"], p0, abs_tol=1e-4)
    assert d_base["action"] == "proceed"  # 0.62 >= 0.50

    # Low TA reduces posterior; high TA increases posterior
    d_low_ta = eng.decide({**setup, "ta_score": 10})
    d_high_ta = eng.decide({**setup, "ta_score": 90})
    assert d_low_ta["posterior"] < d_base["posterior"] < d_high_ta["posterior"]

    # TimeMachine positive pass boosts posterior; negative fail reduces posterior; ok=False is neutral
    tm_pass = TimeMachineResult(
        ok=True, passed=True, ticker="AAPL", direction="long",
        n_sessions=30, n_replays=10000, target_prob=0.65, stop_prob=0.25, neither_prob=0.10,
        target_share=0.72, breakeven_share=0.33, edge_pp=0.39, expected_r=1.05,
        p10_close=99.0, p50_close=102.0, p90_close=105.0,
        hist_fires=30, hist_wins=20, hist_losses=7,
        verdict="pass", reason="pass", latency_ms=10,
    )
    tm_reject = TimeMachineResult(
        ok=True, passed=False, ticker="AAPL", direction="long",
        n_sessions=30, n_replays=10000, target_prob=0.20, stop_prob=0.70, neither_prob=0.10,
        target_share=0.22, breakeven_share=0.50, edge_pp=-0.28, expected_r=-0.50,
        p10_close=95.0, p50_close=98.0, p90_close=100.5,
        hist_fires=30, hist_wins=6, hist_losses=21,
        verdict="reject", reason="reject", latency_ms=10,
    )
    tm_fail_open = TimeMachineResult(
        ok=False, passed=True, ticker="AAPL", direction="long",
        n_sessions=5, n_replays=0, target_prob=0.0, stop_prob=0.0, neither_prob=0.0,
        target_share=0.0, breakeven_share=0.5, edge_pp=0.0, expected_r=0.0,
        p10_close=100.0, p50_close=100.0, p90_close=100.0,
        hist_fires=0, hist_wins=0, hist_losses=0,
        verdict="insufficient_history", reason="fail-open", latency_ms=1,
    )

    d_tm_pass = eng.decide(setup, timemachine=tm_pass)
    d_tm_reject = eng.decide(setup, timemachine=tm_reject)
    d_tm_open = eng.decide(setup, timemachine=tm_fail_open)
    assert d_tm_pass["posterior"] > d_base["posterior"]
    assert d_tm_reject["posterior"] < d_base["posterior"]
    assert d_tm_open["posterior"] == d_base["posterior"]

    # Swarm advice handling
    def _advice(verdict: str, adjust: float = 0.0) -> SwarmAdvice:
        return SwarmAdvice(
            preset="test", run_id="r1", verdict=verdict, confidence_adjust=adjust,
            conviction="medium", thesis_long="x", thesis_short="y",
            risk_gates_triggered=[], monitor_keys=[], cost_usd=0.0, latency_ms=1,
        )

    assert eng.decide(setup, swarm_advice=_advice("veto")) == {"action": "reject", "posterior": 0.0, "prior": round(p0, 4)}
    assert eng.decide(setup, swarm_advice=_advice("wait")) == {"action": "wait", "posterior": 0.0, "prior": round(p0, 4)}

    d_reduced = eng.decide(setup, swarm_advice=_advice("proceed_reduced", adjust=0.0))
    assert d_reduced["posterior"] < d_base["posterior"]

    d_boosted = eng.decide(setup, swarm_advice=_advice("proceed", adjust=0.4))
    assert d_boosted["posterior"] > d_base["posterior"]


def test_bayesian_regime_thresholds_and_env_override(monkeypatch: pytest.MonkeyPatch):
    eng = BayesianDecisionEngineUS()
    # pullback prior = 0.55, neutral TA=50 -> posterior = 0.55
    base = {"setup_type": "pullback", "time_bucket": "midday", "ta_score": 50}
    assert eng.decide({**base, "regime": "bull"})["action"] == "proceed"       # 0.55 >= 0.45
    assert eng.decide({**base, "regime": "neutral"})["action"] == "proceed"    # 0.55 >= 0.50
    assert eng.decide({**base, "regime": "fear"})["action"] == "proceed"       # 0.55 >= 0.55
    assert eng.decide({**base, "regime": "choppy"})["action"] == "reject"      # 0.55 < 0.58
    assert eng.decide({**base, "regime": "bear_mode"})["action"] == "reject"   # 0.55 < 0.60

    monkeypatch.setenv("BAYESIAN_THRESHOLD_BULL", "0.70")
    assert eng.decide({**base, "regime": "bull"})["action"] == "reject"        # 0.55 < 0.70


def test_bayesian_exponential_decay_record_outcome():
    eng = BayesianDecisionEngineUS()
    entry0 = eng._get_or_seed("momentum", "bull", "morning")
    a0, b0 = entry0["alpha"], entry0["beta"]
    assert math.isclose(a0, 0.58 * 10.0, abs_tol=1e-9)
    assert math.isclose(b0, 0.42 * 10.0, abs_tol=1e-9)

    updated_win = eng.record_outcome("momentum", won=True, regime="bull", time_bucket="morning", realized_r=1.5)
    assert math.isclose(updated_win["alpha"], a0 * 0.985 + 1.0, abs_tol=1e-9)
    assert math.isclose(updated_win["beta"], b0 * 0.985 + 0.0, abs_tol=1e-9)

    a1, b1 = updated_win["alpha"], updated_win["beta"]
    updated_loss = eng.record_outcome("momentum", won=False, regime="bull", time_bucket="morning", realized_r=-1.0)
    assert math.isclose(updated_loss["alpha"], a1 * 0.985 + 0.0, abs_tol=1e-9)
    assert math.isclose(updated_loss["beta"], b1 * 0.985 + 1.0, abs_tol=1e-9)
    assert updated_loss["wins"] == 1.0
    assert updated_loss["losses"] == 1.0
    assert math.isclose(updated_loss["avg_r"], 0.25, abs_tol=1e-9)


@pytest.mark.asyncio
async def test_bayesian_async_mongo_persistence():
    store: dict[tuple[str, str, str], dict] = {}

    async def fake_update_one(flt, upd, upsert=False):
        key = (flt["setup_type"], flt["regime"], flt["time_bucket"])
        store[key] = dict(upd["$set"])

    def fake_find(query, proj=None):
        cursor = MagicMock()
        cursor.to_list = AsyncMock(return_value=list(store.values()))
        return cursor

    db = MagicMock()
    db.bayesian_priors = MagicMock()
    db.bayesian_priors.update_one = AsyncMock(side_effect=fake_update_one)
    db.bayesian_priors.find = MagicMock(side_effect=fake_find)

    eng1 = BayesianDecisionEngineUS()
    for _ in range(5):
        eng1.record_outcome("mean_reversion", won=True, regime="fear", time_bucket="power_hour", realized_r=2.0)
    await eng1.save_prior(db, "mean_reversion", regime="fear", time_bucket="power_hour")
    assert db.bayesian_priors.update_one.await_count == 1

    eng2 = BayesianDecisionEngineUS()
    loaded = await eng2.load_priors(db)
    assert loaded == 1
    e1 = eng1._beta_priors[("mean_reversion", "fear", "power_hour")]
    e2 = eng2._beta_priors[("mean_reversion", "fear", "power_hour")]
    assert math.isclose(e1["alpha"], e2["alpha"], abs_tol=1e-9)
    assert math.isclose(e1["beta"], e2["beta"], abs_tol=1e-9)
    assert e2["wins"] == 5.0
