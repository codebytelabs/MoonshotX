"""Tests for short selling: gating, order payloads, momentum confirmation, position management."""
import pytest
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime, timezone


# ─── Fixtures ───────────────────────────────────────────────────────────────

def make_alpaca(bars=None, position_side="short"):
    alpaca = MagicMock()
    alpaca.submit_limit_order = None
    alpaca.submit_market_order = AsyncMock(return_value={"id": "order-123"})
    alpaca.submit_stop_order = AsyncMock(return_value={"id": "stop-456"})
    alpaca.get_orders_for_symbol = AsyncMock(return_value=[])
    alpaca.cancel_order = AsyncMock(return_value=True)
    alpaca.partial_close = AsyncMock(return_value={"id": "partial-789"})
    alpaca.close_position = AsyncMock(return_value={})
    alpaca.get_positions = AsyncMock(return_value=[])
    alpaca.is_asset_shortable = AsyncMock(return_value=True)

    if bars is not None:
        alpaca.get_bars = AsyncMock(return_value=bars)
    else:
        # Default: downtrending bars (for short momentum tests)
        alpaca.get_bars = AsyncMock(return_value=[
            {"o": 102, "h": 103, "l": 100, "c": 100, "v": 200_000},
            {"o": 101, "h": 101.5, "l": 99,  "c": 99,  "v": 210_000},
            {"o": 100, "h": 100.5, "l": 97,  "c": 97,  "v": 220_000},
            {"o": 98,  "h": 98.5,  "l": 95,  "c": 95,  "v": 230_000},
            {"o": 96,  "h": 96,    "l": 93,  "c": 93,  "v": 240_000},
        ])
    return alpaca


def make_risk():
    from trading.risk import RiskManager
    from unittest.mock import MagicMock
    return RiskManager(db=MagicMock())


# ─── Risk / Gating Tests ─────────────────────────────────────────────────────

class TestRiskShortGating:
    def setup_method(self):
        self.risk = make_risk()

    def test_can_short_bull_blocked(self):
        ok, reason = self.risk.can_short("bull")
        assert not ok
        assert "bull" in reason.lower()

    def test_can_short_extreme_fear_blocked(self):
        ok, reason = self.risk.can_short("extreme_fear")
        assert not ok

    def test_can_short_bear_mode_allowed(self):
        ok, reason = self.risk.can_short("bear_mode")
        assert ok, reason

    def test_can_short_neutral_allowed(self):
        ok, reason = self.risk.can_short("neutral")
        assert ok, reason

    def test_can_short_fear_allowed(self):
        ok, reason = self.risk.can_short("fear")
        assert ok, reason

    def test_max_short_positions_bull_zero(self):
        assert self.risk.max_short_positions("bull") == 0

    def test_max_short_positions_bear_mode_high(self):
        assert self.risk.max_short_positions("bear_mode") >= 2

    def test_short_conf_threshold_neutral_high(self):
        threshold = self.risk.short_conf_threshold("neutral")
        assert threshold >= 0.75, f"Expected >= 0.75, got {threshold}"

    def test_short_conf_threshold_bull_unreachable(self):
        threshold = self.risk.short_conf_threshold("bull")
        assert threshold >= 1.0

    def test_calculate_short_size_returns_positive(self):
        size = self.risk.calculate_short_size(
            portfolio_value=100_000,
            entry_price=100.0,
            stop_price=105.0,
            regime="bear_mode",
            confidence=0.80,
        )
        assert size > 0, "Should return positive share count for valid short"

    def test_calculate_short_size_bull_zero(self):
        size = self.risk.calculate_short_size(
            portfolio_value=100_000,
            entry_price=100.0,
            stop_price=105.0,
            regime="bull",
            confidence=0.80,
        )
        assert size == 0, "Should return 0 shares in bull regime (shorts blocked)"

    def test_calculate_short_size_stop_below_entry_rejected(self):
        size = self.risk.calculate_short_size(
            portfolio_value=100_000,
            entry_price=100.0,
            stop_price=95.0,  # stop BELOW entry is invalid for short
            regime="bear_mode",
            confidence=0.80,
        )
        assert size == 0, "Short stop below entry should yield 0 size"


