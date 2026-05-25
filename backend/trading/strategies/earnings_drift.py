from typing import Any
from .base import StrategySignal

class EarningsDriftStrategy:
    """Within 1-3 days post-earnings; gap-up + price holding > 50% gap retracement -> drift continuation entry."""
    def analyze(self, ticker: str, data: Any) -> StrategySignal | None:
        return None
