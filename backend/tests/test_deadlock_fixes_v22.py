"""Regression tests proving the 4 Dec-18 entry-funnel deadlocks are resolved."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest

from trading.bayesian_engine import SETUP_PRIORS_US, BayesianDecisionEngineUS
from trading.loop import MECH_SHORT_CONV, TradingLoop
from trading.strategies.breakout import BreakoutStrategy
from trading.strategies.momentum import MomentumStrategy
from trading.timemachine import evaluate_signal_timemachine

_ET = ZoneInfo("America/New_York")


def _make_sessions(n_sessions: int = 25, drift: float = 0.0001) -> list[dict]:
    bars: list[dict] = []
    day = datetime(2026, 10, 1, 9, 30, tzinfo=_ET)
    generated = 0
    while generated < n_sessions:
        if day.weekday() < 5:
            p = 100.0
            for slot in range(78):
                ts = day + timedelta(minutes=5 * slot)
                c = p * (1.0 + drift)
                bars.append({
                    "t": ts.isoformat(),
                    "o": round(p, 4),
                    "h": round(max(p, c) * 1.001, 4),
                    "l": round(min(p, c) * 0.999, 4),
                    "c": round(c, 4),
                    "v": 1000,
                })
                p = c
            generated += 1
        day += timedelta(days=1)
    return bars


def test_invent_prior_reaches_prefilter_with_strong_ta():
    """Invent candidates with strong TA/RS/catalysts no longer deadlock below 0.70."""
    assert "invent" in SETUP_PRIORS_US
    eng = BayesianDecisionEngineUS()
    strong = eng.decide({"setup_type": "invent", "regime": "neutral", "ta_score": 76})
    weak = eng.decide({"setup_type": "invent", "regime": "neutral", "ta_score": 45})
    assert strong["posterior"] >= 0.57
    assert weak["posterior"] < 0.57


@pytest.mark.asyncio
async def test_evaluate_signal_timemachine_passes_modest_positive_edge(monkeypatch):
    """Positive E[R] in [0.02, 0.14] passes runtime TM gate instead of dying at +0.15R."""
    monkeypatch.delenv("TM_MIN_EXPECTED_R", raising=False)
    monkeypatch.delenv("TM_MIN_EDGE_PP", raising=False)

    class _Broker:
        async def get_market_bars_range(self, *args, **kwargs):
            return {"SMCI": _make_sessions(25, drift=0.00018)}

    res = await evaluate_signal_timemachine(
        _Broker(),
        {"ticker": "SMCI", "direction": "long", "entry_price": 100.0, "stop_price": 99.0, "target_price": 102.0},
        now_et=datetime(2026, 12, 18, 10, 15, tzinfo=_ET),
        n_replays=2000,
    )
    assert res.ok is True
    assert res.expected_r >= 0.02
    assert res.passed is True


def test_momentum_pod_fires_with_rolling_10bar_volume_after_heavy_open():
    """Midday trend rallies with 1.3x recent 10-bar volume pass even after a 5x opening spike."""
    start = datetime(2026, 12, 18, 9, 30, tzinfo=_ET)
    bars: list[dict] = []
    p = 100.0
    for i in range(40):
        delta = -0.58 if i % 3 == 2 else 0.55
        o = p
        c = p + delta
        h = max(o, c) + 0.25
        l = min(o, c) - 0.20
        # Huge 8000-share opening volume vs 1000-share midday baseline -> bar 39 is 1400 (1.4x recent)
        if i < 6:
            v = 8000.0
        elif i == 39:
            v = 1400.0
        else:
            v = 1000.0
        bars.append({"t": (start + timedelta(minutes=5 * i)).isoformat(), "o": o, "h": h, "l": l, "c": c, "v": v})
        p = c

    class _Broker:
        async def get_bars(self, ticker, timeframe="5Min", limit=78):
            return bars

    sig = asyncio.run(MomentumStrategy().analyze("QQQ", _Broker()))
    assert sig is not None
    assert sig.setup_type == "momentum"
    assert sig.direction == "long"


def test_breakout_midmorning_uses_rolling_volume_baseline():
    """BreakoutStrategy past 10:15 ET compares against 10-bar rolling volume rather than 09:30 spike."""
    day = datetime(2026, 12, 18, 9, 30, tzinfo=_ET)
    bars: list[dict] = []
    for i in range(13):
        t = (day + timedelta(minutes=5 * i)).isoformat()
        if i < 3:
            bars.append({"t": t, "o": 100.0, "h": 101.0, "l": 99.5, "c": 100.5, "v": 10000.0})
        elif i < 12:
            bars.append({"t": t, "o": 100.4, "h": 100.9, "l": 100.0, "c": 100.7, "v": 1000.0})
        else:
            # Breaks above 101.0 at 10:30 ET on 1800 vol (>1.5x recent, <1.5x 09:30 OR vol)
            bars.append({"t": t, "o": 100.7, "h": 101.8, "l": 100.6, "c": 101.7, "v": 2500.0})

    class _Broker:
        async def get_bars(self, ticker, timeframe="5Min", limit=78):
            return bars

    sig = asyncio.run(BreakoutStrategy().analyze("NVDA", _Broker(), {"price": 101.7, "atr": 0.8}))
    assert sig is not None
    assert sig.setup_type == "breakout"


@pytest.mark.asyncio
async def test_mechanical_short_069_executes_instead_of_dying_below_075():
    """TimeMachine+Swarm-approved 0.69 short_breakdown executes in bear_mode/fear via MECH_SHORT_CONV."""
    broker = MagicMock()
    broker.is_asset_shortable = AsyncMock(return_value=True)
    broker.get_positions = AsyncMock(return_value=[])
    broker.get_orders = AsyncMock(return_value=[])
    broker.get_orders_for_symbol = AsyncMock(return_value=[])
    broker.submit_limit_order = None
    broker.submit_market_order = AsyncMock(return_value={"id": "ord-short-1", "status": "accepted"})
    broker.submit_stop_order = AsyncMock(return_value={"id": "stop-short-1", "status": "accepted"})

    data_broker = MagicMock()
    # Provide weak/bearish 5m bars for confirm_short_momentum
    start = datetime(2026, 12, 18, 9, 30, tzinfo=_ET)
    bear_bars = [
        {"t": (start + timedelta(minutes=5 * i)).isoformat(), "o": 70.5 - 0.1 * i, "h": 70.6 - 0.1 * i, "l": 70.3 - 0.1 * i, "c": 70.35 - 0.1 * i, "v": 1500}
        for i in range(15)
    ]
    data_broker.get_bars = AsyncMock(return_value=bear_bars)

    db = MagicMock()
    db.positions = MagicMock()
    db.positions.insert_one = AsyncMock()
    db.agent_logs = MagicMock()
    db.agent_logs.insert_one = AsyncMock()

    risk = MagicMock()
    risk.can_short = MagicMock(return_value=(True, "ok"))
    risk.max_short_positions = MagicMock(return_value=4)
    risk.short_conf_threshold = MagicMock(return_value=0.75)
    risk.calculate_short_size = MagicMock(return_value=20)
    risk.record_trade_opened = MagicMock()

    loop = TradingLoop(
        db=db, broker=broker, data_broker=data_broker,
        pipeline=MagicMock(llm_cost_today=0.0), regime_manager=MagicMock(),
        scanner=MagicMock(), risk_manager=risk, swarm_engine=MagicMock(),
        bayesian_engine=BayesianDecisionEngineUS(), broadcast_fn=MagicMock(),
    )
    assert MECH_SHORT_CONV["bear_mode"] == 0.68
    ok = await loop._execute_entry(
        {
            "ticker": "ON",
            "mechanical": True,
            "portfolio_value": 10_000.0,
            "regime": "bear_mode",
            "md": {"price": 69.74, "atr": 0.5, "atr_pct": 1.8},
            "result": {
                "side": "sell",
                "direction": "SHORT",
                "setup_type": "short_breakdown",
                "mechanical": True,
                "verdict": {"conviction_score": 0.69},
                "plan": {"entry_price": 69.74, "stop_loss": 69.95, "take_profit": 69.36},
            },
        },
        open_count=0,
        open_positions=[],
        portfolio_value=10_000.0,
        regime="bear_mode",
    )
    assert ok is True
    broker.submit_market_order.assert_awaited_once()
