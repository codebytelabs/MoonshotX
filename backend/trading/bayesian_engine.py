"""Beta-Bernoulli conjugate priors & log-odds Bayesian decision engine."""
from __future__ import annotations

import logging
import math
import os
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

_ET = ZoneInfo("America/New_York")
_PRIOR_STRENGTH = 10.0
_DECAY = 0.985

SETUP_PRIORS_US = {
    "momentum": 0.58,
    "breakout": 0.62,
    "pullback": 0.55,
    "mean_reversion": 0.42,
    "consolidation_breakout": 0.60,
    "earnings_drift": 0.54,
    "short_breakdown": 0.56,
    "vwap_reclaim": 0.57,
    "invent": 0.54,
    "neutral": 0.48,
}

_DEFAULT_THRESHOLDS = {
    "bull": 0.45,
    "neutral": 0.50,
    "fear": 0.55,
    "choppy": 0.58,
    "bear_mode": 0.60,
    "extreme_fear": 0.65,
}


def time_bucket_for(dt: datetime | None = None) -> str:
    """Return ET intraday session bucket: morning (<11:30), midday (<14:00), power_hour (>=14:00)."""
    if dt is None:
        dt_et = datetime.now(_ET)
    elif dt.tzinfo is None:
        dt_et = dt.replace(tzinfo=_ET)
    else:
        dt_et = dt.astimezone(_ET)

    hm = (dt_et.hour, dt_et.minute)
    if hm < (11, 30):
        return "morning"
    if hm < (14, 0):
        return "midday"
    return "power_hour"


