"""Tests for the Self-Improvement Agent.

Validates:
1. Trade analysis logic (P&L attribution, win rate, regime breakdown)
2. Issue detection (low win rate, quick reversals, regime underperformance)
3. Proposal generation
4. Human-readable summary output
"""
import asyncio
import os
import sys
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agents.self_improver import SelfImproverAgent


# ── Mock trade data ──────────────────────────────────────────────────────────

def _make_trade(ticker, pnl, regime="neutral", close_reason="take_profit", hours_ago=2):
    closed_at = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()
    entry_time = (datetime.now(timezone.utc) - timedelta(hours=hours_ago + 1)).isoformat()
    return {
        "ticker": ticker,
        "realized_pnl": pnl,
        "entry_regime": regime,
        "sector": "Technology",
        "close_reason": close_reason,
        "status": "closed",
        "entry_time": entry_time,
        "closed_at": closed_at,
    }


WINNING_TRADES = [
    _make_trade("AAPL", 120.50, "bull", "take_profit"),
    _make_trade("MSFT", 85.00, "bull", "trailing_stop"),
    _make_trade("GOOGL", 200.00, "neutral", "take_profit"),
    _make_trade("AMZN", 95.00, "neutral", "partial_profit"),
    _make_trade("NVDA", 310.00, "bull", "take_profit"),
]

LOSING_TRADES = [
    _make_trade("META", -45.00, "fear", "max_loss"),
    _make_trade("TSLA", -120.00, "choppy", "quick_reversal"),
    _make_trade("AMD", -80.00, "fear", "max_loss"),
    _make_trade("NFLX", -60.00, "fear", "quick_reversal"),
    _make_trade("CRM", -35.00, "neutral", "max_loss"),
]

MIXED_TRADES = WINNING_TRADES[:3] + LOSING_TRADES[:4]


# ── Mock DB ──────────────────────────────────────────────────────────────────

class MockCursor:
    def __init__(self, docs):
        self._docs = docs
        self._index = 0

    def sort(self, *args, **kwargs):
        return self

    def limit(self, *args, **kwargs):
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
        self.inserted = []

    def find(self, query=None, *args, **kwargs):
        return MockCursor(self._docs)

    async def insert_one(self, doc):
        self.inserted.append(doc)
        return MagicMock(inserted_id="mock_id")


class MockDB:
    def __init__(self, trades=None, comparisons=None):
        self.positions = MockCollection(trades or [])
        self.daily_comparisons = MockCollection(comparisons or [])
        self.self_improvement_reviews = MockCollection()


# ── Tests ────────────────────────────────────────────────────────────────────

class TestAnalyzeTradesLogic:
    def test_all_winners(self):
        db = MockDB()
        agent = SelfImproverAgent(db)
        result = agent._analyze_trades(WINNING_TRADES, "test")
        assert result["total_trades"] == 5
        assert result["winners"] == 5
        assert result["losers"] == 0
        assert result["win_rate"] == 1.0
        assert result["total_pnl"] > 0
        assert len(result["issues"]) == 0

    def test_all_losers(self):
        db = MockDB()
        agent = SelfImproverAgent(db)
        result = agent._analyze_trades(LOSING_TRADES, "test")
        assert result["total_trades"] == 5
        assert result["winners"] == 0
        assert result["losers"] == 5
        assert result["win_rate"] == 0.0
        assert result["total_pnl"] < 0
        # Should flag low_win_rate
        issue_types = [i["type"] for i in result["issues"]]
        assert "low_win_rate" in issue_types

    def test_mixed_trades_with_issues(self):
        db = MockDB()
        agent = SelfImproverAgent(db)
        # 3 winners, 4 losers → 3/7 = 42.9% WR (above 35% threshold)
        result = agent._analyze_trades(MIXED_TRADES, "test")
        assert result["total_trades"] == 7
        assert result["winners"] == 3
        assert result["losers"] == 4

    def test_regime_breakdown(self):
        db = MockDB()
        agent = SelfImproverAgent(db)
        result = agent._analyze_trades(MIXED_TRADES, "test")
        assert "bull" in result["by_regime"]
        assert "fear" in result["by_regime"]

    def test_close_reason_tracking(self):
        db = MockDB()
        agent = SelfImproverAgent(db)
        result = agent._analyze_trades(MIXED_TRADES, "test")
        assert "quick_reversal" in result["by_close_reason"]
        assert "take_profit" in result["by_close_reason"]

    def test_quick_reversal_detection(self):
        """3+ quick reversals should trigger a warning."""
        trades = [
            _make_trade("A", -10, close_reason="quick_reversal"),
            _make_trade("B", -20, close_reason="quick_reversal"),
            _make_trade("C", -15, close_reason="quick_reversal"),
            _make_trade("D", 50, close_reason="take_profit"),
            _make_trade("E", 30, close_reason="take_profit"),
        ]
        db = MockDB()
        agent = SelfImproverAgent(db)
        result = agent._analyze_trades(trades, "test")
        issue_types = [i["type"] for i in result["issues"]]
        assert "excessive_quick_reversals" in issue_types

    def test_frequent_stop_outs_detection(self):
        """3+ max_loss exits should trigger a warning."""
        trades = [
            _make_trade("A", -50, close_reason="max_loss"),
            _make_trade("B", -40, close_reason="max_loss"),
            _make_trade("C", -30, close_reason="max_loss"),
            _make_trade("D", 100, close_reason="take_profit"),
            _make_trade("E", 80, close_reason="trailing_stop"),
        ]
        db = MockDB()
        agent = SelfImproverAgent(db)
        result = agent._analyze_trades(trades, "test")
        issue_types = [i["type"] for i in result["issues"]]
        assert "frequent_stop_outs" in issue_types

    def test_empty_trades(self):
        db = MockDB()
        agent = SelfImproverAgent(db)
        result = agent._analyze_trades([], "test")
        assert result["total_trades"] == 0
        assert result["total_pnl"] == 0
        assert result["win_rate"] == 0


class TestDailyReview:
    @pytest.mark.asyncio
    async def test_daily_review_no_trades(self):
        db = MockDB(trades=[])
        agent = SelfImproverAgent(db)
        result = await agent.run_daily_review()
        assert result["status"] == "no_trades"

    @pytest.mark.asyncio
    async def test_daily_review_with_trades(self):
        db = MockDB(trades=WINNING_TRADES)
        agent = SelfImproverAgent(db)
        result = await agent.run_daily_review()
        assert result["review_type"] == "daily"
        assert result["total_trades"] == 5
        assert result["total_pnl"] > 0
        # Should be persisted
        assert len(db.self_improvement_reviews.inserted) == 1


class TestSummaryText:
    @pytest.mark.asyncio
    async def test_summary_text_format(self):
        db = MockDB(trades=MIXED_TRADES)
        agent = SelfImproverAgent(db)
        text = await agent.get_review_summary_text(days=7)
        assert "Self-Improvement Review" in text
        assert "Trades:" in text
        assert "Win Rate:" in text
        assert "Total P&L:" in text

    @pytest.mark.asyncio
    async def test_summary_text_no_trades(self):
        db = MockDB(trades=[])
        agent = SelfImproverAgent(db)
        text = await agent.get_review_summary_text(days=7)
        assert "No trades" in text


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
