from typing import Any
from .base import StrategySignal

class MeanReversionStrategy:
    """RSI < 33 then > 35; price below lower BB; recovery candle; 1h trend filter (skip strong downtrends)."""
    def analyze(self, ticker: str, data: Any) -> StrategySignal | None:
        return None