def _regime_threshold(regime: str) -> float:
    key = (regime or "neutral").strip().lower()
    env_name = f"BAYESIAN_THRESHOLD_{key.upper()}"
    default = _DEFAULT_THRESHOLDS.get(key, 0.50)
    raw = os.environ.get(env_name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


class BayesianDecisionEngineUS:
    def __init__(self, mode: str = "normal"):
        self.mode = mode
        self.priors = dict(SETUP_PRIORS_US)
        self._beta_priors: dict[tuple[str, str, str], dict[str, float]] = {}

    def _get_or_seed(self, setup_type: str, regime: str, time_bucket: str) -> dict[str, float]:
        key = (setup_type, regime, time_bucket)
        entry = self._beta_priors.get(key)
        if entry is None:
            p0 = float(self.priors.get(setup_type, 0.50))
            p0 = max(0.01, min(0.99, p0))
            entry = {
                "alpha": p0 * _PRIOR_STRENGTH,
                "beta": (1.0 - p0) * _PRIOR_STRENGTH,
                "wins": 0.0,
                "losses": 0.0,
                "avg_r": 0.0,
            }
            self._beta_priors[key] = entry
        return entry

    def decide(
        self,
        setup: dict,
        swarm_advice: Any = None,
        swarm_weight: float = 0.30,
        timemachine: Any = None,
        tm_weight: float = 0.45,
        mechanical: bool = False,
    ) -> dict:
        setup_type = str(setup.get("setup_type") or "neutral")
        regime = str(setup.get("regime") or "neutral").strip().lower()
        time_bucket = str(setup.get("time_bucket") or time_bucket_for())

        entry = self._get_or_seed(setup_type, regime, time_bucket)
        alpha = max(1e-4, float(entry["alpha"]))
        beta = max(1e-4, float(entry["beta"]))
        p0 = max(1e-4, min(1.0 - 1e-4, alpha / (alpha + beta)))
        log_odds = math.log(p0 / (1.0 - p0))

        # Bounded TA log-likelihood ratio in [-0.8, +0.8]
        ta_score = float(setup.get("ta_score", 50.0) if setup.get("ta_score") is not None else 50.0)
        ta_clamped = max(0.0, min(100.0, ta_score))
        log_odds += ((ta_clamped - 50.0) / 50.0) * 0.8

        # TimeMachine log-likelihood ratio when available and valid (ok=True)
        if timemachine is not None and bool(getattr(timemachine, "ok", False)):
            edge_pp = float(getattr(timemachine, "edge_pp", 0.0) or 0.0)
            expected_r = float(getattr(timemachine, "expected_r", 0.0) or 0.0)
            raw_tm = max(-2.0, min(2.0, edge_pp * 3.0 + expected_r * 1.5))
            if bool(getattr(timemachine, "passed", False)):
                log_odds += raw_tm * tm_weight * 2.0
            else:
                log_odds += min(0.0, raw_tm) * tm_weight * 2.0

        # Swarm advisory log-likelihood ratio + hard vetoes
        if swarm_advice is not None:
            verdict = (
                swarm_advice.get("verdict")
                if isinstance(swarm_advice, dict)
                else getattr(swarm_advice, "verdict", None)
            )
            conf_adj_raw = (
                swarm_advice.get("confidence_adjust", 0.0)
                if isinstance(swarm_advice, dict)
                else getattr(swarm_advice, "confidence_adjust", 0.0)
            )
            conf_adj = float(conf_adj_raw or 0.0)

            if verdict == "veto":
                return {"action": "reject", "posterior": 0.0, "prior": round(p0, 4)}
            if verdict == "wait":
                if mechanical:
                    # Swarm is veto-only for mechanical setups; soften wait instead of hard-killing.
                    log_odds += -0.25
                else:
                    return {"action": "wait", "posterior": 0.0, "prior": round(p0, 4)}
            if verdict == "proceed_reduced":
                log_odds += -0.45
            log_odds += conf_adj * swarm_weight * 2.0

        posterior = 1.0 / (1.0 + math.exp(-max(-6.0, min(6.0, log_odds))))
        threshold = _regime_threshold(regime)
        action = "proceed" if posterior >= threshold else "reject"
        return {
            "action": action,
            "posterior": round(posterior, 4),
            "prior": round(p0, 4),
        }

    def record_outcome(
        self,
        setup_type: str,
        won: bool,
        regime: str = "neutral",
        time_bucket: str = "morning",
        realized_r: float = 0.0,
    ) -> dict[str, float]:
        norm_regime = (regime or "neutral").strip().lower()
        norm_bucket = time_bucket or "morning"
        entry = self._get_or_seed(setup_type, norm_regime, norm_bucket)

        entry["alpha"] = entry["alpha"] * _DECAY + (1.0 if won else 0.0)
        entry["beta"] = entry["beta"] * _DECAY + (0.0 if won else 1.0)
        if won:
            entry["wins"] = entry.get("wins", 0.0) + 1.0
        else:
            entry["losses"] = entry.get("losses", 0.0) + 1.0
        total_trades = entry["wins"] + entry["losses"]
        prev_avg_r = entry.get("avg_r", 0.0)
        entry["avg_r"] = ((prev_avg_r * (total_trades - 1.0)) + float(realized_r)) / total_trades
        return dict(entry)

    async def load_priors(self, db: Any) -> int:
        """Load persisted Beta priors from db.bayesian_priors into memory."""
        if db is None:
            return 0
        docs = await db.bayesian_priors.find({}, {"_id": 0}).to_list(500)
        loaded = 0
        for doc in docs or []:
            setup_type = doc.get("setup_type")
            regime = str(doc.get("regime") or "neutral").strip().lower()
            time_bucket = str(doc.get("time_bucket") or "morning")
            if not setup_type:
                continue
            alpha = float(doc.get("alpha", _PRIOR_STRENGTH * 0.5))
            beta = float(doc.get("beta", _PRIOR_STRENGTH * 0.5))
            self._beta_priors[(setup_type, regime, time_bucket)] = {
                "alpha": max(1e-4, alpha),
                "beta": max(1e-4, beta),
                "wins": float(doc.get("wins", 0.0)),
                "losses": float(doc.get("losses", 0.0)),
                "avg_r": float(doc.get("avg_r", 0.0)),
            }
            loaded += 1
        return loaded

    async def save_prior(
        self,
        db: Any,
        setup_type: str,
        regime: str = "neutral",
        time_bucket: str = "morning",
    ) -> None:
        """Upsert a single (setup_type, regime, time_bucket) Beta prior to db.bayesian_priors."""
        if db is None:
            return
        norm_regime = (regime or "neutral").strip().lower()
        norm_bucket = time_bucket or "morning"
        entry = self._get_or_seed(setup_type, norm_regime, norm_bucket)
        doc = {
            "setup_type": setup_type,
            "regime": norm_regime,
            "time_bucket": norm_bucket,
            "alpha": float(entry["alpha"]),
            "beta": float(entry["beta"]),
            "wins": float(entry.get("wins", 0.0)),
            "losses": float(entry.get("losses", 0.0)),
            "avg_r": float(entry.get("avg_r", 0.0)),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        await db.bayesian_priors.update_one(
            {
                "setup_type": setup_type,
                "regime": norm_regime,
                "time_bucket": norm_bucket,
            },
            {"$set": doc},
            upsert=True,
        )
