"""End-to-end Wave 2 integration tests for MoonshotX-Pulse v2.0."""
from __future__ import annotations

import json
import tempfile
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from httpx import ASGITransport, AsyncClient

import server
from agent.providers import StubChatLLM
from agent.skills import SkillLoader
from agent.tools import ToolRegistry
from swarm.engine import SwarmEngine
from trading.bayesian_engine import BayesianDecisionEngineUS
from trading.loop import TradingLoop
from trading.risk import RiskManager, marketable_limit_price
from trading.timemachine import _DAY_BARS_CACHE

_ET = ZoneInfo("America/New_York")


@pytest.fixture(autouse=True)
def _hermetic_swarm_env(monkeypatch):
    monkeypatch.setenv("SWARM_ENABLED", "true")
    monkeypatch.setenv("SWARM_PRETRADE_PRESET", "pretrade_committee_v2")
    monkeypatch.setenv("BATCH_PREFILTER_SCREEN", "false")
    monkeypatch.setenv("SWARM_DAILY_BUDGET_USD", "5.00")


# ── In-memory DB & Broker Test Doubles ────────────────────────────────────────

class _FakeCursor:
    def __init__(self, docs: list[dict]):
        self._docs = list(docs)

    def sort(self, key: str, direction: int = 1):
        self._docs.sort(key=lambda d: d.get(key) or "", reverse=(direction < 0))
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
        self.docs: list[dict] = list(initial or [])
        self._seq = 0

    def _matches(self, doc: dict, flt: dict) -> bool:
        for k, v in (flt or {}).items():
            if isinstance(v, dict):
                if "$in" in v and doc.get(k) not in v["$in"]:
                    return False
                if "$gt" in v and not ((doc.get(k) or "") > v["$gt"]):
                    return False
                if "$gte" in v and not ((doc.get(k) or "") >= v["$gte"]):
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

    async def insert_one(self, doc: dict):
        self._seq += 1
        stored = dict(doc)
        stored.setdefault("_id", f"id-{self._seq}")
        self.docs.append(stored)
        return SimpleNamespace(inserted_id=stored["_id"])

    async def update_one(self, flt: dict, upd: dict, upsert: bool = False):
        fields = dict(upd.get("$set", {}))
        for doc in self.docs:
            if self._matches(doc, flt):
                doc.update(fields)
                return SimpleNamespace(matched_count=1, modified_count=1)
        if upsert:
            self._seq += 1
            created = {**{k: v for k, v in flt.items() if not isinstance(v, dict)}, **fields}
            created.setdefault("_id", f"id-{self._seq}")
            self.docs.append(created)
            return SimpleNamespace(matched_count=0, modified_count=0, upserted_id=created["_id"])
        return SimpleNamespace(matched_count=0, modified_count=0)

    async def find_one(self, flt: dict | None = None, proj: dict | None = None, sort=None):
        matches = [d for d in self.docs if self._matches(d, flt or {})]
        if sort:
            key, direction = sort[0]
            matches.sort(key=lambda d: d.get(key) or "", reverse=(direction < 0))
        return self._project(matches[0], proj) if matches else None

    def find(self, flt: dict | None = None, proj: dict | None = None):
        matches = [self._project(d, proj) for d in self.docs if self._matches(d, flt or {})]
        return _FakeCursor(matches)


def _make_db(closed_positions: list[dict] | None = None):
    return SimpleNamespace(
        positions=_FakeCollection(closed_positions),
        agent_logs=_FakeCollection(),
        regime_history=_FakeCollection(),
        nav_snapshots=_FakeCollection(),
        morning_briefs=_FakeCollection(),
        cooldowns=_FakeCollection(),
        bayesian_priors=_FakeCollection(),
        daily_comparisons=_FakeCollection(),
        system_events=_FakeCollection(),
    )


