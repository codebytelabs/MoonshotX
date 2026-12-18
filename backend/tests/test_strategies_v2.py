"""Tests for MoonshotX-Pulse v2.0 5 Strategy Pods + ShortBreakdown + RegimeEngineUS."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from trading.regime_engine import REGIME_WEIGHTS_US, RegimeEngineUS
from trading.strategies.base import StrategySignal
from trading.strategies.breakout import BreakoutStrategy, _atr_wilder, _wilder_rsi_series
from trading.strategies.earnings_drift import EarningsDriftStrategy
from trading.strategies.mean_reversion import MeanReversionStrategy
from trading.strategies.mechanical import find_mechanical_signal
from trading.strategies.momentum import MomentumStrategy
from trading.strategies.short_breakdown import ShortBreakdownStrategy
from trading.strategies.vwap_reclaim import VwapReclaimStrategy

_ET = ZoneInfo("America/New_York")


@pytest.fixture(autouse=True)
def _hermetic_regime_weights(monkeypatch):
    monkeypatch.delenv("REGIME_WEIGHT_OVERRIDES_JSON", raising=False)


class _FakeBroker:
    def __init__(self, bars: list[dict]):
        self._bars = bars

    async def get_bars(self, ticker: str, timeframe: str = "5Min", limit: int = 78):
        return self._bars


def _make_bar(day: datetime, hour: int, minute: int, o: float, h: float, l: float, c: float, v: float) -> dict:
    ts = datetime(day.year, day.month, day.day, hour, minute, tzinfo=_ET)
    return {"t": ts.isoformat(), "o": o, "h": h, "l": l, "c": c, "v": v}


def _make_series(start_dt: datetime, specs: list[tuple[float, float, float, float, float]]) -> list[dict]:
    bars = []
    cur = start_dt
    for o, h, l, c, v in specs:
        bars.append({"t": cur.isoformat(), "o": o, "h": h, "l": l, "c": c, "v": v})
        cur = cur + timedelta(minutes=5)
    return bars


# ---------------------------------------------------------------------------
# 1. BreakoutStrategy (15-min ORB, ZoneInfo ET, RVOL, or_mid/ATR stop)
# ---------------------------------------------------------------------------

def test_breakout_15m_orb_est_and_edt():
    for month, day_num in [(1, 15), (7, 15)]:  # EST winter & EDT summer
        day = datetime(2026, month, day_num, 9, 30, tzinfo=_ET)
        bars = [
            _make_bar(day, 9, 30, 100.0, 100.6, 99.6, 100.2, 1000),
            _make_bar(day, 9, 35, 100.2, 100.8, 99.9, 100.5, 1200),
            _make_bar(day, 9, 40, 100.5, 101.0, 100.1, 100.7, 1100),
            # Fresh break above 101.0 with RVOL >= 1.5x (avg OR vol = 1100 -> >= 1650)
            _make_bar(day, 9, 45, 100.7, 102.2, 100.6, 102.0, 2200),
        ]
        sig = asyncio.run(BreakoutStrategy().analyze("AAPL", _FakeBroker(bars), {"price": 102.0, "atr": 1.0}))
        assert sig is not None
        assert sig.setup_type == "breakout"
        assert sig.direction == "long"
        # or_high=101.0, or_low=99.6 -> or_mid=100.3; entry-1.2*1.0=100.8 -> stop=max(100.3, 100.8)=100.8
        assert sig.stop_loss == 100.8
        assert sig.take_profit == round(102.0 + 2.0 * (102.0 - 100.8), 4)


def test_breakout_rvol_and_continuation_window():
    day = datetime(2026, 7, 15, 9, 30, tzinfo=_ET)
    or_bars = [
        _make_bar(day, 9, 30, 100.0, 100.5, 99.5, 100.2, 2000),
        _make_bar(day, 9, 35, 100.2, 100.8, 99.8, 100.4, 2000),
        _make_bar(day, 9, 40, 100.4, 101.0, 100.0, 100.8, 2000),
    ]
    # Low RVOL rejected
    low_vol = or_bars + [_make_bar(day, 9, 45, 100.8, 102.0, 100.7, 101.8, 2500)]
    assert asyncio.run(BreakoutStrategy().analyze("AAPL", _FakeBroker(low_vol))) is None

    # Continuation at 10:15 (45m <= 90m) above VWAP passes
    cont_bars = or_bars + [
        _make_bar(day, 9, 45, 100.8, 101.5, 100.7, 101.3, 3500),
        _make_bar(day, 10, 15, 101.3, 102.1, 101.2, 102.0, 3500),
    ]
    sig = asyncio.run(BreakoutStrategy().analyze("AAPL", _FakeBroker(cont_bars)))
    assert sig is not None and sig.stop_loss == 100.25  # or_mid = (101.0 + 99.5) / 2

    # Late continuation at 11:15 (105m > 90m) rejected
    late_bars = or_bars + [
        _make_bar(day, 9, 45, 100.8, 101.5, 100.7, 101.3, 3500),
        _make_bar(day, 11, 15, 101.3, 102.1, 101.2, 102.0, 3500),
    ]
    assert asyncio.run(BreakoutStrategy().analyze("AAPL", _FakeBroker(late_bars))) is None


# ---------------------------------------------------------------------------
# 2. VwapReclaimStrategy (now_et window, EMA9>=EMA20*0.999, min risk)
# ---------------------------------------------------------------------------

def test_vwap_reclaim_window_and_ema_guard():
    start = datetime(2026, 7, 15, 9, 30, tzinfo=_ET)
    # 21 rising bars with a brief dip below VWAP on bar -2 then green reclaim on bar -1
    specs = []
    p = 100.0
    for i in range(18):
        p += 0.15
        specs.append((p - 0.1, p + 0.1, p - 0.2, p, 1000.0))
    # Dip below VWAP (~101.4) then reclaim
    specs.append((102.5, 102.6, 100.6, 100.8, 1200.0))
    specs.append((100.8, 101.1, 100.5, 100.9, 1200.0))
    specs.append((100.9, 102.2, 100.8, 102.1, 1800.0))
    bars = _make_series(start, specs)

    strat = VwapReclaimStrategy()
    # Outside window -> None
    assert asyncio.run(strat.analyze("MSFT", _FakeBroker(bars), now_et=datetime(2026, 7, 15, 9, 55, tzinfo=_ET))) is None
    assert asyncio.run(strat.analyze("MSFT", _FakeBroker(bars), now_et=datetime(2026, 7, 15, 14, 31, tzinfo=_ET))) is None

    # Inside window -> signal
    sig = asyncio.run(strat.analyze("MSFT", _FakeBroker(bars), now_et=datetime(2026, 7, 15, 11, 15, tzinfo=_ET)))
    assert sig is not None
    assert sig.setup_type == "pullback"
    assert sig.direction == "long"
    assert sig.entry_price - sig.stop_loss >= 0.0005 * sig.entry_price

    # Strong downtrend where EMA9 < EMA20 * 0.999 -> rejected
    down_specs = []
    dp = 120.0
    for _ in range(19):
        dp -= 0.7
        down_specs.append((dp + 0.2, dp + 0.3, dp - 0.2, dp, 1000.0))
    # Tiny bounce below VWAP then above last close? Even if above VWAP, EMA9 < EMA20*0.999 rejects
    down_specs.append((dp, dp + 0.1, dp - 0.5, dp - 0.2, 1000.0))
    down_specs.append((dp - 0.2, dp + 0.5, dp - 0.3, dp + 0.4, 1500.0))
    down_bars = _make_series(start, down_specs)
    assert asyncio.run(strat.analyze("MSFT", _FakeBroker(down_bars), now_et=datetime(2026, 7, 15, 11, 15, tzinfo=_ET))) is None


# ---------------------------------------------------------------------------
# 3. MomentumStrategy
# ---------------------------------------------------------------------------

def _momentum_bars(last_vol: float = 2200.0, overheat: bool = False) -> list[dict]:
    start = datetime(2026, 7, 15, 9, 30, tzinfo=_ET)
    specs = []
    p = 100.0
    for i in range(25):
        if overheat:
            delta = 0.6
        else:
            # 2 up bars, 1 pullback so Wilder RSI stays in [45, 70] while trend stays up
            delta = -0.58 if i % 3 == 2 else 0.55
        o = p
        c = p + delta
        h = max(o, c) + 0.25
        l = min(o, c) - 0.20
        v = last_vol if i == 24 else 1100.0
        specs.append((o, h, l, c, v))
        p = c
    return _make_series(start, specs)


def test_momentum_pod_signals_and_filters():
    strat = MomentumStrategy()
    # Too few bars
    assert asyncio.run(strat.analyze("NVDA", _FakeBroker(_momentum_bars()[:21]))) is None

    # Valid momentum setup
    bars = _momentum_bars(last_vol=2200.0, overheat=False)
    rsi = _wilder_rsi_series([b["c"] for b in bars], 14)[-1]
    assert 45.0 <= rsi <= 70.0
    sig = asyncio.run(strat.analyze("NVDA", _FakeBroker(bars)))
    assert sig is not None
    assert sig.setup_type == "momentum"
    assert sig.direction == "long"
    atr_5m = _atr_wilder(bars, 14)
    expected_stop = round(bars[-1]["c"] - 1.2 * atr_5m, 4)
    assert abs(sig.stop_loss - expected_stop) < 0.01
    assert abs(sig.take_profit - (sig.entry_price + 2.0 * (sig.entry_price - sig.stop_loss))) < 1e-3

    # Low volume rejected
    assert asyncio.run(strat.analyze("NVDA", _FakeBroker(_momentum_bars(last_vol=1100.0)))) is None

    # Overbought RSI (>70) rejected
    assert asyncio.run(strat.analyze("NVDA", _FakeBroker(_momentum_bars(last_vol=2500.0, overheat=True)))) is None


# ---------------------------------------------------------------------------
# 4. MeanReversionStrategy
# ---------------------------------------------------------------------------

def _mean_reversion_bars(green_bounce: bool = True, last_vol: float = 2500.0) -> list[dict]:
    start = datetime(2026, 7, 15, 9, 30, tzinfo=_ET)
    specs = []
    # High-volume anchor near 105 so session VWAP stays high and std stays tight
    specs.append((105.0, 105.5, 104.5, 105.0, 12000.0))
    p = 105.0
    for i in range(18):
        # Sharp selloff with tiny pauses so RSI drops < 28
        delta = -0.55 if i < 14 else -0.85
        o = p
        c = p + delta
        h = o + 0.15
        l = c - 0.25
        specs.append((o, h, l, c, 900.0))
        p = c
    # Bar 19: strong reversal candle pushing RSI > 32 from < 28
    if green_bounce:
        specs.append((p, p + 4.8, p - 0.3, p + 4.5, last_vol))
    else:
        specs.append((p + 0.2, p + 0.4, p - 0.5, p - 0.3, last_vol))
    return _make_series(start, specs)


def test_mean_reversion_pod():
    strat = MeanReversionStrategy()
    assert asyncio.run(strat.analyze("META", _FakeBroker(_mean_reversion_bars()[:19]))) is None

    bars = _mean_reversion_bars(green_bounce=True, last_vol=2500.0)
    rsis = _wilder_rsi_series([b["c"] for b in bars], 14)
    assert any(r < 28.0 for r in rsis[-3:]) and rsis[-1] > 32.0

    sig = asyncio.run(strat.analyze("META", _FakeBroker(bars)))
    assert sig is not None
    assert sig.setup_type == "mean_reversion"
    assert sig.direction == "long"
    assert sig.stop_loss < sig.entry_price
    assert sig.take_profit >= sig.entry_price + 1.2 * (sig.entry_price - sig.stop_loss) - 1e-3

    # Red candle rejected
    assert asyncio.run(strat.analyze("META", _FakeBroker(_mean_reversion_bars(green_bounce=False)))) is None
    # Low volume rejected
    assert asyncio.run(strat.analyze("META", _FakeBroker(_mean_reversion_bars(last_vol=900.0)))) is None


# ---------------------------------------------------------------------------
# 5. EarningsDriftStrategy
# ---------------------------------------------------------------------------

def test_earnings_drift_pod():
    day = datetime(2026, 7, 15, 9, 30, tzinfo=_ET)
    bars = [
        _make_bar(day, 9, 30, 103.0, 103.5, 102.2, 103.2, 2000),
        _make_bar(day, 9, 35, 103.2, 104.0, 102.8, 103.8, 1800),
        _make_bar(day, 9, 40, 103.8, 104.4, 103.4, 104.2, 1900),
        _make_bar(day, 9, 55, 104.2, 105.0, 104.0, 104.8, 2200),
    ]
    strat = EarningsDriftStrategy()

    # No catalyst -> None
    assert asyncio.run(strat.analyze("NFLX", _FakeBroker(bars), {"prev_close": 100.0})) is None
    # Gap < 2% -> None
    assert asyncio.run(strat.analyze("NFLX", _FakeBroker(bars), {"pead_catalyst": True, "prev_close": 101.5})) is None
    # Before 09:50 ET -> None
    early_bars = bars[:3] + [_make_bar(day, 9, 45, 104.2, 104.6, 104.0, 104.5, 1700)]
    assert asyncio.run(strat.analyze("NFLX", _FakeBroker(early_bars), {"earnings_beat": True, "prev_close": 100.0})) is None

    # Valid PEAD drift
    sig = asyncio.run(strat.analyze("NFLX", _FakeBroker(bars), {"pead_catalyst": True, "prev_close": 100.0}))
    assert sig is not None
    assert sig.setup_type == "earnings_drift"
    assert sig.direction == "long"
    assert sig.stop_loss == 102.2  # or_low
    assert sig.take_profit == round(104.8 + 2.0 * (104.8 - 102.2), 4)


# ---------------------------------------------------------------------------
# 6. ShortBreakdownStrategy
# ---------------------------------------------------------------------------

def test_short_breakdown_pod_both_triggers_and_vix_gate():
    day = datetime(2026, 7, 15, 9, 30, tzinfo=_ET)
    or_bars = [
        _make_bar(day, 9, 30, 100.0, 100.6, 99.6, 100.1, 1000),
        _make_bar(day, 9, 35, 100.1, 100.5, 99.5, 99.8, 1100),
        _make_bar(day, 9, 40, 99.8, 100.2, 99.4, 99.6, 900),
    ]
    # Trigger (a): 15m OR breakdown (or_low=99.4, or_mid=100.0, RVOL>=1.5x, close<VWAP)
    bd_bars = or_bars + [_make_bar(day, 9, 45, 99.5, 99.6, 98.2, 98.4, 2200)]

    strat = ShortBreakdownStrategy()
    # VIX >= 35 rejected
    assert asyncio.run(strat.analyze("TSLA", _FakeBroker(bd_bars), {"vix": 35.0})) is None

    sig = asyncio.run(strat.analyze("TSLA", _FakeBroker(bd_bars), {"vix": 22.0}))
    assert sig is not None
    assert sig.setup_type == "short_breakdown"
    assert sig.direction == "short"
    assert sig.stop_loss > sig.entry_price
    risk = sig.stop_loss - sig.entry_price
    assert risk >= 0.0005 * sig.entry_price
    assert abs(sig.take_profit - (sig.entry_price - 1.8 * risk)) < 1e-3

    # Trigger (b): Failed VWAP Rejection (prev closed > VWAP, current red bar closes < VWAP)
    rej_bars = [
        _make_bar(day, 10, 0, 100.0, 100.4, 99.8, 100.2, 1000),
        _make_bar(day, 10, 5, 100.2, 100.8, 100.1, 100.7, 1000),
        _make_bar(day, 10, 10, 100.7, 100.9, 100.3, 100.6, 1000),
        _make_bar(day, 10, 15, 100.5, 100.6, 99.2, 99.3, 1200),
    ]
    sig_rej = asyncio.run(strat.analyze("TSLA", _FakeBroker(rej_bars), {"vix": 24.0}))
    assert sig_rej is not None
    assert sig_rej.direction == "short"
    assert sig_rej.stop_loss > sig_rej.entry_price


# ---------------------------------------------------------------------------
# 7. RegimeEngineUS routing across all 6 regimes + mechanical.py
# ---------------------------------------------------------------------------

def test_regime_weights_us_exact():
    assert set(REGIME_WEIGHTS_US.keys()) == {"bull", "neutral", "choppy", "fear", "bear_mode", "extreme_fear"}
    assert REGIME_WEIGHTS_US["bull"] == {"breakout": 0.45, "momentum": 0.35, "earnings_drift": 0.20}
    assert REGIME_WEIGHTS_US["neutral"] == {"breakout": 0.25, "vwap_reclaim": 0.25, "mean_reversion": 0.30, "earnings_drift": 0.20}
    assert REGIME_WEIGHTS_US["choppy"] == {"mean_reversion": 0.65, "earnings_drift": 0.20, "short_breakdown": 0.15}
    assert REGIME_WEIGHTS_US["fear"] == {"mean_reversion": 0.45, "short_breakdown": 0.45, "earnings_drift": 0.10}
    assert REGIME_WEIGHTS_US["bear_mode"] == {"short_breakdown": 0.80, "mean_reversion": 0.20}
    assert REGIME_WEIGHTS_US["extreme_fear"] == {}


class _StubPod:
    def __init__(self, sig: StrategySignal | None):
        self._sig = sig

    async def analyze(self, ticker, data_broker, md=None):
        return self._sig


def _sig(setup: str, direction: str, conf: float) -> StrategySignal:
    stop = 98.0 if direction == "long" else 102.0
    tp = 104.0 if direction == "long" else 96.4
    return StrategySignal("SPY", direction, setup, 100.0, stop, tp, 75, conf)


def test_regime_engine_routing_all_6_regimes():
    engine = RegimeEngineUS()
    engine.pods = {
        "breakout": _StubPod(_sig("breakout", "long", 0.80)),
        "vwap_reclaim": _StubPod(_sig("pullback", "long", 0.90)),
        "momentum": _StubPod(_sig("momentum", "long", 0.85)),
        "mean_reversion": _StubPod(_sig("mean_reversion", "long", 0.80)),
        "earnings_drift": _StubPod(_sig("earnings_drift", "long", 0.82)),
        "short_breakdown": _StubPod(_sig("short_breakdown", "short", 0.78)),
    }

    # bull: breakout 0.80*0.45=0.36 > momentum 0.85*0.35=0.2975 > earnings 0.82*0.20=0.164
    assert asyncio.run(engine.scan_all("SPY", None, {}, "bull")).setup_type == "breakout"
    # neutral: mean_reversion 0.80*0.30=0.24 > vwap 0.90*0.25=0.225 > breakout 0.20
    assert asyncio.run(engine.scan_all("SPY", None, {}, "neutral")).setup_type == "mean_reversion"
    # choppy: mean_reversion 0.80*0.65=0.52 wins
    assert asyncio.run(engine.scan_all("SPY", None, {}, "choppy")).setup_type == "mean_reversion"
    # fear: mean_reversion 0.80*0.45=0.36 > short_breakdown 0.78*0.45=0.351
    assert asyncio.run(engine.scan_all("SPY", None, {}, "fear")).setup_type == "mean_reversion"
    # bear_mode: short_breakdown 0.78*0.80=0.624 > mean_reversion 0.80*0.20=0.16
    assert asyncio.run(engine.scan_all("SPY", None, {}, "bear_mode")).setup_type == "short_breakdown"
    # extreme_fear: blocked -> None
    assert asyncio.run(engine.scan_all("SPY", None, {}, "extreme_fear")) is None


def test_mechanical_delegates_to_regime_engine_us():
    day = datetime(2026, 7, 15, 9, 30, tzinfo=_ET)
    bars = [
        _make_bar(day, 9, 30, 100.0, 100.5, 99.5, 100.2, 1000),
        _make_bar(day, 9, 35, 100.2, 100.7, 99.8, 100.4, 1000),
        _make_bar(day, 9, 40, 100.4, 100.9, 100.0, 100.6, 1000),
        _make_bar(day, 9, 45, 100.6, 102.0, 100.5, 101.9, 2500),
    ]
    sig_bull = asyncio.run(find_mechanical_signal("AAPL", _FakeBroker(bars), {"price": 101.9, "atr": 1.0}, "bull"))
    assert sig_bull is not None and sig_bull.setup_type == "breakout"
    assert asyncio.run(find_mechanical_signal("AAPL", _FakeBroker(bars), {"price": 101.9, "atr": 1.0}, "extreme_fear")) is None
