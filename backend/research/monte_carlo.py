"""Monte Carlo block-bootstrap return and drawdown simulator."""
from __future__ import annotations

import math
from typing import Sequence

import numpy as np

DEFAULT_HORIZONS: dict[str, int] = {"1M": 21, "3M": 63, "1Y": 252}


def _clean_returns(daily_returns: Sequence[float] | np.ndarray) -> np.ndarray:
    arr = np.asarray(daily_returns, dtype=float).ravel()
    if arr.size == 0:
        return arr
    return arr[np.isfinite(arr)]


def run_monte_carlo_simulation(
    daily_returns: Sequence[float] | np.ndarray,
    n_paths: int = 2000,
    block_size: int = 5,
    seed: int = 42,
    horizons: dict[str, int] | None = None,
) -> dict:
    """Simulate cumulative return cones and tail drawdowns via circular block bootstrap.

    Uses fixed-length circular block resampling (default ``block_size=5`` trading days)
    to preserve short-horizon volatility clustering and return autocorrelation.
    """
    h_map = dict(DEFAULT_HORIZONS if horizons is None else horizons)
    arr = _clean_returns(daily_returns)
    n_input = int(arr.size)
    eff_paths = max(0, int(n_paths))
    eff_block = max(1, int(block_size))

    if n_input == 0 or eff_paths == 0:
        return {
            "n_paths": eff_paths,
            "block_size": eff_block,
            "seed": int(seed),
            "n_input_days": n_input,
            "horizons": {
                key: {
                    "days": int(days),
                    "p5_pct": 0.0,
                    "p25_pct": 0.0,
                    "p50_pct": 0.0,
                    "p75_pct": 0.0,
                    "p95_pct": 0.0,
                    "prob_positive": 0.0,
                }
                for key, days in h_map.items()
            },
            "dd95_pct": 0.0,
            "dd50_pct": 0.0,
            "dd99_pct": 0.0,
        }

    dd_days = max(1, int(h_map.get("1Y", 252)))
    max_days = max([dd_days, *(max(1, int(d)) for d in h_map.values())])
    b = min(eff_block, n_input)

    rng = np.random.default_rng(int(seed))
    n_blocks = math.ceil(max_days / b)
    starts = rng.integers(0, n_input, size=(eff_paths, n_blocks))
    offsets = np.arange(b)
    idx = (
        (starts[:, :, None] + offsets[None, None, :]).reshape(eff_paths, n_blocks * b)[:, :max_days]
        % n_input
    )

    sim_rets = np.clip(arr[idx], -0.999999, None)
    wealth = np.cumprod(1.0 + sim_rets, axis=1)

    horizons_out: dict[str, dict] = {}
    for key, days in h_map.items():
        d = int(days)
        if d <= 0:
            horizons_out[key] = {
                "days": d,
                "p5_pct": 0.0,
                "p25_pct": 0.0,
                "p50_pct": 0.0,
                "p75_pct": 0.0,
                "p95_pct": 0.0,
                "prob_positive": 0.0,
            }
            continue
        h_ret = (wealth[:, d - 1] - 1.0) * 100.0
        p5, p25, p50, p75, p95 = np.percentile(h_ret, [5, 25, 50, 75, 95])
        horizons_out[key] = {
            "days": d,
            "p5_pct": round(float(p5), 4),
            "p25_pct": round(float(p25), 4),
            "p50_pct": round(float(p50), 4),
            "p75_pct": round(float(p75), 4),
            "p95_pct": round(float(p95), 4),
            "prob_positive": round(float(np.mean(h_ret > 0.0)), 4),
        }

    path_wealth = np.concatenate([np.ones((eff_paths, 1)), wealth[:, :dd_days]], axis=1)
    peaks = np.maximum.accumulate(path_wealth, axis=1)
    max_dds = np.min((path_wealth / peaks - 1.0) * 100.0, axis=1)
    dd99, dd95, dd50 = np.percentile(max_dds, [1, 5, 50])

    return {
        "n_paths": eff_paths,
        "block_size": eff_block,
        "seed": int(seed),
        "n_input_days": n_input,
        "horizons": horizons_out,
        "dd95_pct": round(float(dd95), 4),
        "dd50_pct": round(float(dd50), 4),
        "dd99_pct": round(float(dd99), 4),
    }
