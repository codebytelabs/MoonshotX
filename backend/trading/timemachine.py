"""TimeMachine — Monte-Carlo slot-ratio path simulator & historical rule replayer."""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np

logger = logging.getLogger("moonshotx.timemachine")

_ET = ZoneInfo("America/New_York")
_N_SLOTS = 78
_MIN_BARS_PER_SESSION = 75
_MIN_SESSIONS = 20

# Per-day bar cache: {(ticker, et_date_iso): list[dict]}
_DAY_BARS_CACHE: dict[tuple[str, str], list[dict]] = {}


@dataclass
class TimeMachineResult:
    ok: bool
    passed: bool
    ticker: str
    direction: str
    n_sessions: int
    n_replays: int
    target_prob: float
    stop_prob: float
    neither_prob: float
    target_share: float
    breakeven_share: float
    edge_pp: float
    expected_r: float
    p10_close: float
    p50_close: float
    p90_close: float
    hist_fires: int
    hist_wins: int
    hist_losses: int
    verdict: str
    reason: str
    latency_ms: int


def _parse_ts(val: Any) -> datetime | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
    if isinstance(val, (int, float)):
        v = float(val)
        if v > 1e14:
            v /= 1e9
        elif v > 1e11:
            v /= 1e3
        return datetime.fromtimestamp(v, tz=timezone.utc)
    s = str(val).strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _extract_ohlc(bar: dict) -> tuple[float, float, float, float] | None:
    try:
        o = float(bar.get("o") if bar.get("o") is not None else bar["open"])
        h = float(bar.get("h") if bar.get("h") is not None else bar["high"])
        l = float(bar.get("l") if bar.get("l") is not None else bar["low"])
        c = float(bar.get("c") if bar.get("c") is not None else bar["close"])
    except (KeyError, TypeError, ValueError):
        return None
    if o <= 0.0 or h <= 0.0 or l <= 0.0 or c <= 0.0:
        return None
    return (o, h, l, c)


def _group_sessions(bars_60d: list[dict]) -> np.ndarray:
    """Group 5-min bars into full ET regular sessions (09:30-16:00) normalized to 78 slots."""
    by_day: dict[Any, list[tuple[int, datetime, tuple[float, float, float, float]]]] = {}

    for bar in bars_60d or []:
        dt = _parse_ts(bar.get("t") if bar.get("t") is not None else bar.get("timestamp"))
        if dt is None:
            continue
        ohlc = _extract_ohlc(bar)
        if ohlc is None:
            continue
        dt_et = dt.astimezone(_ET)
        mins = dt_et.hour * 60 + dt_et.minute
        if mins < 570 or mins >= 960:  # 09:30 <= t < 16:00 ET
            continue
        slot = (mins - 570) // 5
        if 0 <= slot < _N_SLOTS:
            by_day.setdefault(dt_et.date(), []).append((slot, dt_et, ohlc))

    sessions: list[np.ndarray] = []
    for day in sorted(by_day):
        items = by_day[day]
        if len(items) < _MIN_BARS_PER_SESSION:
            continue
        items.sort(key=lambda x: x[1])
        grid = np.zeros((_N_SLOTS, 4), dtype=np.float64)
        filled = np.zeros(_N_SLOTS, dtype=bool)
        for slot, _, ohlc in items:
            grid[slot] = ohlc
            filled[slot] = True

        if int(np.sum(filled)) < _MIN_BARS_PER_SESSION:
            continue

        # Normalize minor gaps (75-77 bars -> 78 slots) via forward-fill then back-fill
        first_idx = int(np.argmax(filled))
        if not filled[0]:
            first_open = grid[first_idx, 0]
            grid[:first_idx] = first_open
            filled[:first_idx] = True
        for s in range(1, _N_SLOTS):
            if not filled[s]:
                prev_close = grid[s - 1, 3]
                grid[s] = prev_close

        sessions.append(grid)

    if not sessions:
        return np.empty((0, _N_SLOTS, 4), dtype=np.float64)
    return np.stack(sessions, axis=0)


