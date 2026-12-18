"""RegimeEngineUS — regime-weighted parallel strategy pod router."""
from __future__ import annotations

import asyncio
import json
import os

from trading.strategies.base import StrategySignal
from trading.strategies.breakout import BreakoutStrategy
from trading.strategies.earnings_drift import EarningsDriftStrategy
from trading.strategies.mean_reversion import MeanReversionStrategy
from trading.strategies.momentum import MomentumStrategy
from trading.strategies.short_breakdown import ShortBreakdownStrategy
from trading.strategies.vwap_reclaim import VwapReclaimStrategy

REGIME_WEIGHTS_US: dict[str, dict[str, float]] = {
    "bull": {"breakout": 0.45, "momentum": 0.35, "earnings_drift": 0.20},
    "neutral": {"breakout": 0.25, "vwap_reclaim": 0.25, "mean_reversion": 0.30, "earnings_drift": 0.20},
    "choppy": {"mean_reversion": 0.65, "earnings_drift": 0.20, "short_breakdown": 0.15},
    "fear": {"mean_reversion": 0.45, "short_breakdown": 0.45, "earnings_drift": 0.10},
    "bear_mode": {"short_breakdown": 0.80, "mean_reversion": 0.20},
    "extreme_fear": {},
}


class RegimeEngineUS:
    def __init__(self, regime_manager=None):
        self.regime_manager = regime_manager
        self.REGIME_WEIGHTS_US = REGIME_WEIGHTS_US
        self.overrides: dict[str, dict[str, float]] = {}
        self._env_override_raw: str = ""
        self._env_overrides: dict[str, dict[str, float]] = {}
        self.pods = {
            "breakout": BreakoutStrategy(),
            "vwap_reclaim": VwapReclaimStrategy(),
            "momentum": MomentumStrategy(),
            "mean_reversion": MeanReversionStrategy(),
            "earnings_drift": EarningsDriftStrategy(),
            "short_breakdown": ShortBreakdownStrategy(),
        }

    def _load_env_overrides(self) -> dict[str, dict[str, float]]:
        raw_ov = os.environ.get("REGIME_WEIGHT_OVERRIDES_JSON", "").strip()
        if raw_ov != self._env_override_raw:
            self._env_override_raw = raw_ov
            self._env_overrides = {}
            if raw_ov:
                try:
                    parsed = json.loads(raw_ov)
                    if isinstance(parsed, dict):
                        self._env_overrides = parsed
                except Exception:
                    pass
        return self._env_overrides

    def set_runtime_weight_overrides(self, overrides: dict):
        self.overrides = overrides

    def get_effective_weights(self, regime: str) -> dict[str, float]:
        key = (regime or "neutral").lower()
        if key in self.overrides:
            return self.overrides[key]
        env_ov = self._load_env_overrides()
        if key in env_ov:
            return env_ov[key]
        return self.REGIME_WEIGHTS_US.get(key, {})

    async def _run_pod(self, name: str, ticker: str, data_broker, md: dict | None) -> StrategySignal | None:
        pod = self.pods.get(name)
        if pod is None:
            return None
        try:
            return await pod.analyze(ticker, data_broker, md)
        except Exception:
            return None

    async def scan_all(
        self,
        ticker: str,
        data_broker,
        md: dict | None = None,
        regime: str = "neutral",
    ) -> StrategySignal | None:
        weights = self.get_effective_weights(regime)
        active = [(name, float(w)) for name, w in weights.items() if float(w) > 0 and name in self.pods]
        if not active:
            return None

        results = await asyncio.gather(
            *(self._run_pod(name, ticker, data_broker, md) for name, _ in active),
            return_exceptions=True,
        )

        best_sig: StrategySignal | None = None
        best_score = -1.0
        for (_, weight), res in zip(active, results):
            if isinstance(res, StrategySignal):
                score = res.confidence * weight
                if score > best_score:
                    best_score = score
                    best_sig = res
        return best_sig
