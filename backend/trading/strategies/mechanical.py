"""Phase 1 mechanical strategy orchestrator — ORB then VWAP reclaim."""
from __future__ import annotations

from .base import StrategySignal
from .breakout import BreakoutStrategy
from .vwap_reclaim import VwapReclaimStrategy

_orb = BreakoutStrategy()
_vwap = VwapReclaimStrategy()


async def find_mechanical_signal(
    ticker: str,
    data_broker,
    md: dict | None = None,
    regime: str = "neutral",
) -> StrategySignal | None:
    """Try ORB first, then VWAP. Skip ORB in extreme_fear. In choppy/fear prefer ORB only if confidence>=0.75."""
    regime = (regime or "neutral").lower()

    if regime != "extreme_fear":
        sig = await _orb.analyze(ticker, data_broker, md)
        if sig is not None:
            if regime in ("choppy", "fear") and sig.confidence < 0.75:
                pass
            else:
                return sig

    return await _vwap.analyze(ticker, data_broker, md)