def _fail_open_result(
    ticker: str,
    direction: str,
    n_sessions: int,
    entry_price: float,
    breakeven_share: float,
    verdict: str,
    reason: str,
    t0: float,
) -> TimeMachineResult:
    return TimeMachineResult(
        ok=False,
        passed=True,
        ticker=ticker,
        direction=direction,
        n_sessions=n_sessions,
        n_replays=0,
        target_prob=0.0,
        stop_prob=0.0,
        neither_prob=0.0,
        target_share=0.0,
        breakeven_share=round(breakeven_share, 4),
        edge_pp=0.0,
        expected_r=0.0,
        p10_close=round(float(entry_price), 4),
        p50_close=round(float(entry_price), 4),
        p90_close=round(float(entry_price), 4),
        hist_fires=0,
        hist_wins=0,
        hist_losses=0,
        verdict=verdict,
        reason=reason,
        latency_ms=max(0, int(round((time.perf_counter() - t0) * 1000))),
    )


def run_timemachine(
    bars_60d: list[dict],
    direction: str,
    entry_price: float,
    stop_price: float,
    target_price: float,
    entry_slot: int = 9,
    flat_slot: int = 75,
    n_replays: int = 10000,
    window: int = 3,
    seed: int = 19,
    min_expected_r: float = 0.15,
    min_edge_pp: float = 0.05,
    ticker: str = "",
) -> TimeMachineResult:
    """Run vectorized slot-ratio Monte Carlo + historical session replay."""
    t0 = time.perf_counter()
    norm_dir = (direction or "long").strip().lower()
    if norm_dir == "buy":
        norm_dir = "long"
    elif norm_dir == "sell":
        norm_dir = "short"
    is_long = norm_dir != "short"
    norm_dir = "long" if is_long else "short"

    entry_price = float(entry_price)
    stop_price = float(stop_price)
    target_price = float(target_price)

    risk = (entry_price - stop_price) if is_long else (stop_price - entry_price)
    reward = (target_price - entry_price) if is_long else (entry_price - target_price)
    if entry_price <= 0.0 or risk <= 0.0 or reward <= 0.0:
        return _fail_open_result(
            ticker=ticker,
            direction=norm_dir,
            n_sessions=0,
            entry_price=entry_price,
            breakeven_share=0.5,
            verdict="invalid_geometry",
            reason=f"Invalid price geometry entry={entry_price} stop={stop_price} target={target_price}",
            t0=t0,
        )

    r_multiple = reward / risk
    breakeven_share = 1.0 / (1.0 + r_multiple)

    sessions = _group_sessions(bars_60d)
    n_sessions = int(sessions.shape[0])
    if n_sessions < _MIN_SESSIONS:
        return _fail_open_result(
            ticker=ticker,
            direction=norm_dir,
            n_sessions=n_sessions,
            entry_price=entry_price,
            breakeven_share=breakeven_share,
            verdict="insufficient_history",
            reason=f"Only {n_sessions} full sessions (< {_MIN_SESSIONS} required) — fail-open",
            t0=t0,
        )

    e_slot = max(0, min(_N_SLOTS - 2, int(entry_slot)))
    f_slot = max(e_slot + 1, min(_N_SLOTS - 1, int(flat_slot)))

    # Build slot ratio pools (o, h, l, c) / prev_close for slots 1..77 -> shape (78, S, 4)
    ratios = np.ones((_N_SLOTS, n_sessions, 4), dtype=np.float64)
    prev_close = sessions[:, :-1, 3]  # (S, 77)
    ratios[1:, :, :] = np.transpose(sessions[:, 1:, :] / prev_close[:, :, None], (1, 0, 2))

    rng = np.random.default_rng(seed)
    sim_close = np.full(n_replays, entry_price, dtype=np.float64)
    status = np.zeros(n_replays, dtype=np.int8)  # 0=active, 1=target, -1=stop
    active = np.ones(n_replays, dtype=bool)

    for slot in range(e_slot + 1, f_slot + 1):
        sampled_slots = np.clip(slot + rng.integers(-window, window + 1, size=n_replays), 1, 77)
        sess_idx = rng.integers(0, n_sessions, size=n_replays)
        step = ratios[sampled_slots, sess_idx]  # (n_replays, 4): o, h, l, c

        bar_high = sim_close * step[:, 1]
        bar_low = sim_close * step[:, 2]
        bar_close = sim_close * step[:, 3]

        # Conservative stop-before-target check on ambiguous bars
        if is_long:
            hit_stop = active & (bar_low <= stop_price)
            hit_target = active & (~hit_stop) & (bar_high >= target_price)
        else:
            hit_stop = active & (bar_high >= stop_price)
            hit_target = active & (~hit_stop) & (bar_low <= target_price)

        if np.any(hit_stop):
            status[hit_stop] = -1
            active[hit_stop] = False
        if np.any(hit_target):
            status[hit_target] = 1
            active[hit_target] = False

        sim_close = bar_close

    target_hits = int(np.sum(status == 1))
    stop_hits = int(np.sum(status == -1))
    neither_hits = n_replays - target_hits - stop_hits

    target_prob = target_hits / n_replays
    stop_prob = stop_hits / n_replays
    neither_prob = neither_hits / n_replays
    target_share = target_hits / max(1, target_hits + stop_hits)
    edge_pp = target_share - breakeven_share

    path_r = np.empty(n_replays, dtype=np.float64)
    path_r[status == 1] = r_multiple
    path_r[status == -1] = -1.0
    if neither_hits > 0:
        neither_mask = status == 0
        if is_long:
            path_r[neither_mask] = (sim_close[neither_mask] - entry_price) / risk
        else:
            path_r[neither_mask] = (entry_price - sim_close[neither_mask]) / risk

    expected_r = float(np.mean(path_r))
    p10_close, p50_close, p90_close = [float(x) for x in np.percentile(sim_close, [10.0, 50.0, 90.0])]

    # Replay rule across prior full sessions
    hist_fires = n_sessions
    hist_wins = 0
    hist_losses = 0
    stop_mult = stop_price / entry_price
    target_mult = target_price / entry_price
    for i in range(n_sessions):
        h_entry = float(sessions[i, e_slot, 3])
        h_stop = h_entry * stop_mult
        h_target = h_entry * target_mult
        for s in range(e_slot + 1, f_slot + 1):
            hi = float(sessions[i, s, 1])
            lo = float(sessions[i, s, 2])
            if is_long:
                if lo <= h_stop:
                    hist_losses += 1
                    break
                if hi >= h_target:
                    hist_wins += 1
                    break
            else:
                if hi >= h_stop:
                    hist_losses += 1
                    break
                if lo <= h_target:
                    hist_wins += 1
                    break

    if min_expected_r <= 0.05 and (target_hits + stop_hits) < 0.20 * n_replays:
        # When most paths finish at EOD close before hitting fixed SL/TP, judge by positive win share & EV.
        eod_win_share = float(np.mean(path_r > 0.0))
        passed = bool((expected_r >= min_expected_r) and (eod_win_share > 0.50))
    else:
        passed = bool((expected_r >= min_expected_r) and (edge_pp >= min_edge_pp))
    verdict = "pass" if passed else "reject"
    reason = (
        f"{verdict.upper()} expR={expected_r:+.3f} (min {min_expected_r:+.2f}), "
        f"edge={edge_pp:+.3f} (share={target_share:.3f} vs be={breakeven_share:.3f}), "
        f"sessions={n_sessions}, hist={hist_wins}W/{hist_losses}L/{hist_fires}"
    )

    return TimeMachineResult(
        ok=True,
        passed=passed,
        ticker=ticker,
        direction=norm_dir,
        n_sessions=n_sessions,
        n_replays=n_replays,
        target_prob=round(target_prob, 4),
        stop_prob=round(stop_prob, 4),
        neither_prob=round(neither_prob, 4),
        target_share=round(target_share, 4),
        breakeven_share=round(breakeven_share, 4),
        edge_pp=round(edge_pp, 4),
        expected_r=round(expected_r, 4),
        p10_close=round(p10_close, 4),
        p50_close=round(p50_close, 4),
        p90_close=round(p90_close, 4),
        hist_fires=hist_fires,
        hist_wins=hist_wins,
        hist_losses=hist_losses,
        verdict=verdict,
        reason=reason,
        latency_ms=max(0, int(round((time.perf_counter() - t0) * 1000))),
    )


