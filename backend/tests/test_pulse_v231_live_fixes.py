"""Regression tests for Pulse v2.3.1 live VM7 bug fixes (Dec 21-22 audit)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest

from trading.alpaca_client import AlpacaClient
from trading.bayesian_engine import BayesianDecisionEngineUS
from trading.loop import TradingLoop
from trading.position_manager import PositionManager
from trading.scanner import UniverseScanner
from trading.strategies.breakout import BreakoutStrategy
from trading.strategies.short_breakdown import ShortBreakdownStrategy

_ET = ZoneInfo("America/New_York")


def _bar(day: datetime, hh: int, mm: int, o: float, h: float, l: float, c: float, v: float) -> dict:
    dt = day.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return {"t": dt.isoformat(), "o": o, "h": h, "l": l, "c": c, "v": v}


class _FakeBroker:
    def __init__(self, bars):
        self._bars = bars

    async def get_bars(self, ticker, timeframe="5Min", limit=78):
        return self._bars


# 1. IEX vs SIP bar0_rvol isolation + pagination
@pytest.mark.asyncio
async def test_iex_bar0_rvol_never_divides_iex_by_sip_avg_daily_vol():
    """Single-day IEX bars must NOT divide tiny IEX bar0 volume by yfinance SIP avg_daily_vol."""
    day = datetime(2026, 12, 22, 9, 30, tzinfo=_ET)
    # IEX 09:30 bar is only 5,000 shares while SIP avg_daily_vol is 10,000,000 (~128k/5m bar -> 0.04x if wrongly mixed)
    iex_bars_1day = [_bar(day, 9, 30, 100.0, 101.0, 99.5, 100.8, 5000)]

    data_broker = MagicMock()
    data_broker.data_feed = "iex"
    data_broker.get_market_bars_range = AsyncMock(return_value={"CEG": iex_bars_1day})

    scanner = UniverseScanner(data_broker=data_broker)
    payloads = [{"ticker": "CEG", "avg_daily_vol": 10_000_000.0, "volume_ratio": 1.65, "bar0_rvol": 1.0}]
    await scanner._enrich_bar0_rvol(payloads)

    # Must fall back cleanly to SIP volume_ratio (1.65), NOT 5000 / (10M/78) = 0.039
    assert payloads[0]["bar0_rvol"] == pytest.approx(1.65, abs=1e-3)


@pytest.mark.asyncio
async def test_iex_bar0_rvol_uses_same_feed_multiday_history_when_present():
    """Multi-day IEX 09:30 bars compute exact apples-to-apples IEX/IEX bar0_rvol."""
    bars = []
    base_day = datetime(2026, 12, 8, 9, 30, tzinfo=_ET)
    for d in range(5):
        dt = base_day + timedelta(days=d)
        bars.append(_bar(dt, 9, 30, 100.0, 101.0, 99.5, 100.5, 10_000))
    bars.append(_bar(base_day + timedelta(days=6), 9, 30, 101.0, 102.5, 100.8, 102.2, 18_000))

    data_broker = MagicMock()
    data_broker.data_feed = "iex"
    data_broker.get_market_bars_range = AsyncMock(return_value={"NVDA": bars})

    scanner = UniverseScanner(data_broker=data_broker)
    payloads = [{"ticker": "NVDA", "avg_daily_vol": 80_000_000.0, "volume_ratio": 1.1, "bar0_rvol": 1.0}]
    await scanner._enrich_bar0_rvol(payloads)

    assert payloads[0]["bar0_rvol"] == pytest.approx(1.8, abs=1e-3)


@pytest.mark.asyncio
async def test_alpaca_get_market_bars_range_paginates():
    """get_market_bars_range follows next_page_token so multi-day 5m history isn't truncated."""
    client = AlpacaClient("k", "s", data_feed="iex")
    pages = [
        {"bars": {"NVDA": [{"t": "2026-12-10T14:30:00Z", "v": 100}]}, "next_page_token": "tok2"},
        {"bars": {"NVDA": [{"t": "2026-12-11T14:30:00Z", "v": 200}]}, "next_page_token": None},
    ]
    call_idx = {"i": 0}

    def _fake_data_get(url):
        res = pages[call_idx["i"]]
        call_idx["i"] += 1
        return res

    client._data_get = _fake_data_get
    merged = await client.get_market_bars_range(["NVDA"], "5Min", "2026-12-01T00:00:00Z", "2026-12-22T00:00:00Z")
    assert len(merged["NVDA"]) == 2
    assert call_idx["i"] == 2


