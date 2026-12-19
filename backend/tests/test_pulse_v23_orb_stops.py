"""Unit tests for MoonshotX-Pulse v2.3 Wave 1 Agent 1: Scanner RVOL/Daily-ATR & 5m Opening-Drive ORB stops."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from trading import scanner
from trading.scanner import UniverseScanner, compute_bar0_rvol, compute_daily_atr, passes_rvol_rs_gate
from trading.strategies.breakout import BreakoutStrategy
from trading.strategies.short_breakdown import ShortBreakdownStrategy

_ET = ZoneInfo("America/New_York")


class _FakeBroker:
    def __init__(self, bars: list[dict]):
        self._bars = bars

    async def get_bars(self, ticker: str, timeframe: str = "5Min", limit: int = 78):
        return self._bars


def _make_bar(day: datetime, hour: int, minute: int, o: float, h: float, l: float, c: float, v: float) -> dict:
    ts = datetime(day.year, day.month, day.day, hour, minute, tzinfo=_ET)
    return {"t": ts.isoformat(), "o": o, "h": h, "l": l, "c": c, "v": v}


def _make_daily_df(n_days: int, price: float = 100.0, high_spread: float = 2.0, low_spread: float = 2.0) -> pd.DataFrame:
    closes = [price] * n_days
    highs = [price + high_spread] * n_days
    lows = [price - low_spread] * n_days
    return pd.DataFrame(
        {
            "Open": closes,
            "High": highs,
            "Low": lows,
            "Close": closes,
            "Volume": [1_560_000] * n_days,
        }
    )


# ---------------------------------------------------------------------------
# 1. Scanner: daily_atr, daily_atr_pct, bar0_rvol, passes_rvol_rs_gate
# ---------------------------------------------------------------------------

def test_scanner_daily_atr_and_pct_computation_and_fallback():
    # Insufficient daily bars (<14) -> 0.0
    hist_short = _make_daily_df(10, price=100.0)
    datr_s, datr_pct_s = compute_daily_atr(hist_short, price=100.0)
    assert datr_s == 0.0
    assert datr_pct_s == 0.0

    # 20 daily bars with constant High-Low range = 4.0 -> 14d ATR == 4.0, pct == 0.04
    hist_ok = _make_daily_df(20, price=100.0, high_spread=2.0, low_spread=2.0)
    datr, datr_pct = compute_daily_atr(hist_ok, price=100.0)
    assert datr == 4.0
    assert datr_pct == pytest.approx(0.04, rel=1e-5)

    # _fetch_stock_data includes daily_atr, daily_atr_pct, bar0_rvol
    mock_ticker = MagicMock()
    mock_ticker.history.return_value = hist_ok
    with patch("trading.scanner.yf.Ticker", return_value=mock_ticker):
        payload = scanner._fetch_stock_data("AAPL")
    assert payload["error"] is None
    assert payload["daily_atr"] == 4.0
    assert payload["daily_atr_pct"] == pytest.approx(0.04, rel=1e-5)
    assert payload["bar0_rvol"] == 1.0


def test_scanner_bar0_rvol_multiday_and_single_day_fallback():
    # Empty/None -> 1.0
    assert compute_bar0_rvol(None) == 1.0
    assert compute_bar0_rvol([]) == 1.0

    # 10 prior days with 09:30 vol = 10_000 (plus premarket 09:25 noise ignored), today 09:30 vol = 22_500 -> 2.25
    bars: list[dict] = []
    d = datetime(2026, 7, 1, 9, 30, tzinfo=_ET)
    generated = 0
    while generated < 11:
        if d.weekday() < 5:
            bars.append(_make_bar(d, 9, 25, 99.0, 99.5, 98.5, 99.2, 50_000))  # premarket ignored
            v0 = 22_500 if generated == 10 else 10_000
            bars.append(_make_bar(d, 9, 30, 100.0, 100.5, 99.5, 100.2, v0))
            bars.append(_make_bar(d, 9, 35, 100.2, 100.8, 100.0, 100.6, 8_000))
            generated += 1
        d += timedelta(days=1)
    assert compute_bar0_rvol(bars) == pytest.approx(2.25, rel=1e-4)

    # Single-day fallback: today bar0_vol = 40_000, avg_daily_vol = 1_560_000 -> baseline = 20_000 -> 2.0
    single_day = [_make_bar(datetime(2026, 7, 15, tzinfo=_ET), 9, 30, 100.0, 100.5, 99.5, 100.2, 40_000)]
    assert compute_bar0_rvol(single_day, avg_daily_vol=1_560_000) == pytest.approx(2.0, rel=1e-4)

    # UniverseScanner.get_ticker_data enriches bar0_rvol via data_broker
    fake_broker = MagicMock()
    fake_broker.get_market_bars_range = AsyncMock(return_value={"AAPL": bars})
    us = UniverseScanner(data_broker=fake_broker)
    mock_ticker = MagicMock()
    mock_ticker.history.return_value = _make_daily_df(20, price=100.0, high_spread=1.5, low_spread=1.5)
    with patch("trading.scanner.yf.Ticker", return_value=mock_ticker):
        md = asyncio.run(us.get_ticker_data("AAPL"))
    assert md["bar0_rvol"] == pytest.approx(2.25, rel=1e-4)
    assert md["daily_atr"] == 3.0
    assert md["daily_atr_pct"] == pytest.approx(0.03, rel=1e-5)


def test_passes_rvol_rs_gate():
    # Neutral fallback when none of bar0_rvol / rvol / gap_pct / rs_vs_spy are present
    assert passes_rvol_rs_gate({}, "long") == (True, "ok")
    assert passes_rvol_rs_gate({"price": 100.0}, "short") == (True, "ok")

    # Long pass via bar0_rvol >= 1.25 and rs_vs_spy >= 0.2
    ok, reason = passes_rvol_rs_gate({"bar0_rvol": 1.30, "gap_pct": 0.2, "rs_vs_spy": 0.35}, "long")
    assert ok is True and reason == "ok"
    ok_buy, _ = passes_rvol_rs_gate({"bar0_rvol": 1.25, "rs_vs_spy": 0.2}, "buy")
    assert ok_buy is True

    # Long reject on low bar0_rvol and low gap
    ok_low, r_low = passes_rvol_rs_gate({"bar0_rvol": 1.10, "gap_pct": 0.8, "rs_vs_spy": 0.5}, "long")
    assert ok_low is False and "low_rvol_and_gap" in r_low

    # Long reject on weak RS vs SPY
    ok_rs, r_rs = passes_rvol_rs_gate({"bar0_rvol": 2.0, "rs_vs_spy": 0.1}, "long")
    assert ok_rs is False and "rs_vs_spy_too_low" in r_rs

    # Gap override |gap_pct| >= 1.5 passes even when bar0_rvol < 1.25
    assert passes_rvol_rs_gate({"bar0_rvol": 0.9, "gap_pct": 1.6, "rs_vs_spy": 0.4}, "long") == (True, "ok")
    assert passes_rvol_rs_gate({"bar0_rvol": 0.8, "gap_pct": -1.8, "rs_vs_spy": -0.3}, "short") == (True, "ok")

    # Short pass ("short" and "sell") and reject on positive RS
    assert passes_rvol_rs_gate({"rvol": 1.4, "rs_vs_spy": -0.25}, "sell") == (True, "ok")
    ok_s_bad, r_s_bad = passes_rvol_rs_gate({"bar0_rvol": 1.5, "rs_vs_spy": -0.1}, "short")
    assert ok_s_bad is False and "rs_vs_spy_too_high" in r_s_bad


# ---------------------------------------------------------------------------
# 2. BreakoutStrategy & ShortBreakdownStrategy in 5m Opening-Drive mode
# ---------------------------------------------------------------------------

def test_breakout_5m_open_drive_wide_daily_atr_stop_and_2r(monkeypatch):
    monkeypatch.setenv("PULSE_ORB_BARS", "1")
    day = datetime(2026, 7, 15, 9, 30, tzinfo=_ET)
    # Only 2 bars: 09:30 OR bar + 09:35 breakout bar
    bars = [
        _make_bar(day, 9, 30, 100.0, 100.4, 99.8, 100.2, 1000),
        _make_bar(day, 9, 35, 100.2, 101.2, 100.1, 101.0, 2000),
    ]
    # Case A: daily_atr=4.0 -> 0.50*4.0 = 2.00 > 0.008*101 = 0.808 > tight OR stop
    sig = asyncio.run(BreakoutStrategy().analyze("AAPL", _FakeBroker(bars), {"price": 101.0, "daily_atr": 4.0}))
    assert sig is not None
    assert sig.direction == "long"
    assert sig.entry_price == 101.0
    assert sig.stop_loss == round(101.0 - 2.0, 4)
    assert sig.take_profit == round(101.0 + 4.0, 4)
    assert sig.metadata == {"orb_bars": 1, "structural_stop_dist": 2.0, "daily_atr": 4.0}

    # Case B: existing_stop_dist (101.0 - 100.1 = 0.90) dominates 0.50*0.5=0.25 and 0.008*101=0.808
    sig_existing = asyncio.run(BreakoutStrategy().analyze("AAPL", _FakeBroker(bars), {"price": 101.0, "daily_atr": 0.5}))
    assert sig_existing is not None
    assert sig_existing.stop_loss == 100.1
    assert sig_existing.take_profit == round(101.0 + 2.0 * 0.90, 4)
    assert sig_existing.metadata["structural_stop_dist"] == 0.9

    # Case C: narrow daily_atr=0.5 & tight breakout (existing=0.50) -> 0.008 * 100.6 = 0.8048 floor dominates
    tight_bars = [
        _make_bar(day, 9, 30, 100.0, 100.4, 99.8, 100.2, 1000),
        _make_bar(day, 9, 35, 100.2, 100.7, 100.1, 100.6, 2000),
    ]
    sig_floor = asyncio.run(BreakoutStrategy().analyze("AAPL", _FakeBroker(tight_bars), {"price": 100.6, "daily_atr": 0.5}))
    assert sig_floor is not None
    expected_dist = round(0.008 * 100.6, 4)
    assert sig_floor.stop_loss == round(100.6 - expected_dist, 4)
    assert sig_floor.take_profit == round(100.6 + 2.0 * expected_dist, 4)
    assert sig_floor.metadata["structural_stop_dist"] == expected_dist

    # Case D: daily_atr_pct=0.03 fallback + md["orb_bars"]=1 override without env var
    monkeypatch.delenv("PULSE_ORB_BARS", raising=False)
    sig_pct = asyncio.run(
        BreakoutStrategy().analyze("AAPL", _FakeBroker(bars), {"price": 101.0, "daily_atr_pct": 0.03, "orb_bars": 1})
    )
    assert sig_pct is not None
    exp_pct_dist = round(0.50 * (0.03 * 101.0), 4)
    assert sig_pct.stop_loss == round(101.0 - exp_pct_dist, 4)
    assert sig_pct.take_profit == round(101.0 + 2.0 * exp_pct_dist, 4)
    assert sig_pct.metadata["orb_bars"] == 1


def test_short_breakdown_5m_open_drive_wide_stop_and_2r(monkeypatch):
    monkeypatch.setenv("PULSE_ORB_BARS", "1")
    day = datetime(2026, 7, 15, 9, 30, tzinfo=_ET)
    bars = [
        _make_bar(day, 9, 30, 100.4, 100.6, 99.8, 100.0, 1000),
        _make_bar(day, 9, 35, 99.9, 100.0, 98.8, 99.0, 2000),
    ]
    sig = asyncio.run(
        ShortBreakdownStrategy().analyze(
            "TSLA",
            _FakeBroker(bars),
            {"vix": 22.0, "price": 99.0, "daily_atr": 4.0},
        )
    )
    assert sig is not None
    assert sig.direction == "short"
    assert sig.setup_type == "short_breakdown"
    # 0.50 * 4.0 = 2.00 > 0.008 * 99.0 = 0.792 > existing tight stop
    assert sig.stop_loss == round(99.0 + 2.0, 4)
    assert sig.take_profit == round(99.0 - 4.0, 4)
    assert sig.metadata == {"orb_bars": 1, "structural_stop_dist": 2.0, "daily_atr": 4.0}


def test_legacy_15m_mode_preserved_when_env_unset(monkeypatch):
    monkeypatch.delenv("PULSE_ORB_BARS", raising=False)
    day = datetime(2026, 7, 15, 9, 30, tzinfo=_ET)
    # Only 2 bars -> rejected in legacy 15m mode (requires 3 OR bars + 1 breakout bar = 4)
    two_bars = [
        _make_bar(day, 9, 30, 100.0, 100.4, 99.8, 100.2, 1000),
        _make_bar(day, 9, 35, 100.2, 101.2, 100.1, 101.0, 2000),
    ]
    assert asyncio.run(BreakoutStrategy().analyze("AAPL", _FakeBroker(two_bars), {"price": 101.0})) is None
    assert asyncio.run(ShortBreakdownStrategy().analyze("TSLA", _FakeBroker(two_bars), {"vix": 22.0})) is None
