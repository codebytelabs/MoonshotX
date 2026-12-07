"""Tests for timezone_calendar.py and scanner.py (Calendar & Scanner slice)."""
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd
import pytest
import requests

from trading import scanner
from trading.timezone_calendar import (
    CPI_NFP_DATES,
    ET,
    FOMC_DECISION_DATES,
    NYSE_EARLY_CLOSE,
    NYSE_HOLIDAYS,
    eod_force_close_et,
    eod_no_entry_et,
    filter_closed_bars,
    is_macro_freeze,
    is_trading_day,
    market_close_utc,
    now_et,
    parse_ts,
    session_close_et,
    session_open_et,
    to_et,
)


def test_est_vs_edt_conversion():
    # 2026-12-07 is EST (UTC-5)
    utc_winter = datetime(2026, 12, 7, 14, 30, tzinfo=timezone.utc)
    et_winter = to_et(utc_winter)
    assert et_winter.tzinfo == ET
    assert et_winter.utcoffset() == timedelta(hours=-5)
    assert (et_winter.hour, et_winter.minute) == (9, 30)

    # 2026-07-10 is EDT (UTC-4)
    utc_summer = datetime(2026, 7, 10, 13, 30, tzinfo=timezone.utc)
    et_summer = to_et(utc_summer)
    assert et_summer.utcoffset() == timedelta(hours=-4)
    assert (et_summer.hour, et_summer.minute) == (9, 30)

    # Naive datetime assumed UTC
    naive_winter = datetime(2026, 12, 7, 15, 0)
    assert to_et(naive_winter).hour == 10
    assert now_et().tzinfo == ET


def test_parse_ts_formats():
    iso_z = parse_ts("2026-12-07T14:30:00Z")
    assert iso_z == datetime(2026, 12, 7, 14, 30, tzinfo=timezone.utc)

    iso_naive = parse_ts("2026-12-07T14:30:00")
    assert iso_naive == datetime(2026, 12, 7, 14, 30, tzinfo=timezone.utc)

    iso_offset = parse_ts("2026-12-07T09:30:00-05:00")
    assert iso_offset == datetime(2026, 12, 7, 14, 30, tzinfo=timezone.utc)

    sec = int(datetime(2026, 12, 7, 14, 30, tzinfo=timezone.utc).timestamp())
    assert parse_ts(sec) == datetime(2026, 12, 7, 14, 30, tzinfo=timezone.utc)
    assert parse_ts(sec * 1000) == datetime(2026, 12, 7, 14, 30, tzinfo=timezone.utc)
    assert parse_ts(sec * 1_000_000_000) == datetime(2026, 12, 7, 14, 30, tzinfo=timezone.utc)

    assert parse_ts(None) is None
    assert parse_ts(True) is None
    assert parse_ts("not-a-timestamp") is None
    assert parse_ts(float("nan")) is None


def test_nyse_calendar_and_early_close_cutoffs():
    assert "2026-11-27" in NYSE_EARLY_CLOSE
    assert "2026-12-24" in NYSE_EARLY_CLOSE
    assert "2027-11-26" in NYSE_EARLY_CLOSE
    assert "2026-12-25" in NYSE_HOLIDAYS
    assert "2027-12-24" in NYSE_HOLIDAYS

    assert is_trading_day(date(2026, 12, 7)) is True
    assert is_trading_day(date(2026, 12, 5)) is False   # Saturday
    assert is_trading_day(date(2026, 12, 25)) is False  # Christmas
    assert is_trading_day(date(2026, 12, 24)) is True   # Early close

    # Early close 2026-12-24: 13:00 ET close, 12:30 ET no-entry, 12:45 ET force-close
    d_early = date(2026, 12, 24)
    assert session_open_et(d_early) == datetime(2026, 12, 24, 9, 30, tzinfo=ET)
    assert session_close_et(d_early) == datetime(2026, 12, 24, 13, 0, tzinfo=ET)
    assert eod_no_entry_et(d_early) == datetime(2026, 12, 24, 12, 30, tzinfo=ET)
    assert eod_force_close_et(d_early) == datetime(2026, 12, 24, 12, 45, tzinfo=ET)
    assert market_close_utc(d_early) == datetime(2026, 12, 24, 18, 0, tzinfo=timezone.utc)

    # Regular EST day
    d_reg = date(2026, 12, 7)
    assert session_close_et(d_reg) == datetime(2026, 12, 7, 16, 0, tzinfo=ET)
    assert eod_no_entry_et(d_reg) == datetime(2026, 12, 7, 15, 30, tzinfo=ET)
    assert eod_force_close_et(d_reg) == datetime(2026, 12, 7, 15, 45, tzinfo=ET)
    assert market_close_utc(d_reg) == datetime(2026, 12, 7, 21, 0, tzinfo=timezone.utc)

    # Regular EDT day
    assert market_close_utc(date(2026, 7, 10)) == datetime(2026, 7, 10, 20, 0, tzinfo=timezone.utc)


