"""
AgentLoop — 5-layer context compression ReAct loop.
Ported from Vibe-Trading agent/src/agent/loop.py pattern.

Layers:
  1. microcompact   — mutate old tool messages in-place (no LLM)
  2. context_collapse — head/tail trim (no LLM)
  3. auto_compact   — LLM structured summary at 70% budget
  4. compact_tool   — model-triggered via a registered tool
  5. iterative_update — summary-of-summary for very long runs
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
import os
from dataclasses import dataclass, field
from typing import Any

try:
    from loguru import logger
except ImportError:
    import logging
    logger = logging.getLogger(__name__)

from .context import ContextBuilder
from .memory import WorkspaceMemory
from .providers import ChatLLM, ChatResponse
from .tools import ToolRegistry
from .trace import TraceWriter

# ── Token estimation ─────────────────────────────────────────────────────────
_CHARS_PER_TOKEN = 4  # rough approximation


def _token_estimate(messages: list[dict]) -> int:
    total = 0
    for m in messages:
        content = m.get("content") or ""
        if isinstance(content, list):
            content = " ".join(c.get("text", "") for c in content if isinstance(c, dict))
        total += len(str(content)) // _CHARS_PER_TOKEN
    return total


@dataclass
class CompactionEvent:
    layer: int
    iteration: int
    tokens_before: int
    tokens_after: int
    method: str


@dataclass
class RunResult:
    run_id: str
    final_text: str
    iterations: int
    tool_calls: list[dict] = field(default_factory=list)
    cost_usd: float = 0.0
    latency_ms: int = 0
    compactions: list[CompactionEvent] = field(default_factory=list)
    success: bool = True
    error: str = ""


class AgentLoop:
    """ReAct loop with 5-layer context compression."""

    def __init__(
        self,
        chat: ChatLLM,
        registry: ToolRegistry,
        context: ContextBuilder,
        trace: TraceWriter,
        workspace: WorkspaceMemory | None = None,
        token_budget: int | None = None,
        max_iterations: int = 60,
        max_run_usd: float = 0.50,
    ) -> None:
        self._chat = chat
        self._registry = registry
        self._ctx = context
        self._trace = trace
        self._ws = workspace or WorkspaceMemory()
        self._token_budget = token_budget if token_budget is not None else int(os.environ.get("AGENT_TOKEN_BUDGET", 40000))
        self._max_iter = max_iterations
        self._max_usd = max_run_usd
        self._compactions: list[CompactionEvent] = []
        self._tool_call_log: list[dict] = []
        self._total_cost: float = 0.0

    # ── Public ───────────────────────────────────────────────────────────────

    async def run(
        self,
        prompt: str,
        tool_names: list[str] | None = None,
        memory_tags: list[str] | None = None,
        memory_query: str = "",
        skill_hints: str = "",
        system_extra: str = "",
    ) -> RunResult:
        t0 = time.monotonic()
        run_id = self._trace.run_id
        self._ws.goal = prompt

        system_prompt = self._ctx.build(
            skill_hints=skill_hints,
            memory_tags=memory_tags,
            memory_query=memory_query,
            extra=system_extra,
        )
        messages: list[dict] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ]
        tools = self._registry.schemas(tool_names) if tool_names else []

        self._trace.emit("run_start", {"prompt": prompt[:200], "tool_names": tool_names})
        final_text = ""
        iterations = 0

        try:
            for iteration in range(self._max_iter):
                iterations = iteration + 1

                # Budget checks
                if self._total_cost >= self._max_usd:
                    logger.warning(f"[loop] Cost cap ${self._max_usd:.2f} hit at iteration {iteration}")
                    final_text = "Cost cap reached. Stopping."
                    break

                # Compression checks
                tok = _token_estimate(messages)
                if tok > self._token_budget * 0.70:
                    messages = await self._auto_compact(messages, iteration, tok)
                elif tok > self._token_budget * 0.50:
                    messages = self._context_collapse(messages, iteration, tok)
                messages = self._microcompact(messages, iteration)

                resp: ChatResponse = await self._chat.chat(
                    messages=messages,
                    tools=tools if tools else None,
                    temperature=0.2,
                    max_tokens=4096,
                )
                self._total_cost += resp.cost_usd
                self._trace.emit("llm_response", {
                    "iteration": iteration,
                    "text_len": len(resp.text),
                    "tool_calls": len(resp.tool_calls),
                    "cost_usd": resp.cost_usd,
                    "latency_ms": resp.latency_ms,
                })

                if resp.tool_calls:
                    messages.append({"role": "assistant", "content": resp.text or None, "tool_calls": [
                        {"id": tc.id, "type": "function", "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)}}
                        for tc in resp.tool_calls
                    ]})
                    for tc in resp.tool_calls:
                        result = await self._dispatch_tool(tc.name, tc.arguments)
                        self._tool_call_log.append({"name": tc.name, "args": tc.arguments, "result": str(result)[:500]})
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": json.dumps(result) if not isinstance(result, str) else result,
                        })
                else:
                    final_text = resp.text
                    messages.append({"role": "assistant", "content": final_text})
                    break

        except Exception as exc:
            logger.exception(f"[loop] run {run_id} failed: {exc}")
            latency_ms = int((time.monotonic() - t0) * 1000)
            return RunResult(
                run_id=run_id, final_text="", iterations=iterations,
                tool_calls=self._tool_call_log, cost_usd=self._total_cost,
                latency_ms=latency_ms, compactions=self._compactions,
                success=False, error=str(exc),
            )

        latency_ms = int((time.monotonic() - t0) * 1000)
        self._trace.emit("run_end", {
            "iterations": iterations, "cost_usd": self._total_cost, "latency_ms": latency_ms
        })
        result = RunResult(
            run_id=run_id, final_text=final_text, iterations=iterations,
            tool_calls=self._tool_call_log, cost_usd=self._total_cost,
            latency_ms=latency_ms, compactions=self._compactions,
        )
        self._trace.write_summary({
            "run_id": run_id, "goal": prompt, "final_text": final_text[:500],
            "cost_usd": self._total_cost, "iterations": iterations, "latency_ms": latency_ms,
            "tool_calls": len(self._tool_call_log), "compactions": len(self._compactions),
        })
        return result

    # ── Layer 1: microcompact ────────────────────────────────────────────────

    def _microcompact(self, messages: list[dict], iteration: int) -> list[dict]:
        """Truncate tool result messages older than 3 tool cycles."""
        tool_indices = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
        if len(tool_indices) <= 3:
            return messages
        for idx in tool_indices[:-3]:
            content = messages[idx].get("content", "")
            if len(str(content)) > 200:
                messages[idx]["content"] = str(content)[:200] + " [truncated]"
        return messages

    # ── Layer 2: context_collapse ────────────────────────────────────────────

    def _context_collapse(self, messages: list[dict], iteration: int, tok_before: int) -> list[dict]:
        """Keep system + first user + last 12 messages."""
        if len(messages) <= 15:
            return messages
        head = messages[:2]
        tail = messages[-12:]
        collapsed = head + [{"role": "system", "content": f"[{len(messages) - 14} messages collapsed]"}] + tail
        tok_after = _token_estimate(collapsed)
        self._compactions.append(CompactionEvent(2, iteration, tok_before, tok_after, "context_collapse"))
        return collapsed

    # ── Layer 3: auto_compact ────────────────────────────────────────────────

    async def _auto_compact(self, messages: list[dict], iteration: int, tok_before: int) -> list[dict]:
        """Ask LLM to summarize conversation history into a compact block."""
        history_text = "\n".join(
            f"{m['role'].upper()}: {str(m.get('content', ''))[:300]}"
            for m in messages[2:-2]  # skip system + recent
        )
        summary_prompt = (
            f"Summarize the following conversation history in under 500 words, "
            f"preserving all decisions, tool results, and numeric values:\n\n{history_text[:6000]}"
        )
        try:
            resp = await self._chat.chat(
                messages=[{"role": "user", "content": summary_prompt}],
                temperature=0.1, max_tokens=600,
            )
            self._total_cost += resp.cost_usd
            summary = resp.text
        except Exception:
            summary = "[auto-compact: LLM unavailable, truncating]"

        compact = [
            messages[0],  # system
            messages[1],  # original user goal
            {"role": "system", "content": f"[Conversation summary]\n{summary}"},
        ] + messages[-2:]  # last exchange

        tok_after = _token_estimate(compact)
        self._compactions.append(CompactionEvent(3, iteration, tok_before, tok_after, "auto_compact"))
        self._trace.emit("compaction", {"layer": 3, "iteration": iteration, "tokens_before": tok_before, "tokens_after": tok_after})
        return compact

    # ── Tool dispatch ────────────────────────────────────────────────────────

    async def _dispatch_tool(self, name: str, arguments: dict) -> Any:
        tool = self._registry.get(name)
        if tool is None:
            return f"Error: tool '{name}' not found"
        try:
            result = await tool.run(**arguments)
            return result
        except Exception as exc:
            return f"Tool error: {exc}"

    # ── Helpers ──────────────────────────────────────────────────────────────

    def _fix_tool_pairs(self, messages: list[dict]) -> list[dict]:
        """Ensure every tool_call has a corresponding tool result."""
        fixed = []
        for i, m in enumerate(messages):
            fixed.append(m)
            if m.get("role") == "assistant":
                for tc in m.get("tool_calls") or []:
                    tc_id = tc.get("id")
                    has_result = any(
                        msg.get("role") == "tool" and msg.get("tool_call_id") == tc_id
                        for msg in messages[i + 1:]
                    )
                    if not has_result:
                        fixed.append({"role": "tool", "tool_call_id": tc_id, "content": "[result unavailable after compaction]"})
        return fixed
