"""Statistical helpers for research validation."""
from __future__ import annotations

import math
from typing import Sequence

import numpy as np

_EULER_MASCHERONI = 0.5772156649


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_ppf(p: float) -> float:
    """Acklam rational approximation for standard normal inverse CDF (max err ~5e-9)."""
    if p <= 0.0:
        return -math.inf
    if p >= 1.0:
        return math.inf
    if p == 0.5:
        return 0.0

    a = (
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    )
    plow = 0.02425
    phigh = 1.0 - plow

    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        return (
            (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5])
            / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
        )
    if p > phigh:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        return -(
            (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5])
            / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
        )

    q = p - 0.5
    r = q * q
    return (
        (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q
        / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
    )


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
    euler = _EULER_MASCHERONI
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
    return _norm_cdf(z)


def probabilistic_sharpe(sharpe: float, benchmark_sharpe: float = 0.0, n_obs: int = 252) -> float:
    """Probability observed Sharpe exceeds benchmark (simplified)."""
    if n_obs <= 1:
        return 0.0
    se = math.sqrt((1 + 0.5 * sharpe ** 2) / (n_obs - 1))
    if se <= 0:
        return 0.0
    z = (sharpe - benchmark_sharpe) / se
    return _norm_cdf(z)


def deflated_sharpe_bldp(
    daily_returns: Sequence[float] | np.ndarray,
    n_trials: int = 1,
    trial_sr_std: float | None = None,
) -> dict:
    """Exact Bailey & López de Prado (2014) Eq. 8 Deflated Sharpe Ratio.

    Computes non-annualized daily Sharpe, sample skewness and excess kurtosis,
    Probabilistic Sharpe Ratio (PSR vs 0), expected maximum null Sharpe ``sr_star``
    across ``n_trials``, and Deflated Sharpe Ratio (DSR).
    """
    arr = np.asarray(daily_returns, dtype=float).ravel()
    arr = arr[np.isfinite(arr)] if arr.size else arr
    t_obs = int(arr.size)
    m_trials = max(1, int(n_trials))

    if t_obs < 3:
        return {
            "sr_daily": 0.0,
            "sr_annual": 0.0,
            "sr_star_daily": 0.0,
            "psr": 0.0,
            "dsr": 0.0,
            "n_trials": m_trials,
            "n_obs": t_obs,
            "skew": 0.0,
            "excess_kurtosis": 0.0,
        }

    mu = float(np.mean(arr))
    sd = float(np.std(arr, ddof=1))
    if sd <= 1e-12 or not math.isfinite(sd):
        return {
            "sr_daily": 0.0,
            "sr_annual": 0.0,
            "sr_star_daily": 0.0,
            "psr": 0.0,
            "dsr": 0.0,
            "n_trials": m_trials,
            "n_obs": t_obs,
            "skew": 0.0,
            "excess_kurtosis": 0.0,
        }

    sr_hat = mu / sd
    sr_annual = sr_hat * math.sqrt(252.0)

    centered = arr - mu
    m2 = float(np.mean(centered ** 2))
    m3 = float(np.mean(centered ** 3))
    m4 = float(np.mean(centered ** 4))
    skew = m3 / (m2 ** 1.5) if m2 > 0.0 else 0.0
    kurt = (m4 / (m2 ** 2.0) - 3.0) if m2 > 0.0 else 0.0

    denom = math.sqrt(max(1e-12, 1.0 - skew * sr_hat + ((kurt + 3.0 - 1.0) / 4.0) * (sr_hat ** 2)))
    sqrt_t_minus_1 = math.sqrt(t_obs - 1)

    psr = _norm_cdf(sr_hat * sqrt_t_minus_1 / denom)

    if trial_sr_std is None:
        sigma_sr = (1.0 / math.sqrt(max(t_obs, 2))) if m_trials > 1 else 0.0
    else:
        sigma_sr = max(0.0, float(trial_sr_std))

    if m_trials > 1:
        gamma = _EULER_MASCHERONI
        sr_star = sigma_sr * (
            (1.0 - gamma) * _norm_ppf(1.0 - 1.0 / m_trials)
            + gamma * _norm_ppf(1.0 - 1.0 / (m_trials * math.e))
        )
    else:
        sr_star = 0.0

    dsr = _norm_cdf((sr_hat - sr_star) * sqrt_t_minus_1 / denom)

    return {
        "sr_daily": float(sr_hat),
        "sr_annual": float(sr_annual),
        "sr_star_daily": float(sr_star),
        "psr": float(psr),
        "dsr": float(dsr),
        "n_trials": m_trials,
        "n_obs": t_obs,
        "skew": float(skew),
        "excess_kurtosis": float(kurt),
    }