def _make_sessions(
    n_sessions: int = 25,
    step_fn=None,
) -> list[dict]:
    start_day = datetime(2026, 4, 1, 9, 30, tzinfo=_ET)
    bars: list[dict] = []
    for d in range(n_sessions):
        day_start = start_day + timedelta(days=d)
        prev_c = 100.0
        for s in range(78):
            ts_et = day_start + timedelta(minutes=5 * s)
            if step_fn is not None:
                o, h, l, c = step_fn(d, s, prev_c)
            else:
                c = prev_c * 1.0012
                o, h, l = prev_c, c * 1.0005, prev_c * 0.9998
            bars.append({
                "t": ts_et.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
                "o": round(o, 4),
                "h": round(h, 4),
                "l": round(l, 4),
                "c": round(c, 4),
                "v": 1000,
            })
            prev_c = c
    return bars


def _make_intraday_orb_bars(direction: str = "long") -> list[dict]:
    day = datetime.now(_ET).date()

    def bar(o, h, l, c, v, hour, minute):
        ts = datetime(day.year, day.month, day.day, hour, minute, tzinfo=_ET).astimezone(timezone.utc)
        return {"t": ts.isoformat().replace("+00:00", "Z"), "o": o, "h": h, "l": l, "c": c, "v": v}

    if direction == "short":
        return [
            bar(100.0, 100.5, 99.5, 100.2, 1000, 9, 30),
            bar(100.2, 100.6, 99.6, 100.1, 1000, 9, 35),
            bar(100.1, 100.4, 99.4, 99.9, 1000, 9, 40),
            bar(99.8, 99.9, 97.8, 98.0, 3000, 9, 45),
        ]
    return [
        bar(99.2, 100.0, 99.0, 99.5, 1000, 9, 30),
        bar(99.5, 100.2, 99.4, 100.0, 1100, 9, 35),
        bar(100.0, 100.5, 99.8, 100.3, 1200, 9, 40),
        bar(100.4, 101.6, 100.3, 101.4, 3200, 9, 45),
    ]


def _make_swarm(verdict: str = "proceed", tmpdir: str = "") -> tuple[SwarmEngine, StubChatLLM]:
    cro_json = json.dumps({
        "verdict": verdict,
        "confidence_adjust": 0.05 if verdict == "proceed" else -0.15,
        "conviction": "high",
        "thesis_long": "ORB breakout confirmed on strong RVOL.",
        "thesis_short": "Manageable ATR pullback risk.",
        "risk_gates_triggered": [],
        "scenarios": [
            {"label": "base", "probability": 0.6, "outcome": "Continues to 2R"},
            {"label": "bull", "probability": 0.25, "outcome": "Trends to 3R"},
            {"label": "bear", "probability": 0.15, "outcome": "Stops at 1R"},
        ],
        "citations": ["5m_orb"],
    })
    stub = StubChatLLM(responses=[
        "Bull tape: momentum expanding on volume.",
        "Bear trap: minor overhead resistance.",
        "News 8-K: no imminent earnings or 8-K catalyst risk.",
        f"```json\n{cro_json}\n```",
    ])
    engine = SwarmEngine(
        chat=stub,
        registry=ToolRegistry(),
        skill_loader=SkillLoader(),
        base_trace_dir=tmpdir,
    )
    return engine, stub