# 2. 5m Opening-Drive ORB unchoked when bar1_vol < 1.5 * bar0_vol
def test_5m_opendrive_orb_long_and_short_not_choked_by_bar0_auction_volume(monkeypatch):
    """In orb_bars=1 mode, 09:35 breakout fires even when bar1 vol is smaller than 09:30 auction spike."""
    monkeypatch.setenv("PULSE_ORB_BARS", "1")
    day = datetime(2026, 12, 22, 9, 30, tzinfo=_ET)

    # Long breakout: bar0 has huge 50k opening auction vol, bar1 breaks above OR high on normal 20k vol
    long_bars = [
        _bar(day, 9, 30, 100.0, 101.0, 99.5, 100.6, 50_000),
        _bar(day, 9, 35, 100.6, 102.0, 100.5, 101.8, 20_000),
    ]
    sig_long = asyncio.run(
        BreakoutStrategy().analyze("NVDA", _FakeBroker(long_bars), {"price": 101.8, "daily_atr": 4.0})
    )
    assert sig_long is not None
    assert sig_long.direction == "long"
    assert sig_long.entry_price - sig_long.stop_loss >= 2.0 - 1e-3  # 0.50 * daily_atr = 2.0
    assert sig_long.take_profit - sig_long.entry_price == pytest.approx(2.0 * (sig_long.entry_price - sig_long.stop_loss), abs=1e-2)

    # Short breakdown: bar0 has 50k vol, bar1 breaks below OR low & VWAP on 18k vol
    short_bars = [
        _bar(day, 9, 30, 100.0, 100.8, 99.2, 99.6, 50_000),
        _bar(day, 9, 35, 99.5, 99.6, 98.0, 98.2, 18_000),
    ]
    sig_short = asyncio.run(
        ShortBreakdownStrategy().analyze("AMD", _FakeBroker(short_bars), {"price": 98.2, "daily_atr": 4.0, "vix": 18.0})
    )
    assert sig_short is not None
    assert sig_short.direction == "short"
    assert sig_short.stop_loss - sig_short.entry_price >= 2.0 - 1e-3


