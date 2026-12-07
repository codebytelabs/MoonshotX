"""Minimal vectorized fund-engine backtest harness."""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

COST_BPS_ROUND_TRIP = 10  # 10 bps round-trip stub


def run_engine_backtest(
    prices: pd.DataFrame | dict[str, list[float]],
    weights_schedule: list[tuple[str, dict[str, float]]] | None = None,
    *,
    rebalance_freq: str = "ME",
    initial_capital: float = 100_000.0,
    cost_bps: float = COST_BPS_ROUND_TRIP,
) -> dict[str, Any]:
    """Run a simple monthly-rebalance backtest.

    Args:
        prices: DataFrame (index=dates, columns=tickers) or {ticker: [prices]}.
        weights_schedule: optional list of (date_str, weights) overrides.
        rebalance_freq: pandas offset alias for rebalance dates (default month-end).
        initial_capital: starting NAV.
        cost_bps: round-trip cost in basis points applied on rebalance turnover.

    Returns:
        dict with sharpe, max_dd, turnover, total_return, nav_series (list).
    """
    if isinstance(prices, dict):
        px = pd.DataFrame(prices)
    else:
        px = prices.copy()
    if px.empty or len(px) < 2:
        return {"sharpe": 0.0, "max_dd": 0.0, "turnover": 0.0, "total_return": 0.0, "nav_series": []}

    px = px.sort_index()
    rets = px.pct_change().fillna(0.0)
    dates = px.index

    # Default: equal-weight all columns, rebalance monthly
    tickers = list(px.columns)
    default_w = {t: 1.0 / len(tickers) for t in tickers}
    schedule_map: dict[str, dict[str, float]] = {}
    if weights_schedule:
        for d, w in weights_schedule:
            schedule_map[str(d)[:10]] = w

    rebalance_dates = set(pd.date_range(dates[0], dates[-1], freq=rebalance_freq).strftime("%Y-%m-%d"))
    current_w = default_w.copy()
    nav = initial_capital
    nav_hist: list[float] = [nav]
    daily_rets: list[float] = []
    turnover_sum = 0.0

    for i in range(1, len(dates)):
        d_str = str(dates[i])[:10]
        if d_str in schedule_map:
            new_w = schedule_map[d_str]
            turnover = sum(abs(new_w.get(t, 0) - current_w.get(t, 0)) for t in set(current_w) | set(new_w))
            turnover_sum += turnover
            nav *= 1.0 - (cost_bps / 10_000) * turnover
            current_w = {k: v for k, v in new_w.items() if k != "CASH"}
        elif d_str in rebalance_dates and not schedule_map:
            # implicit equal-weight refresh
            turnover = sum(abs(default_w.get(t, 0) - current_w.get(t, 0)) for t in tickers)
            turnover_sum += turnover
            nav *= 1.0 - (cost_bps / 10_000) * turnover
            current_w = default_w.copy()

        port_ret = sum(current_w.get(t, 0) * float(rets.iloc[i][t]) for t in tickers if t in rets.columns)
        nav *= 1.0 + port_ret
        daily_rets.append(port_ret)
        nav_hist.append(nav)

    if not daily_rets:
        return {"sharpe": 0.0, "max_dd": 0.0, "turnover": 0.0, "total_return": 0.0, "nav_series": nav_hist}

    dr = np.array(daily_rets)
    sharpe = float(dr.mean() / dr.std() * np.sqrt(252)) if dr.std() > 1e-12 else 0.0
    nav_arr = np.array(nav_hist)
    peak = np.maximum.accumulate(nav_arr)
    dd = (nav_arr - peak) / peak
    max_dd = float(dd.min())
    total_return = float(nav / initial_capital - 1.0)
    avg_turnover = turnover_sum / max(1, len(rebalance_dates))

    return {
        "sharpe": round(sharpe, 4),
        "max_dd": round(max_dd, 4),
        "turnover": round(avg_turnover, 4),
        "total_return": round(total_return, 4),
        "nav_series": [round(v, 2) for v in nav_hist[-30:]],
    }


def spy_buy_hold_sanity() -> dict[str, Any]:
    """Synthetic SPY-like uptrend sanity check — should show positive total return."""
    n = 252
    trend = np.linspace(100, 130, n) + np.random.default_rng(42).normal(0, 0.5, n)
    dates = pd.date_range("2024-01-01", periods=n, freq="B")
    px = pd.DataFrame({"SPY": trend}, index=dates)
    return run_engine_backtest(px)
