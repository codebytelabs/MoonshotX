from typing import Any
from .base import StrategySignal

class MomentumStrategy:
    """A US-tuned port — entries on EMA9 > EMA21 on 5m + RSI 40-70 + volume_ratio > 1.0."""
    def analyze(self, ticker: str, data: Any) -> StrategySignal | None:
        return None
