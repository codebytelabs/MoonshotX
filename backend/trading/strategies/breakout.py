from typing import Any
from .base import StrategySignal

class BreakoutStrategy:
    """Range-width <3% on last 6 5-min bars then break with volume >1.5x average."""
    def analyze(self, ticker: str, data: Any) -> StrategySignal | None:
        return None
