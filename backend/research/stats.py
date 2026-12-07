"""Statistical helpers for research validation."""
from __future__ import annotations

import math


def deflated_sharpe(
    sharpe: float,
    *,
    n_obs: int,
    n_trials: int = 1,
    skew: float = 0.0,
    kurtosis: float = 3.0,
) -> float:
    """Approximate deflated Sharpe ratio (Bailey & López de Prado style).

    Penalizes for multiple testing (n_trials) and finite sample length.
    Returns probabilistic Sharpe estimate in [0, 1] scale when n_obs > 1.
    """
    if n_obs <= 1 or sharpe == 0:
        return 0.0
    # Euler-Mascheroni approx for expected max Sharpe under null
    euler = 0.5772156649
    if n_trials > 1:
        expected_max = math.sqrt(2 * math.log(n_trials)) * (1 - euler / (2 * math.log(max(n_trials, 2))))
    else:
        expected_max = 0.0
    # Sharpe standard error adjustment for non-normal returns
    se = math.sqrt((1 + 0.5 * sharpe ** 2 - skew * sharpe + (kurtosis - 3) / 4 * sharpe ** 2) / max(n_obs - 1, 1))
    if se <= 0:
        return 0.0
    z = (sharpe - expected_max) / se
    # Normal CDF approximation
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def probabilistic_sharpe(sharpe: float, benchmark_sharpe: float = 0.0, n_obs: int = 252) -> float:
    """Probability observed Sharpe exceeds benchmark (simplified)."""
    if n_obs <= 1:
        return 0.0
    se = math.sqrt((1 + 0.5 * sharpe ** 2) / (n_obs - 1))
    if se <= 0:
        return 0.0
    z = (sharpe - benchmark_sharpe) / se
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))
