from typing import Any
from .base import StrategySignal

class DefensiveStrategy:
    """ETF-only (XLP, XLV, GLD, TLT) momentum during fear regimes."""
    def analyze(self, ticker: str, data: Any) -> StrategySignal | None:
        return None
