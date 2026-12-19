"""Circular block-bootstrap confidence intervals for daily return series."""
from __future__ import annotations

import math
from typing import Callable, Sequence

import numpy as np


def _clean_returns(daily_returns: Sequence[float] | np.ndarray) -> np.ndarray:
    arr = np.asarray(daily_returns, dtype=float).ravel()
    if arr.size == 0:
        return arr
    return arr[np.isfinite(arr)]


def _annualized_sharpe(r: np.ndarray) -> float:
    if r.size < 2:
        return 0.0
    sd = float(np.std(r, ddof=1))
    if sd <= 1e-12 or not math.isfinite(sd):
        return 0.0
    return float(np.mean(r) / sd * math.sqrt(252.0))


def _cagr_pct(r: np.ndarray) -> float:
    if r.size == 0:
        return 0.0
    mult = float(np.prod(np.maximum(1.0 + r, 1e-9)))
    years = r.size / 252.0
    if years <= 0.0:
        return 0.0
    return float((mult ** (1.0 / years) - 1.0) * 100.0)


def _max_dd_pct(r: np.ndarray) -> float:
    if r.size == 0:
        return 0.0
    wealth = np.concatenate([[1.0], np.cumprod(np.maximum(1.0 + r, 1e-9))])
    peaks = np.maximum.accumulate(wealth)
    return float(np.min(wealth / peaks - 1.0) * 100.0)


def block_bootstrap_ci(
    daily_returns: Sequence[float] | np.ndarray,
    metric_fn: Callable[[np.ndarray], float] | None = None,
    n_boot: int = 1000,
    block_size: int = 5,
    alpha: float = 0.05,
    seed: int = 42,
) -> dict:
    """Compute circular block-bootstrap confidence intervals for a return metric."""
    arr = _clean_returns(daily_returns)
    fn = _annualized_sharpe if metric_fn is None else metric_fn
    eff_boot = max(1, int(n_boot))
    eff_block = max(1, int(block_size))
    eff_alpha = min(max(float(alpha), 1e-6), 0.999999)

    n = int(arr.size)
    if n < 2:
        pt = float(fn(arr)) if n > 0 else 0.0
        if not math.isfinite(pt):
            pt = 0.0
        return {
            "point_estimate": pt,
            "ci_low": pt,
            "ci_high": pt,
            "alpha": eff_alpha,
            "n_boot": eff_boot,
            "block_size": eff_block,
        }

    pt = float(fn(arr))
    if not math.isfinite(pt):
        pt = 0.0

    b = min(eff_block, n)
    rng = np.random.default_rng(int(seed))
    n_blocks = math.ceil(n / b)
    starts = rng.integers(0, n, size=(eff_boot, n_blocks))
    offsets = np.arange(b)
    idx = (starts[:, :, None] + offsets[None, None, :]).reshape(eff_boot, n_blocks * b)[:, :n] % n
    samples = arr[idx]

    boot_vals: list[float] = []
    for row in samples:
        val = float(fn(row))
        if math.isfinite(val):
            boot_vals.append(val)

    if not boot_vals:
        lo = hi = pt
    else:
        lo = float(np.percentile(boot_vals, 100.0 * (eff_alpha / 2.0)))
        hi = float(np.percentile(boot_vals, 100.0 * (1.0 - eff_alpha / 2.0)))

    return {
        "point_estimate": round(pt, 6),
        "ci_low": round(lo, 6),
        "ci_high": round(hi, 6),
        "alpha": eff_alpha,
        "n_boot": eff_boot,
        "block_size": eff_block,
    }


def summarize_return_cis(
    daily_returns: Sequence[float] | np.ndarray,
    n_boot: int = 1000,
    block_size: int = 5,
    seed: int = 42,
) -> dict:
    """Return block-bootstrap confidence intervals for Sharpe, CAGR %, and MaxDD %."""
    return {
        "sharpe": block_bootstrap_ci(
            daily_returns,
            metric_fn=_annualized_sharpe,
            n_boot=n_boot,
            block_size=block_size,
            seed=seed,
        ),
        "cagr_pct": block_bootstrap_ci(
            daily_returns,
            metric_fn=_cagr_pct,
            n_boot=n_boot,
            block_size=block_size,
            seed=seed,
        ),
        "max_dd_pct": block_bootstrap_ci(
            daily_returns,
            metric_fn=_max_dd_pct,
            n_boot=n_boot,
            block_size=block_size,
            seed=seed,
        ),
    }


def calculate_bootstrap_ci(*args, **kwargs) -> dict:
    """Backward-compatible alias for :func:`block_bootstrap_ci`."""
    return block_bootstrap_ci(*args, **kwargs)
