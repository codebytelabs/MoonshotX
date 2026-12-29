"""Regression tests for Pulse v2.3.3: Parkinson causal vol sizing, SPY vol-spike throttle,
Open-Drive scan cache fast-path, and newly blocked leveraged ETFs (IONX/SMCX/PLTZ).
"""
from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pandas as pd
import pytest

from trading import scanner as sc
from trading.bayesian_engine import BayesianDecisionEngineUS
from trading.loop import TradingLoop
from trading.risk import RiskManager, compute_vol_regime_mult


def _daily_df(ranges_pct: list[float], base: float = 100.0) -> pd.DataFrame:
    rows = []
    for r in ranges_pct:
        lo = base * (1.0 - r / 2.0)
        hi = base * (1.0 + r / 2.0)
        rows.append({"Open": base, "High": hi, "Low": lo, "Close": base, "Volume": 10_000_000})
    return pd.DataFrame(rows)


def test_compute_parkinson_vol_strictly_causal_and_detects_vol_expansion():
    """Today's partial bar (iloc[-1]) must NOT leak; 5d expansion over 22d calm raises ratio > 1.30."""
    calm = [0.012] * 25
    # Add 5 recent expansion days (3.0% range) + 1 huge 25% today bar that MUST be ignored!
    df_calm_with_today_spike = _daily_df(calm + [0.25])
    pk_calm, ratio_calm = sc.compute_parkinson_vol(df_calm_with_today_spike)
    assert pk_calm > 0.005
    assert ratio_calm == pytest.approx(1.0, abs=0.05)  # today's 25% bar ignored!

    df_spike = _daily_df(calm + [0.036] * 5 + [0.010])
    pk_spike, ratio_spike = sc.compute_parkinson_vol(df_spike)
    assert pk_spike > pk_calm
    assert ratio_spike > 1.30


def test_compute_vol_regime_mult_and_risk_manager_parkinson_sizing():
    assert compute_vol_regime_mult(None) == 1.0
    assert compute_vol_regime_mult(1.10) == 1.0
    assert compute_vol_regime_mult(1.30) == 1.0
    assert compute_vol_regime_mult(1.31) == pytest.approx(0.60)

    rm = RiskManager(db=MagicMock())
    # Wide 8% stop so notional cap (35%) doesn't bind
    sh_normal = rm.calculate_position_size(
        portfolio_value=10_000.0,
        entry_price=100.0,
        stop_price=92.0,
        regime="neutral",
        confidence=0.72,
        daily_atr_pct=0.025,
        parkinson_vol_pct=0.025,
        vol_regime_mult=1.0,
    )
    sh_throttled = rm.calculate_position_size(
        portfolio_value=10_000.0,
        entry_price=100.0,
        stop_price=92.0,
        regime="neutral",
        confidence=0.72,
        daily_atr_pct=0.025,
        parkinson_vol_pct=0.025,
        vol_regime_mult=0.60,
    )
    sh_high_pk = rm.calculate_position_size(
        portfolio_value=10_000.0,
        entry_price=100.0,
        stop_price=92.0,
        regime="neutral",
        confidence=0.72,
        daily_atr_pct=0.025,
        parkinson_vol_pct=0.050,  # 2x Parkinson range -> smaller shares
        vol_regime_mult=1.0,
    )
    assert sh_normal > sh_throttled >= 1
    assert sh_normal > sh_high_pk >= 1


@pytest.mark.asyncio
async def test_scanner_get_ticker_data_uses_fresh_rank_cache_avoiding_serial_lag(monkeypatch):
    """get_ticker_data reuses fresh _SCORE_CACHE hit instead of calling _fetch_stock_data again."""
    called = {"fetch": 0}

    def _boom(*args, **kwargs):
        called["fetch"] += 1
        raise AssertionError("Should not call _fetch_stock_data on fresh cache hit")

    monkeypatch.setattr(sc, "_fetch_stock_data", _boom)
    monkeypatch.setitem(
        sc._SCORE_CACHE,
        "full_scan_neutral",
        {
            "updated_at": datetime.now(timezone.utc),
            "data": [{"ticker": "NVDA", "price": 135.0, "parkinson_vol_pct": 0.031, "error": None}],
        },
    )

    scanner = sc.UniverseScanner(data_broker=None)
    md = await scanner.get_ticker_data("NVDA")
    assert md["ticker"] == "NVDA"
    assert md["parkinson_vol_pct"] == 0.031
    assert called["fetch"] == 0
    # Returned dict must be a shallow copy so caller mutations don't poison cache
    md["price"] = 999.0
    assert sc._SCORE_CACHE["full_scan_neutral"]["data"][0]["price"] == 135.0


def test_newly_blocked_single_stock_leveraged_etfs():
    for sym in ("IONX", "IONL", "IONZ", "RKLX", "PLTZ", "MSTL", "SOFX", "SMCX", "SMCL"):
        assert sc._is_tradeable_ticker(sym) is False
        assert sc.filter_nasdaq_symbol(sym) is False
    for real_stock in ("IONQ", "IREN", "RKLB", "PLTR", "SMCI", "SOFI"):
        assert sc._is_tradeable_ticker(real_stock) is True


@pytest.mark.asyncio
async def test_loop_execute_entry_forwards_parkinson_and_spy_vol_throttle(monkeypatch):
    monkeypatch.setenv("PULSE_EXIT_MODE", "fixed_2r")
    broker = MagicMock()
    broker.submit_limit_order = AsyncMock(return_value={"id": "ord-1", "order_class": "bracket", "legs": []})
    broker.submit_stop_order = AsyncMock()
    broker.get_orders_for_symbol = AsyncMock(return_value=[])

    db = MagicMock()
    db.positions = MagicMock()
    db.positions.insert_one = AsyncMock()

    rm = RiskManager(db=db)
    rm.record_trade = MagicMock()

    loop = TradingLoop(
        db=db,
        broker=broker,
        data_broker=MagicMock(),
        pipeline=MagicMock(llm_cost_today=0.0),
        regime_manager=MagicMock(),
        scanner=MagicMock(),
        risk_manager=rm,
        swarm_engine=MagicMock(),
        bayesian_engine=BayesianDecisionEngineUS(),
        broadcast_fn=MagicMock(),
    )

    ok = await loop._execute_entry(
        {
            "ticker": "NVDA",
            "mechanical": True,
            "md": {
                "price": 100.0,
                "daily_atr_pct": 0.025,
                "parkinson_vol_pct": 0.030,
                "spy_pk_vol_ratio": 1.42,  # > 1.30 -> 0.60x throttle!
            },
            "result": {
                "side": "buy",
                "direction": "LONG",
                "setup_type": "breakout",
                "mechanical": True,
                "verdict": {"conviction_score": 0.72},
                "plan": {"entry_price": 100.0, "stop_loss": 92.0, "take_profit": 116.0},
            },
        },
        open_count=0,
        open_positions=[],
        portfolio_value=10_000.0,
        regime="neutral",
    )
    assert ok is True
    submitted_qty = broker.submit_limit_order.call_args.kwargs["qty"]
    expected_qty = rm.calculate_position_size(
        portfolio_value=10_000.0,
        entry_price=100.0,
        stop_price=92.0,
        regime="neutral",
        confidence=0.72,
        daily_atr_pct=0.025,
        parkinson_vol_pct=0.030,
        vol_regime_mult=0.60,
    )
    assert submitted_qty == expected_qty
