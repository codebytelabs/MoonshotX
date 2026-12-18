"""Offline unit tests for Wave-1 Package 2: Smart-Buzz Trap Guard & Scanner v2."""
from __future__ import annotations

import sys
import types
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest
import requests

from trading import buzz, morning_brief, scanner


@pytest.fixture(autouse=True)
def _reset_caches():
    buzz._BUZZ_CACHE.clear()
    buzz._NEWS_VELOCITY_CACHE.clear()
    scanner._SPY_BENCHMARK_CACHE.clear()
    scanner._SCORE_CACHE.clear()
    yield
    buzz._BUZZ_CACHE.clear()
    buzz._NEWS_VELOCITY_CACHE.clear()
    scanner._SPY_BENCHMARK_CACHE.clear()
    scanner._SCORE_CACHE.clear()


@pytest.mark.asyncio
async def test_apewisdom_refresh_cache_and_ttl():
    payload = {
        "count": 4,
        "results": [
            {
                "rank": 1,
                "ticker": "NVDA",
                "mentions": 600,
                "upvotes": 3200,
                "mentions_24h_ago": 150,
            },
            {
                "rank": 2,
                "ticker": "GME",
                "mentions": 240,
                "upvotes": 900,
                "mentions_24h_ago": 80,
            },
            {
                "rank": 12,
                "ticker": "AAPL",
                "mentions": 15,
                "upvotes": 40,
                "mentions_24h_ago": 15,
            },
            {
                "rank": 25,
                "ticker": "MSFT",
                "mentions": 6,
                "upvotes": 12,
                "mentions_24h_ago": 12,
            },
        ],
    }
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json.return_value = payload

    with patch("trading.buzz.requests.get", return_value=resp) as mock_get:
        data = await buzz.refresh_buzz_cache(tickers=["NVDA", "PLTR"])
        assert mock_get.call_count == 1
        assert "NVDA" in data
        assert data["NVDA"]["mentions"] == 600
        assert data["NVDA"]["rank"] == 1
        assert data["NVDA"]["upvotes"] == 3200
        assert data["NVDA"]["mentions_24h_ago"] == 150
        assert data["NVDA"]["mention_velocity"] == 4.0
        assert data["NVDA"]["buzz_z"] >= 2.5
        assert data["NVDA"]["buzz_tag"] == "viral"

        # Cache hit within 15m TTL does not refetch
        cached = await buzz.refresh_buzz_cache()
        assert mock_get.call_count == 1
        assert cached["NVDA"]["mentions"] == 600

        # force=True triggers fresh fetch
        await buzz.refresh_buzz_cache(force=True)
        assert mock_get.call_count == 2

    nvda = buzz.get_ticker_buzz("nvda")
    assert nvda["ticker"] == "NVDA"
    assert nvda["buzz_z"] >= 2.5
    assert nvda["rank"] == 1

    unknown = buzz.get_ticker_buzz("ZZZZ")
    assert unknown == {
        "ticker": "ZZZZ",
        "buzz_z": 0.0,
        "mentions": 0,
        "rank": None,
        "news_velocity": 0.0,
        "buzz_tag": "quiet",
    }

    top = buzz.get_top_buzz_tickers(limit=2)
    assert [t["ticker"] for t in top] == ["NVDA", "GME"]


@pytest.mark.asyncio
async def test_apewisdom_network_error_never_raises():
    with patch("trading.buzz.requests.get", side_effect=requests.Timeout("timed out")):
        res = await buzz.refresh_buzz_cache(force=True)
    assert res == {}


def test_get_news_velocity_7d_vs_30d():
    now = datetime.now(timezone.utc)
    items = [
        {"providerPublishTime": (now - timedelta(hours=6)).timestamp()},
        {"providerPublishTime": (now - timedelta(days=1)).timestamp()},
        {"content": {"pubDate": (now - timedelta(days=2)).isoformat()}},
        {"providerPublishTime": (now - timedelta(days=15)).timestamp()},
    ]
    mock_ticker = MagicMock()
    mock_ticker.news = items
    with patch("trading.buzz.yf.Ticker", return_value=mock_ticker):
        vel = buzz.get_news_velocity("NVDA")
    assert vel > 1.0  # 3 articles in 7d vs 4 in 30d -> 3/7 / (4/30) = 3.21


