"""
SwarmEngine — DAG multi-agent executor.
Runs tasks in topological layers using asyncio.gather for parallelism.
Emits a SwarmAdvice at the end.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

from loguru import logger

from agent.context import ContextBuilder
from agent.loop import AgentLoop
from agent.memory import WorkspaceMemory
from agent.providers import ChatLLM
from agent.skills import SkillLoader
from agent.tools import ToolRegistry
from agent.trace import TraceWriter
from .advice import SwarmAdvice
from .preset_loader import SwarmPreset, TaskSpec


class SwarmEngine:
    def __init__(
        self,
        chat: ChatLLM,
        registry: ToolRegistry,
        skill_loader: SkillLoader | None = None,
        base_trace_dir: str = "data/agent_runs",
    ) -> None:
        self._chat = chat
        self._registry = registry
        self._skills = skill_loader
        self._base_trace_dir = base_trace_dir

    async def run(
        self,
        preset: SwarmPreset,
        inputs: dict[str, Any],
        budget_usd: float = 0.50,
        timeout_seconds: int = 30,
    ) -> Any:
        run_id = str(uuid.uuid4())[:8]
        t0 = time.monotonic()
        total_cost = 0.0
        task_outputs: dict[str, str] = {}

        logger.info(f"[swarm] Starting preset='{preset.name}' run_id={run_id} budget=${budget_usd:.2f}")

        try:
            layers = preset.topological_layers()
        except ValueError as exc:
            logger.error(f"[swarm] Preset topology error: {exc}")
            return SwarmAdvice.neutral(preset=preset.name, run_id=run_id)

        try:
            async with asyncio.timeout(timeout_seconds):
                for layer_idx, layer_tasks in enumerate(layers):
                    results = await asyncio.gather(
                        *[
                            self._run_task(
                                task=task,
                                preset=preset,
                                inputs=inputs,
                                task_outputs=task_outputs,
                                budget_usd=budget_usd - total_cost,
                                run_id=f"{run_id}-t{layer_idx}",
                            )
                            for task in layer_tasks
                        ],
                        return_exceptions=True,
                    )
                    for task, result in zip(layer_tasks, results):
                        if isinstance(result, Exception):
                            logger.warning(f"[swarm] Task '{task.id}' failed: {result}")
                            task_outputs[task.id] = f"[Task failed: {result}]"
                        else:
                            text, cost = result
                            task_outputs[task.id] = text
                            total_cost += cost
                        if total_cost >= budget_usd:
                            logger.warning(f"[swarm] Budget ${budget_usd:.2f} exhausted after layer {layer_idx}")
                            break

        except asyncio.TimeoutError:
            logger.warning(f"[swarm] Timeout after {timeout_seconds}s for run {run_id}")

        latency_ms = int((time.monotonic() - t0) * 1000)

        # Extract advice from last task output
        last_task = preset.tasks[-1]
        final_text = task_outputs.get(last_task.id, "")

        # Fail-open: if every task failed (e.g. OpenRouter 402, total network
        # outage, all tasks errored), don't let the swarm block trades. Return
        # a neutral "proceed" advice so the underlying Bayesian gate decides.
        all_failed = task_outputs and all(
            v.startswith("[Task failed:") or v.startswith("[Task timed out]") or not v.strip()
            for v in task_outputs.values()
        )
        last_failed = final_text.startswith("[Task failed:") or final_text.startswith("[Task timed out]") or not final_text.strip()
        if all_failed or last_failed:
            logger.warning(
                f"[swarm] All tasks failed for preset='{preset.name}' run_id={run_id} "
                f"— returning neutral advice (fail-open)"
            )
            advice = SwarmAdvice.neutral(preset=preset.name, run_id=run_id)
            advice = SwarmAdvice(
                preset=advice.preset, run_id=advice.run_id,
                verdict=advice.verdict, confidence_adjust=advice.confidence_adjust,
                conviction=advice.conviction,
                thesis_long="Swarm API unavailable — bypassing.",
                thesis_short="Swarm API unavailable — bypassing.",
                risk_gates_triggered=["swarm_api_unavailable"],
                monitor_keys=advice.monitor_keys,
                cost_usd=total_cost, latency_ms=latency_ms,
            )
        else:
            advice = SwarmAdvice.from_text(
                text=final_text,
                preset=preset.name,
                run_id=run_id,
                cost_usd=total_cost,
                latency_ms=latency_ms,
            )

        if getattr(preset, "advice_schema_version", 1) == "raw":
            return final_text

        logger.info(
            f"[swarm] Done preset='{preset.name}' run_id={run_id} "
            f"verdict={advice.verdict} cost=${total_cost:.4f} latency={latency_ms}ms"
        )
        return advice

    async def _run_task(
        self,
        task: TaskSpec,
        preset: SwarmPreset,
        inputs: dict[str, Any],
        task_outputs: dict[str, str],
        budget_usd: float,
        run_id: str,
    ) -> tuple[str, float]:
        agent_spec = preset.agent(task.agent_id)
        if agent_spec is None:
            return f"[Agent '{task.agent_id}' not found in preset]", 0.0

        # Build prompt from template + dependency outputs
        prompt = task.prompt_template
        for key, value in inputs.items():
            prompt = prompt.replace(f"{{{key}}}", str(value))
        for dep_key, dep_task_id in task.input_from.items():
            dep_text = task_outputs.get(dep_task_id, "[not available]")
            prompt = prompt.replace(f"{{{dep_key}}}", dep_text[:2000])

        # Assemble skill hints
        skill_hints = ""
        if self._skills and agent_spec.skills:
            skill_hints = self._skills.system_prompt_for(agent_spec.skills)

        trace = TraceWriter(run_id=f"{run_id}-{task.id}", base_dir=self._base_trace_dir)
        workspace = WorkspaceMemory(goal=prompt)
        ctx = ContextBuilder(persona=agent_spec.system_prompt)

        loop = AgentLoop(
            chat=self._chat,
            registry=self._registry,
            context=ctx,
            trace=trace,
            workspace=workspace,
            max_iterations=agent_spec.max_iterations,
            max_run_usd=min(budget_usd, 0.30),
        )

        effective_timeout = max(500, int(getattr(task, "timeout_ms", 8000))) / 1000.0
        try:
            result = await asyncio.wait_for(
                loop.run(
                    prompt=prompt,
                    tool_names=agent_spec.tools if agent_spec.tools else None,
                    skill_hints=skill_hints,
                ),
                timeout=effective_timeout,
            )
            return result.final_text, result.cost_usd
        except asyncio.TimeoutError:
            return f'{{"verdict":"skip","reason":"timeout","task":"{task.id}"}}', 0.0
