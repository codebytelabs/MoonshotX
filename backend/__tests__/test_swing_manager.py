"""Tests for the Swing/Multi-Day Strategy Manager.

Validates:
1. Macro allocation weights by regime
2. Rebalance trigger logic (first run, regime change, timer)
3. Swing book enable/disable flag
4. Emergency close in extreme_fear
5. Summary output format
"""
import asyncio
import os
import sys
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from trading.swing_manager import SwingManager, MACRO_ALLOCATIONS, MAX_SWING_PCT


# ── Mock DB & Alpaca ─────────────────────────────────────────────────────────

class MockCursor:
    def __init__(self, docs):
        self._docs = docs
        self._index = 0

    def sort(self, *args, **kwargs):
        return self

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._index >= len(self._docs):
            raise StopAsyncIteration
        doc = dict(self._docs[self._index])
        self._index += 1
        return doc


class MockCollection:
    def __init__(self, docs=None):
        self._docs = docs or []

    def find(self, query=None, *args, **kwargs):
        return MockCursor(self._docs)

    async def count_documents(self, query):
        return len(self._docs)

    async def insert_one(self, doc):
        self._docs.append(doc)
        return MagicMock(inserted_id="mock_id")

    async def update_one(self, filter, update):
        return MagicMock(modified_count=1)


class MockDB:
    def __init__(self, swing_positions=None):
        self.swing_positions = MockCollection(swing_positions or [])
        self.swing_rebalances = MockCollection()


class MockAlpaca:
    async def submit_market_order(self, symbol, qty, side, **kwargs):
        return {"id": f"order_{symbol}_{side}", "status": "accepted"}

    async def get_account(self):
        return {"portfolio_value": "100000", "equity": "100000"}


# ── Tests ────────────────────────────────────────────────────────────────────

class TestMacroAllocations:
    def test_bull_allocation_sums_to_less_than_1(self):
        total = sum(MACRO_ALLOCATIONS["bull"].values())
        assert total < 1.0, f"Bull allocation {total} should leave room for cash"

    def test_extreme_fear_is_all_cash(self):
        assert len(MACRO_ALLOCATIONS.get("extreme_fear", {})) == 0

    def test_bear_mode_is_defensive(self):
        alloc = MACRO_ALLOCATIONS["bear_mode"]
        assert "SPY" not in alloc, "No equities in bear_mode"
        assert "QQQ" not in alloc, "No equities in bear_mode"
        total = sum(alloc.values())
        assert total < 0.50, f"Bear mode should be >50% cash, got {1-total:.0%} cash"

    def test_all_regimes_have_allocation(self):
        for regime in ["bull", "neutral", "fear", "choppy", "bear_mode", "extreme_fear"]:
            assert regime in MACRO_ALLOCATIONS


class TestSwingManagerDisabled:
    @pytest.mark.asyncio
    async def test_disabled_by_default(self):
        db = MockDB()
        alpaca = MockAlpaca()
        mgr = SwingManager(db, alpaca)
        # ENABLE_SWING_BOOK env var not set → disabled
        # (The module reads from env at import time; we test the check_and_rebalance gate)
        with patch("trading.swing_manager.ENABLE_SWING", False):
            result = await mgr.check_and_rebalance("bull", 100000)
        assert result["status"] == "disabled"

    @pytest.mark.asyncio
    async def test_summary_when_disabled(self):
        db = MockDB()
        alpaca = MockAlpaca()
        mgr = SwingManager(db, alpaca)
        with patch("trading.swing_manager.ENABLE_SWING", False):
            result = await mgr.get_swing_summary()
        assert result["enabled"] is False


class TestSwingManagerEnabled:
    @pytest.mark.asyncio
    async def test_first_run_triggers_rebalance(self):
        db = MockDB()
        alpaca = MockAlpaca()
        mgr = SwingManager(db, alpaca)

        with patch("trading.swing_manager.ENABLE_SWING", True), \
             patch.object(mgr, "_get_price", new_callable=AsyncMock, return_value=500.0):
            result = await mgr.check_and_rebalance("bull", 100000)

        assert result["status"] == "rebalanced"
        assert result["reason"] == "first_run"
        assert result["regime"] == "bull"
        assert result["swing_budget"] == 100000 * MAX_SWING_PCT

    @pytest.mark.asyncio
    async def test_regime_change_triggers_rebalance(self):
        db = MockDB()
        alpaca = MockAlpaca()
        mgr = SwingManager(db, alpaca)
        mgr._last_rebalance = datetime.now(timezone.utc) - timedelta(days=1)
        mgr._current_regime = "bull"

        with patch("trading.swing_manager.ENABLE_SWING", True), \
             patch.object(mgr, "_get_price", new_callable=AsyncMock, return_value=500.0):
            result = await mgr.check_and_rebalance("fear", 100000)

        assert result["status"] == "rebalanced"
        assert "regime_change" in result["reason"]

    @pytest.mark.asyncio
    async def test_no_rebalance_when_same_regime_recent(self):
        db = MockDB()
        alpaca = MockAlpaca()
        mgr = SwingManager(db, alpaca)
        mgr._last_rebalance = datetime.now(timezone.utc) - timedelta(days=1)
        mgr._current_regime = "neutral"

        with patch("trading.swing_manager.ENABLE_SWING", True):
            result = await mgr.check_and_rebalance("neutral", 100000)

        assert result["status"] == "no_rebalance_needed"

    @pytest.mark.asyncio
    async def test_extreme_fear_closes_all(self):
        swing_pos = [{"symbol": "SPY", "qty": 10, "status": "open", "book": "swing"}]
        db = MockDB(swing_positions=swing_pos)
        alpaca = MockAlpaca()
        mgr = SwingManager(db, alpaca)

        with patch("trading.swing_manager.ENABLE_SWING", True):
            result = await mgr.check_and_rebalance("extreme_fear", 100000)

        assert result["status"] == "all_closed"
        assert "extreme_fear" in result["reason"]

    @pytest.mark.asyncio
    async def test_summary_with_positions(self):
        swing_pos = [
            {"symbol": "SPY", "qty": 10, "entry_price": 500.0, "status": "open", "book": "swing", "entry_regime": "bull"},
            {"symbol": "GLD", "qty": 20, "entry_price": 200.0, "status": "open", "book": "swing", "entry_regime": "bull"},
        ]
        db = MockDB(swing_positions=swing_pos)
        alpaca = MockAlpaca()
        mgr = SwingManager(db, alpaca)

        with patch("trading.swing_manager.ENABLE_SWING", True), \
             patch.object(mgr, "_get_price", new_callable=AsyncMock, return_value=510.0):
            result = await mgr.get_swing_summary()

        assert result["enabled"] is True
        assert result["positions_count"] == 2
        assert result["total_value"] > 0
        assert len(result["positions"]) == 2


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
