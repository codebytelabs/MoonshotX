import os
import logging

logger = logging.getLogger(__name__)

SETUP_PRIORS_US = {
    "momentum":              0.58,
    "breakout":              0.62,
    "pullback":              0.55,
    "mean_reversion":        0.42,
    "consolidation_breakout":0.60,
    "earnings_drift":        0.54,
    "neutral":               0.48,
}

class BayesianDecisionEngineUS:
    def __init__(self, mode: str = "normal"):
        self.mode = mode
        self.priors = dict(SETUP_PRIORS_US)

    def decide(self, setup: dict, swarm_advice=None, swarm_weight: float = 0.30) -> dict:
        setup_type = setup.get("setup_type", "neutral")
        posterior = self.priors.get(setup_type, 0.5)
        
        # Simple TA adjustment
        ta_score = setup.get("ta_score", 50)
        # normalize TA to [0.5, 1.5]
        ta_multiplier = ta_score / 50.0 
        posterior *= ta_multiplier
        posterior = min(posterior, 0.99)
        
        if swarm_advice:
            if swarm_advice.verdict == "veto":
                return {"action": "reject", "posterior": 0.0}
            elif swarm_advice.verdict == "proceed_reduced":
                # proceed_reduced cuts posterior by swarm_weight
                posterior *= (1.0 - swarm_weight)
            elif swarm_advice.verdict == "wait":
                return {"action": "wait", "posterior": 0.0}
            elif swarm_advice.verdict == "proceed":
                # proceed boosts posterior
                posterior *= (1.0 + swarm_weight)
                posterior = min(posterior, 0.99)
        
        action = "proceed" if posterior >= 0.50 else "reject"
        return {"action": action, "posterior": posterior}

    def record_outcome(self, setup_type: str, won: bool):
        alpha = 0.05
        prior = self.priors.get(setup_type, 0.5)
        outcome = 1.0 if won else 0.0
        self.priors[setup_type] = prior * (1 - alpha) + outcome * alpha
