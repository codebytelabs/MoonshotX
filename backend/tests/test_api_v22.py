"""Wave-2 Package 5 tests for MoonshotX-Pulse v2.2 API telemetry endpoints."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pandas as pd
import pytest
from httpx import ASGITransport, AsyncClient

import server
from trading import buzz, catalysts
from trading.scanner import UniverseScanner, _SCORE_CACHE


class _FakeCursor:
    def __init__(self, docs: list[dict]):
        self._docs = list(docs)

    def sort(self, key: str, direction: int = 1):
        self._docs.sort(key=lambda d: str(d.get(key) or ""), reverse=(direction < 0))
        return self

    def limit(self, n: int):
        self._docs = self._docs[:n]
        return self

    async def to_list(self, length=None):
        if length is None:
            return list(self._docs)
        return list(self._docs[:length])


class _FakeCollection:
    def __init__(self, initial: list[dict] | None = None):
        self.docs = list(initial or [])

    def _matches(self, doc: dict, flt: dict) -> bool:
        for k, v in (flt or {}).items():
            if isinstance(v, dict):
                if "$in" in v and doc.get(k) not in v["$in"]:
                    return False
            elif doc.get(k) != v:
                return False
        return True

    def _project(self, doc: dict, proj: dict | None) -> dict:
        out = dict(doc)
        if proj:
            if proj.get("_id") == 0:
                out.pop("_id", None)
            inc = [k for k, val in proj.items() if k != "_id" and val == 1]
            if inc:
                out = {k: out[k] for k in inc if k in out}
        return out

    def find(self, flt: dict | None = None, proj: dict | None = None):
        matches = [self._project(d, proj) for d in self.docs if self._matches(d, flt or {})]
        return _FakeCursor(matches)


def _make_db(positions: list[dict] | None = None):
    return SimpleNamespace(positions=_FakeCollection(positions))


@pytest.fixture(autouse=True)
def _isolated_caches():
    orig_cat = dict(catalysts._CATALYST_CACHE)
    orig_buzz = dict(buzz._BUZZ_CACHE)
    orig_score = dict(_SCORE_CACHE)
    catalysts._CATALYST_CACHE.clear()
    buzz._BUZZ_CACHE.clear()
    _SCORE_CACHE.clear()
    yield
    catalysts._CATALYST_CACHE.clear()
    catalysts._CATALYST_CACHE.update(orig_cat)
    buzz._BUZZ_CACHE.clear()
    buzz._BUZZ_CACHE.update(orig_buzz)
    _SCORE_CACHE.clear()
    _SCORE_CACHE.update(orig_score)


@pytest.mark.asyncio
async def test_api_positions_enriches_cached_catalysts_and_buzz(monkeypatch):
    now = datetime.now(timezone.utc)
    catalysts._CATALYST_CACHE["NVDA"] = {
        "fetched_at": now,
        "data": {
            "ticker": "NVDA",
            "has_8k": True,
            "items_8k": ["2.02"],
            "headline_8k": "Earnings release",
            "has_13d": False,
            "filer_13d": "",
            "pead_catalyst": True,
            "earnings_beat": True,
            "eps_surprise_pct": 12.4,
            "days_to_earnings": 99,
            "negative_8k": False,
            "catalyst_tags": ["PEAD", "8-K:2.02"],
            "catalyst_summary": "PEAD (+12.4% EPS beat)",
        },
    }
    catalysts._CATALYST_CACHE["AAPL"] = {
        "fetched_at": now,
        "data": {
            "ticker": "AAPL",
            "has_8k": False,
            "items_8k": [],
            "headline_8k": "",
            "has_13d": True,
            "filer_13d": "Activist Fund",
            "pead_catalyst": False,
            "earnings_beat": False,
            "eps_surprise_pct": None,
            "days_to_earnings": 99,
            "negative_8k": False,
            "catalyst_tags": ["13D"],
            "catalyst_summary": "13D activist filing",
        },
    }
    buzz._BUZZ_CACHE["data"] = {
        "NVDA": {
            "ticker": "NVDA",
            "buzz_z": 2.35,
            "mentions": 180,
            "rank": 2,
            "news_velocity": 1.8,
            "buzz_tag": "elevated",
        }
    }

    fake_db = _make_db([
        {
            "ticker": "NVDA",
            "status": "open",
            "stop_loss": 98.0,
            "take_profit": 108.0,
            "entry_price": 100.0,
            "initial_risk": 2.0,
            "setup_type": "earnings_drift",
            "decision_id": "dec-nvda",
        },
        {
            "ticker": "AAPL",
            "status": "open",
            "stop_loss": 195.0,
            "take_profit": 210.0,
            "entry_price": 200.0,
            "initial_risk": 5.0,
            "setup_type": "breakout",
            "decision_id": "dec-aapl",
        },
        {
            "ticker": "MSFT",
            "status": "open",
            "stop_loss": 390.0,
            "take_profit": 420.0,
            "entry_price": 400.0,
            "initial_risk": 10.0,
            "setup_type": "pullback",
            "decision_id": "dec-msft",
        },
    ])

    fake_broker = MagicMock()
    fake_broker.get_positions = AsyncMock(return_value=[
        {
            "symbol": "NVDA",
            "qty": "10",
            "avg_entry_price": "100.0",
            "current_price": "103.0",
            "market_value": "1030.0",
            "cost_basis": "1000.0",
            "unrealized_pl": "30.0",
            "unrealized_plpc": "0.03",
            "side": "long",
        },
        {
            "symbol": "AAPL",
            "qty": "5",
            "avg_entry_price": "200.0",
            "current_price": "202.0",
            "market_value": "1010.0",
            "cost_basis": "1000.0",
            "unrealized_pl": "10.0",
            "unrealized_plpc": "0.01",
            "side": "long",
        },
        {
            "symbol": "MSFT",
            "qty": "3",
            "avg_entry_price": "400.0",
            "current_price": "405.0",
            "market_value": "1215.0",
            "cost_basis": "1200.0",
            "unrealized_pl": "15.0",
            "unrealized_plpc": "0.0125",
            "side": "long",
        },
    ])
    fake_loop = MagicMock()
    fake_loop.position_mgr = MagicMock()
    fake_loop.position_mgr._tracking = {}
    fake_loop.position_mgr.get_tracking_snapshot = MagicMock(return_value={})

    monkeypatch.setattr(server, "db", fake_db)
    monkeypatch.setattr(
        server,
        "get_components",
        lambda: (fake_broker, MagicMock(), MagicMock(), MagicMock(), MagicMock(), fake_loop),
    )

    transport = ASGITransport(app=server.app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/positions")

    assert resp.status_code == 200
    by_sym = {p["ticker"]: p for p in resp.json()}

    assert by_sym["NVDA"]["pead_catalyst"] is True
    assert by_sym["NVDA"]["has_8k"] is True
    assert by_sym["NVDA"]["has_13d"] is False
    assert "PEAD" in by_sym["NVDA"]["catalyst_tags"]
    assert "8-K:2.02" in by_sym["NVDA"]["catalyst_tags"]
    assert by_sym["NVDA"]["buzz_z"] == 2.35
    assert by_sym["NVDA"]["buzz_tag"] == "elevated"

    assert by_sym["AAPL"]["has_13d"] is True
    assert by_sym["AAPL"]["has_8k"] is False
    assert "13D" in by_sym["AAPL"]["catalyst_tags"]
    assert by_sym["AAPL"]["buzz_z"] == 0.0
    assert by_sym["AAPL"]["buzz_tag"] == "quiet"

    # Unseen ticker falls back to neutral O(1) defaults
    assert by_sym["MSFT"]["catalyst_tags"] == []
    assert by_sym["MSFT"]["pead_catalyst"] is False
    assert by_sym["MSFT"]["has_8k"] is False
    assert by_sym["MSFT"]["has_13d"] is False
    assert by_sym["MSFT"]["buzz_z"] == 0.0
    assert by_sym["MSFT"]["buzz_tag"] == "quiet"


@pytest.mark.asyncio
async def test_api_catalysts_cached_and_refresh(monkeypatch):
    now = datetime.now(timezone.utc)
    catalysts._CATALYST_CACHE["TSLA"] = {
        "fetched_at": now,
        "data": {
            "ticker": "TSLA",
            "has_8k": True,
            "items_8k": ["7.01"],
            "headline_8k": "Delivery update",
            "has_13d": False,
            "filer_13d": "",
            "pead_catalyst": False,
            "earnings_beat": False,
            "eps_surprise_pct": None,
            "days_to_earnings": 99,
            "negative_8k": False,
            "catalyst_tags": ["8-K:7.01"],
            "catalyst_summary": "8-K (7.01)",
        },
    }
    buzz._BUZZ_CACHE["data"] = {
        "TSLA": {"ticker": "TSLA", "buzz_z": 2.9, "mentions": 320, "rank": 1, "news_velocity": 2.1, "buzz_tag": "viral"},
        "AMD": {"ticker": "AMD", "buzz_z": 1.6, "mentions": 110, "rank": 4, "news_velocity": 1.1, "buzz_tag": "elevated"},
    }

    transport = ASGITransport(app=server.app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r_cached = await client.get("/api/catalysts")

    assert r_cached.status_code == 200
    body = r_cached.json()
    assert body["refreshed"] is False
    assert body["catalyst_count"] == 1
    assert "TSLA" in body["catalysts"]
    assert body["buzz_count"] == 2
    assert body["top_buzz"][0]["ticker"] == "TSLA"

    refresh_cat = AsyncMock(return_value={})
    refresh_buzz = AsyncMock(return_value={})
    monkeypatch.setattr(server, "_scanner", SimpleNamespace(_dynamic_universe=["NVDA", "TSLA"]))

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        with patch("trading.catalysts.refresh_intraday_catalysts", refresh_cat), \
             patch("trading.buzz.refresh_buzz_cache", refresh_buzz):
            r_ref = await client.get("/api/catalysts?refresh=true")

    assert r_ref.status_code == 200
    assert r_ref.json()["refreshed"] is True
    refresh_cat.assert_awaited_once()
    refresh_buzz.assert_awaited_once()


@pytest.mark.asyncio
async def test_api_performance_fill_reconciliation_metrics(monkeypatch):
    fake_db = _make_db([
        {
            "ticker": "NVDA",
            "status": "closed",
            "setup_type": "earnings_drift",
            "realized_pnl": 400.0,
            "realized_r": 2.0,
            "initial_risk": 2.0,
            "entry_price": 100.0,
            "stop_loss": 98.0,
            "qty": 100,
            "realized_pnl_source": "broker_fill",
            "exit_slippage_bps": 4.5,
            "close_reason": "bracket_tp",
            "pead_catalyst": True,
            "catalyst_tags": ["PEAD"],
            "closed_at": "2026-12-18T15:30:00Z",
        },
        {
            "ticker": "AMD",
            "status": "closed",
            "setup_type": "breakout",
            "realized_pnl": -150.0,
            "realized_r": -1.0,
            "initial_risk": 1.5,
            "entry_price": 150.0,
            "stop_loss": 148.5,
            "qty": 100,
            "realized_pnl_source": "broker_fill",
            "exit_slippage_bps": -2.5,
            "close_reason": "bracket_stop",
            "pead_catalyst": False,
            "catalyst_tags": [],
            "closed_at": "2026-12-18T14:30:00Z",
        },
        {
            "ticker": "META",
            "status": "closed",
            "setup_type": "pullback",
            "realized_pnl": 90.0,
            "realized_r": 0.9,
            "initial_risk": 2.0,
            "entry_price": 500.0,
            "stop_loss": 498.0,
            "qty": 50,
            "realized_pnl_source": "pm_estimate",
            "close_reason": "trailing_stop",
            "pead_catalyst": "none",
            "catalyst_tags": [],
            "closed_at": "2026-12-18T13:30:00Z",
        },
    ])

    fake_broker = MagicMock()
    fake_broker.get_account = AsyncMock(return_value={"equity": "5340.0"})

    def _fake_data_get(path: str):
        if "activities/FILL" in path:
            return []
        if "portfolio/history" in path:
            return {"equity": [5000.0, 5340.0], "timestamp": [1700000000, 1700086400]}
        return {}

    fake_broker._get = MagicMock(side_effect=_fake_data_get)

    monkeypatch.setattr(server, "db", fake_db)
    monkeypatch.setattr(server, "_data_broker", fake_broker)
    monkeypatch.setattr(server, "get_data_broker", lambda: fake_broker)
    monkeypatch.setattr(
        server,
        "get_components",
        lambda: (fake_broker, MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock()),
    )

    transport = ASGITransport(app=server.app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/performance")

    assert resp.status_code == 200
    data = resp.json()

    # Legacy fields + by_strategy_pod intact
    for k in ("total_trades", "win_rate", "profit_factor", "total_pnl", "overall", "daily", "weekly", "monthly", "by_strategy_pod"):
        assert k in data

    fr = data["fill_reconciliation"]
    assert fr["total_closed"] == 3
    assert fr["reconciled_count"] == 2
    assert fr["avg_exit_slippage_bps"] == 1.0  # (4.5 + (-2.5)) / 2
    assert fr["pead_trades"] == 1
    assert fr["bracket_stops"] == 1
    assert fr["bracket_tps"] == 1
    assert len(fr["recent_trades"]) == 3
    top_trade = fr["recent_trades"][0]
    assert top_trade["ticker"] == "NVDA"
    assert top_trade["setup_type"] == "earnings_drift"
    assert top_trade["realized_r"] == 2.0
    assert top_trade["exit_slippage_bps"] == 4.5
    assert top_trade["realized_pnl_source"] == "broker_fill"


@pytest.mark.asyncio
async def test_api_universe_includes_rs_gap_catalysts_and_buzz(monkeypatch):
    now = datetime.now(timezone.utc)
    catalysts._CATALYST_CACHE["NVDA"] = {
        "fetched_at": now,
        "data": {
            "ticker": "NVDA",
            "has_8k": True,
            "items_8k": ["2.02"],
            "headline_8k": "Beat",
            "has_13d": False,
            "filer_13d": "",
            "pead_catalyst": True,
            "earnings_beat": True,
            "eps_surprise_pct": 10.0,
            "days_to_earnings": 99,
            "negative_8k": False,
            "catalyst_tags": ["PEAD", "8-K:2.02"],
            "catalyst_summary": "PEAD",
        },
    }
    buzz._BUZZ_CACHE["data"] = {
        "NVDA": {"ticker": "NVDA", "buzz_z": 2.8, "mentions": 240, "rank": 1, "news_velocity": 2.0, "buzz_tag": "viral"}
    }

    idx = pd.date_range("2026-11-01", periods=30, freq="B")
    close = np.linspace(100.0, 120.0, 30)
    open_p = close * 0.995
    open_p[-1] = close[-2] * 1.02  # +2% gap on latest bar
    df = pd.DataFrame({
        "Open": open_p,
        "High": close * 1.01,
        "Low": close * 0.99,
        "Close": close,
        "Volume": np.full(30, 1_500_000.0),
    }, index=idx)

    scanner = UniverseScanner(data_broker=None)
    scanner._dynamic_universe = ["NVDA"]
    scanner._last_discovery = now

    monkeypatch.setattr(
        server,
        "get_components",
        lambda: (MagicMock(), MagicMock(), MagicMock(), scanner, MagicMock(), MagicMock()),
    )

    with patch("trading.scanner._get_spy_benchmark_returns", return_value=(0.005, 0.015)), \
         patch("trading.scanner.yf.Ticker") as mock_ticker:
        mock_ticker.return_value.history.return_value = df
        transport = ASGITransport(app=server.app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/api/universe")

    assert resp.status_code == 200
    rows = resp.json()
    assert len(rows) == 1
    row = rows[0]
    assert row["ticker"] == "NVDA"
    assert "rs_vs_spy_1d" in row
    assert "rs_vs_spy_5d" in row
    assert row["gap_pct"] == pytest.approx(2.0, abs=0.05)
    assert row["pead_catalyst"] is True
    assert row["has_8k"] is True
    assert "PEAD" in row["catalyst_tags"]
    assert row["buzz_z"] == 2.8
    assert row["buzz_tag"] == "viral"
