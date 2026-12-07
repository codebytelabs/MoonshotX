"""ChatLLM provider abstraction. OpenRouter / Anthropic / OpenAI / Ollama / Stub."""
from __future__ import annotations
import json, os, time
from dataclasses import dataclass, field
from typing import Any, Optional, Protocol, runtime_checkable

import httpx
try:
    from loguru import logger as _lg
except ImportError:
    import logging
    _lg = logging.getLogger(__name__)

@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict

@dataclass
class ChatResponse:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage_input_tokens: int = 0
    usage_output_tokens: int = 0
    cost_usd: float = 0.0
    model: str = ""
    latency_ms: int = 0

_COST_TABLE: dict[str, tuple[float, float]] = {
    "minimax/minimax-m4": (0.00080, 0.00310),
    "moonshotai/kimi-k3.1-pro": (0.000253, 0.00810),
    "~google/gemini-hydrogen-latest": (0.00150, 0.00750),
    "google/gemini-4-hydrogen": (0.00150, 0.00750),
    "deepseek/deepseek-chat": (0.00032, 0.00089),
    "deepseek/deepseek-v4-flash": (0.00009, 0.00018),
    "anthropic/claude-haiku-4-5": (0.00080, 0.00400),
    "anthropic/claude-sonnet-4-5": (0.003, 0.015),
    "anthropic/claude-opus-4": (0.015, 0.075),
    "google/gemini-2.5-flash-lite-preview-09-2025": (0.00010, 0.00040),
    "google/gemini-3.1-flash-lite-preview": (0.00025, 0.00150),
    "openai/gpt-4o-mini": (0.00015, 0.0006),
    "openai/gpt-4o": (0.0025, 0.01),
    "openai/o1-mini": (0.003, 0.012),
}
_DEFAULT_COST = (0.0002, 0.0008)

def _estimate_cost(model: str, in_tok: int, out_tok: int) -> float:
    in_rate, out_rate = _COST_TABLE.get(model, _DEFAULT_COST)
    return (in_tok / 1000 * in_rate) + (out_tok / 1000 * out_rate)

@runtime_checkable
class ChatLLM(Protocol):
    async def chat(self, messages: list[dict], tools: list[dict] | None = None,
                   temperature: float = 0.2, max_tokens: int = 4096) -> ChatResponse: ...

class OpenRouterChatLLM:
    def __init__(self, api_key: str, model: str,
                 base_url: str = "https://openrouter.ai/api/v1", timeout: float = 60.0,
                 fallback_model: str | None = None, reasoning_effort: str | None = None):
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.fallback_model = (fallback_model if fallback_model is not None else os.environ.get("SWARM_FALLBACK_MODEL", "")).strip()
        effort = reasoning_effort if reasoning_effort is not None else os.environ.get("OPENROUTER_REASONING_EFFORT", "low")
        self.reasoning_effort = effort.strip().lower()

    async def _post_model(self, model: str, messages, tools, temperature: float, max_tokens: int) -> ChatResponse:
        t0 = time.monotonic()
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max(2048, int(max_tokens or 2048)),
        }
        if self.reasoning_effort and self.reasoning_effort not in ("off", "none", "disabled"):
            body["reasoning"] = {"effort": self.reasoning_effort}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(
                f"{self.base_url}/chat/completions",
                json=body,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "HTTP-Referer": "https://moonshotx.local",
                    "X-Title": "MoonshotX Agent",
                },
            )
            resp.raise_for_status()
            data = resp.json()

        latency_ms = int((time.monotonic() - t0) * 1000)
        choice = data["choices"][0]
        msg = choice["message"]

        text = msg.get("content") or ""
        if not text and not msg.get("tool_calls"):
            raise ValueError(f"Empty completion content from {model}")

        tool_calls: list[ToolCall] = []
        for tc in msg.get("tool_calls") or []:
            args = tc["function"].get("arguments", "{}")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            tool_calls.append(ToolCall(id=tc["id"], name=tc["function"]["name"], arguments=args))

        usage = data.get("usage", {})
        in_tok = usage.get("prompt_tokens", 0)
        out_tok = usage.get("completion_tokens", 0)

        return ChatResponse(
            text=text,
            tool_calls=tool_calls,
            usage_input_tokens=in_tok,
            usage_output_tokens=out_tok,
            cost_usd=_estimate_cost(model, in_tok, out_tok),
            model=model,
            latency_ms=latency_ms,
        )

    async def chat(self, messages, tools=None, temperature=0.2, max_tokens=4096):
        candidates = [self.model]
        if self.fallback_model and self.fallback_model != self.model:
            candidates.append(self.fallback_model)
        last_exc: Exception | None = None
        for idx, m in enumerate(candidates):
            try:
                return await self._post_model(m, messages, tools, temperature, max_tokens)
            except Exception as exc:
                last_exc = exc
                if idx + 1 < len(candidates):
                    _lg.warning(f"OpenRouter primary {m} failed ({exc}) — falling back to {candidates[idx + 1]}")
        assert last_exc is not None
        raise last_exc

class OllamaChatLLM(OpenRouterChatLLM):
    def __init__(self, model: str, base_url: str = "http://localhost:11434/v1", timeout: float = 120.0):
        super().__init__(api_key="ollama", model=model, base_url=base_url, timeout=timeout)
    async def chat(self, *a, **kw):
        resp = await super().chat(*a, **kw)
        resp.cost_usd = 0.0
        return resp

class StubChatLLM:
    def __init__(self, responses: list[str] | None = None):
        self._responses = responses or []
        self._idx = 0
    async def chat(self, messages, tools=None, temperature=0.2, max_tokens=4096):
        text = self._responses[self._idx % len(self._responses)] if self._responses else "Stub response."
        self._idx += 1
        return ChatResponse(text=text, model="stub", latency_ms=1)

def build_provider() -> ChatLLM:
    provider = os.environ.get("AGENT_PROVIDER", "openrouter").lower()
    model = os.environ.get("AGENT_MODEL", "anthropic/claude-haiku-4-5")
    if provider == "openrouter":
        return OpenRouterChatLLM(api_key=os.environ.get("OPENROUTER_API_KEY", ""), model=model)
    if provider == "ollama":
        return OllamaChatLLM(model=model, base_url=os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434/v1"))
    if provider == "stub":
        return StubChatLLM()
    return OpenRouterChatLLM(api_key=os.environ.get("OPENROUTER_API_KEY", ""), model=model)
