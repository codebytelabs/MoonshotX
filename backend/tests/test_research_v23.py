"""Unit tests for MoonshotX-Pulse v2.3 research engine and audit report."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from research.bootstrap_ci import (
    block_bootstrap_ci,
    calculate_bootstrap_ci,
    summarize_return_cis,
)
from research.monte_carlo import run_monte_carlo_simulation
from research.stats import deflated_sharpe, deflated_sharpe_bldp, probabilistic_sharpe


def _make_positive_series(n: int = 300, seed: int = 123) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.normal(loc=0.0012, scale=0.008, size=n)


def test_monte_carlo_determinism_monotonicity_and_drawdown():
    rets = _make_positive_series(n=252, seed=7)
    res1 = run_monte_carlo_simulation(rets, n_paths=500, block_size=5, seed=42)
    res2 = run_monte_carlo_simulation(rets, n_paths=500, block_size=5, seed=42)
    assert res1 == res2
    assert res1["n_paths"] == 500
    assert res1["block_size"] == 5
    assert res1["seed"] == 42
    assert res1["n_input_days"] == 252

    for key, days in (("1M", 21), ("3M", 63), ("1Y", 252)):
        h = res1["horizons"][key]
        assert h["days"] == days
        assert h["p5_pct"] <= h["p25_pct"] <= h["p50_pct"] <= h["p75_pct"] <= h["p95_pct"]
        assert 0.0 <= h["prob_positive"] <= 1.0

    assert res1["dd99_pct"] <= res1["dd95_pct"] <= res1["dd50_pct"] <= 0.0
    assert res1["dd95_pct"] < 0.0
    # Cleanly JSON serializable
    json.dumps(res1)


def test_monte_carlo_empty_and_short_series_safe():
    empty_res = run_monte_carlo_simulation([], n_paths=200, block_size=5, seed=42)
    assert empty_res["n_input_days"] == 0
    assert empty_res["dd95_pct"] == 0.0
    assert empty_res["horizons"]["1Y"]["p50_pct"] == 0.0

    short_res = run_monte_carlo_simulation([0.01, -0.005], n_paths=100, block_size=5, seed=42)
    assert short_res["n_input_days"] == 2
    assert short_res["horizons"]["1M"]["p5_pct"] <= short_res["horizons"]["1M"]["p95_pct"]
    assert short_res["dd95_pct"] <= 0.0


def test_bootstrap_ci_bounds_and_summary():
    rets = _make_positive_series(n=252, seed=99)
    ci = block_bootstrap_ci(rets, n_boot=400, block_size=5, alpha=0.05, seed=42)
    assert ci["ci_low"] <= ci["point_estimate"] <= ci["ci_high"]
    assert ci["alpha"] == 0.05
    assert ci["n_boot"] == 400
    assert ci["block_size"] == 5

    # Alias compatibility
    ci_alias = calculate_bootstrap_ci(rets, n_boot=400, block_size=5, alpha=0.05, seed=42)
    assert ci_alias == ci

    summary = summarize_return_cis(rets, n_boot=400, block_size=5, seed=42)
    assert set(summary.keys()) == {"sharpe", "cagr_pct", "max_dd_pct"}
    for metric_key in ("sharpe", "cagr_pct", "max_dd_pct"):
        m = summary[metric_key]
        assert m["ci_low"] <= m["point_estimate"] <= m["ci_high"]

    # Empty / constant safety
    empty_ci = block_bootstrap_ci([], n_boot=50)
    assert empty_ci["point_estimate"] == 0.0
    const_ci = block_bootstrap_ci([0.0] * 30, n_boot=50)
    assert const_ci["point_estimate"] == 0.0


def test_deflated_sharpe_bldp_properties_and_legacy_compat():
    # Legacy signatures preserved
    assert 0.0 <= deflated_sharpe(1.5, n_obs=252, n_trials=12) <= 1.0
    assert 0.0 <= probabilistic_sharpe(1.5, benchmark_sharpe=0.0, n_obs=252) <= 1.0

    # Strong positive series
    strong = _make_positive_series(n=488, seed=11)
    r1 = deflated_sharpe_bldp(strong, n_trials=1)
    r12 = deflated_sharpe_bldp(strong, n_trials=12)
    r50 = deflated_sharpe_bldp(strong, n_trials=50)

    assert r1["n_obs"] == 488
    assert r1["sr_daily"] > 0.0
    assert r1["sr_annual"] > 1.0
    assert abs(r1["dsr"] - r1["psr"]) < 1e-12
    assert r1["psr"] > 0.90
    assert r12["dsr"] <= r12["psr"]
    assert r50["dsr"] <= r12["dsr"] <= r1["dsr"]
    assert r12["sr_star_daily"] > 0.0

    # Zero-mean noise
    rng = np.random.default_rng(2026)
    noise = rng.normal(loc=0.0, scale=0.01, size=252)
    rn = deflated_sharpe_bldp(noise, n_trials=12)
    assert rn["dsr"] < 0.50

    # Empty / degenerate safety
    assert deflated_sharpe_bldp([], n_trials=12)["dsr"] == 0.0
    assert deflated_sharpe_bldp([0.001] * 20, n_trials=12)["dsr"] == 0.0


def test_pulse_v23_audit_report_schema():
    report_path = Path(__file__).resolve().parents[1] / "data" / "pulse_v23_audit_report.json"
    assert report_path.exists()
    with report_path.open() as f:
        report = json.load(f)

    assert report["version"] == "v2.3"
    assert report["codename"] == "Apex OpenDrive"
    assert report["selected_profile"] == "P2b_Apex_OpenDrive"
    assert report["dataset"]["total_days"] == 488
    assert report["dataset"]["is_days"] == 246
    assert report["dataset"]["oos_days"] == 242

    assert "benchmarks" in report
    for bm in ("SPY_OOS_2026", "QQQ_OOS_2026", "SPY_2Y", "QQQ_2Y"):
        assert bm in report["benchmarks"]

    ablations = report["ablations"]
    ab_names = {a["name"]: a for a in ablations}
    assert "V0_Legacy_Pulse_v22" in ab_names
    assert ab_names["V0_Legacy_Pulse_v22"]["verdict"] == "REPLACED"
    assert ab_names["B0_ORB5m_Base"]["verdict"] == "BASE"
    assert ab_names["A2_ToD_OpenDrive30m"]["verdict"] == "KEEP"
    assert ab_names["C1_VolSize_DDGov"]["verdict"] == "KEEP"
    assert ab_names["E1_RVOL_RS_Gate"]["verdict"] == "KEEP"
    assert ab_names["B1_VWAP_Breadth"]["verdict"] == "REJECT"

    frontier = {p["name"]: p for p in report["pareto_frontier"]}
    for required in ("P1_Shield_075", "P2_Apex_Balanced", "P2b_Apex_OpenDrive", "P3_Apex_Growth"):
        assert required in frontier
        prof = frontier[required]
        assert prof["dsr_bldp"] > 0.80
        assert prof["psr"] > 0.90
        for horizon in ("1m", "3m", "1y"):
            p5, p50, p95 = prof["mc_2y"][horizon]
            assert p5 <= p50 <= p95
        assert prof["mc_2y"]["dd95_1y"] < 0.0

    assert len(report["rejected_hypotheses"]) >= 4