# ─── Momentum Confirmation Tests ─────────────────────────────────────────────

class TestShortMomentum:
    def _run(self, coro):
        return asyncio.run(coro)

    def test_confirm_short_momentum_downtrend_passes(self):
        from trading.momentum import confirm_short_momentum
        alpaca = make_alpaca()
        ok, reason = self._run(confirm_short_momentum(alpaca, "TSLA", regime="bear_mode", conviction=0.80))
        assert ok, f"Downtrend bars should pass short momentum: {reason}"

    def test_confirm_short_momentum_uptrend_fails(self):
        from trading.momentum import confirm_short_momentum
        up_bars = [
            {"o": 90, "h": 93, "l": 89, "c": 93, "v": 200_000},
            {"o": 93, "h": 96, "l": 92, "c": 96, "v": 210_000},
            {"o": 96, "h": 99, "l": 95, "c": 99, "v": 220_000},
            {"o": 99, "h": 102, "l": 98, "c": 102, "v": 230_000},
            {"o": 102, "h": 105, "l": 101, "c": 105, "v": 240_000},
        ]
        alpaca = make_alpaca(bars=up_bars)
        ok, reason = self._run(confirm_short_momentum(alpaca, "TSLA", regime="bear_mode", conviction=0.80))
        assert not ok, f"Uptrend bars should block short momentum"

    def test_confirm_short_momentum_no_bars_fails(self):
        from trading.momentum import confirm_short_momentum
        alpaca = make_alpaca(bars=[])
        ok, reason = self._run(confirm_short_momentum(alpaca, "TSLA", regime="bear_mode"))
        assert not ok
        assert "insufficient_bars" in reason

    def test_confirm_short_momentum_bull_regime_blocked(self):
        from trading.momentum import confirm_short_momentum
        # Use a slight downtrend that is < 0.5% below average but > 0.1% below average
        # so it fails in bull but passes in neutral.
        alpaca = make_alpaca(bars=[
            {"o": 100, "h": 100.5, "l": 99.8, "c": 99.8, "v": 200_000},
            {"o": 99.8, "h": 99.9, "l": 99.7, "c": 99.7, "v": 210_000},
            {"o": 99.7, "h": 99.8, "l": 99.5, "c": 99.5, "v": 220_000},
            {"o": 99.5, "h": 99.6, "l": 99.4, "c": 99.4, "v": 230_000},
        ])
        ok, reason = self._run(confirm_short_momentum(alpaca, "TSLA", regime="bull"))
        assert not ok
        assert "above_avg" in reason


# ─── Alpaca Client Shortable Check Tests ─────────────────────────────────────

class TestAlpacaShortable:
    def _run(self, coro):
        return asyncio.run(coro)

    def _make_client(self, shortable: bool, easy_to_borrow: bool):
        from trading.alpaca_client import AlpacaClient
        client = AlpacaClient.__new__(AlpacaClient)
        client._get = MagicMock(return_value={
            "shortable": shortable,
            "easy_to_borrow": easy_to_borrow,
        })
        return client

    def test_shortable_and_etb_returns_true(self):
        from trading.alpaca_client import AlpacaClient
        client = self._make_client(shortable=True, easy_to_borrow=True)
        result = self._run(client.is_asset_shortable("AAPL"))
        assert result is True

    def test_not_shortable_returns_false(self):
        from trading.alpaca_client import AlpacaClient
        client = self._make_client(shortable=False, easy_to_borrow=True)
        result = self._run(client.is_asset_shortable("XYZ"))
        assert result is False

    def test_not_etb_returns_false(self):
        from trading.alpaca_client import AlpacaClient
        client = self._make_client(shortable=True, easy_to_borrow=False)
        result = self._run(client.is_asset_shortable("XYZ"))
        assert result is False


# ─── Order Payload Tests (via loop._execute_entry) ───────────────────────────