# 3. PositionManager fixed_2r skips quick_reversal/momentum_fade AND enforces software TP/SL
@pytest.mark.asyncio
async def test_fixed_2r_skips_quick_reversal_and_enforces_software_tp_and_sl():
    broker = MagicMock()
    broker.get_orders_for_symbol = AsyncMock(return_value=[])
    broker.cancel_order = AsyncMock(return_value=True)
    broker.close_position = AsyncMock(return_value={"id": "close-1"})

    db = MagicMock()
    db.positions = MagicMock()
    db.positions.find_one = AsyncMock(
        return_value={
            "ticker": "FSLR",
            "status": "open",
            "created_at": (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat(),
            "stop_loss": 148.0,
            "take_profit": 154.19,
            "regime": "neutral",
            "setup_type": "breakout",
        }
    )
    db.positions.update_one = AsyncMock()
    db.cooldowns = MagicMock()
    db.cooldowns.update_one = AsyncMock()

    pm = PositionManager(broker=broker, db=db, broadcast_fn=MagicMock(), exit_mode="fixed_2r")

    # Case A: -2.4% dip in 15 min (would trigger quick_reversal in ladder mode), still well above SL $148 -> MUST HOLD
    broker.get_positions = AsyncMock(
        return_value=[{
            "symbol": "FSLR",
            "qty": "8",
            "avg_entry_price": "153.22",
            "current_price": "149.55",  # -2.4%, above $148 SL
            "unrealized_pl": "-29.36",
            "side": "long",
        }]
    )
    await pm.manage_positions("neutral")
    broker.close_position.assert_not_called()

    # Case B: price hits take_profit $154.19 -> MUST CLOSE with fixed_2r_tp!
    broker.get_positions = AsyncMock(
        return_value=[{
            "symbol": "FSLR",
            "qty": "8",
            "avg_entry_price": "153.22",
            "current_price": "154.50",
            "unrealized_pl": "10.24",
            "side": "long",
        }]
    )
    await pm.manage_positions("neutral")
    broker.close_position.assert_awaited_once_with("FSLR")
    close_reason = db.positions.update_one.call_args[0][1]["$set"]["close_reason"]
    assert close_reason.startswith("fixed_2r_tp")


# 4. Native Alpaca bracket order avoids 403 standalone stop + _sync_positions guards pending limit orders
@pytest.mark.asyncio
async def test_fixed_2r_submits_native_bracket_and_sync_respects_pending_orders(monkeypatch):
    monkeypatch.setenv("PULSE_EXIT_MODE", "fixed_2r")

    broker = MagicMock()
    broker.submit_limit_order = AsyncMock(
        return_value={
            "id": "ord-brk-1",
            "order_class": "bracket",
            "legs": [{"id": "leg-stop-1", "type": "stop"}],
        }
    )
    broker.submit_stop_order = AsyncMock()
    broker.get_positions = AsyncMock(return_value=[])
    broker.get_orders = AsyncMock(return_value=[{"id": "ord-brk-1", "symbol": "NVDA", "type": "limit", "side": "buy"}])
    broker.get_orders_for_symbol = AsyncMock(return_value=[])

    db = MagicMock()
    db.positions = MagicMock()
    db.positions.insert_one = AsyncMock()
    db.positions.update_one = AsyncMock()
    cur = MagicMock()
    cur.to_list = AsyncMock(return_value=[{"_id": "id1", "ticker": "NVDA", "status": "open", "unrealized_pnl": 0.0}])
    db.positions.find = MagicMock(return_value=cur)

    risk = MagicMock()
    risk.calculate_position_size = MagicMock(return_value=10)
    risk.record_trade = MagicMock()

    loop = TradingLoop(
        db=db,
        broker=broker,
        data_broker=MagicMock(),
        pipeline=MagicMock(llm_cost_today=0.0),
        regime_manager=MagicMock(),
        scanner=MagicMock(),
        risk_manager=risk,
        swarm_engine=MagicMock(),
        bayesian_engine=BayesianDecisionEngineUS(),
        broadcast_fn=MagicMock(),
    )

    ok = await loop._execute_entry(
        {
            "ticker": "NVDA",
            "mechanical": True,
            "md": {"price": 100.0, "daily_atr_pct": 0.03},
            "result": {
                "side": "buy",
                "direction": "LONG",
                "setup_type": "breakout",
                "mechanical": True,
                "verdict": {"conviction_score": 0.80},
                "plan": {"entry_price": 100.0, "stop_loss": 97.0, "take_profit": 106.0},
            },
        },
        open_count=0,
        open_positions=[],
        portfolio_value=10_000.0,
        regime="neutral",
    )
    assert ok is True
    # Native bracket kwargs passed to submit_limit_order
    kw = broker.submit_limit_order.call_args.kwargs
    assert kw["stop_loss_price"] == 97.0
    assert kw["take_profit_price"] == 106.0
    # Standalone submit_stop_order skipped completely (zero 403 race!)
    broker.submit_stop_order.assert_not_called()

    # _sync_positions must NOT close NVDA while its entry limit order is still pending
    await loop._sync_positions()
    db.positions.update_one.assert_not_called()
