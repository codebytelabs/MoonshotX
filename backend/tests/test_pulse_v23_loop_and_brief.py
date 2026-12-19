"""Unit & integration tests for Pulse v2.3 ('Apex OpenDrive') brief normalization & loop controls."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from trading.bayesian_engine import BayesianDecisionEngineUS
from trading.loop import (
    TradingLoop,
    _passes_v23_rvol_rs_gate,
    is_open_drive_window,
)
from trading.morning_brief import normalize_brief_doc, normalize_trading_stance
from trading.risk import RiskManager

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


def _make_minimal_db(briefs: list[dict] | None = None):
    return SimpleNamespace(
        positions=_FakeCollection(),
        agent_logs=_FakeCollection(),
        regime_history=_FakeCollection(),
        nav_snapshots=_FakeCollection(),
        morning_briefs=_FakeCollection(briefs),
        cooldowns=_FakeCollection(),
        bayesian_priors=_FakeCollection(),
        daily_comparisons=_FakeCollection(),
    )


def _make_state():
    return SimpleNamespace(
        is_running=True,
        is_halted=False,
        regime="bull",
        raw_regime="bull",
        confirmation_steps=3,
        loop_count=0,
    )


def _make_loop(equity: float = 100_000.0, last_equity: float = 100_000.0, risk_mgr=None):
    db = _make_minimal_db()
    broker = MagicMock()
    broker.get_clock = AsyncMock(return_value={
        "is_open": True,
        "next_close": (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat(),
    })
    broker.get_account = AsyncMock(return_value={
        "portfolio_value": str(equity),
        "equity": str(equity),
        "last_equity": str(last_equity),
    })
    broker.get_positions = AsyncMock(return_value=[])
    broker.get_orders = AsyncMock(return_value=[])
    broker.get_orders_for_symbol = AsyncMock(return_value=[])
    broker.cancel_order = AsyncMock(return_value=True)
    broker.get_bars = AsyncMock(return_value=[])
    broker.get_market_bars_range = AsyncMock(return_value={})
    broker.submit_limit_order = AsyncMock(return_value={"id": "lmt-1"})
    broker.submit_market_order = AsyncMock(return_value={"id": "mkt-1"})
    broker.submit_stop_order = AsyncMock(return_value={"id": "stp-1"})

    regime_mgr = MagicMock()
    regime_mgr.get_current = AsyncMock(return_value={
        "regime": "bull",
        "raw_regime": "bull",
        "confirmation_steps": 3,
        "confidence": 0.9,
        "vix": 16.0,
        "fear_greed": 60,
    })

    scanner = MagicMock()
    scanner.get_top_candidates = AsyncMock(return_value=[])
    scanner.get_ticker_data = AsyncMock(return_value={})

    pipeline = MagicMock(llm_cost_today=0.0)
    risk = risk_mgr if risk_mgr is not None else RiskManager(db)
    loop = TradingLoop(
        db=db,
        broker=broker,
        data_broker=broker,
        pipeline=pipeline,
        regime_manager=regime_mgr,
        scanner=scanner,
        risk_manager=risk,
        swarm_engine=MagicMock(),
        bayesian_engine=BayesianDecisionEngineUS(mode="normal"),
        broadcast_fn=MagicMock(),
    )
    loop._last_chiron = datetime.now(timezone.utc)
    return loop, broker, scanner, db


# ── 1. Morning Brief Stance Normalization ─────────────────────────────────────

class TestMorningBriefNormalization:
    def test_normalize_trading_stance_dict_variants(self):
        raw_sit_out = {"bias": "sit_out", "reason": "CPI morning"}
        stance, detail = normalize_trading_stance(raw_sit_out)
        assert stance == "sit_out"
        assert detail == raw_sit_out

        raw_cautious = {"bias": "cautiously_neutral", "recommended_exposure_pct": 40}
        stance2, detail2 = normalize_trading_stance(raw_cautious)
        assert stance2 == "cautiously_neutral"
        assert detail2 == raw_cautious

        assert normalize_trading_stance({"stance": "  Aggressive-Long "})[0] == "aggressive_long"
        assert normalize_trading_stance({"mode": "Cautious Mode"})[0] == "cautious_mode"
        assert normalize_trading_stance({"value": "NORMAL"})[0] == "normal"
        assert normalize_trading_stance({"unknown": "abc"})[0] == "neutral"

    def test_normalize_trading_stance_str_none_and_whitespace_hyphen(self):
        assert normalize_trading_stance("  Sit-Out ") == ("sit_out", None)
        assert normalize_trading_stance("cautiously neutral") == ("cautiously_neutral", None)
        assert normalize_trading_stance("") == ("neutral", None)
        assert normalize_trading_stance("   ") == ("neutral", None)
        assert normalize_trading_stance(None) == ("neutral", None)
        assert normalize_trading_stance(42) == ("neutral", None)

    def test_normalize_brief_doc_heals_dict_and_preserves_fields(self):
        assert normalize_brief_doc(None) is None

        doc = {
            "brief_date": "2026-12-18",
            "trading_stance": {"bias": "cautiously_neutral", "recommended_exposure_pct": 40},
            "expected_regime": "choppy",
            "top_picks": ["NVDA"],
            "avoid_picks": ["TSLA"],
        }
        healed = normalize_brief_doc(doc)
        assert healed is not doc
        assert healed["trading_stance"] == "cautiously_neutral"
        assert healed["stance_detail"] == {"bias": "cautiously_neutral", "recommended_exposure_pct": 40}
        assert healed["expected_regime"] == "choppy"
        assert healed["top_picks"] == ["NVDA"]
        assert healed["avoid_picks"] == ["TSLA"]

        # Already-normalized doc keeps existing stance_detail intact
        re_healed = normalize_brief_doc(healed)
        assert re_healed["trading_stance"] == "cautiously_neutral"
        assert re_healed["stance_detail"] == {"bias": "cautiously_neutral", "recommended_exposure_pct": 40}

    @pytest.mark.asyncio
    async def test_premarket_scan_handles_dict_sit_out_and_heals_saved_doc(self):
        loop, _, scanner, db = _make_loop()
        dict_brief = {
            "trading_stance": {"bias": "Sit-Out", "recommended_exposure_pct": 0},
            "expected_regime": "fear",
            "top_picks": ["NVDA"],
            "avoid_picks": ["BAD"],
            "hot_sectors": ["Utilities"],
            "brief_summary": "Stay flat into FOMC.",
            "raw_intel": {"us_futures": {}, "headlines": [], "pre_market_movers": []},
        }
        with patch("trading.loop.run_morning_brief", new=AsyncMock(return_value=dict_brief)):
            await loop._pre_market_scan("fear", {"vix": 28.0, "fear_greed": 25}, 100_000.0)

        scanner.get_top_candidates.assert_not_called()
        assert len(db.morning_briefs.docs) == 1
        saved = db.morning_briefs.docs[0]
        assert saved["trading_stance"] == "sit_out"
        assert saved["stance_detail"] == {"bias": "Sit-Out", "recommended_exposure_pct": 0}
        assert loop._brief_avoid == {"BAD"}
        assert loop._brief_top_picks == {"NVDA"}

    @pytest.mark.asyncio
    async def test_load_brief_lists_heals_legacy_dict_brief_on_read(self):
        legacy_doc = {
            "brief_date": "2026-12-18",
            "trading_stance": {"bias": "cautiously_neutral", "recommended_exposure_pct": 40},
            "top_picks": [{"symbol": "msft"}],
            "avoid_picks": ["gme"],
        }
        loop, _, _, db = _make_loop()
        db.morning_briefs.docs.append(legacy_doc)
        await loop._load_brief_lists(datetime(2026, 12, 18, tzinfo=_ET).date())
        assert loop._brief_top_picks == {"MSFT"}
        assert loop._brief_avoid == {"GME"}


# ── 2. Opening-Drive Window ───────────────────────────────────────────────────

class TestOpenDriveWindow:
    @pytest.mark.parametrize(
        "hour,minute,expected",
        [
            (9, 34, False),
            (9, 35, True),
            (9, 59, True),
            (10, 0, True),
            (10, 1, False),
            (14, 30, False),
        ],
    )
    def test_is_open_drive_window_boundaries(self, hour: int, minute: int, expected: bool):
        dt = datetime(2026, 12, 18, hour, minute, tzinfo=_ET)
        assert is_open_drive_window(dt) is expected

    def test_is_open_drive_window_converts_utc_to_et(self):
        # 14:40 UTC in Dec (EST = UTC-5) -> 09:40 ET -> True
        dt_utc = datetime(2026, 12, 18, 14, 40, tzinfo=timezone.utc)
        assert is_open_drive_window(dt_utc) is True
        # 15:05 UTC in Dec -> 10:05 ET -> False
        dt_utc_late = datetime(2026, 12, 18, 15, 5, tzinfo=timezone.utc)
        assert is_open_drive_window(dt_utc_late) is False

    @pytest.mark.asyncio
    async def test_open_drive_only_blocks_orb_outside_window(self, monkeypatch):
        monkeypatch.setenv("PULSE_OPEN_DRIVE_ONLY", "true")
        loop, broker, scanner, _ = _make_loop()
        scanner.get_top_candidates = AsyncMock(return_value=["NVDA"])
        scanner.get_ticker_data = AsyncMock(return_value={
            "ticker": "NVDA", "price": 120.0, "atr": 1.2, "atr_pct": 1.0,
            "sector": "Technology", "composite_score": 0.75, "bayesian_score": 0.70,
        })
        mech_sig = SimpleNamespace(
            setup_type="breakout", direction="long", entry_price=120.0,
            stop_loss=118.0, take_profit=124.0, confidence=0.82, ta_score=80,
        )
        late_et = datetime(2026, 12, 18, 11, 15, tzinfo=_ET)
        with patch("trading.timezone_calendar.now_et", return_value=late_et), \
             patch("trading.timezone_calendar.is_macro_freeze", return_value=(False, "")), \
             patch("trading.loop.is_in_blackout", new_callable=AsyncMock, return_value=(False, "ok")), \
             patch("trading.loop.update_reversal_state", new_callable=AsyncMock, return_value={"active": False}), \
             patch("trading.loop.find_mechanical_signal", new_callable=AsyncMock, return_value=mech_sig), \
             patch("trading.timemachine.evaluate_signal_timemachine", new_callable=AsyncMock) as tm_mock:
            await loop._cycle(_make_state())

        tm_mock.assert_not_called()
        broker.submit_limit_order.assert_not_called()


# ── 3. Stocks-in-Play RVOL + RS vs SPY Gate ───────────────────────────────────

class TestRvolRsGate:
    def test_long_pass_and_reject(self):
        # Pass via bar0_rvol + positive RS
        ok, _ = _passes_v23_rvol_rs_gate({"bar0_rvol": 1.35, "rvol": 0.9, "gap_pct": 0.2, "rs_vs_spy": 0.45}, "LONG")
        assert ok is True

        # Pass via fallback rvol (or volume_ratio)
        ok_vr, _ = _passes_v23_rvol_rs_gate({"volume_ratio": 1.30, "gap_pct": 0.0, "rs_vs_spy_1d": 0.25}, "LONG")
        assert ok_vr is True

        # Reject weak RVOL & small gap
        ok_low_vol, reason = _passes_v23_rvol_rs_gate({"bar0_rvol": 1.05, "rvol": 1.10, "gap_pct": 0.8, "rs_vs_spy": 0.6}, "LONG")
        assert ok_low_vol is False
        assert "rvol" in reason

        # Reject weak RS vs SPY on LONG
        ok_weak_rs, reason_rs = _passes_v23_rvol_rs_gate({"bar0_rvol": 1.6, "rs_vs_spy": 0.15}, "LONG")
        assert ok_weak_rs is False
        assert "rs" in reason_rs

    def test_short_pass_and_reject(self):
        ok, _ = _passes_v23_rvol_rs_gate({"bar0_rvol": 1.40, "rs_vs_spy": -0.35}, "SHORT")
        assert ok is True

        ok_bad_rs, _ = _passes_v23_rvol_rs_gate({"bar0_rvol": 1.50, "rs_vs_spy": -0.10}, "SHORT")
        assert ok_bad_rs is False

        ok_pos_rs, _ = _passes_v23_rvol_rs_gate({"rvol": 1.80, "rs_vs_spy": 0.50}, "SHORT")
        assert ok_pos_rs is False

    def test_gap_override_allows_low_rvol(self):
        # Gap >= 1.5% satisfies activity requirement for both LONG and SHORT
        ok_long, _ = _passes_v23_rvol_rs_gate({"bar0_rvol": 0.8, "rvol": 0.9, "gap_pct": 1.6, "rs_vs_spy": 0.25}, "LONG")
        assert ok_long is True

        ok_short, _ = _passes_v23_rvol_rs_gate({"bar0_rvol": 0.8, "rvol": 0.9, "gap_pct": -1.8, "rs_vs_spy": -0.25}, "SHORT")
        assert ok_short is True

    @pytest.mark.asyncio
    async def test_rvol_rs_gate_env_blocks_weak_candidate_in_cycle(self, monkeypatch):
        monkeypatch.setenv("PULSE_RVOL_RS_GATE", "true")
        loop, broker, scanner, _ = _make_loop()
        scanner.get_top_candidates = AsyncMock(return_value=["NVDA"])
        scanner.get_ticker_data = AsyncMock(return_value={
            "ticker": "NVDA", "price": 120.0, "atr": 1.2, "atr_pct": 1.0,
            "bar0_rvol": 0.90, "gap_pct": 0.10, "rs_vs_spy_1d": 0.05,
            "sector": "Technology", "composite_score": 0.75, "bayesian_score": 0.70,
        })
        mech_sig = SimpleNamespace(
            setup_type="breakout", direction="long", entry_price=120.0,
            stop_loss=118.0, take_profit=124.0, confidence=0.82, ta_score=80,
        )
        open_et = datetime(2026, 12, 18, 9, 45, tzinfo=_ET)
        with patch("trading.timezone_calendar.now_et", return_value=open_et), \
             patch("trading.timezone_calendar.is_macro_freeze", return_value=(False, "")), \
             patch("trading.loop.is_in_blackout", new_callable=AsyncMock, return_value=(False, "ok")), \
             patch("trading.loop.update_reversal_state", new_callable=AsyncMock, return_value={"active": False}), \
             patch("trading.loop.find_mechanical_signal", new_callable=AsyncMock, return_value=mech_sig), \
             patch("trading.timemachine.evaluate_signal_timemachine", new_callable=AsyncMock) as tm_mock:
            await loop._cycle(_make_state())

        tm_mock.assert_not_called()
        broker.submit_limit_order.assert_not_called()


# ── 4. 2-Step Intraday DD Governor & Telemetry & Sizing Kwargs ────────────────

class TestIntradayDDGovernorAndTelemetry:
    def test_loop_exposes_v23_telemetry_attributes(self, monkeypatch):
        monkeypatch.setenv("PULSE_PROFILE", "capital_shield")
        monkeypatch.setenv("PULSE_EXIT_MODE", "fixed_2r")
        loop, _, _, _ = _make_loop()
        assert loop.pulse_profile_name == "capital_shield"
        assert loop.exit_mode == "fixed_2r"
        assert loop.dd_governor_state == "NORMAL"
        assert loop.dd_size_mult == 1.0
        assert loop.intraday_dd_pct == 0.0

    @pytest.mark.asyncio
    async def test_intraday_dd_governor_transitions_and_halt_blocks_entries(self):
        loop, broker, scanner, _ = _make_loop(equity=100_000.0, last_equity=100_000.0)
        loop.position_mgr.manage_positions = AsyncMock()
        state = _make_state()
        open_et = datetime(2026, 12, 18, 9, 45, tzinfo=_ET)

        with patch("trading.timezone_calendar.now_et", return_value=open_et), \
             patch("trading.timezone_calendar.is_macro_freeze", return_value=(False, "")), \
             patch("trading.loop.update_reversal_state", new_callable=AsyncMock, return_value={"active": False}):
            # Step 1: SOD captured at $100,000 -> NORMAL (1.0x)
            await loop._cycle(state)
            assert loop._sod_equity == 100_000.0
            assert loop.dd_governor_state == "NORMAL"
            assert loop.dd_size_mult == 1.0
            assert loop.intraday_dd_pct == 0.0

            # Step 2: -1.3% intraday DD ($98,700) -> CAUTION (0.5x), entries still allowed
            broker.get_account.return_value = {
                "portfolio_value": "98700", "equity": "98700", "last_equity": "100000",
            }
            loop._last_scan_time = None
            await loop._cycle(state)
            assert loop.dd_governor_state == "CAUTION"
            assert loop.dd_size_mult == 0.5
            assert loop.intraday_dd_pct == pytest.approx(-1.3, abs=1e-3)
            assert scanner.get_top_candidates.await_count == 2

            # Step 3: -2.3% intraday DD ($97,700) -> HALT_ENTRIES (0.0x), manage_positions runs, entries blocked
            broker.get_account.return_value = {
                "portfolio_value": "97700", "equity": "97700", "last_equity": "100000",
            }
            loop._last_scan_time = None
            await loop._cycle(state)
            assert loop.dd_governor_state == "HALT_ENTRIES"
            assert loop.dd_size_mult == 0.0
            assert loop.intraday_dd_pct == pytest.approx(-2.3, abs=1e-3)
            assert loop.position_mgr.manage_positions.await_count == 3
            # Scanner was NOT called on Step 3
            assert scanner.get_top_candidates.await_count == 2

    @pytest.mark.asyncio
    async def test_execute_entry_passes_daily_atr_pct_and_dd_mult_safely(self):
        # 1. Legacy risk mock without daily_atr_pct / dd_size_mult kwargs
        class _LegacyRisk:
            def calculate_position_size(self, portfolio_value, entry_price, stop_price, regime, confidence=0.7):
                return 10

            def record_trade(self, pnl):
                pass

        loop_legacy, broker_l, _, _ = _make_loop(risk_mgr=_LegacyRisk())
        loop_legacy.dd_size_mult = 0.5
        ok_legacy = await loop_legacy._execute_entry(
            {
                "ticker": "NVDA",
                "mechanical": True,
                "md": {"price": 100.0, "atr": 1.0, "daily_atr_pct": 0.025},
                "result": {
                    "side": "buy",
                    "direction": "LONG",
                    "setup_type": "breakout",
                    "mechanical": True,
                    "verdict": {"conviction_score": 0.85},
                    "plan": {"entry_price": 100.0, "stop_loss": 98.0, "take_profit": 104.0},
                },
            },
            open_count=0,
            open_positions=[],
            portfolio_value=100_000.0,
            regime="bull",
        )
        assert ok_legacy is True
        broker_l.submit_limit_order.assert_awaited_once()

        # 2. Upgraded RiskManager receives daily_atr_pct and dd_size_mult=0.5 (halves shares)
        # Use wide structural stop (92.0 -> 8% risk distance) so sizing stays below 35% cap
        loop_full, broker_f, _, _ = _make_loop()
        loop_full.dd_size_mult = 1.0
        full_shares = loop_full.risk.calculate_position_size(
            portfolio_value=100_000.0, entry_price=100.0, stop_price=92.0,
            regime="bull", confidence=0.85, daily_atr_pct=0.025, dd_size_mult=1.0,
        )
        loop_full.dd_size_mult = 0.5
        ok_full = await loop_full._execute_entry(
            {
                "ticker": "AAPL",
                "mechanical": True,
                "md": {"price": 100.0, "atr": 1.0, "daily_atr_pct": 0.025},
                "result": {
                    "side": "buy",
                    "direction": "LONG",
                    "setup_type": "breakout",
                    "mechanical": True,
                    "verdict": {"conviction_score": 0.85},
                    "plan": {"entry_price": 100.0, "stop_loss": 92.0, "take_profit": 116.0},
                },
            },
            open_count=0,
            open_positions=[],
            portfolio_value=100_000.0,
            regime="bull",
        )
        assert ok_full is True
        placed_qty = broker_f.submit_limit_order.call_args.kwargs["qty"]
        assert placed_qty == int(full_shares * 0.5)