def _sig_get(signal: Any, *keys: str, default: Any = None) -> Any:
    for k in keys:
        if isinstance(signal, dict):
            if k in signal and signal[k] is not None:
                return signal[k]
        else:
            val = getattr(signal, k, None)
            if val is not None:
                return val
    return default


async def evaluate_signal_timemachine(
    data_broker: Any,
    signal: Any,
    now_et: datetime | None = None,
    n_replays: int = 10000,
    min_expected_r: float | None = None,
    min_edge_pp: float | None = None,
) -> TimeMachineResult:
    """Fetch 60d 5-min bars (cached per ticker & ET day) and run TimeMachine gate."""
    t0 = time.perf_counter()
    ticker = str(_sig_get(signal, "ticker", "symbol", default="") or "").upper()
    direction = str(_sig_get(signal, "direction", "side", default="long") or "long").lower()
    entry_price = float(_sig_get(signal, "entry_price", "price", default=0.0) or 0.0)
    stop_price = float(_sig_get(signal, "stop_price", "stop_loss", default=0.0) or 0.0)
    target_price = float(_sig_get(signal, "target_price", "take_profit", default=0.0) or 0.0)

    if now_et is None:
        now_et_dt = datetime.now(_ET)
    elif now_et.tzinfo is None:
        now_et_dt = now_et.replace(tzinfo=_ET)
    else:
        now_et_dt = now_et.astimezone(_ET)

    mins = now_et_dt.hour * 60 + now_et_dt.minute
    default_slot = (mins - 570) // 5 if 570 <= mins < 945 else 9
    entry_slot = int(_sig_get(signal, "entry_slot", default=default_slot))

    if not ticker or data_broker is None:
        return _fail_open_result(
            ticker=ticker,
            direction=direction,
            n_sessions=0,
            entry_price=entry_price,
            breakeven_share=0.5,
            verdict="broker_unavailable",
            reason="Missing ticker or data_broker — fail-open",
            t0=t0,
        )

    cache_key = (ticker, now_et_dt.date().isoformat())
    bars_60d = _DAY_BARS_CACHE.get(cache_key)

    if bars_60d is None:
        start_iso = (now_et_dt - timedelta(days=90)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        end_iso = now_et_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            raw = await data_broker.get_market_bars_range([ticker], "5Min", start_iso, end_iso)
        except Exception as exc:
            logger.warning(f"[TimeMachine] get_market_bars_range failed for {ticker}: {exc} — fail-open")
            return _fail_open_result(
                ticker=ticker,
                direction=direction,
                n_sessions=0,
                entry_price=entry_price,
                breakeven_share=0.5,
                verdict="broker_error",
                reason=f"Broker error ({exc}) — fail-open",
                t0=t0,
            )

        if isinstance(raw, dict):
            bars_60d = raw.get(ticker) or []
        elif isinstance(raw, list):
            bars_60d = raw
        else:
            bars_60d = []

        if not bars_60d:
            return _fail_open_result(
                ticker=ticker,
                direction=direction,
                n_sessions=0,
                entry_price=entry_price,
                breakeven_share=0.5,
                verdict="no_bars",
                reason=f"No 5Min bars returned for {ticker} — fail-open",
                t0=t0,
            )
        _DAY_BARS_CACHE[cache_key] = bars_60d

    eff_min_r = (
        float(min_expected_r)
        if min_expected_r is not None
        else float(os.environ.get("TM_MIN_EXPECTED_R", "0.02") or "0.02")
    )
    eff_min_edge = (
        float(min_edge_pp)
        if min_edge_pp is not None
        else float(os.environ.get("TM_MIN_EDGE_PP", "0.0") or "0.0")
    )
    return run_timemachine(
        bars_60d=bars_60d,
        direction=direction,
        entry_price=entry_price,
        stop_price=stop_price,
        target_price=target_price,
        entry_slot=entry_slot,
        n_replays=n_replays,
        min_expected_r=eff_min_r,
        min_edge_pp=eff_min_edge,
        ticker=ticker,
    )
