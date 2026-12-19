"""Wave-2 Agent 5 tests for MoonshotX-Pulse v2.3 API, WebSocket & UI safety endpoints."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

import server


def test_api_research_audit_returns_report():
    client = TestClient(server.app)
    resp = client.get("/api/research/audit")

    assert resp.status_code == 200
    data = resp.json()
    assert data["selected_profile"] == "P2b_Apex_OpenDrive"
    assert isinstance(data["pareto_frontier"], list)
    assert len(data["pareto_frontier"]) >= 3
    assert isinstance(data["ablations"], list)
    assert isinstance(data["benchmarks"], dict)
    assert "SPY_OOS_2026" in data["benchmarks"]
    assert "QQQ_OOS_2026" in data["benchmarks"]


def test_api_system_status_includes_v23_telemetry(monkeypatch):
    monkeypatch.setenv("PULSE_PROFILE", "apex_opendrive")
    monkeypatch.setenv("PULSE_EXIT_MODE", "fixed_2r")
    monkeypatch.setenv("PULSE_OPEN_DRIVE_ONLY", "true")
    monkeypatch.setenv("PULSE_RVOL_RS_GATE", "true")

    fake_pipeline = SimpleNamespace(llm_cost_today=0.1234)
    fake_regime_mgr = SimpleNamespace(_confirmation_steps=3)
    fake_risk_mgr = SimpleNamespace(daily_trades=2, daily_pnl=145.5)
    fake_loop = SimpleNamespace(
        dd_governor_state="CAUTION",
        dd_size_mult=0.5,
        intraday_dd_pct=-1.42,
    )

    monkeypatch.setattr(
        server,
        "get_components",
        lambda: (MagicMock(), fake_pipeline, fake_regime_mgr, MagicMock(), fake_risk_mgr, fake_loop),
    )

    with patch("trading.timezone_calendar.is_macro_freeze", return_value=(False, "")):
        client = TestClient(server.app)
        resp = client.get("/api/system/status")

    assert resp.status_code == 200
    data = resp.json()
    assert data["pulse_profile"] == "apex_opendrive"
    assert data["pulse_profile_config"]["label"] == "Apex OpenDrive"
    assert data["exit_mode"] == "fixed_2r"
    assert data["dd_governor_state"] == "CAUTION"
    assert data["dd_size_mult"] == pytest.approx(0.5)
    assert data["intraday_dd_pct"] == pytest.approx(-1.42)
    assert data["open_drive_only"] is True
    assert data["rvol_rs_gate"] is True


@pytest.mark.asyncio
async def test_connection_manager_broadcast_drops_broken_clients():
    mgr = server.ConnectionManager()

    healthy_ws = MagicMock()
    healthy_ws.accept = AsyncMock()
    healthy_ws.send_json = AsyncMock()

    broken_runtime_ws = MagicMock()
    broken_runtime_ws.accept = AsyncMock()
    broken_runtime_ws.send_json = AsyncMock(side_effect=RuntimeError("WebSocket is not connected"))

    class FakeConnectionClosedError(Exception):
        pass

    broken_closed_ws = MagicMock()
    broken_closed_ws.accept = AsyncMock()
    broken_closed_ws.send_json = AsyncMock(side_effect=FakeConnectionClosedError("no close frame received or sent"))

    await mgr.connect(healthy_ws)
    await mgr.connect(broken_runtime_ws)
    await mgr.connect(broken_closed_ws)

    # Must not raise and must remove only broken sockets
    await mgr.broadcast({"type": "loop_tick", "loop_count": 1})

    healthy_ws.send_json.assert_awaited_once_with({"type": "loop_tick", "loop_count": 1})
    assert mgr.connections == [healthy_ws]

    # Fire-and-forget schedule helper also completes cleanly even if send fails
    healthy_ws.send_json = AsyncMock(side_effect=FakeConnectionClosedError("closed"))
    orig_mgr = server.manager
    server.manager = mgr
    try:
        task = server._schedule_broadcast({"type": "ping"})
        assert task is not None
        await asyncio.sleep(0)
        assert task.done()
        assert mgr.connections == []
    finally:
        server.manager = orig_mgr


def test_api_morning_brief_heals_legacy_dict_stance(monkeypatch):
    legacy_doc = {
        "created_at": "2026-12-18T14:06:00Z",
        "trading_stance": {
            "bias": "cautiously_neutral",
            "recommended_exposure_pct": 40,
            "rationale": "FOMC risk",
        },
        "expected_regime": "neutral",
        "session_sentiment": "cautious",
        "brief_summary": "Mixed futures ahead of macro print.",
        "hot_sectors": ["Semiconductors"],
        "avoid_sectors": ["Utilities"],
        "top_picks": ["NVDA"],
        "macro_risks": ["Rates volatility"],
        "raw_intel_summary": {"futures_count": 4, "headlines_count": 10, "movers_count": 5},
    }

    fake_briefs = MagicMock()
    fake_briefs.find_one = AsyncMock(return_value=legacy_doc)
    fake_db = SimpleNamespace(morning_briefs=fake_briefs)
    monkeypatch.setattr(server, "db", fake_db)
    monkeypatch.setattr(server, "BRAIN_MODE", "standalone")

    client = TestClient(server.app)
    resp = client.get("/api/morning-brief")

    assert resp.status_code == 200
    data = resp.json()
    assert data["available"] is True
    assert isinstance(data["trading_stance"], str)
    assert data["trading_stance"] == "cautiously_neutral"
    assert data["stance_detail"]["recommended_exposure_pct"] == 40
