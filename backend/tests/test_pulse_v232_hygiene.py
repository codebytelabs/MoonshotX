"""Unit tests for MoonshotX-Pulse v2.3.2 scanner & morning brief hygiene."""
from __future__ import annotations

import pytest

from trading.morning_brief import normalize_brief_doc, normalize_trading_stance
from trading.scanner import _is_tradeable_ticker, filter_nasdaq_symbol

_REJECTED_ETFS = [
    "NVDL", "NVDX", "NVDS", "NVDQ", "CONL", "MSTU", "MSTX", "MSTZ",
    "TSLT", "TSLZ", "AMDL", "AMDD", "AAPU", "AAPD", "MSFU", "GGLL",
    "METU", "PLTU", "ASTX", "IBIT", "FBTC", "ETHA", "ARKB", "GBTC", "ETHE",
]


@pytest.mark.parametrize("sym", ["NVDL", "IBIT", "MSTU", "CONL", "ASTX"])
def test_scanner_rejects_key_leveraged_and_crypto_etfs(sym: str):
    assert _is_tradeable_ticker(sym) is False
    assert _is_tradeable_ticker(sym.lower()) is False
    assert filter_nasdaq_symbol(sym) is False
    assert filter_nasdaq_symbol(sym.lower()) is False


def test_scanner_rejects_full_v232_etf_blocklist():
    for sym in _REJECTED_ETFS:
        assert _is_tradeable_ticker(sym) is False, f"_is_tradeable_ticker allowed {sym}"
        assert filter_nasdaq_symbol(sym) is False, f"filter_nasdaq_symbol allowed {sym}"


@pytest.mark.parametrize("sym", ["NVDA", "AMD", "TSLA", "COIN", "ASTS"])
def test_scanner_keeps_underlying_common_stocks(sym: str):
    assert _is_tradeable_ticker(sym) is True
    assert filter_nasdaq_symbol(sym) is True


def test_normalize_trading_stance_preserves_short_enums():
    for token in (
        "sit_out",
        "cautiously_neutral",
        "neutral",
        "normal",
        "bullish",
        "bearish",
        "defensive",
    ):
        assert normalize_trading_stance(token) == (token, None)


def test_normalize_trading_stance_collapses_dec24_cautiously_bullish_prose():
    dec24 = (
        "cautiously_bullish_into_the_open,_with_approximately_50_65%_gross_exposure_"
        "and_tight_stops_ahead_of_the_early_christmas_eve_close."
    )
    stance, detail = normalize_trading_stance(dec24)
    assert stance == "cautiously_bullish"
    assert detail == {"raw_stance": dec24}

    doc = normalize_brief_doc({"brief_date": "2026-12-24", "trading_stance": dec24})
    assert doc["trading_stance"] == "cautiously_bullish"
    assert doc["stance_detail"] == {"raw_stance": dec24}

    # Re-normalizing preserves stance_detail
    doc2 = normalize_brief_doc(doc)
    assert doc2["trading_stance"] == "cautiously_bullish"
    assert doc2["stance_detail"] == {"raw_stance": dec24}


def test_normalize_trading_stance_collapses_dec23_defensive_prose():
    dec23 = (
        "Defensive and selective into the open; reduce gross exposure, favor high-quality "
        "momentum leaders, and avoid chasing extended pre-market gaps."
    )
    stance, detail = normalize_trading_stance(dec23)
    assert stance == "defensive"
    assert detail == {"raw_stance": dec23}

    doc = normalize_brief_doc({
        "brief_date": "2026-12-23",
        "trading_stance": dec23,
    })
    assert doc["trading_stance"] == "defensive"
    assert doc["stance_detail"] == {"raw_stance": dec23}


def test_normalize_brief_doc_keeps_existing_stance_detail_dict():
    existing = {"bias": "defensive", "gross_cap_pct": 35}
    prose = "Selective and cautious posture across mega-cap tech, keeping stops tight."
    doc = normalize_brief_doc({
        "trading_stance": prose,
        "stance_detail": existing,
    })
    assert doc["trading_stance"] == "defensive"
    assert doc["stance_detail"] == existing


def test_normalize_trading_stance_detects_sit_out_in_prose():
    prose_sit = "Best to sit out this morning until volatility compresses after the print."
    assert normalize_trading_stance(prose_sit) == ("sit_out", {"raw_stance": prose_sit})

    prose_stand = "Stand down on new longs today; wait for clean post-event price discovery."
    assert normalize_trading_stance(prose_stand) == ("sit_out", {"raw_stance": prose_stand})

    prose_stay = "Stay out of intraday breakout entries ahead of FOMC."
    assert normalize_trading_stance(prose_stay) == ("sit_out", {"raw_stance": prose_stay})


def test_normalize_trading_stance_other_prose_buckets_and_dicts():
    assert normalize_trading_stance("Cautiously bearish tilt, favor defensive hedges.")[0] == "cautiously_bearish"
    assert normalize_trading_stance("Cautiously neutral stance pending breadth confirmation.")[0] == "cautiously_neutral"
    assert normalize_trading_stance("Risk-on tone with aggressive momentum follow-through.")[0] == "bullish"
    assert normalize_trading_stance("Risk-off tape with broad bearish breadth.")[0] == "bearish"
    assert normalize_trading_stance("Unclear direction ahead of rebalancing flows, wait and see.")[0] == "neutral"

    dict_prose = {"bias": "Cautiously bullish into the open, keep size around 50%.", "note": "xmas eve"}
    assert normalize_trading_stance(dict_prose) == ("cautiously_bullish", dict_prose)