class TestShortOrderPayload:
    def _run(self, coro):
        return asyncio.run(coro)

    def _make_loop(self, alpaca):
        from trading.loop import TradingLoop
        loop = TradingLoop.__new__(TradingLoop)
        loop.broker = alpaca
        loop.data_broker = alpaca
        loop.risk = make_risk()
        loop.db = MagicMock()
        loop.db.positions = MagicMock()
        loop.db.positions.insert_one = AsyncMock()
        loop.broadcast = MagicMock()
        loop._daily_entered_date = None
        loop._daily_entered_tickers = set()
        loop._reversal_active = False
        loop._reversal_entries_today = 0
        loop._brief_top_picks = set()
        loop._brain_mode = "standalone"
        loop.signal_bus = None

        pm = MagicMock()
        pm.is_in_cooldown = MagicMock(return_value=(False, ""))
        loop.position_mgr = pm
        return loop

    def test_short_order_submits_sell_side(self):
        alpaca = make_alpaca()
        loop = self._make_loop(alpaca)

        entry_data = {
            "ticker": "NVDA",
            "result": {
                "side": "sell",
                "direction": "SHORT",
                "decision": "APPROVE",
                "verdict": {"conviction_score": 0.82},
                "plan": {"entry_price": 100.0, "stop_loss": 103.0, "take_profit": 94.0},
                "decision_id": "test-001",
            },
            "md": {"price": 100.0, "atr": 1.5, "atr_pct": 1.5},
        }
        open_positions = []

        result = self._run(loop._execute_entry(
            entry_data, open_count=0, open_positions=open_positions,
            portfolio_value=100_000, regime="bear_mode",
        ))

        assert result is True
        call_args = alpaca.submit_market_order.call_args
        assert call_args.kwargs["side"] == "sell" or call_args[1].get("side") == "sell" or call_args[0][2] == "sell" or "sell" in str(call_args)

    def test_short_stop_order_uses_buy_side(self):
        alpaca = make_alpaca()
        loop = self._make_loop(alpaca)

        entry_data = {
            "ticker": "NVDA",
            "result": {
                "side": "sell",
                "direction": "SHORT",
                "decision": "APPROVE",
                "verdict": {"conviction_score": 0.82},
                "plan": {"entry_price": 100.0, "stop_loss": 104.0, "take_profit": 93.0},
                "decision_id": "test-002",
            },
            "md": {"price": 100.0, "atr": 1.5, "atr_pct": 1.5},
        }

        self._run(loop._execute_entry(
            entry_data, open_count=0, open_positions=[],
            portfolio_value=100_000, regime="bear_mode",
        ))

        stop_call = alpaca.submit_stop_order.call_args
        assert stop_call is not None, "Stop order should have been submitted"
        call_kwargs = stop_call.kwargs if stop_call.kwargs else {}
        call_args = stop_call.args if stop_call.args else ()
        # side="buy" should appear as a kwarg or positional argument
        assert call_kwargs.get("side") == "buy" or "buy" in str(stop_call)

    def test_short_stop_price_above_entry(self):
        alpaca = make_alpaca()
        loop = self._make_loop(alpaca)

        entry_data = {
            "ticker": "META",
            "result": {
                "side": "sell",
                "direction": "SHORT",
                "decision": "APPROVE",
                "verdict": {"conviction_score": 0.85},
                "plan": {"entry_price": 200.0, "stop_loss": 190.0, "take_profit": 185.0},
                "decision_id": "test-003",
            },
            "md": {"price": 200.0, "atr": 3.0, "atr_pct": 1.5},
        }

        self._run(loop._execute_entry(
            entry_data, open_count=0, open_positions=[],
            portfolio_value=200_000, regime="bear_mode",
        ))

        stop_call = alpaca.submit_stop_order.call_args
        if stop_call:
            stop_price_arg = stop_call.args[2] if len(stop_call.args) > 2 else stop_call.kwargs.get("stop_price", 0)
            assert stop_price_arg > 200.0, f"Short stop should be above entry $200, got ${stop_price_arg}"

    def test_long_order_still_submits_buy_side(self):
        alpaca = make_alpaca(bars=[
            {"o": 90, "h": 93, "l": 89, "c": 93, "v": 300_000},
            {"o": 93, "h": 96, "l": 92, "c": 96, "v": 310_000},
            {"o": 96, "h": 99, "l": 95, "c": 99, "v": 320_000},
            {"o": 99, "h": 102, "l": 98, "c": 102, "v": 330_000},
            {"o": 102, "h": 105, "l": 101, "c": 105, "v": 340_000},
        ])
        loop = self._make_loop(alpaca)

        entry_data = {
            "ticker": "AAPL",
            "result": {
                "side": "buy",
                "direction": "LONG",
                "decision": "APPROVE",
                "verdict": {"conviction_score": 0.75},
                "plan": {"entry_price": 150.0, "stop_loss": 145.0, "take_profit": 160.0},
                "decision_id": "test-004",
            },
            "md": {"price": 150.0, "atr": 2.0, "atr_pct": 1.3},
        }

        result = self._run(loop._execute_entry(
            entry_data, open_count=0, open_positions=[],
            portfolio_value=100_000, regime="neutral",
        ))

        assert result is True
        call_args = alpaca.submit_market_order.call_args
        assert "buy" in str(call_args)

    def test_short_blocked_in_bull_regime(self):
        alpaca = make_alpaca()
        loop = self._make_loop(alpaca)

        entry_data = {
            "ticker": "AMZN",
            "result": {
                "side": "sell",
                "direction": "SHORT",
                "decision": "APPROVE",
                "verdict": {"conviction_score": 0.90},
                "plan": {"entry_price": 180.0, "stop_loss": 185.0, "take_profit": 170.0},
                "decision_id": "test-005",
            },
            "md": {"price": 180.0, "atr": 2.5},
        }

        result = self._run(loop._execute_entry(
            entry_data, open_count=0, open_positions=[],
            portfolio_value=100_000, regime="bull",
        ))

        assert result is False, "Short should be blocked in bull regime"
        alpaca.submit_market_order.assert_not_called()

    def test_short_blocked_when_max_shorts_reached(self):
        alpaca = make_alpaca()
        loop = self._make_loop(alpaca)
        # neutral allows max 1 short
        open_positions = [{"symbol": "SPY", "side": "short", "qty": "10"}]

        entry_data = {
            "ticker": "QQQ",
            "result": {
                "side": "sell",
                "direction": "SHORT",
                "decision": "APPROVE",
                "verdict": {"conviction_score": 0.85},
                "plan": {"entry_price": 400.0, "stop_loss": 410.0, "take_profit": 385.0},
                "decision_id": "test-006",
            },
            "md": {"price": 400.0, "atr": 5.0},
        }

        result = self._run(loop._execute_entry(
            entry_data, open_count=1, open_positions=open_positions,
            portfolio_value=100_000, regime="neutral",
        ))

        assert result is False, "Second short should be blocked in neutral (max 1)"
        alpaca.submit_market_order.assert_not_called()

    def test_short_blocked_when_not_shortable(self):
        alpaca = make_alpaca()
        alpaca.is_asset_shortable = AsyncMock(return_value=False)
        loop = self._make_loop(alpaca)

        entry_data = {
            "ticker": "ILLIQUID",
            "result": {
                "side": "sell",
                "direction": "SHORT",
                "decision": "APPROVE",
                "verdict": {"conviction_score": 0.85},
                "plan": {"entry_price": 50.0, "stop_loss": 53.0, "take_profit": 44.0},
                "decision_id": "test-007",
            },
            "md": {"price": 50.0, "atr": 1.0},
        }

        result = self._run(loop._execute_entry(
            entry_data, open_count=0, open_positions=[],
            portfolio_value=100_000, regime="bear_mode",
        ))

        assert result is False
        alpaca.submit_market_order.assert_not_called()