def test_apply_smart_buzz_gate_matrix():
    # LONG confirmed catalyst boost
    res_confirm = buzz.apply_smart_buzz_gate(
        buzz_z=1.8, has_catalyst=True, negative_8k=False, rsi=62.0, direction="LONG"
    )
    assert res_confirm["gate"] == "confirmed_catalyst"
    assert res_confirm["allow_entry"] is True
    assert res_confirm["score_delta"] == 0.06

    # LONG euphoria trap block (viral + no catalyst + overbought RSI >= 75)
    res_trap = buzz.apply_smart_buzz_gate(
        buzz_z=2.8, has_catalyst=False, negative_8k=False, rsi=78.5, direction="LONG"
    )
    assert res_trap["gate"] == "euphoria_trap"
    assert res_trap["allow_entry"] is False
    assert res_trap["score_delta"] == -0.12

    # LONG euphoria + negative 8-K block
    res_neg_long = buzz.apply_smart_buzz_gate(
        buzz_z=3.0, has_catalyst=True, negative_8k=True, rsi=55.0, direction="LONG"
    )
    assert res_neg_long["gate"] == "euphoria_negative_8k"
    assert res_neg_long["allow_entry"] is False
    assert res_neg_long["score_delta"] == -0.15

    # SHORT squeeze veto on viral ticker without negative 8-K
    res_sq = buzz.apply_smart_buzz_gate(
        buzz_z=2.7, has_catalyst=False, negative_8k=False, rsi=70.0, direction="SHORT"
    )
    assert res_sq["gate"] == "short_squeeze_veto"
    assert res_sq["allow_entry"] is False
    assert res_sq["score_delta"] == -0.20

    # SHORT allowed and boosted when backed by negative 8-K
    res_short_ok = buzz.apply_smart_buzz_gate(
        buzz_z=2.7, has_catalyst=True, negative_8k=True, rsi=45.0, direction="SHORT"
    )
    assert res_short_ok["gate"] == "negative_catalyst_confirm"
    assert res_short_ok["allow_entry"] is True
    assert res_short_ok["score_delta"] == 0.05

    # Neutral fallback
    res_neutral = buzz.apply_smart_buzz_gate(buzz_z=0.4, direction="LONG")
    assert res_neutral["gate"] == "neutral"
    assert res_neutral["allow_entry"] is True
    assert res_neutral["score_delta"] == 0.0


def _make_ohlcv(opens: list[float], closes: list[float], volume: float = 2_000_000.0) -> pd.DataFrame:
    highs = [max(o, c) + 0.5 for o, c in zip(opens, closes)]
    lows = [min(o, c) - 0.5 for o, c in zip(opens, closes)]
    return pd.DataFrame(
        {
            "Open": opens,
            "High": highs,
            "Low": lows,
            "Close": closes,
            "Volume": [volume] * len(closes),
        }
    )


def test_scanner_true_opening_gap_and_rs_vs_spy_cached():
    # Stock: prev_close=100.0, today open=104.0 (+4% opening gap), today close=101.0 (+1% close-to-close)
    stock_closes = [100.0] * 19 + [100.0, 101.0]
    stock_opens = [100.0] * 20 + [104.0]
    stock_hist = _make_ohlcv(stock_opens, stock_closes)

    # SPY: flat 200 -> 200, then -1% today (198.0), 5d return = -1%
    spy_closes = [200.0] * 20 + [198.0]
    spy_opens = [200.0] * 21
    spy_hist = _make_ohlcv(spy_opens, spy_closes)

    spy_calls = 0

    def fake_ticker(sym: str):
        nonlocal spy_calls
        m = MagicMock()
        if sym == "SPY":
            spy_calls += 1
            m.history.return_value = spy_hist
        else:
            m.history.return_value = stock_hist
        return m

    with patch("trading.scanner.yf.Ticker", side_effect=fake_ticker):
        out1 = scanner._fetch_stock_data("AAPL", regime="neutral")
        out2 = scanner._fetch_stock_data("MSFT", regime="neutral")

    assert out1["error"] is None
    assert out1["prev_close"] == 100.0
    assert out1["open_price"] == 104.0
    # True opening gap is +4.0% (NOT close-to-close +1.0%)
    assert out1["gap_pct"] == 4.0
    # Stock 1d return = +1.0%, SPY 1d return = -1.0% -> RS 1d = +2.00 pp
    assert out1["rs_vs_spy_1d"] == 2.0
    # Stock 5d return = (101 - 100)/100 = +1.0%, SPY 5d return = (198 - 200)/200 = -1.0% -> RS 5d = +2.00 pp
    assert out1["rs_vs_spy_5d"] == 2.0
    # SPY was fetched ONCE and cached for subsequent stock scans
    assert spy_calls == 1
    assert out2["rs_vs_spy_1d"] == 2.0


