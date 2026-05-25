from dataclasses import dataclass
from typing import Literal

@dataclass
class StrategySignal:
    ticker: str
    direction: Literal["long", "short"]
    setup_type: str
    entry_price: float
    stop_loss: float
    take_profit: float
    ta_score: int
    confidence: float