def _make_broker(
    intraday_bars: list[dict],
    hist_bars: list[dict],
    ticker: str,
    open_positions: list[dict] | None = None,
    use_limit: bool = True,
):
    broker = MagicMock()
    broker.get_clock = AsyncMock(return_value={
        "is_open": True,
        "next_close": (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat(),
    })
    broker.get_account = AsyncMock(return_value={
        "portfolio_value": "100000",
        "equity": "100000",
        "last_equity": "100000",
    })
    broker.get_positions = AsyncMock(return_value=list(open_positions or []))
    broker.get_orders = AsyncMock(return_value=[])
    broker.get_orders_for_symbol = AsyncMock(return_value=[])
    broker.cancel_order = AsyncMock(return_value=True)
    broker.is_asset_shortable = AsyncMock(return_value=True)
    broker.submit_stop_order = AsyncMock(return_value={"id": "stop-001"})
    broker.submit_market_order = AsyncMock(return_value={"id": "mkt-001"})
    if use_limit:
        broker.submit_limit_order = AsyncMock(return_value={"id": "lmt-001"})
    else:
        broker.submit_limit_order = None
    broker.get_bars = AsyncMock(return_value=intraday_bars)
    broker.get_market_bars_range = AsyncMock(return_value={ticker: hist_bars})
    return broker


def _make_loop(
    db,
    broker,
    swarm: SwarmEngine,
    regime: str = "bull",
    ticker: str = "NVDA",
    price: float = 101.4,
    atr: float = 0.8,
):
    pipeline = MagicMock()
    pipeline.llm_cost_today = 0.0

    regime_mgr = MagicMock()
    regime_mgr.get_current = AsyncMock(return_value={
        "regime": regime,
        "raw_regime": regime,
        "confirmation_steps": 3,
        "confidence": 0.9,
        "vix": 16.0,
        "fear_greed": 60,
    })

    scanner = MagicMock()
    scanner.get_top_candidates = AsyncMock(return_value=[ticker])
    scanner.get_ticker_data = AsyncMock(return_value={
        "ticker": ticker,
        "price": price,
        "atr": atr,
        "atr_pct": round((atr / price) * 100, 2),
        "sector": "Technology",
        "days_to_earnings": 30,
        "composite_score": 0.78,
        "bayesian_score": 0.72,
    })

    risk_mgr = RiskManager(db)
    bayesian = BayesianDecisionEngineUS(mode="normal")
    loop = TradingLoop(
        db=db,
        broker=broker,
        data_broker=broker,
        pipeline=pipeline,
        regime_manager=regime_mgr,
        scanner=scanner,
        risk_manager=risk_mgr,
        swarm_engine=swarm,
        bayesian_engine=bayesian,
        broadcast_fn=MagicMock(),
    )
    loop._last_chiron = datetime.now(timezone.utc)
    return loop


def _make_state():
    return SimpleNamespace(
        is_running=True,
        is_halted=False,
        regime="neutral",
        raw_regime="neutral",
        confirmation_steps=3,
        loop_count=0,
    )


# ── End-to-End Integration Tests ──────────────────────────────────────────────

class TestPulseE2EV2:
    @pytest.mark.asyncio
    async def test_macro_freeze_skips_entry_scan_still_manages_positions(self):
        _DAY_BARS_CACHE.clear()
        db = _make_db()
        open_pos = [{
            "symbol": "AAPL",
            "side": "long",
            "qty": "10",
            "avg_entry_price": "150.0",
            "current_price": "152.0",
            "unrealized_pl": "20.0",
        }]
        broker = _make_broker(
            intraday_bars=_make_intraday_orb_bars("long"),
            hist_bars=_make_sessions(25),
            ticker="NVDA",
            open_positions=open_pos,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            swarm, stub = _make_swarm("proceed", tmpdir=tmpdir)
            loop = _make_loop(db, broker, swarm, regime="bull", ticker="NVDA")
            loop.position_mgr.manage_positions = AsyncMock()
            state = _make_state()

            with patch("trading.timezone_calendar.is_macro_freeze", return_value=(True, "FOMC decision freeze")), \
                 patch("trading.loop.is_in_blackout", new_callable=AsyncMock, return_value=(False, "ok")), \
                 patch("trading.loop.update_reversal_state", new_callable=AsyncMock, return_value={"active": False}):
                await loop._cycle(state)

        loop.position_mgr.manage_positions.assert_awaited_once_with("bull")
        loop.scanner.get_top_candidates.assert_not_called()
        broker.submit_limit_order.assert_not_called()
        broker.submit_market_order.assert_not_called()
        assert stub._idx == 0
        broadcast_types = [c.args[0]["type"] for c in loop.broadcast.call_args_list]
        assert "macro_freeze" in broadcast_types

    @pytest.mark.asyncio
    async def test_mechanical_long_orb_timemachine_swarm_v2_marketable_limit_and_initial_risk(self):
        _DAY_BARS_CACHE.clear()
        db = _make_db()
        broker = _make_broker(
            intraday_bars=_make_intraday_orb_bars("long"),
            hist_bars=_make_sessions(25),
            ticker="NVDA",
            use_limit=True,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            swarm, stub = _make_swarm("proceed", tmpdir=tmpdir)
            loop = _make_loop(db, broker, swarm, regime="bull", ticker="NVDA", price=101.4, atr=0.8)
            state = _make_state()

            with patch("trading.timezone_calendar.is_macro_freeze", return_value=(False, "")), \
                 patch("trading.loop.is_in_blackout", new_callable=AsyncMock, return_value=(False, "ok")), \
                 patch("trading.loop.update_reversal_state", new_callable=AsyncMock, return_value={"active": False}):
                await loop._cycle(state)

        assert stub._idx == 4  # 4 adversarial agents in pretrade_committee_v2
        broker.submit_limit_order.assert_awaited_once()
        lmt_kw = broker.submit_limit_order.call_args.kwargs
        assert lmt_kw["symbol"] == "NVDA"
        assert lmt_kw["side"] == "buy"
        assert lmt_kw["limit_price"] == marketable_limit_price("buy", 101.4)

        broker.submit_stop_order.assert_awaited_once()
        assert len(db.positions.docs) == 1
        pos_doc = db.positions.docs[0]
        assert pos_doc["direction"] == "LONG"
        assert pos_doc["side"] == "buy"
        assert pos_doc["setup_type"] == "breakout"
        assert pos_doc["atr_5m"] == 0.8
        assert pos_doc["initial_risk"] == round(abs(pos_doc["entry_price"] - pos_doc["stop_loss"]), 4)
        assert pos_doc["initial_risk"] > 0

        assert len(db.agent_logs.docs) == 1
        log_doc = db.agent_logs.docs[0]
        assert log_doc["timemachine"]["ok"] is True
        assert log_doc["timemachine"]["passed"] is True
        assert state.regime == "bull"
        assert state.raw_regime == "bull"
        assert state.confirmation_steps == 3

    @pytest.mark.asyncio
    async def test_mechanical_short_breakdown_routes_sell_and_short(self):
        _DAY_BARS_CACHE.clear()
        db = _make_db()

        def bear_step(d, s, prev_c):
            c = prev_c * 0.9988
            return prev_c, prev_c * 1.0002, c * 0.9995, c

        broker = _make_broker(
            intraday_bars=_make_intraday_orb_bars("short"),
            hist_bars=_make_sessions(25, step_fn=bear_step),
            ticker="TSLA",
            use_limit=True,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            swarm, stub = _make_swarm("proceed", tmpdir=tmpdir)
            loop = _make_loop(db, broker, swarm, regime="bear_mode", ticker="TSLA", price=98.0, atr=0.8)
            state = _make_state()

            with patch("trading.timezone_calendar.is_macro_freeze", return_value=(False, "")), \
                 patch("trading.loop.is_in_blackout", new_callable=AsyncMock, return_value=(False, "ok")), \
                 patch("trading.loop.update_reversal_state", new_callable=AsyncMock, return_value={"active": False}):
                await loop._cycle(state)

        assert stub._idx == 4
        broker.submit_limit_order.assert_awaited_once()
        lmt_kw = broker.submit_limit_order.call_args.kwargs
        assert lmt_kw["symbol"] == "TSLA"
        assert lmt_kw["side"] == "sell"
        assert lmt_kw["limit_price"] == marketable_limit_price("sell", 98.0)

        stop_kw = broker.submit_stop_order.call_args.kwargs
        assert stop_kw["side"] == "buy"
        assert stop_kw["stop_price"] > 98.0

        assert len(db.positions.docs) == 1
        pos_doc = db.positions.docs[0]
        assert pos_doc["side"] == "sell"
        assert pos_doc["direction"] == "SHORT"
        assert pos_doc["setup_type"] == "short_breakdown"
        assert pos_doc["initial_risk"] > 0

    @pytest.mark.asyncio
    async def test_timemachine_negative_edge_blocks_before_swarm_zero_llm_calls(self):
        _DAY_BARS_CACHE.clear()
        db = _make_db()

        def ambiguous_loss_step(d, s, prev_c):
            if s > 9:
                return prev_c, prev_c * 1.05, prev_c * 0.95, prev_c
            return prev_c, prev_c * 1.0005, prev_c * 0.9995, prev_c

        broker = _make_broker(
            intraday_bars=_make_intraday_orb_bars("long"),
            hist_bars=_make_sessions(25, step_fn=ambiguous_loss_step),
            ticker="NVDA",
            use_limit=True,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            swarm, stub = _make_swarm("proceed", tmpdir=tmpdir)
            loop = _make_loop(db, broker, swarm, regime="bull", ticker="NVDA", price=101.4, atr=0.8)
            state = _make_state()

            with patch("trading.timezone_calendar.is_macro_freeze", return_value=(False, "")), \
                 patch("trading.loop.is_in_blackout", new_callable=AsyncMock, return_value=(False, "ok")), \
                 patch("trading.loop.update_reversal_state", new_callable=AsyncMock, return_value={"active": False}):
                await loop._cycle(state)

        assert stub._idx == 0  # Zero LLM calls made when TimeMachine rejects
        broker.submit_limit_order.assert_not_called()
        broker.submit_market_order.assert_not_called()
        assert len(db.positions.docs) == 0


class TestPulseApiV2Schemas:
    @pytest.mark.asyncio
    async def test_system_status_and_performance_by_strategy_pod_schemas(self, monkeypatch):
        closed_docs = [
            {
                "ticker": "NVDA",
                "status": "closed",
                "setup_type": "breakout",
                "realized_pnl": 400.0,
                "initial_risk": 2.0,
                "shares": 100,
            },
            {
                "ticker": "AMD",
                "status": "closed",
                "setup_type": "breakout",
                "realized_pnl": -100.0,
                "initial_risk": 1.0,
                "shares": 100,
            },
            {
                "ticker": "TSLA",
                "status": "closed",
                "setup_type": "short_breakdown",
                "realized_pnl": 300.0,
                "initial_risk": 1.5,
                "shares": 100,
            },
        ]
        fake_db = _make_db(closed_positions=closed_docs)

        fake_broker = MagicMock()
        fake_broker._get = MagicMock(side_effect=lambda path: (
            [] if "activities/FILL" in path
            else {"equity": [10000.0, 10600.0], "timestamp": [1700000000, 1700086400]}
        ))
        fake_broker.get_account = AsyncMock(return_value={"equity": "10600.0", "portfolio_value": "10600.0"})
        fake_broker.get_positions = AsyncMock(return_value=[])
        fake_broker.get_bars = AsyncMock(return_value=_make_intraday_orb_bars("long"))
        fake_broker.get_market_bars_range = AsyncMock(return_value={"NVDA": _make_sessions(25)})

        fake_pipeline = MagicMock(llm_cost_today=0.12)
        fake_regime = MagicMock(_confirmation_steps=3)
        fake_scanner = MagicMock()
        fake_risk = RiskManager(fake_db)
        fake_risk.daily_trades = 2
        fake_risk.daily_pnl = 600.0
        fake_loop = MagicMock()
        fake_loop.position_mgr = MagicMock()
        fake_loop.position_mgr._tracking = {}
        fake_loop.position_mgr.get_tracking_snapshot = MagicMock(return_value={})

        monkeypatch.setattr(server, "db", fake_db)
        monkeypatch.setattr(server, "_data_broker", fake_broker)
        monkeypatch.setattr(
            server,
            "get_components",
            lambda: (fake_broker, fake_pipeline, fake_regime, fake_scanner, fake_risk, fake_loop),
        )
        monkeypatch.setattr(server.state, "regime", "bull")
        monkeypatch.setattr(server.state, "raw_regime", "neutral")
        monkeypatch.setattr(server.state, "confirmation_steps", 3)

        transport = ASGITransport(app=server.app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            with patch("trading.timezone_calendar.is_macro_freeze", return_value=(True, "CPI freeze")), \
                 patch("trading.risk.PDT_GUARD", True):
                status_resp = await client.get("/api/system/status")
                perf_resp = await client.get("/api/performance")
                tm_resp = await client.get("/api/pulse/timemachine/NVDA")

        assert status_resp.status_code == 200
        st = status_resp.json()
        assert st["macro_freeze"] is True
        assert st["macro_freeze_reason"] == "CPI freeze"
        assert st["raw_regime"] == "neutral"
        assert st["confirmation_steps"] == 3
        assert st["pdt_guard"] is True
        assert st["regime"] == "bull"
        assert st["daily_trades"] == 2

        assert perf_resp.status_code == 200
        pf = perf_resp.json()
        for legacy_key in (
            "total_trades", "win_rate", "profit_factor", "total_pnl",
            "overall", "daily", "weekly", "monthly",
        ):
            assert legacy_key in pf
        assert "by_strategy_pod" in pf
        pods = pf["by_strategy_pod"]
        assert pods["breakout"]["trades"] == 2
        assert pods["breakout"]["wins"] == 1
        assert pods["breakout"]["win_rate"] == 0.5
        assert pods["breakout"]["avg_r"] == 0.5
        assert pods["breakout"]["profit_factor"] == 4.0
        assert pods["breakout"]["total_pnl"] == 300.0
        assert pods["short_breakdown"]["trades"] == 1
        assert pods["short_breakdown"]["wins"] == 1
        assert pods["short_breakdown"]["avg_r"] == 2.0

        assert tm_resp.status_code == 200
        tm_json = tm_resp.json()
        assert tm_json["ticker"] == "NVDA"
        assert tm_json["ok"] is True
        assert "expected_r" in tm_json
        assert "edge_pp" in tm_json

    @pytest.mark.asyncio
    async def test_positions_endpoint_enriches_r_multiple_and_setup_fields(self, monkeypatch):
        fake_db = _make_db([
            {
                "ticker": "NVDA",
                "status": "open",
                "stop_loss": 98.0,
                "take_profit": 106.0,
                "entry_price": 100.0,
                "initial_risk": 2.0,
                "setup_type": "breakout",
                "decision_id": "dec-1",
            }
        ])
        fake_broker = MagicMock()
        fake_broker.get_positions = AsyncMock(return_value=[{
            "symbol": "NVDA",
            "qty": "50",
            "avg_entry_price": "100.0",
            "current_price": "103.0",
            "market_value": "5150.0",
            "cost_basis": "5000.0",
            "unrealized_pl": "150.0",
            "unrealized_plpc": "0.03",
            "side": "long",
        }])
        fake_loop = MagicMock()
        fake_loop.position_mgr = MagicMock()
        fake_loop.position_mgr._tracking = {
            "NVDA": {"trailing_active": True, "high_watermark": 103.5, "breakeven_set": True}
        }
        fake_loop.position_mgr.get_tracking_snapshot = MagicMock(return_value={
            "NVDA": {
                "current_r": 1.5,
                "initial_risk": 2.0,
                "target_1r": 102.0,
                "target_2r": 104.0,
                "stop_loss": 100.8,
                "trailing_active": True,
                "breakeven_set": True,
                "setup_type": "breakout",
            }
        })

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
        items = resp.json()
        assert len(items) == 1
        item = items[0]
        assert item["target_1r"] == 102.0
        assert item["target_2r"] == 104.0
        assert item["current_r"] == 1.5
        assert item["setup_type"] == "breakout"
        assert item["trailing_active"] is True
        assert item["breakeven_set"] is True

    @pytest.mark.asyncio
    async def test_early_close_christmas_eve_eod_cutoff(self):
        db = _make_db()
        broker = _make_broker(
            intraday_bars=_make_intraday_orb_bars("long"),
            hist_bars=[],
            ticker="NVDA",
            open_positions=[{"symbol": "NVDA", "side": "long", "qty": "10", "avg_entry_price": "100", "current_price": "101", "unrealized_pl": "10"}],
        )
        # Omit next_close to exercise timezone_calendar early-close fallback (2026-12-24 closes 13:00 ET)
        broker.get_clock = AsyncMock(return_value={"is_open": True})
        broker.close_all_positions = AsyncMock(return_value=[])
        with tempfile.TemporaryDirectory() as tmpdir:
            swarm, _ = _make_swarm("proceed", tmpdir=tmpdir)
            loop = _make_loop(db, broker, swarm, regime="bull", ticker="NVDA")
            state = _make_state()
            xmas_eve_1246 = datetime(2026, 12, 24, 12, 46, tzinfo=_ET)

            with patch("trading.timezone_calendar.now_et", return_value=xmas_eve_1246), \
                 patch("trading.loop.update_reversal_state", new_callable=AsyncMock, return_value={"active": False}), \
                 patch("trading.loop.log_daily_comparison", new_callable=AsyncMock, return_value={"portfolio_return_pct": 0.5}):
                await loop._cycle(state)

        broker.close_all_positions.assert_awaited_once_with(cancel_orders=True)
