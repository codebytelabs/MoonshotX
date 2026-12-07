"""Mechanical strategy orchestrator — delegates to RegimeEngineUS weighted pods."""
from __future__ import annotations

from ..regime_engine import RegimeEngineUS
from .base import StrategySignal

_engine = RegimeEngineUS()


async def find_mechanical_signal(
    ticker: str,
    data_broker,
    md: dict | None = None,
    regime: str = "neutral",
) -> StrategySignal | None:
    """Scan active regime-weighted pods and return highest-scoring StrategySignal."""
    return await _engine.scan_all(ticker, data_broker, md=md, regime=regime)