def test_macro_freeze_windows_and_toggle(monkeypatch):
    monkeypatch.setenv("MACRO_FREEZE_ENABLED", "true")

    # CPI day 08:30 ET
    assert "2026-12-10" in CPI_NFP_DATES
    frozen, reason = is_macro_freeze(datetime(2026, 12, 10, 8, 30, tzinfo=ET))
    assert frozen is True
    assert "CPI/NFP" in reason

    # Just outside CPI window
    assert is_macro_freeze(datetime(2026, 12, 10, 8, 24, tzinfo=ET)) == (False, "")
    assert is_macro_freeze(datetime(2026, 12, 10, 8, 46, tzinfo=ET)) == (False, "")

    # FOMC day 14:15 ET
    assert "2026-12-09" in FOMC_DECISION_DATES
    frozen_fomc, reason_fomc = is_macro_freeze(datetime(2026, 12, 9, 14, 15, tzinfo=ET))
    assert frozen_fomc is True
    assert "FOMC" in reason_fomc

    # Outside FOMC window
    assert is_macro_freeze(datetime(2026, 12, 9, 13, 54, tzinfo=ET)) == (False, "")
    assert is_macro_freeze(datetime(2026, 12, 9, 14, 46, tzinfo=ET)) == (False, "")

    # Toggle off via env var
    monkeypatch.setenv("MACRO_FREEZE_ENABLED", "false")
    assert is_macro_freeze(datetime(2026, 12, 10, 8, 30, tzinfo=ET)) == (False, "")
    assert is_macro_freeze(datetime(2026, 12, 9, 14, 15, tzinfo=ET)) == (False, "")


def test_filter_closed_bars():
    ref_now = datetime(2026, 12, 7, 14, 40, 0, tzinfo=timezone.utc)
    bars = [
        {"t": "2026-12-07T14:30:00Z", "o": 100, "h": 101, "l": 99, "c": 100.5},   # closes 14:35 <= 14:40 -> keep
        {"t": "2026-12-07T14:35:00Z", "o": 100.5, "h": 102, "l": 100, "c": 101},   # closes 14:40 == 14:40 -> keep
        {"t": "2026-12-07T14:38:00Z", "o": 101, "h": 102, "l": 100, "c": 101.5},   # closes 14:43 > 14:40 -> drop
        {"t": "2026-12-07T14:30:00Z", "o": 100, "h": 101, "l": None, "c": 100.5},  # missing l -> drop
        {"t": "2026-12-07T14:30:00Z", "o": 100, "h": 101, "l": 99},                # missing c -> drop
    ]
    closed = filter_closed_bars(bars, interval_sec=300, now=ref_now)
    assert len(closed) == 2
    assert closed[0]["t"] == "2026-12-07T14:30:00Z"
    assert closed[1]["t"] == "2026-12-07T14:35:00Z"


def test_filter_nasdaq_symbol():
    # Clean common stocks / ADRs / share class
    assert scanner.filter_nasdaq_symbol("AAPL", "Apple Inc. - Common Stock") is True
    assert scanner.filter_nasdaq_symbol("BRK.B", "Berkshire Hathaway Inc. Class B") is True
    assert scanner.filter_nasdaq_symbol("UNH", "UnitedHealth Group Incorporated") is True
    assert scanner.filter_nasdaq_symbol("TSM", "Taiwan Semiconductor Manufacturing ADR") is True

    # Rejects: SPAC units, warrants, rights, preferreds, test issues, ETFs, NextShares, notes/ETNs/debentures
    assert scanner.filter_nasdaq_symbol("SPAC.U", "Apex Acquisition Units") is False
    assert scanner.filter_nasdaq_symbol("SPACU", "Apex Acquisition Unit") is False
    assert scanner.filter_nasdaq_symbol("ABCD.W", "ABCD Corp Warrant") is False
    assert scanner.filter_nasdaq_symbol("ABCDW") is False
    assert scanner.filter_nasdaq_symbol("XYZ.R") is False
    assert scanner.filter_nasdaq_symbol("BAC$K", "Bank of America Preferred") is False
    assert scanner.filter_nasdaq_symbol("TEST", "Test Issue", is_test=True) is False
    assert scanner.filter_nasdaq_symbol("SPY", "SPDR S&P 500 ETF Trust", is_etf=True) is False
    assert scanner.filter_nasdaq_symbol("TQQQ") is False
    assert scanner.filter_nasdaq_symbol("EVFTC", "Eaton Vance NextShares") is False
    assert scanner.filter_nasdaq_symbol("XYZNT", "XYZ Senior Notes") is False
    assert scanner.filter_nasdaq_symbol("BARN", "Barclays ETN") is False
    assert scanner.filter_nasdaq_symbol("ABCDB", "ABC Debentures") is False