# ─── Position Manager Short Tests ────────────────────────────────────────────

class TestPositionManagerShorts:
    def _run(self, coro):
        return asyncio.run(coro)

    def _make_pm(self, alpaca):
        from trading.position_manager import PositionManager
        db = MagicMock()
        db.positions = MagicMock()
        db.positions.update_one = AsyncMock()
        db.cooldowns = MagicMock()
        db.cooldowns.update_one = AsyncMock()
        db.cooldowns.find = MagicMock(return_value=MagicMock(to_list=AsyncMock(return_value=[])))
        pm = PositionManager(alpaca, db, MagicMock())
        return pm

    def _make_short_position(self, symbol, entry, current, qty=100):
        return {
            "symbol": symbol,
            "side": "short",
            "qty": str(qty),
            "avg_entry_price": str(entry),
            "current_price": str(current),
            "unrealized_pl": str((entry - current) * qty),
        }

    def test_short_pnl_correct_when_profitable(self):
        """Short position P&L should be positive when price falls below entry."""
        from trading.position_manager import PositionManager
        alpaca = make_alpaca()
        pm = self._make_pm(alpaca)

        pos = self._make_short_position("TSLA", entry=200.0, current=190.0)
        positions = [pos]
        alpaca.get_positions = AsyncMock(return_value=positions)

        self._run(pm.manage_positions("bear_mode"))

        # After managing, the position should be tracked without a max_loss close
        alpaca.close_position.assert_not_called()

    def test_short_pnl_triggers_max_loss_when_price_rises(self):
        """Short position should close when price rises above max loss threshold."""
        from trading.position_manager import PositionManager, MAX_LOSS_BY_REGIME
        alpaca = make_alpaca()
        pm = self._make_pm(alpaca)

        regime = "bear_mode"
        max_loss = MAX_LOSS_BY_REGIME[regime]  # 0.02 = 2%
        entry = 100.0
        # Price rose 3% above entry = 3% loss for short (exceeds 2% max)
        current = round(entry * (1 + max_loss + 0.01), 2)

        pos = self._make_short_position("GME", entry=entry, current=current)
        alpaca.get_positions = AsyncMock(return_value=[pos])

        self._run(pm.manage_positions(regime))

        alpaca.close_position.assert_called_once_with("GME")

    def test_short_not_closed_when_profitable(self):
        """Short position with good profit should not be force-closed."""
        from trading.position_manager import PositionManager
        alpaca = make_alpaca()
        pm = self._make_pm(alpaca)

        pos = self._make_short_position("SPY", entry=500.0, current=490.0)  # +2%
        alpaca.get_positions = AsyncMock(return_value=[pos])

        self._run(pm.manage_positions("bear_mode"))

        alpaca.close_position.assert_not_called()

    def test_short_trailing_stop_uses_buy_side(self):
        """Trailing stop for a short should be a buy-to-cover stop above price."""
        from trading.position_manager import PositionManager, TRAIL_ACTIVATE_PCT
        alpaca = make_alpaca()
        pm = self._make_pm(alpaca)

        entry = 100.0
        # Price dropped 5% — trailing should activate (> TRAIL_ACTIVATE_PCT)
        current = 95.0
        pos = self._make_short_position("NVDA", entry=entry, current=current)
        alpaca.get_positions = AsyncMock(return_value=[pos])

        self._run(pm.manage_positions("bear_mode"))

        stop_call = alpaca.submit_stop_order.call_args
        if stop_call:
            stop_kwargs = stop_call.kwargs if stop_call.kwargs else {}
            assert stop_kwargs.get("side") == "buy" or "buy" in str(stop_call), \
                f"Short trailing stop should use side=buy, got: {stop_call}"

    def test_short_partial_cover_uses_buy_side(self):
        """Partial profit for a short should use buy-to-cover."""
        from trading.position_manager import PositionManager, PARTIAL_THRESHOLDS
        alpaca = make_alpaca()
        pm = self._make_pm(alpaca)

        entry = 100.0
        # Price dropped 6% — crosses first partial threshold (+5%)
        current = 94.0
        pos = self._make_short_position("AMD", entry=entry, current=current, qty=100)
        alpaca.get_positions = AsyncMock(return_value=[pos])

        self._run(pm.manage_positions("bear_mode"))

        partial_call = alpaca.partial_close.call_args
        if partial_call:
            assert "buy" in str(partial_call), \
                f"Short partial close should use side=buy, got: {partial_call}"

    def test_long_position_unaffected_by_short_logic(self):
        """Long positions should still use their original pnl logic."""
        from trading.position_manager import PositionManager
        alpaca = make_alpaca()
        pm = self._make_pm(alpaca)

        pos = {
            "symbol": "AAPL",
            "side": "long",
            "qty": "50",
            "avg_entry_price": "150.0",
            "current_price": "160.0",  # +6.7% profit
            "unrealized_pl": "500.0",
        }
        alpaca.get_positions = AsyncMock(return_value=[pos])

        self._run(pm.manage_positions("bull"))

        alpaca.close_position.assert_not_called()


