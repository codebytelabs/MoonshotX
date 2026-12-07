"""Walk-forward analysis helper for OOS validation."""
from __future__ import annotations

from typing import Any, Callable

import numpy as np
import pandas as pd

from .engine_backtest import run_engine_backtest
from .stats import deflated_sharpe


def run_walk_forward_analysis(
    prices: pd.DataFrame,
    *,
    train_days: int = 504,
    test_days: int = 63,
    step_days: int | None = None,
    n_trials: int = 1,
    strategy_fn: Callable[[pd.DataFrame], dict[str, float]] | None = None,
) -> dict[str, Any]:
    """Rolling train/test split returning out-of-sample metrics.

    Args:
        prices: price DataFrame indexed by date.
        train_days: in-sample window length (trading days).
        test_days: OOS window length.
        step_days: roll step (defaults to test_days).
        n_trials: number of strategy variants tested (for deflated Sharpe).
        strategy_fn: optional callable(train_prices) -> weights dict.

    Returns:
        OOS metrics dict with windows, mean_sharpe, deflated_sharpe, n_trials.
    """
    step = step_days or test_days
    px = prices.sort_index()
    n = len(px)
    if n < train_days + test_days:
        return {"ok": False, "error": "insufficient history", "n_trials": n_trials}

    windows: list[dict] = []
    oos_sharpes: list[float] = []
    oos_returns: list[float] = []

    start = 0
    while start + train_days + test_days <= n:
        train = px.iloc[start : start + train_days]
        test = px.iloc[start + train_days : start + train_days + test_days]
        if strategy_fn:
            weights = strategy_fn(train)
            schedule = [(str(test.index[0])[:10], weights)]
            result = run_engine_backtest(test, schedule)
        else:
            result = run_engine_backtest(test)
        windows.append({
            "train_start": str(train.index[0])[:10],
            "test_start": str(test.index[0])[:10],
            "test_end": str(test.index[-1])[:10],
            **{k: result[k] for k in ("sharpe", "max_dd", "total_return", "turnover")},
        })
        oos_sharpes.append(result["sharpe"])
        oos_returns.append(result["total_return"])
        start += step

    mean_sharpe = float(np.mean(oos_sharpes)) if oos_sharpes else 0.0
    dsr = deflated_sharpe(mean_sharpe, n_obs=len(oos_sharpes) * 63, n_trials=n_trials)

    return {
        "ok": True,
        "windows": len(windows),
        "oos_sharpe_mean": round(mean_sharpe, 4),
        "oos_return_mean": round(float(np.mean(oos_returns)) if oos_returns else 0.0, 4),
        "deflated_sharpe": round(dsr, 4),
        "n_trials": n_trials,
        "details": windows[:5],
    }


def simple_train_test_split(
    prices: pd.DataFrame,
    train_frac: float = 0.7,
    n_trials: int = 1,
) -> dict[str, Any]:
    """Simple single split train/test helper."""
    px = prices.sort_index()
    split = int(len(px) * train_frac)
    train, test = px.iloc[:split], px.iloc[split:]
    if len(test) < 5:
        return {"ok": False, "error": "test set too small"}
    is_result = run_engine_backtest(train)
    oos_result = run_engine_backtest(test)
    return {
        "ok": True,
        "in_sample": is_result,
        "out_of_sample": oos_result,
        "deflated_sharpe": deflated_sharpe(oos_result["sharpe"], n_obs=len(test), n_trials=n_trials),
        "n_trials": n_trials,
    }