def test_scanner_spy_failure_fallback_and_catalyst_buzz_merge():
    stock_closes = [100.0 + i * 0.5 for i in range(21)]
    stock_hist = _make_ohlcv(stock_closes, stock_closes)

    buzz._BUZZ_CACHE["data"] = {
        "NVDA": {
            "ticker": "NVDA",
            "buzz_z": 2.1,
            "mentions": 120,
            "rank": 2,
            "news_velocity": 1.5,
            "buzz_tag": "elevated",
        }
    }
    buzz._BUZZ_CACHE["updated_at"] = datetime.now(timezone.utc)

    fake_catalysts = types.ModuleType("trading.catalysts")
    fake_catalysts.get_ticker_catalyst = lambda sym: (
        {
            "ticker": sym,
            "has_8k": True,
            "has_13d": False,
            "pead_catalyst": True,
            "negative_8k": False,
            "catalyst_tags": ["8-K", "PEAD"],
        }
        if sym == "NVDA"
        else {}
    )

    def fake_ticker(sym: str):
        m = MagicMock()
        if sym == "SPY":
            m.history.side_effect = RuntimeError("SPY unavailable")
        else:
            m.history.return_value = stock_hist
        return m

    with patch("trading.scanner.yf.Ticker", side_effect=fake_ticker):
        with patch.dict(sys.modules, {"trading.catalysts": fake_catalysts}):
            with_cat = scanner._fetch_stock_data("NVDA", regime="neutral")
        # Baseline without catalyst
        with patch.dict(sys.modules, {"trading.catalysts": None}):
            scanner._SPY_BENCHMARK_CACHE.clear()
            without_cat = scanner._fetch_stock_data("AAPL", regime="neutral")

    assert with_cat["error"] is None
    assert with_cat["rs_vs_spy_1d"] == 0.0
    assert with_cat["rs_vs_spy_5d"] == 0.0
    assert with_cat["has_8k"] is True
    assert with_cat["pead_catalyst"] is True
    assert with_cat["buzz_z"] == 2.1
    assert with_cat["buzz_tag"] == "elevated"
    assert round(with_cat["composite_score"] - without_cat["composite_score"], 3) == 0.08


@pytest.mark.asyncio
async def test_discover_universe_includes_liquid_catalyst_tickers():
    liquid_hist = _make_ohlcv([50.0] * 21, [51.0] * 21, volume=1_000_000.0)  # $51M/day
    illiquid_hist = _make_ohlcv([50.0] * 21, [51.0] * 21, volume=10_000.0)   # $0.51M/day

    fake_catalysts = types.ModuleType("trading.catalysts")
    fake_catalysts.get_all_cached_catalysts = lambda: {
        "CATOK": {"has_8k": True, "has_13d": False, "pead_catalyst": False},
        "CATLOW": {"has_13d": True, "has_8k": False, "pead_catalyst": False},
    }
    fake_catalysts.get_ticker_catalyst = lambda sym: (
        {"has_8k": True} if sym == "CATOK" else {"has_13d": True}
    )

    def fake_ticker(sym: str):
        m = MagicMock()
        m.history.return_value = illiquid_hist if sym == "CATLOW" else liquid_hist
        return m

    us = scanner.UniverseScanner(data_broker=None)
    with patch("trading.scanner.yf.Ticker", side_effect=fake_ticker), \
         patch.object(us, "_quick_scan_watchlist", new_callable=AsyncMock, return_value=[]), \
         patch.dict(sys.modules, {"trading.catalysts": fake_catalysts}):
        uni = await us._discover_universe(regime="neutral")

    assert "CATOK" in uni
    assert "CATLOW" not in uni
    assert us.get_discovery_stats()["from_sec_catalysts"] == 1


@pytest.mark.asyncio
async def test_morning_brief_intel_and_prompt_include_catalysts_and_buzz():
    buzz._BUZZ_CACHE["data"] = {
        "NVDA": {
            "ticker": "NVDA",
            "buzz_z": 2.95,
            "mentions": 410,
            "rank": 1,
            "news_velocity": 2.1,
            "buzz_tag": "viral",
        },
        "TSLA": {
            "ticker": "TSLA",
            "buzz_z": 1.60,
            "mentions": 150,
            "rank": 4,
            "news_velocity": 1.2,
            "buzz_tag": "elevated",
        },
    }
    buzz._BUZZ_CACHE["updated_at"] = datetime.now(timezone.utc)

    fake_catalysts = types.ModuleType("trading.catalysts")
    fake_catalysts.get_all_cached_catalysts = lambda: {
        "SMCI": {
            "has_8k": True,
            "negative_8k": True,
            "headline": "Item 4.02 Non-Reliance on Previously Issued Financial Statements",
        },
        "PLTR": {
            "pead_catalyst": True,
            "headline": "Beat EPS estimates by 22% with raised FY guidance",
        },
    }

    mock_broker = MagicMock()
    mock_broker.get_top_movers = AsyncMock(return_value=["NVDA", "PLTR"])

    with patch("trading.morning_brief._fetch_price", return_value=None), \
         patch("trading.morning_brief._fetch_news", return_value=["Futures edge higher"]), \
         patch.dict(sys.modules, {"trading.catalysts": fake_catalysts}):
        intel = await morning_brief.gather_overnight_intel(mock_broker)

    assert len(intel["sec_catalysts"]) == 2
    assert len(intel["social_buzz"]) == 2
    assert intel["social_buzz"][0]["ticker"] == "NVDA"

    prompt = morning_brief._build_brief_prompt(
        intel=intel,
        regime_data={"regime": "neutral", "vix": 16.2, "fear_greed_index": 58},
        watchlist=["NVDA", "PLTR", "SMCI"],
    )
    assert "SEC CATALYSTS (8-K / 13D / PEAD)" in prompt
    assert "SMCI [neg-8K]" in prompt
    assert "PLTR [PEAD]" in prompt
    assert "SOCIAL BUZZ VELOCITY" in prompt
    assert "NVDA: z=+2.95 | mentions=410 | rank=#1 | viral" in prompt
