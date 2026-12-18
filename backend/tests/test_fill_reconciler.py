"""Unit tests for Broker Fill Reconciler, Bayesian priors, and PM estimate source tagging."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from trading.bayesian_engine import SETUP_PRIORS_US, BayesianDecisionEngineUS
from trading.fill_reconciler import reconcile_closed_fills_from_broker
from trading.position_manager import PositionManager


class _FakeCursor:
    def __init__(self, docs: list[dict]):
        self._docs = list(docs)

    def sort(self, key: str, direction: int = 1):
        self._docs.sort(key=lambda d: d.get(key) or "", reverse=(direction < 0))
        return self

    async def to_list(self, length=None):
        if length is None:
            return list(self._docs)
        return list(self._docs[:length])


class _FakePositionsCollection:
    def __init__(self, docs: list[dict] | None = None):
        self.docs: list[dict] = [dict(d) for d in (docs or [])]

    def _matches(self, doc: dict, flt: dict) -> bool:
        for k, v in (flt or {}).items():
            if isinstance(v, dict):
                if "$ne" in v and doc.get(k) == v["$ne"]:
                    return False
            elif doc.get(k) != v:
                return False
        return True

    def find(self, flt: dict | None = None):
        matches = [dict(d) for d in self.docs if self._matches(d, flt or {})]
        return _FakeCursor(matches)

    async def update_one(self, flt: dict, upd: dict, upsert: bool = False):
        fields = dict(upd.get("$set", {}))
        for doc in self.docs:
            if self._matches(doc, flt):
                doc.update(fields)
                return SimpleNamespace(matched_count=1, modified_count=1)
        return SimpleNamespace(matched_count=0, modified_count=0)


def _make_db(docs: list[dict] | None = None):
    return SimpleNamespace(
        positions=_FakePositionsCollection(docs),
        cooldowns=MagicMock(update_one=AsyncMock()),
    )


@pytest.mark.asyncio
async def test_reconcile_long_bracket_stop_overrides_stale_pnl():
    t0 = datetime(2026, 12, 18, 14, 30, tzinfo=timezone.utc)
    db = _make_db([
        {
            "_id": "pos-1",
            "ticker": "NVDA",
            "direction": "LONG",
            "side": "buy",
            "shares": 10,
            "entry_price": 100.0,
            "stop_loss": 98.0,
            "take_profit": 106.0,
            "initial_risk": 2.0,
            "unrealized_pnl": 12.0,
            "realized_pnl": 12.0,
            "realized_pnl_source": "pm_estimate",
            "close_reason": "broker_sync",
            "status": "closed",
            "created_at": t0.isoformat(),
            "closed_at": (t0 + timedelta(minutes=25)).isoformat(),
        }
    ])

    broker = MagicMock()
    broker.get_orders = AsyncMock(return_value=[
        {
            "id": "stop-ord-1",
            "symbol": "NVDA",
            "side": "sell",
            "type": "stop",
            "status": "filled",
            "filled_qty": "10",
            "filled_avg_price": "96.50",
            "filled_at": (t0 + timedelta(minutes=24)).isoformat(),
        },
        {
            # Stale order from an earlier trade before created_at - 60s: must be ignored.
            "id": "old-ord-0",
            "symbol": "NVDA",
            "side": "sell",
            "type": "market",
            "status": "filled",
            "filled_qty": "10",
            "filled_avg_price": "105.00",
            "filled_at": (t0 - timedelta(minutes=10)).isoformat(),
        },
    ])

    res = await reconcile_closed_fills_from_broker(broker, db)
    assert res["reconciled"] == 1
    assert res["skipped"] == 0
    assert res["errors"] == 0
    assert res["tickers"] == ["NVDA"]

    doc = db.positions.docs[0]
    assert doc["exit_price"] == 96.5
    assert doc["realized_pnl"] == -35.0
    assert doc["realized_r"] == -1.75
    assert doc["close_reason"] == "bracket_stop"
    assert doc["realized_pnl_source"] == "broker_fill"
    assert doc["exit_order_id"] == "stop-ord-1"
    assert doc["exit_slippage_bps"] == -153.1  # (96.5 - 98.0) / 98.0 * 10000
    assert "reconciled_at" in doc


@pytest.mark.asyncio
async def test_reconcile_short_limit_take_profit():
    t0 = datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc)
    db = _make_db([
        {
            "_id": "pos-short-1",
            "ticker": "PLTR",
            "direction": "SHORT",
            "side": "sell",
            "shares": 10,
            "entry_price": 50.0,
            "stop_loss": 51.5,
            "take_profit": 47.0,
            "initial_risk": 1.5,
            "status": "closed",
            "close_reason": "",
            "created_at": t0.isoformat(),
            "closed_at": (t0 + timedelta(minutes=18)).isoformat(),
        }
    ])

    broker = MagicMock()
    broker.get_orders = AsyncMock(return_value=[
        {
            "id": "tp-ord-1",
            "symbol": "PLTR",
            "side": "buy",
            "type": "limit",
            "status": "filled",
            "filled_qty": "10",
            "filled_avg_price": "47.00",
            "limit_price": "47.00",
            "filled_at": (t0 + timedelta(minutes=17)).isoformat(),
        }
    ])

    res = await reconcile_closed_fills_from_broker(broker, db)
    assert res["reconciled"] == 1
    doc = db.positions.docs[0]
    assert doc["exit_price"] == 47.0
    assert doc["realized_pnl"] == 30.0
    assert doc["realized_r"] == 2.0
    assert doc["close_reason"] == "bracket_tp"
    assert doc["realized_pnl_source"] == "broker_fill"
    assert doc["exit_slippage_bps"] == 0.0


@pytest.mark.asyncio
async def test_reconcile_is_idempotent_on_second_run():
    t0 = datetime(2026, 12, 18, 14, 30, tzinfo=timezone.utc)
    db = _make_db([
        {
            "_id": "pos-1",
            "ticker": "AAPL",
            "direction": "LONG",
            "shares": 5,
            "entry_price": 200.0,
            "stop_loss": 198.0,
            "initial_risk": 2.0,
            "status": "closed",
            "close_reason": "closed",
            "created_at": t0.isoformat(),
        }
    ])

    broker = MagicMock()
    broker.get_orders = AsyncMock(return_value=[
        {
            "id": "ord-1",
            "symbol": "AAPL",
            "side": "sell",
            "type": "stop",
            "status": "filled",
            "filled_qty": "5",
            "filled_avg_price": "198.0",
            "filled_at": (t0 + timedelta(minutes=5)).isoformat(),
        }
    ])

    first = await reconcile_closed_fills_from_broker(broker, db)
    assert first["reconciled"] == 1
    assert broker.get_orders.await_count == 1

    second = await reconcile_closed_fills_from_broker(broker, db)
    assert second["reconciled"] == 0
    assert second["skipped"] == 0
    assert second["errors"] == 0
    assert broker.get_orders.await_count == 1


@pytest.mark.asyncio
async def test_reconcile_handles_missing_entry_split_fills_and_broker_errors():
    t0 = datetime(2026, 12, 18, 14, 0, tzinfo=timezone.utc)

    # 1) Missing entry_price + two split exit fills + preserved non-generic close_reason
    db = _make_db([
        {
            "_id": "pos-split",
            "ticker": "AMD",
            "direction": "LONG",
            "shares": 10,
            "entry_price": 0.0,
            "order_id": "entry-amd",
            "intended_exit_price": 102.0,
            "initial_risk": 2.0,
            "status": "closed",
            "close_reason": "stale_exit:choppy",
            "created_at": t0.isoformat(),
            "closed_at": (t0 + timedelta(minutes=30)).isoformat(),
        }
    ])
    broker = MagicMock()
    broker.get_orders = AsyncMock(return_value=[
        {
            "id": "entry-amd",
            "symbol": "AMD",
            "side": "buy",
            "type": "limit",
            "status": "filled",
            "filled_qty": "10",
            "filled_avg_price": "100.00",
            "filled_at": (t0 - timedelta(seconds=10)).isoformat(),  # within -60s clock skew tolerance
        },
        {
            "id": "exit-amd-1",
            "symbol": "AMD",
            "side": "sell",
            "type": "market",
            "status": "filled",
            "filled_qty": "4",
            "filled_avg_price": "101.50",
            "filled_at": (t0 + timedelta(minutes=28)).isoformat(),
        },
        {
            "id": "exit-amd-2",
            "symbol": "AMD",
            "side": "sell",
            "type": "market",
            "status": "filled",
            "filled_qty": "6",
            "filled_avg_price": "102.50",
            "filled_at": (t0 + timedelta(minutes=29)).isoformat(),
        },
    ])

    res = await reconcile_closed_fills_from_broker(broker, db)
    assert res["reconciled"] == 1
    doc = db.positions.docs[0]
    assert doc["entry_price"] == 100.0
    assert doc["exit_price"] == 102.1  # (4*101.5 + 6*102.5) / 10
    assert doc["realized_pnl"] == 21.0
    assert doc["realized_r"] == 1.05
    assert doc["close_reason"] == "stale_exit:choppy"
    assert doc["exit_slippage_bps"] == 9.8  # (102.1 - 102.0) / 102.0 * 10000 = +9.804 -> 9.8

    # 2) Broker without get_orders returns cleanly
    no_orders_broker = SimpleNamespace()
    res_no_method = await reconcile_closed_fills_from_broker(no_orders_broker, db)
    assert res_no_method == {"reconciled": 0, "skipped": 0, "errors": 0, "tickers": []}

    # 3) Broker get_orders exception handled gracefully
    db_err = _make_db([{"_id": "p2", "ticker": "MSFT", "status": "closed"}])
    failing_broker = MagicMock()
    failing_broker.get_orders = AsyncMock(side_effect=RuntimeError("api down"))
    res_err = await reconcile_closed_fills_from_broker(failing_broker, db_err)
    assert res_err["reconciled"] == 0
    assert res_err["errors"] == 1
    assert res_err["skipped"] == 1


def test_bayesian_engine_includes_short_breakdown_and_vwap_reclaim_priors():
    assert SETUP_PRIORS_US["short_breakdown"] == 0.56
    assert SETUP_PRIORS_US["vwap_reclaim"] == 0.57

    eng = BayesianDecisionEngineUS()
    assert eng.priors["short_breakdown"] == 0.56
    assert eng.priors["vwap_reclaim"] == 0.57

    sb = eng._get_or_seed("short_breakdown", "bear_mode", "morning")
    vr = eng._get_or_seed("vwap_reclaim", "neutral", "morning")
    assert pytest.approx(sb["alpha"] / (sb["alpha"] + sb["beta"])) == 0.56
    assert pytest.approx(vr["alpha"] / (vr["alpha"] + vr["beta"])) == 0.57


@pytest.mark.asyncio
async def test_position_manager_close_sets_pm_estimate_source():
    broker = MagicMock()
    broker.get_orders_for_symbol = AsyncMock(return_value=[])
    broker.close_position = AsyncMock(return_value={})
    db = MagicMock()
    db.positions = MagicMock(update_one=AsyncMock())
    db.cooldowns = MagicMock(update_one=AsyncMock())

    pm = PositionManager(broker, db, MagicMock())
    pm._tracking["TSLA"] = {"last_price": 248.5}

    await pm._close_full_position("TSLA", 10, "stale_exit:choppy", unrealized_pnl=-15.25)

    db.positions.update_one.assert_awaited_once()
    flt, upd = db.positions.update_one.call_args[0]
    assert flt == {"ticker": "TSLA", "status": "open"}
    fields = upd["$set"]
    assert fields["status"] == "closed"
    assert fields["realized_pnl"] == -15.25
    assert fields["realized_pnl_source"] == "pm_estimate"
    assert fields["intended_exit_price"] == 248.5