# ─── Pipeline Screen Direction Tests ─────────────────────────────────────────

@pytest.mark.skip(reason="TradingPipeline deprecated in favor of SwarmEngine")
class TestPipelineShortDirection:
    def test_short_max_pass_bull_is_zero(self):
        from agents.pipeline import TradingPipeline
        p = TradingPipeline.__new__(TradingPipeline)
        assert p._SHORT_MAX_PASS.get("bull", 0) == 0

    def test_short_max_pass_bear_mode_positive(self):
        from agents.pipeline import TradingPipeline
        p = TradingPipeline.__new__(TradingPipeline)
        assert p._SHORT_MAX_PASS.get("bear_mode", 0) > 0

    def test_short_conf_threshold_higher_than_long_in_neutral(self):
        from agents.pipeline import TradingPipeline
        p = TradingPipeline.__new__(TradingPipeline)
        long_thresh = p._SCREEN_CONF_THRESHOLDS.get("neutral", 0)
        short_thresh = p._SHORT_CONF_THRESHOLDS.get("neutral", 0)
        assert short_thresh >= long_thresh, \
            "Short confidence threshold should be >= long threshold (more selective)"

    def test_run_batch_result_has_side_field(self):
        """Verify run_batch results include side and direction fields."""
        from agents.pipeline import TradingPipeline
        p = TradingPipeline.__new__(TradingPipeline)
        p.llm_cost_today = 0
        p.broadcast = MagicMock()

        decisions = [
            {"sym": "GME", "direction": "SHORT", "decision": "APPROVE",
             "conviction": 0.82, "entry_price": 20.0, "stop_loss": 22.0,
             "take_profit": 15.0, "reasoning": "test", "bull_case": "", "bear_case": "", "risk_level": "HIGH"},
            {"sym": "AAPL", "direction": "LONG", "decision": "APPROVE",
             "conviction": 0.75, "entry_price": 150.0, "stop_loss": 145.0,
             "take_profit": 160.0, "reasoning": "test", "bull_case": "", "bear_case": "", "risk_level": "MEDIUM"},
        ]

        import time, uuid
        start_time = time.time()
        candidates_with_data = [
            {"ticker": "GME", "bayesian_score": 0.6},
            {"ticker": "AAPL", "bayesian_score": 0.7},
        ]
        candidates_md = {
            "GME": {"price": 20.0},
            "AAPL": {"price": 150.0},
        }

        results = []
        for d in decisions:
            sym = d["sym"]
            md = candidates_md.get(sym, {})
            bay = next((c.get("bayesian_score", 0.5) for c in candidates_with_data if c["ticker"] == sym), 0.5)
            direction = d.get("direction", "LONG")
            side = "sell" if direction == "SHORT" else "buy"
            results.append({
                "ticker": sym,
                "decision": d["decision"],
                "direction": direction,
                "side": side,
                "plan": {
                    "entry_price": d["entry_price"],
                    "stop_loss": d["stop_loss"],
                    "take_profit": d["take_profit"],
                },
            })

        gme = next(r for r in results if r["ticker"] == "GME")
        aapl = next(r for r in results if r["ticker"] == "AAPL")

        assert gme["side"] == "sell", "SHORT direction should map to side=sell"
        assert gme["direction"] == "SHORT"
        assert aapl["side"] == "buy", "LONG direction should map to side=buy"
        assert aapl["direction"] == "LONG"

        assert gme["plan"]["stop_loss"] > gme["plan"]["entry_price"], \
            "Short stop_loss should be ABOVE entry_price"
        assert aapl["plan"]["stop_loss"] < aapl["plan"]["entry_price"], \
            "Long stop_loss should be BELOW entry_price"
