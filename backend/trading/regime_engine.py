import os

class RegimeEngineUS:
    def __init__(self, regime_manager=None):
        self.regime_manager = regime_manager
        self.REGIME_WEIGHTS_US = {
            "bull": {"momentum": 0.4, "breakout": 0.4, "mean_reversion": 0.2},
            "bear": {"mean_reversion": 0.6, "pullback": 0.4},
            "neutral": {"consolidation_breakout": 0.5, "mean_reversion": 0.5},
            "fear": {"defensive": 0.8, "mean_reversion": 0.2},
        }
        self.overrides = {}

    def set_runtime_weight_overrides(self, overrides: dict):
        self.overrides = overrides

    def get_effective_weights(self, regime: str) -> dict:
        if regime in self.overrides:
            return self.overrides[regime]
        return self.REGIME_WEIGHTS_US.get(regime, {})
