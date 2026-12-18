"""
SwarmAdvice — structured advisory output from the swarm engine.
Consumed by BayesianEngine.decide() to adjust confidence and enforce vetoes.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Literal


@dataclass(frozen=True)
class SwarmAdvice:
    preset: str
    run_id: str
    verdict: Literal["proceed", "proceed_reduced", "veto", "wait"]
    confidence_adjust: float          # in [-0.5, +0.5]
    conviction: Literal["high", "medium", "low"]
    thesis_long: str
    thesis_short: str
    risk_gates_triggered: list[str]
    monitor_keys: list[dict]          # [{metric, threshold, action}]
    cost_usd: float
    latency_ms: int
    scenarios: list[dict] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "preset": self.preset,
            "run_id": self.run_id,
            "verdict": self.verdict,
            "confidence_adjust": self.confidence_adjust,
            "conviction": self.conviction,
            "thesis_long": self.thesis_long,
            "thesis_short": self.thesis_short,
            "risk_gates_triggered": list(self.risk_gates_triggered),
            "monitor_keys": list(self.monitor_keys),
            "cost_usd": self.cost_usd,
            "latency_ms": self.latency_ms,
            "scenarios": list(self.scenarios),
            "citations": list(self.citations),
        }

    @classmethod
    def neutral(cls, preset: str = "default", run_id: str = "none") -> "SwarmAdvice":
        """Neutral advice — no effect on Bayesian score."""
        return cls(
            preset=preset, run_id=run_id, verdict="proceed",
            confidence_adjust=0.0, conviction="low",
            thesis_long="No analysis available.",
            thesis_short="No analysis available.",
            risk_gates_triggered=[], monitor_keys=[],
            cost_usd=0.0, latency_ms=0,
            scenarios=[], citations=[],
        )

    @classmethod
    def from_text(cls, text: str, preset: str, run_id: str, cost_usd: float, latency_ms: int) -> "SwarmAdvice":
        """Parse a SwarmAdvice from LLM text output (expects JSON block)."""
        data = _extract_json(text)
        verdict = data.get("verdict", "wait")
        if verdict not in ("proceed", "proceed_reduced", "veto", "wait"):
            verdict = "wait"
        conviction = data.get("conviction", "low")
        if conviction not in ("high", "medium", "low"):
            conviction = "low"
        confidence_adjust = float(data.get("confidence_adjust", 0.0))
        confidence_adjust = max(-0.5, min(0.5, confidence_adjust))
        scenarios = list(data.get("scenarios", []))
        if scenarios:
            prob_sum = sum(s.get("probability", 0.0) for s in scenarios)
            base_prob = next((s.get("probability", 0.0) for s in scenarios if s.get("label") == "base"), 0.0)
            if abs(prob_sum - 1.0) > 0.01 or base_prob < 0.50:
                scenarios = []

        return cls(
            preset=preset,
            run_id=run_id,
            verdict=verdict,
            confidence_adjust=confidence_adjust,
            conviction=conviction,
            thesis_long=str(data.get("thesis_long", text[:300])),
            thesis_short=str(data.get("thesis_short", "")),
            risk_gates_triggered=list(data.get("risk_gates_triggered", [])),
            monitor_keys=list(data.get("monitor_keys", [])),
            cost_usd=cost_usd,
            latency_ms=latency_ms,
            scenarios=scenarios,
            citations=list(data.get("citations", [])),
        )


def _extract_json(text: str) -> dict:
    """Extract JSON dict (including nested objects like scenarios) from LLM text."""
    if not text:
        return {}
    stripped = text.strip()

    # 1. Direct bare JSON (most common when prompt asks for strict JSON)
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass

    # 2. Markdown code fence (greedy inside fence so nested braces stay intact)
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if m:
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass

    # 3. Balanced JSON object scan via JSONDecoder.raw_decode
    decoder = json.JSONDecoder()
    first_dict: dict | None = None
    pos = 0
    while True:
        start = text.find("{", pos)
        if start == -1:
            break
        try:
            obj, end = decoder.raw_decode(text, start)
            if isinstance(obj, dict):
                if "verdict" in obj:
                    return obj
                if first_dict is None:
                    first_dict = obj
            pos = end
        except json.JSONDecodeError:
            pos = start + 1
    return first_dict or {}
