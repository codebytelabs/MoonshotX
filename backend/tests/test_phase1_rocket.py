"""Phase 1 rocket — mechanical ORB + risk caps smoke tests."""
import asyncio
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock

from trading.strategies.breakout import BreakoutStrategy
from trading.strategies.mechanical import find_mechanical_signal
from trading.risk import RiskManager, BASE_CONFIG, REGIME_PROFILES
from trading.loop import ENTRY_SCAN_INTERVAL_MINS, MIN_ENTRY_CONVICTION


def test_risk_phase1_constants():
    assert BASE_CONFIG["risk_per_trade_pct"] == 0.01
    assert REGIME_PROFILES["bull"]["size_mult"] == 1.35
    assert REGIME_PROFILES["bull"]["min_pos_floor"] == 2
    assert ENTRY_SCAN_INTERVAL_MINS == 3
    assert MIN_ENTRY_CONVICTION == 0.58


def test_small_account_position_caps():
    rm = RiskManager(MagicMock())
    assert rm.max_positions("bull", 5600) == 3
    assert rm.max_positions("neutral", 5600) == 3
    assert rm.max_positions("fear", 5600) == 2
    assert rm.max_positions("choppy", 5600) == 1


def test_orb_empty_bars():
    class FB:
        async def get_bars(self, *a, **k):
            return []

    assert asyncio.run(BreakoutStrategy().analyze("AAPL", FB())) is None


def test_orb_fresh_break():
    et = timezone(timedelta(hours=-4))
    day = datetime.now(et).date()

    def bar(h, l, c, v, hour, minute):
        t = datetime(day.year, day.month, day.day, hour, minute, tzinfo=et).astimezone(timezone.utc)
        return {"t": t.isoformat(), "o": l, "h": h, "l": l, "c": c, "v": v}

    bars = [
        bar(100, 99, 99.5, 1000, 9, 30),
        bar(100.2, 99.8, 100.0, 1100, 9, 35),
        bar(100.5, 100.0, 100.3, 1200, 9, 40),
        bar(101.5, 100.4, 101.2, 3000, 9, 45),
    ]

    class FB:
        async def get_bars(self, *a, **k):
            return bars

    sig = asyncio.run(BreakoutStrategy().analyze("TEST", FB(), {"price": 101.2, "atr": 1.0}))
    assert sig is not None
    assert sig.setup_type == "breakout"
    assert sig.direction == "long"
    assert sig.stop_loss < sig.entry_price
    assert sig.take_profit > sig.entry_price


def test_extreme_fear_skips_orb():
    class FB:
        async def get_bars(self, *a, **k):
            return [{"t": "2026-07-10T13:30:00Z", "o": 1, "h": 2, "l": 1, "c": 2, "v": 100}] * 10

    sig = asyncio.run(find_mechanical_signal("X", FB(), {}, "extreme_fear"))
    assert sig is None or sig.setup_type == "pullback"
