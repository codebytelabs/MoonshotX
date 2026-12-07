"""Unit tests for research validation harness."""
import numpy as np
import pandas as pd

from research.engine_backtest import run_engine_backtest
from research.stats import deflated_sharpe
from research.walk_forward import simple_train_test_split


def test_engine_backtest_returns_metrics():
    n = 120
    rng = np.random.default_rng(0)
    prices = 100 * np.cumprod(1 + rng.normal(0.0005, 0.01, n))
    dates = pd.date_range("2024-01-01", periods=n, freq="B")
    px = pd.DataFrame({"SPY": prices}, index=dates)
    result = run_engine_backtest(px)
    assert "sharpe" in result
    assert "max_dd" in result
    assert "turnover" in result
    assert "total_return" in result
    assert isinstance(result["sharpe"], float)
    assert isinstance(result["total_return"], float)


def test_deflated_sharpe_bounded():
    dsr = deflated_sharpe(1.5, n_obs=252, n_trials=10)
    assert 0.0 <= dsr <= 1.0


def test_walk_forward_split_runs():
    n = 300
    rng = np.random.default_rng(1)
    prices = 100 * np.cumprod(1 + rng.normal(0.0003, 0.012, n))
    dates = pd.date_range("2023-01-01", periods=n, freq="B")
    px = pd.DataFrame({"AAPL": prices, "MSFT": prices * 1.01}, index=dates)
    result = simple_train_test_split(px, train_frac=0.7, n_trials=3)
    assert result["ok"] is True
    assert "out_of_sample" in result
    assert "deflated_sharpe" in result
