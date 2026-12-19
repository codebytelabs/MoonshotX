"""Unit tests for Pulse v2.3 ('Apex OpenDrive') risk profiles, Daily-ATR vol sizing,
2-step intraday DD governor, and fixed-2R vs ladder-1R2R PositionManager exit modes.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from trading.position_manager import PositionManager, get_exit_mode
from trading.risk import (
    PULSE_PROFILES,
    RiskManager,
    compute_vol_scale,
    evaluate_intraday_dd_governor,
    get_pulse_profile,
)


def _make_broker():
    broker = MagicMock()
    broker.get_positions = AsyncMock(return_value=[])
    broker.get_orders_for_symbol = AsyncMock(return_value=[])
    broker.cancel_order = AsyncMock(return_value=True)
    broker.submit_stop_order = AsyncMock(side_effect=[{"id": f"stop-{i}"} for i in range(1, 20)])
    broker.partial_close = AsyncMock(side_effect=[{"id": f"partial-{i}"} for i in range(1, 20)])
    broker.close_position = AsyncMock(return_value={})
    return broker


def _make_db(pos_doc: dict | None = None):
    db = MagicMock()
    db.positions = MagicMock()
    db.positions.find_one = AsyncMock(return_value=pos_doc)
    db.positions.update_one = AsyncMock()
    db.cooldowns = MagicMock()
    db.cooldowns.update_one = AsyncMock()
    db.cooldowns.find = MagicMock(return_value=MagicMock(to_list=AsyncMock(return_value=[])))
    return db


class TestPulseProfiles:
    def test_all_three_pareto_profiles_present(self):
        assert set(PULSE_PROFILES.keys()) == {"apex_opendrive", "capital_shield", "apex_growth"}

        apex = PULSE_PROFILES["apex_opendrive"]
        assert apex["risk_pct"] == 0.010
        assert apex["max_positions"] == 4
        assert apex["exit_mode"] == "fixed_2r"
        assert apex["orb_bars"] == 1
        assert apex["open_drive_only"] is True
        assert apex["rvol_rs_gate"] is True
        assert apex["dd_caution_pct"] == -1.25
        assert apex["dd_halt_pct"] == -2.25

        shield = PULSE_PROFILES["capital_shield"]
        assert shield["risk_pct"] == 0.0075
        assert shield["max_positions"] == 3

        growth = PULSE_PROFILES["apex_growth"]
        assert growth["risk_pct"] == 0.015
        assert growth["max_positions"] == 5

    def test_get_pulse_profile_resolution_and_fallbacks(self, monkeypatch):
        monkeypatch.delenv("PULSE_PROFILE", raising=False)
        assert get_pulse_profile()["name"] == "apex_opendrive"

        assert get_pulse_profile("CAPITAL_SHIELD")["name"] == "capital_shield"
        assert get_pulse_profile("  Apex_Growth ")["name"] == "apex_growth"
        assert get_pulse_profile("nonexistent_preset")["name"] == "apex_opendrive"

        monkeypatch.setenv("PULSE_PROFILE", "capital_shield")
        assert get_pulse_profile()["name"] == "capital_shield"
        # Explicit name overrides env var
        assert get_pulse_profile("apex_growth")["name"] == "apex_growth"

        monkeypatch.setenv("PULSE_PROFILE", "unknown_env_val")
        assert get_pulse_profile()["name"] == "apex_opendrive"


class TestVolScaleAndDDGovernor:
    def test_compute_vol_scale_clamping_and_edge_cases(self):
        assert compute_vol_scale(None) == 1.0
        assert compute_vol_scale(0.0) == 1.0
        assert compute_vol_scale(-0.02) == 1.0
        assert compute_vol_scale(float("nan")) == 1.0

        assert compute_vol_scale(0.025) == pytest.approx(1.0)
        assert compute_vol_scale(0.06) == pytest.approx(0.55)
        assert compute_vol_scale(0.012) == pytest.approx(1.25)
        assert compute_vol_scale(0.030) == pytest.approx(0.025 / 0.030)

    def test_evaluate_intraday_dd_governor_states(self):
        # Zero / negative SOD equity returns safe NORMAL
        assert evaluate_intraday_dd_governor(10_000.0, 0.0) == {
            "state": "NORMAL",
            "size_mult": 1.0,
            "intraday_dd_pct": 0.0,
        }
        assert evaluate_intraday_dd_governor(10_000.0, -50.0) == {
            "state": "NORMAL",
            "size_mult": 1.0,
            "intraday_dd_pct": 0.0,
        }

        # NORMAL (-0.5%)
        res_norm = evaluate_intraday_dd_governor(9_950.0, 10_000.0)
        assert res_norm == {"state": "NORMAL", "size_mult": 1.0, "intraday_dd_pct": -0.5}

        # CAUTION boundary (-1.25%) and mid (-1.8%)
        res_caut_edge = evaluate_intraday_dd_governor(9_875.0, 10_000.0)
        assert res_caut_edge == {"state": "CAUTION", "size_mult": 0.5, "intraday_dd_pct": -1.25}

        res_caut = evaluate_intraday_dd_governor(9_820.0, 10_000.0)
        assert res_caut == {"state": "CAUTION", "size_mult": 0.5, "intraday_dd_pct": -1.8}

        # HALT_ENTRIES boundary (-2.25%) and deep (-3.0%)
        res_halt_edge = evaluate_intraday_dd_governor(9_775.0, 10_000.0)
        assert res_halt_edge == {"state": "HALT_ENTRIES", "size_mult": 0.0, "intraday_dd_pct": -2.25}

        res_halt = evaluate_intraday_dd_governor(9_700.0, 10_000.0)
        assert res_halt == {"state": "HALT_ENTRIES", "size_mult": 0.0, "intraday_dd_pct": -3.0}

    def test_risk_manager_evaluate_dd_governor_uses_active_profile(self, monkeypatch):
        monkeypatch.setenv("PULSE_PROFILE", "capital_shield")
        rm = RiskManager(MagicMock())
        assert rm.evaluate_dd_governor(9_850.0, 10_000.0)["state"] == "CAUTION"
        assert rm.evaluate_dd_governor(9_750.0, 10_000.0)["state"] == "HALT_ENTRIES"


class TestVolAndDDSizing:
    def test_calculate_position_size_vol_and_dd_scaling_and_cap(self):
        rm = RiskManager(MagicMock())
        # Wide stop (10%) so raw_value stays well below MAX_POSITION_PCT_CAP
        base = rm.calculate_position_size(
            portfolio_value=100_000.0,
            entry_price=100.0,
            stop_price=90.0,
            regime="neutral",
            confidence=0.70,
        )
        explicit_default = rm.calculate_position_size(
            portfolio_value=100_000.0,
            entry_price=100.0,
            stop_price=90.0,
            regime="neutral",
            confidence=0.70,
            daily_atr_pct=None,
            dd_size_mult=1.0,
        )
        assert base == explicit_default == 110  # 100k * 0.01 * 1.10 / 0.10 / 100

        # High vol (6% ATR -> 0.55x) shrinks position
        high_vol = rm.calculate_position_size(
            portfolio_value=100_000.0,
            entry_price=100.0,
            stop_price=90.0,
            regime="neutral",
            confidence=0.70,
            daily_atr_pct=0.06,
        )
        assert high_vol == int((100_000.0 * 0.01 * 1.10 * 0.55 / 0.10) / 100.0)
        assert high_vol < base

        # Low vol (1.2% ATR -> 1.25x) scales up
        low_vol = rm.calculate_position_size(
            portfolio_value=100_000.0,
            entry_price=100.0,
            stop_price=90.0,
            regime="neutral",
            confidence=0.70,
            daily_atr_pct=0.012,
        )
        assert low_vol > base

        # CAUTION dd_size_mult=0.5 halves risk budget
        caution_size = rm.calculate_position_size(
            portfolio_value=100_000.0,
            entry_price=100.0,
            stop_price=90.0,
            regime="neutral",
            confidence=0.70,
            daily_atr_pct=0.025,
            dd_size_mult=0.5,
        )
        assert caution_size == 55

        # Tight stop still respects MAX_POSITION_PCT_CAP (notional cap intact)
        capped = rm.calculate_position_size(
            portfolio_value=100_000.0,
            entry_price=100.0,
            stop_price=99.0,  # 1% stop -> raw_value > $20k target_pos_pct cap
            regime="neutral",
            confidence=0.70,
            daily_atr_pct=0.012,
        )
        assert capped == 200  # capped at 20% of $100k / $100

        # HALT_ENTRIES dd_size_mult=0.0 returns 0 shares
        assert rm.calculate_position_size(
            portfolio_value=100_000.0,
            entry_price=100.0,
            stop_price=90.0,
            regime="bull",
            confidence=0.90,
            daily_atr_pct=0.025,
            dd_size_mult=0.0,
        ) == 0

    def test_calculate_short_size_vol_and_dd_scaling(self):
        rm = RiskManager(MagicMock())
        base = rm.calculate_short_size(
            portfolio_value=100_000.0,
            entry_price=100.0,
            stop_price=110.0,
            regime="bear_mode",
            confidence=0.70,
        )
        assert base == 100

        high_vol = rm.calculate_short_size(
            portfolio_value=100_000.0,
            entry_price=100.0,
            stop_price=110.0,
            regime="bear_mode",
            confidence=0.70,
            daily_atr_pct=0.06,
        )
        assert high_vol == 55

        caution = rm.calculate_short_size(
            portfolio_value=100_000.0,
            entry_price=100.0,
            stop_price=110.0,
            regime="bear_mode",
            confidence=0.70,
            daily_atr_pct=0.025,
            dd_size_mult=0.5,
        )
        assert caution == 50

        halted = rm.calculate_short_size(
            portfolio_value=100_000.0,
            entry_price=100.0,
            stop_price=110.0,
            regime="bear_mode",
            confidence=0.90,
            daily_atr_pct=0.012,
            dd_size_mult=0.0,
        )
        assert halted == 0


class TestPositionManagerExitModes:
    def test_get_exit_mode_and_init_resolution(self, monkeypatch):
        monkeypatch.delenv("PULSE_EXIT_MODE", raising=False)
        assert get_exit_mode() == "ladder_1r2r"

        monkeypatch.setenv("PULSE_EXIT_MODE", "FIXED_2R")
        assert get_exit_mode() == "fixed_2r"

        monkeypatch.setenv("PULSE_EXIT_MODE", "invalid_value")
        assert get_exit_mode() == "ladder_1r2r"

        pm_env = PositionManager(_make_broker(), _make_db(), MagicMock())
        assert pm_env.exit_mode == "ladder_1r2r"

        pm_explicit = PositionManager(_make_broker(), _make_db(), MagicMock(), exit_mode="fixed_2r")
        assert pm_explicit.exit_mode == "fixed_2r"

    @pytest.mark.asyncio
    async def test_fixed_2r_skips_1r_2r_partials_and_stop_ratchets_for_long_and_short(self):
        long_doc = {
            "ticker": "NVDA",
            "status": "open",
            "regime": "bull",
            "stop_loss": 98.0,
            "take_profit": 104.0,
            "atr_5m": 0.80,
            "setup_type": "breakout",
        }
        broker = _make_broker()
        pm = PositionManager(broker, _make_db(long_doc), MagicMock(), exit_mode="fixed_2r")

        # Hit +1.0R and +2.0R — no partial_close, no stop ratchet
        for px in ("102.0", "104.0"):
            broker.get_positions = AsyncMock(return_value=[{
                "symbol": "NVDA",
                "side": "long",
                "qty": "90",
                "avg_entry_price": "100.0",
                "current_price": px,
                "unrealized_pl": "180.0",
            }])
            await pm.manage_positions("bull")

        broker.partial_close.assert_not_called()
        broker.submit_stop_order.assert_not_called()
        broker.cancel_order.assert_not_called()
        snap = pm.get_tracking_snapshot()["NVDA"]
        assert snap["current_r"] == 2.0
        assert snap["breakeven_set"] is False
        assert snap["trailing_active"] is False

        # Direct _manage_r_exits also returns [] without orders
        direct = await pm._manage_r_exits("NVDA", 104.0, 100.0, 90, pm._tracking["NVDA"], 2.0, 2.0, False)
        assert direct == []
        broker.partial_close.assert_not_called()
        broker.submit_stop_order.assert_not_called()

        # Short in fixed_2r mode at +1.5R — no partial cover, no stop ratchet
        short_doc = {
            "ticker": "TSLA",
            "status": "open",
            "regime": "bear_mode",
            "stop_loss": 102.0,
            "take_profit": 96.0,
            "atr_5m": 0.80,
            "setup_type": "breakdown",
        }
        broker_short = _make_broker()
        pm_short = PositionManager(broker_short, _make_db(short_doc), MagicMock(), exit_mode="fixed_2r")
        broker_short.get_positions = AsyncMock(return_value=[{
            "symbol": "TSLA",
            "side": "short",
            "qty": "-90",
            "avg_entry_price": "100.0",
            "current_price": "97.0",
            "unrealized_pl": "270.0",
        }])
        await pm_short.manage_positions("bear_mode")
        broker_short.partial_close.assert_not_called()
        broker_short.submit_stop_order.assert_not_called()
        assert pm_short.get_tracking_snapshot()["TSLA"]["current_r"] == 1.5

    @pytest.mark.asyncio
    async def test_fixed_2r_skips_legacy_pct_fallback_but_keeps_hard_stop(self):
        broker = _make_broker()
        pm = PositionManager(broker, _make_db(None), MagicMock(), exit_mode="fixed_2r")

        # +6% with initial_risk==0 would trigger legacy +5% partial & +3% trail in ladder mode;
        # fixed_2r must skip both.
        broker.get_positions = AsyncMock(return_value=[{
            "symbol": "MSFT",
            "side": "long",
            "qty": "100",
            "avg_entry_price": "100.0",
            "current_price": "106.0",
            "unrealized_pl": "600.0",
        }])
        await pm.manage_positions("bull")
        broker.partial_close.assert_not_called()
        broker.submit_stop_order.assert_not_called()
        broker.close_position.assert_not_called()

        # Hard stop (neutral max_loss = 4%) must still close the position in fixed_2r mode
        broker.get_positions = AsyncMock(return_value=[{
            "symbol": "AMD",
            "side": "long",
            "qty": "50",
            "avg_entry_price": "100.0",
            "current_price": "95.0",
            "unrealized_pl": "-250.0",
        }])
        await pm.manage_positions("neutral")
        broker.close_position.assert_called_once_with("AMD")

    @pytest.mark.asyncio
    async def test_ladder_1r2r_mode_preserves_legacy_partial_ladder(self):
        pos_doc = {
            "ticker": "NVDA",
            "status": "open",
            "regime": "bull",
            "stop_loss": 98.0,
            "take_profit": 106.0,
            "atr_5m": 0.80,
            "setup_type": "breakout",
        }
        broker = _make_broker()
        pm = PositionManager(broker, _make_db(pos_doc), MagicMock(), exit_mode="ladder_1r2r")
        broker.get_positions = AsyncMock(return_value=[{
            "symbol": "NVDA",
            "side": "long",
            "qty": "90",
            "avg_entry_price": "100.0",
            "current_price": "102.0",
            "unrealized_pl": "180.0",
        }])
        await pm.manage_positions("bull")
        broker.partial_close.assert_called_once_with("NVDA", 30, side="sell")
        broker.submit_stop_order.assert_called_once_with("NVDA", 60, 100.8, side="sell")
