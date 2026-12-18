"""Offline unit tests for Intraday Catalyst & PEAD Engine (Wave-1 Package 1)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import httpx
import pandas as pd

from trading import catalysts, earnings
from trading.strategies.earnings_drift import EarningsDriftStrategy

_ET = ZoneInfo("America/New_York")


def _reset_caches():
    catalysts._CATALYST_CACHE.clear()
    catalysts._efts_last_refresh = None
    earnings._earnings_cache.clear()
    earnings._earnings_intel_cache.clear()


def _make_bar(day: datetime, hour: int, minute: int, o: float, h: float, l: float, c: float, v: float) -> dict:
    dt = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return {
        "t": dt.astimezone(timezone.utc).isoformat(),
        "o": o,
        "h": h,
        "l": l,
        "c": c,
        "v": v,
    }


class _FakeBroker:
    def __init__(self, bars):
        self._bars = bars

    async def get_bars(self, ticker: str, timeframe: str = "5Min", limit: int = 78):
        return self._bars


# ---------------------------------------------------------------------------
# 1. 8-K parsing & negative disclosure detection
# ---------------------------------------------------------------------------

def test_parse_8k_items_and_negative_detection():
    text = "Form 8-K Item 2.02 Results of Operations and Item 9.01 Exhibits; price $2.02; Item 2.02 repeated"
    assert catalysts.parse_8k_items(text) == ["2.02", "9.01"]
    assert catalysts.parse_8k_items("") == []

    assert catalysts.is_negative_8k_text("Company announces underwritten public offering of common stock") is True
    assert catalysts.is_negative_8k_text("Files shelf registration and lowers guidance for FY26") is True
    assert catalysts.is_negative_8k_text("CFO departure under Item 5.02") is True
    assert catalysts.is_negative_8k_text("Q2 EPS miss and material weakness identified") is True
    assert catalysts.is_negative_8k_text("Warning of delist or bankruptcy") is True
    assert catalysts.is_negative_8k_text("Routine disclosure", items=["5.02", "9.01"]) is True

    # Positive catalysts & non-matching substrings must NOT be flagged negative
    assert catalysts.is_negative_8k_text("Item 2.02 Beats Q4 estimates and raises guidance for mission-critical AI", items=["2.02"]) is False
    assert catalysts.is_negative_8k_text("Item 1.01 Definitive acquisition agreement", items=["1.01"]) is False


# ---------------------------------------------------------------------------
# 2. SEC EFTS refresh + SC 13D + 6h cache + offline fallback
# ---------------------------------------------------------------------------

def test_refresh_intraday_catalysts_sec_efts_and_cache(monkeypatch):
    _reset_caches()
    monkeypatch.setenv("SEC_USER_AGENT", "MoonshotX-Test/2.2 test@moonshotx.local")

    now = datetime.now(timezone.utc)
    yesterday = now - timedelta(days=1)

    efts_payload = {
        "hits": {
            "hits": [
                {
                    "_source": {
                        "form": "8-K",
                        "display_names": ["NVIDIA CORP (NVDA) (CIK 0001045810)"],
                        "items": ["2.02", "9.01"],
                        "file_description": "Q4 Earnings Beat and Raises Guidance",
                    }
                },
                {
                    "_source": {
                        "form": "SC 13D",
                        "display_names": [
                            "Elliott Investment Management L.P. (CIK 0001791786)",
                            "Southwest Airlines Co (LUV) (CIK 0000092380)",
                        ],
                        "file_description": "Activist stake disclosure",
                    }
                },
                {
                    "_source": {
                        "form": "8-K",
                        "tickers": ["XYZ"],
                        "items": ["5.02", "8.01"],
                        "file_description": "Underwritten public offering and CFO resignation",
                    }
                },
            ]
        }
    }

    captured_requests = []

    class _FakeResp:
        status_code = 200

        def json(self):
            return efts_payload

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            self.timeout = kwargs.get("timeout")
            self.headers = kwargs.get("headers") or {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, params=None):
            captured_requests.append({"url": url, "params": params, "timeout": self.timeout, "headers": self.headers})
            return _FakeResp()

    def _fake_yf_ticker(sym: str):
        m = MagicMock()
        if sym == "NVDA":
            m.calendar = {"Earnings Date": [yesterday.date()]}
            m.earnings_dates = pd.DataFrame(
                {"EPS Estimate": [1.00], "Reported EPS": [1.14], "Surprise(%)": [14.0]},
                index=pd.DatetimeIndex([yesterday]),
            )
        else:
            m.calendar = None
            m.earnings_dates = None
        return m

    with patch("trading.catalysts.httpx.AsyncClient", _FakeAsyncClient), \
         patch("trading.earnings.yf.Ticker", side_effect=_fake_yf_ticker):
        res = asyncio.run(catalysts.refresh_intraday_catalysts(["NVDA", "LUV", "XYZ"]))

    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert req["url"].startswith("https://efts.sec.gov/LATEST/search-index")
    assert req["params"]["forms"] == "8-K,SC 13D,SC 13D/A"
    assert req["timeout"] <= 8.0
    assert req["headers"]["User-Agent"] == "MoonshotX-Test/2.2 test@moonshotx.local"

    nvda = res["NVDA"]
    assert nvda["has_8k"] is True
    assert "2.02" in nvda["items_8k"]
    assert nvda["negative_8k"] is False
    assert nvda["pead_catalyst"] is True
    assert nvda["earnings_beat"] is True
    assert nvda["eps_surprise_pct"] == 14.0
    assert "PEAD" in nvda["catalyst_tags"]
    assert "8-K:2.02" in nvda["catalyst_tags"]

    luv = res["LUV"]
    assert luv["has_13d"] is True
    assert "Elliott" in luv["filer_13d"]
    assert "13D" in luv["catalyst_tags"]

    xyz = res["XYZ"]
    assert xyz["has_8k"] is True
    assert xyz["negative_8k"] is True
    assert "8-K:5.02" in xyz["catalyst_tags"]

    # Second call hits 6h cache -> zero additional HTTP calls
    with patch("trading.catalysts.httpx.AsyncClient", _FakeAsyncClient), \
         patch("trading.earnings.yf.Ticker", side_effect=_fake_yf_ticker):
        res_cached = asyncio.run(catalysts.refresh_intraday_catalysts(["NVDA", "LUV", "XYZ"]))
    assert len(captured_requests) == 1
    assert res_cached["NVDA"]["pead_catalyst"] is True

    # force=True refreshes again
    with patch("trading.catalysts.httpx.AsyncClient", _FakeAsyncClient), \
         patch("trading.earnings.yf.Ticker", side_effect=_fake_yf_ticker):
        asyncio.run(catalysts.refresh_intraday_catalysts(["NVDA"], force=True))
    assert len(captured_requests) == 2

    # Unseen ticker O(1) neutral lookup
    unseen = catalysts.get_ticker_catalyst("UNSEEN")
    assert unseen["ticker"] == "UNSEEN"
    assert unseen["has_8k"] is False
    assert unseen["has_13d"] is False
    assert unseen["pead_catalyst"] is False
    assert unseen["days_to_earnings"] == 99
    assert unseen["catalyst_tags"] == []

    all_cached = catalysts.get_all_cached_catalysts()
    assert "NVDA" in all_cached


def test_refresh_intraday_catalysts_offline_graceful_fallback():
    _reset_caches()

    class _FailingAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, params=None):
            raise httpx.ConnectError("offline")

    with patch("trading.catalysts.httpx.AsyncClient", _FailingAsyncClient), \
         patch("trading.earnings.yf.Ticker", side_effect=RuntimeError("offline")):
        res = asyncio.run(catalysts.refresh_intraday_catalysts(["AAPL"]))

    assert "AAPL" in res
    assert res["AAPL"]["has_8k"] is False
    assert res["AAPL"]["pead_catalyst"] is False
    assert res["AAPL"]["days_to_earnings"] == 99


# ---------------------------------------------------------------------------
# 3. Earnings blackout vs PEAD unlock logic
# ---------------------------------------------------------------------------

def test_earnings_blackout_blocks_pre_and_unlocks_post_beat():
    _reset_caches()
    now = datetime.now(timezone.utc)

    def _make_ticker_mock(days_offset: int, surprise: float | None):
        target_dt = now + timedelta(days=days_offset)
        m = MagicMock()
        m.calendar = {"Earnings Date": [target_dt.date()]}
        if surprise is not None:
            m.earnings_dates = pd.DataFrame(
                {"EPS Estimate": [1.0], "Reported EPS": [1.0 + surprise / 100.0], "Surprise(%)": [surprise]},
                index=pd.DatetimeIndex([target_dt]),
            )
        else:
            m.earnings_dates = pd.DataFrame(
                {"EPS Estimate": [1.0], "Reported EPS": [float("nan")], "Surprise(%)": [float("nan")]},
                index=pd.DatetimeIndex([target_dt]),
            )
        return m

    # Pre-earnings (+1d): MUST block
    with patch("trading.earnings.yf.Ticker", return_value=_make_ticker_mock(1, None)):
        blocked, reason = asyncio.run(earnings.is_in_blackout("PRE1"))
        days = asyncio.run(earnings.get_days_to_earnings("PRE1"))
    assert blocked is True
    assert "earnings in 1d" in reason
    assert days == 1

    # Day 0 with NO beat reported yet: MUST block
    with patch("trading.earnings.yf.Ticker", return_value=_make_ticker_mock(0, None)):
        blocked0, _ = asyncio.run(earnings.is_in_blackout("DAY0"))
    assert blocked0 is True

    # Post-earnings (-1d) with POSITIVE beat (+12.4%): MUST UNLOCK PEAD
    with patch("trading.earnings.yf.Ticker", return_value=_make_ticker_mock(-1, 12.4)):
        blocked_pead, reason_pead = asyncio.run(earnings.is_in_blackout("BEAT1"))
        status = asyncio.run(earnings.get_post_earnings_status("BEAT1"))
    assert blocked_pead is False
    assert reason_pead == "post_earnings_pead (beat +12.4%)"
    assert status["earnings_beat"] is True
    assert status["pead_catalyst"] is True
    assert status["eps_surprise_pct"] == 12.4

    # O(1) merge into catalysts.get_ticker_catalyst without hitting network
    cat = catalysts.get_ticker_catalyst("BEAT1")
    assert cat["pead_catalyst"] is True
    assert cat["earnings_beat"] is True
    assert cat["eps_surprise_pct"] == 12.4
    assert "PEAD" in cat["catalyst_tags"]

    # Post-earnings (-1d) with MISS (-6.5%): MUST stay blocked
    with patch("trading.earnings.yf.Ticker", return_value=_make_ticker_mock(-1, -6.5)):
        blocked_miss, _ = asyncio.run(earnings.is_in_blackout("MISS1"))
    assert blocked_miss is True

    # Clear (+15d): allowed
    with patch("trading.earnings.yf.Ticker", return_value=_make_ticker_mock(15, None)):
        blocked_far, reason_far = asyncio.run(earnings.is_in_blackout("FAR1"))
    assert blocked_far is False
    assert "earnings clear (15d away)" == reason_far

    # Unknown earnings -> 99
    with patch("trading.earnings.yf.Ticker", side_effect=RuntimeError("no data")):
        assert asyncio.run(earnings.get_days_to_earnings("NODATA")) == 99


# ---------------------------------------------------------------------------
# 4. EarningsDriftStrategy on unlocked PEAD ticker
# ---------------------------------------------------------------------------

def test_earnings_drift_triggers_on_unlocked_pead_and_surprise_tolerance():
    _reset_caches()
    now = datetime.now(timezone.utc)
    yesterday = now - timedelta(days=1)

    m = MagicMock()
    m.calendar = {"Earnings Date": [yesterday.date()]}
    m.earnings_dates = pd.DataFrame(
        {"EPS Estimate": [2.00], "Reported EPS": [2.25], "Surprise(%)": [12.5]},
        index=pd.DatetimeIndex([yesterday]),
    )

    with patch("trading.earnings.yf.Ticker", return_value=m):
        in_blackout, reason = asyncio.run(earnings.is_in_blackout("NVDA"))
    assert in_blackout is False
    assert "post_earnings_pead" in reason

    cat = catalysts.get_ticker_catalyst("NVDA")
    assert cat["pead_catalyst"] is True

    day = datetime(2026, 7, 15, 9, 30, tzinfo=_ET)
    # Gap = (101.7 - 100.0) / 100.0 = 1.7% (>= 1.5% tolerance when pead_catalyst & eps_surprise_pct >= 2.0)
    bars_17 = [
        _make_bar(day, 9, 30, 101.7, 102.2, 101.2, 102.0, 2000),
        _make_bar(day, 9, 35, 102.0, 102.6, 101.6, 102.4, 1800),
        _make_bar(day, 9, 40, 102.4, 102.9, 102.1, 102.7, 1900),
        _make_bar(day, 9, 55, 102.7, 103.4, 102.5, 103.2, 2200),
    ]
    strat = EarningsDriftStrategy()

    # Without eps_surprise_pct >= 2.0, 1.7% gap < 2.0% is rejected
    assert asyncio.run(strat.analyze("NVDA", _FakeBroker(bars_17), {"pead_catalyst": True, "prev_close": 100.0})) is None

    # With unlocked PEAD + eps_surprise_pct >= 2.0, 1.7% gap triggers cleanly
    md = {**cat, "prev_close": 100.0}
    sig = asyncio.run(strat.analyze("NVDA", _FakeBroker(bars_17), md))
    assert sig is not None
    assert sig.setup_type == "earnings_drift"
    assert sig.direction == "long"
    assert sig.confidence >= 0.72