def test_fetch_nasdaq_clean_universe_cache_and_fallback():
    scanner._NASDAQ_UNIVERSE_CACHE.clear()

    nasdaq_txt = (
        "Symbol|Security Name|Market Category|Test Issue|Financial Status|Round Lot Size|ETF|NextShares\n"
        "AAPL|Apple Inc. - Common Stock|Q|N|N|100|N|N\n"
        "QQQ|Invesco QQQ Trust|G|N|N|100|Y|N\n"
        "ZTST|Nasdaq Test Issue|Q|Y|N|100|N|N\n"
        "EVFTC|Eaton Vance NextShares|G|N|N|100|N|Y\n"
        "SPACU|Apex SPAC Units|S|N|N|100|N|N\n"
        "File Creation Time: 120720261200|||||||\n"
    )
    other_txt = (
        "ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol\n"
        "BRK.B|Berkshire Hathaway Inc. Class B|N|BRK.B|N|100|N|BRK.B\n"
        "BAC$K|Bank of America Preferred|N|BACpK|N|100|N|BAC-K\n"
        "File Creation Time: 120720261200|||||||\n"
    )

    resp1 = MagicMock(text=nasdaq_txt)
    resp1.raise_for_status = MagicMock()
    resp2 = MagicMock(text=other_txt)
    resp2.raise_for_status = MagicMock()

    with patch("trading.scanner.requests.get", side_effect=[resp1, resp2]) as mock_get:
        res = scanner.fetch_nasdaq_clean_universe(timeout=2.0)
        assert res == ["AAPL", "BRK.B"]
        assert mock_get.call_count == 2

        # Cached call should not invoke requests.get again
        res_cached = scanner.fetch_nasdaq_clean_universe(timeout=2.0)
        assert res_cached == ["AAPL", "BRK.B"]
        assert mock_get.call_count == 2

    # Fallback on error
    scanner._NASDAQ_UNIVERSE_CACHE.clear()
    with patch("trading.scanner.requests.get", side_effect=requests.Timeout("timed out")):
        fallback = scanner.fetch_nasdaq_clean_universe(timeout=0.5)
        assert fallback == list(scanner.BROAD_WATCHLIST)


def _make_hist(closes: list[float], highs: list[float] | None = None) -> pd.DataFrame:
    n = len(closes)
    hi = highs if highs is not None else [c + 0.5 for c in closes]
    lo = [c - 0.5 for c in closes]
    return pd.DataFrame(
        {
            "Open": closes,
            "High": hi,
            "Low": lo,
            "Close": closes,
            "Volume": [1_000_000] * n,
        }
    )


def test_classify_daily_setup_and_fetch_stock_data():
    # 1. breakout_20d: flat 100s then closes at 105 > prior 20d high 100.5
    closes_bo = [100.0] * 20 + [105.0]
    assert scanner.classify_daily_setup(_make_hist(closes_bo)) == "breakout_20d"

    # 2. reclaim_ma20: downtrend below MA20 then reclaims MA20 without making 20d high
    closes_reclaim = [110.0] * 10 + [95.0] * 10 + [104.0]
    assert scanner.classify_daily_setup(_make_hist(closes_reclaim)) == "reclaim_ma20"

    # 3. bull_flag: >=8% impulse then tight shallow pullback above MA20
    closes_flag = [100.0] * 10 + [104.0, 108.0, 112.0, 116.0, 120.0, 122.0, 121.0, 120.5, 120.0, 119.8, 119.5]
    highs_flag = [c + 0.5 for c in closes_flag]
    assert scanner.classify_daily_setup(_make_hist(closes_flag, highs_flag)) == "bull_flag"

    # 4. oversold_bounce: steady selloff driving RSI low then small green bounce still below MA20
    closes_os = [120.0 - i * 1.5 for i in range(20)] + [93.0]
    assert scanner.classify_daily_setup(_make_hist(closes_os)) == "oversold_bounce"

    # 5. none: insufficient bars or flat chop
    assert scanner.classify_daily_setup(_make_hist([100.0] * 10)) == "none"
    assert scanner.classify_daily_setup(_make_hist([100.0] * 21)) == "none"

    # Verify _fetch_stock_data attaches daily_setup
    mock_ticker = MagicMock()
    mock_ticker.history.return_value = _make_hist(closes_bo)
    with patch("trading.scanner.yf.Ticker", return_value=mock_ticker):
        out = scanner._fetch_stock_data("AAPL")
    assert out["error"] is None
    assert out["daily_setup"] == "breakout_20d"
