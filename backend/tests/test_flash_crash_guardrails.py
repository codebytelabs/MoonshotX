"""Tests for intraday flash-crash circuit breakers, unrealized daily loss limit, and emergency exits."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from trading.loop import TradingLoop
from trading.position_manager import PositionManager
from trading.risk import RiskManager


def test_risk_manager_blocks_on_unrealized_intraday_equity_drop():
    rm = RiskManager(MagicMock())
    rm.set_capital(initial=10_000.0, current=9_650.0)  # -3.5% live unrealized loss, daily_pnl=0
    ok_long, reason_long = rm.can_trade("bull")
    ok_short, reason_short = rm.can_short("bear_mode")
    assert ok_long is False
    assert "Daily loss limit" in reason_long
    assert ok_short is False
    assert "Daily loss limit" in reason_short


def test_position_manager_emergency_exits_long_in_extreme_fear():
    pm = PositionManager(MagicMock(), MagicMock(), MagicMock())
    reason = pm._check_regime_exit("NVDA", "extreme_fear", {"entry_regime": "choppy"}, pnl_pct=-0.01)
    assert reason is not None
    assert "extreme_fear" in reason


@pytest.mark.asyncio
async def test_loop_flash_crash_flattens_longs_keeps_shorts_and_cancels_buys():
    broker = MagicMock()
    broker.get_orders = AsyncMock(return_value=[
        {"id": "buy-1", "side": "buy", "symbol": "AMD"},
        {"id": "sl-1", "side": "sell", "symbol": "SPY"},
    ])
    broker.cancel_order = AsyncMock(return_value=True)
    broker.get_positions = AsyncMock(return_value=[
        {"symbol": "NVDA", "side": "long"},
        {"symbol": "TSLA", "side": "short"},
    ])
    broker.close_position = AsyncMock(return_value=True)
    broker.get_bars = AsyncMock(return_value=[
        {"o": 500.0, "c": 499.0},
        {"o": 499.0, "c": 497.0},
        {"o": 497.0, "c": 484.0},  # -2.62% single 5m SPY crash bar
    ])

    db = MagicMock()
    db.positions.update_one = AsyncMock()
    broadcast = MagicMock()

    loop = TradingLoop(
        db=db, broker=broker, data_broker=broker,
        pipeline=MagicMock(llm_cost_today=0.0),
        regime_manager=MagicMock(), scanner=MagicMock(),
        risk_manager=MagicMock(), swarm_engine=MagicMock(),
        bayesian_engine=MagicMock(), broadcast_fn=broadcast,
    )

    tripped, reason = await loop._check_flash_crash("choppy", equity=10_000.0, last_equity=10_000.0)
    assert tripped is True
    assert "spy_5m_shock" in reason

    await loop._handle_flash_crash(reason)
    broker.cancel_order.assert_awaited_once_with("buy-1")
    broker.close_position.assert_awaited_once_with("NVDA")  # TSLA short untouched
    assert loop._flash_halt_until is not None
    assert broadcast.call_args[0][0]["type"] == "flash_crash_halt"
