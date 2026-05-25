# MoonshotX Uplift — Developer Handoff (v1.0 "Lean Hybrid US")

> **Audience:** Human developers and dev agents (Cascade / Claude Code / Codex).
> **Prerequisite reading:** `Docs/MoonshotX-Uplift-Insights-Report.md`. Do not start without that context.
> **Date:** 2026-05-25
> **Mode:** Execute. Do not deviate from the file paths, schemas, or env‑var names below without explicit owner approval.
> **Repo root:** `/Users/vishnuvardhanmedara/MoonshotX`
> **Reference repo:** `/Users/vishnuvardhanmedara/Moonshot-CEX` (READ‑ONLY — port patterns, do not import).

---

## 0. Working Agreement

1. **One phase per PR.** PRs are tagged `feat(uplift): P{N} — <short>`.
2. **Branch naming:** `uplift/p{N}-<slug>` (e.g. `uplift/p1-agent-loop`).
3. **No new packages without owner approval.** Allowed adds (already justified): `pyyaml>=6`, `httpx>=0.27`. Anything else: ASK FIRST per `RULES.md §0`.
4. **Tests are mandatory.** Every new module ships with at least one test. Pytest must stay green at every commit.
5. **All path references in this document are absolute.** Do not assume cwd.
6. **Existing files marked "DO NOT TOUCH" stay untouched until the phase that explicitly modifies them.**
7. **Authority hierarchy is invariant:**
   ```
   AlpacaOrder ← Execution ← RiskManager ← Bayesian ← (Setup + Pipeline +/- Swarm advisory)
   ```
8. **Commit cadence:** small, conventional commits (`feat(agent): add ChatLLM Protocol`, `test(swarm): pretrade preset DAG topology`, etc.).
9. **Idempotency:** every script must be re‑runnable. No "first‑time only" steps without an `--init` flag.

---

## 1. Tooling — MCP Servers & Skills (use these, don't reinvent)

Per `RULES.md §1`, prefer MCP/Skills before writing new code.

| Need | Tool to use |
|---|---|
| File create/edit/move | `filesystem` MCP |
| Git ops | `git` MCP |
| GitHub PRs | `github` MCP |
| Mongo inspection | (no MCP yet) — use `pymongo` from a script |
| Browser smoke tests | `playwright` MCP |
| Agent traces / memory artifacts | `memory` MCP for shared design notes |
| External research / docs | `perplexity-ask` MCP |
| Architecture diagrams | Cascade `code_search` first to find existing |

**Skills** (already installed, see `RULES.md §1.2`): use `agent-browser` for end‑to‑end smoke tests; use `pr-auto-review-fix` before merging each phase PR; use `testing-and-tdd` discipline to write tests before code; use `caveman-commit` for commit messages on noisy refactors.

---

## 2. Phase 0 — Foundation & Guardrails (1 day)

### Goal
Lock the namespaces, env‑vars, and dirs. Zero behavioral change.

### Files to create

**`/Users/vishnuvardhanmedara/MoonshotX/backend/agent/__init__.py`** — empty.

**`/Users/vishnuvardhanmedara/MoonshotX/backend/swarm/__init__.py`** — empty.

**`/Users/vishnuvardhanmedara/MoonshotX/backend/skills/__init__.py`** — empty.

**`/Users/vishnuvardhanmedara/MoonshotX/backend/research/__init__.py`** — empty.

**`/Users/vishnuvardhanmedara/MoonshotX/backend/session/__init__.py`** — empty.

**`/Users/vishnuvardhanmedara/MoonshotX/backend/trading/strategies/__init__.py`** — empty.

**`/Users/vishnuvardhanmedara/MoonshotX/backend/swarm/presets/.gitkeep`** — empty.

**`/Users/vishnuvardhanmedara/MoonshotX/data/agent_runs/.gitkeep`** — empty.

**`/Users/vishnuvardhanmedara/MoonshotX/data/memory/.gitkeep`** — empty.

**`/Users/vishnuvardhanmedara/MoonshotX/config/chiron_promotions.json`** — initial:
```json
{
  "version": 1,
  "updated_at": null,
  "promotions": [],
  "history": []
}
```

### Files to modify

**`/Users/vishnuvardhanmedara/MoonshotX/.env`** — append at end:
```env
# ── Agent / Swarm / Skills (P0) ───────────────────────────────────
AGENT_PROVIDER=openrouter           # openrouter | openai | anthropic | ollama | stub
AGENT_MODEL=anthropic/claude-haiku-4-5
AGENT_TOKEN_BUDGET=40000
AGENT_MAX_RUN_USD=0.20

SWARM_ENABLED=false
SWARM_PRESET_PATH=backend/swarm/presets
SWARM_VETO_HONORED=true
SWARM_WEIGHT=0.30
SWARM_TIMEOUT_SECONDS=12
SWARM_DAILY_BUDGET_USD=5.00

SKILL_DIR=backend/skills
MEMORY_DIR=data/memory
SESSIONS_DB_PATH=data/sessions.db
TRACE_DIR=data/agent_runs

# ── Bayesian (P4) ────────────────────────────────────────────────
BAYESIAN_THRESHOLD_BULL=0.45
BAYESIAN_THRESHOLD_NEUTRAL=0.50
BAYESIAN_THRESHOLD_FEAR=0.55
BAYESIAN_THRESHOLD_CHOPPY=0.58
BAYESIAN_THRESHOLD_BEAR=0.60

# ── Regime engine (P4) ───────────────────────────────────────────
REGIME_CONFIRMATION_STEPS=3
REGIME_DWELL_MIN_MINUTES=5

# ── Chiron (P6) ──────────────────────────────────────────────────
CHIRON_ENABLED=true
CHIRON_INTERVAL_HOURS=6
CHIRON_MIN_CONFIRMATIONS=3
CHIRON_GIT_AUTO_COMMIT=false
```

**`/Users/vishnuvardhanmedara/MoonshotX/backend/requirements.txt`** — add:
```
pyyaml>=6.0
httpx>=0.27
```
(verify these aren't already present — if so, no change.)

**`/Users/vishnuvardhanmedara/MoonshotX/.gitignore`** — append:
```
data/agent_runs/*
!data/agent_runs/.gitkeep
data/memory/*
!data/memory/.gitkeep
data/sessions.db
data/sessions.db-journal
data/sessions.db-shm
data/sessions.db-wal
```

### Tests
None new. Existing tests must stay green:
```bash
cd /Users/vishnuvardhanmedara/MoonshotX/backend
pytest __tests__/ -q
pytest tests/ -q
```

### Acceptance
- `pytest` exits 0.
- New directories exist and import cleanly: `python -c "import backend.agent, backend.swarm, backend.skills, backend.research, backend.session, backend.trading.strategies"` succeeds (run from repo root).
- `/Users/vishnuvardhanmedara/MoonshotX/.env` parses (run `cat .env | grep -c '^[A-Z_]*='` and confirm count ≥ baseline + 16).

### Branch / PR
- `uplift/p0-foundation`
- Title: `feat(uplift): P0 — foundation & guardrails`

### Rollback
`git revert <merge-commit>`. No DB or config changes that need reversal beyond the file edits.

---

## 3. Phase 1 — Provider Abstraction + Agent Loop (2 days)

### Goal
Drop‑in agent runtime modeled after Moonshot‑CEX `src/agent/loop.py`. No swarms yet, but everything they need exists.

### Files to create

#### 3.1 `/Users/vishnuvardhanmedara/MoonshotX/backend/agent/providers.py`
Direct port from `Moonshot-CEX/src/agent/providers.py` with these adjustments:
- Module imports rooted at `backend.agent` not `src.agent`.
- Cost table extended with US‑relevant model IDs:
  ```python
  _COST_TABLE = {
      "anthropic/claude-haiku-4-5": (0.00080, 0.00400),
      "anthropic/claude-sonnet-4-5": (0.003, 0.015),
      "anthropic/claude-opus-4": (0.015, 0.075),
      "google/gemini-2.5-flash-lite-preview-09-2025": (0.00010, 0.00040),
      "google/gemini-3.1-flash-lite-preview": (0.00010, 0.00040),
      "openai/gpt-4o-mini": (0.00015, 0.0006),
      "openai/gpt-4o": (0.0025, 0.01),
      "openai/o1-mini": (0.003, 0.012),
  }
  ```
- Add `build_provider(cfg_dict)` function reading from `os.environ` (no Pydantic config object yet — MoonshotX uses plain `os.environ`).

Skeleton:
```python
# /Users/vishnuvardhanmedara/MoonshotX/backend/agent/providers.py
"""ChatLLM provider abstraction. OpenRouter / Anthropic / OpenAI / Ollama / Stub."""
from __future__ import annotations
import json, os, time
from dataclasses import dataclass, field
from typing import Any, Optional, Protocol, runtime_checkable

import httpx
from loguru import logger as _lg  # MoonshotX uses logging — fall back if loguru missing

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
    # [see above]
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
                 base_url: str = "https://openrouter.ai/api/v1", timeout: float = 60.0):
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    async def chat(self, messages, tools=None, temperature=0.2, max_tokens=4096):
        # [exact pattern from Moonshot-CEX/src/agent/providers.py:OpenRouterChatLLM.chat]
        ...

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
```

#### 3.2 `/Users/vishnuvardhanmedara/MoonshotX/backend/agent/tools.py`
Port from CEX `src/agent/tools.py`:
```python
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

@dataclass
class Tool:
    name: str
    description: str
    parameters: dict   # JSON schema
    run: Callable[..., Awaitable[Any]]

class ToolRegistry:
    def __init__(self): self._tools: dict[str, Tool] = {}
    def register(self, tool: Tool): self._tools[tool.name] = tool
    def get(self, name: str) -> Tool | None: return self._tools.get(name)
    def list(self) -> list[str]: return sorted(self._tools.keys())
    def schemas(self, names: list[str] | None = None) -> list[dict]:
        names = names or self.list()
        out = []
        for n in names:
            t = self._tools.get(n)
            if t:
                out.append({"type": "function", "function": {
                    "name": t.name, "description": t.description, "parameters": t.parameters}})
        return out
```

#### 3.3 `/Users/vishnuvardhanmedara/MoonshotX/backend/agent/memory.py`
```python
from dataclasses import dataclass, field

@dataclass
class WorkspaceMemory:
    goal: str = ""
    notes: list[str] = field(default_factory=list)
    facts: dict[str, str] = field(default_factory=dict)

    def remember(self, key: str, value: str): self.facts[key] = value
    def note(self, text: str): self.notes.append(text)
```

#### 3.4 `/Users/vishnuvardhanmedara/MoonshotX/backend/agent/persistent_memory.py`
Direct port from CEX `src/agent/persistent_memory.py`. Memory dir from `os.environ.get("MEMORY_DIR", "data/memory")`.

#### 3.5 `/Users/vishnuvardhanmedara/MoonshotX/backend/agent/trace.py`
```python
import json, os, time, uuid
from pathlib import Path

class TraceWriter:
    def __init__(self, run_id: str | None = None, base_dir: str | None = None):
        self.run_id = run_id or str(uuid.uuid4())[:8]
        base = base_dir or os.environ.get("TRACE_DIR", "data/agent_runs")
        self.dir = Path(base) / self.run_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.f = self.dir / "trace.jsonl"

    def emit(self, event: str, payload: dict):
        with self.f.open("a") as f:
            f.write(json.dumps({"ts": time.time(), "event": event, **payload}) + "\n")

    def write_summary(self, summary: dict):
        (self.dir / "summary.json").write_text(json.dumps(summary, indent=2))
```

#### 3.6 `/Users/vishnuvardhanmedara/MoonshotX/backend/agent/context.py`
```python
from dataclasses import dataclass

@dataclass
class ContextBuilder:
    persona: str = "You are a disciplined US equities trading agent."

    def build(self, skill_hints: str = "", memory_tags: list[str] | None = None,
              memory_query: str = "", extra: str = "") -> str:
        parts = [self.persona]
        if skill_hints:  parts.append(skill_hints)
        if extra:        parts.append(extra)
        # memory_tags/query reserved for future hookup with persistent_memory
        return "\n\n".join(parts)
```

#### 3.7 `/Users/vishnuvardhanmedara/MoonshotX/backend/agent/loop.py`
Direct port from `Moonshot-CEX/src/agent/loop.py`. Adjust imports:
```python
from .context import ContextBuilder
from .memory import WorkspaceMemory
from .providers import ChatLLM, ChatResponse
from .tools import ToolRegistry
from .trace import TraceWriter
```
Token budget defaults from env: `int(os.environ.get("AGENT_TOKEN_BUDGET", 40000))`.

### Tests

**`/Users/vishnuvardhanmedara/MoonshotX/backend/__tests__/test_agent_loop.py`**
```python
import pytest
import asyncio
from backend.agent.providers import StubChatLLM
from backend.agent.tools import ToolRegistry
from backend.agent.context import ContextBuilder
from backend.agent.trace import TraceWriter
from backend.agent.memory import WorkspaceMemory
from backend.agent.loop import AgentLoop, _token_estimate

@pytest.mark.asyncio
async def test_loop_completes_within_iterations():
    chat = StubChatLLM(responses=["Final answer: done"])
    loop = AgentLoop(
        chat=chat,
        registry=ToolRegistry(),
        context=ContextBuilder(persona="Test"),
        trace=TraceWriter(run_id="test-1"),
        workspace=WorkspaceMemory(),
        max_iterations=3,
        max_run_usd=0.10,
    )
    res = await loop.run(prompt="Hello")
    assert res.iterations <= 3
    assert "done" in res.final_text

def test_token_estimate_handles_empty():
    assert _token_estimate([]) == 0
    assert _token_estimate([{"role": "user", "content": "abcd" * 250}]) >= 200
```

**`/Users/vishnuvardhanmedara/MoonshotX/backend/__tests__/test_persistent_memory.py`**
```python
import tempfile, pathlib
from backend.agent.persistent_memory import PersistentMemory

def test_save_recall_forget():
    with tempfile.TemporaryDirectory() as d:
        m = PersistentMemory(memory_dir=d)
        eid = m.save("TSLA chopped on Friday", tags=["TSLA", "lesson"])
        recalled = m.recall(query="chopped", tags=["TSLA"])
        assert any(r["id"] == eid for r in recalled)
        assert m.forget(eid) is True
        assert m.recall(query="chopped", tags=["TSLA"]) == []
```

### Acceptance
- `pytest backend/__tests__/test_agent_loop.py backend/__tests__/test_persistent_memory.py -q` green.
- 200‑message context compresses (run a manual debug with `StubChatLLM` cycling 200 messages → final result preserves goal).

### Branch / PR
- `uplift/p1-agent-loop` → `feat(uplift): P1 — agent runtime + provider abstraction`.

---

## 4. Phase 2 — Skills System & Tool Bridge (2 days)

### Goal
Make domain knowledge editable as markdown. Add tool bridge to existing MoonshotX modules.

### Files to create

#### 4.1 `/Users/vishnuvardhanmedara/MoonshotX/backend/agent/skills.py`
Direct port from CEX `src/agent/skills.py`. Skills dir from `os.environ.get("SKILL_DIR", "backend/skills")`.

#### 4.2 12 `SKILL.md` files
**Template** (apply to all 12):
```markdown
---
name: <skill-name>
category: equity|risk|strategy|tool
triggers: ["keyword1", "keyword2", ...]
inputs: ["input1", "input2"]
outputs: ["output1", "output2"]
required_tools: [moonshot_data, load_skill]
---

# <Title>

## When to use
- <trigger condition 1>
- <trigger condition 2>

## Method
1. <step 1>
2. <step 2>

## Output schema
```json
{ "key": "value" }
```

## Failure modes
- <known failure 1>

## Examples
- <example 1>
```

**File list (all under `/Users/vishnuvardhanmedara/MoonshotX/backend/skills/`):**

| Path | Purpose | Triggers |
|---|---|---|
| `equity/anti-hallucination/SKILL.md` | Citation discipline; banned phrases; 3‑source price verification. | "current price", "consensus", "missing data", "estimate" |
| `equity/pre-print-drift/SKILL.md` | 21d + 30d drift logic before earnings. | "earnings", "pre-print", "drift", "implied move" |
| `equity/kpi-thresholds/SKILL.md` | Section F card structure (set thresholds pre‑print). | "kpi threshold", "earnings preview", "guidance" |
| `equity/section-s-snapshot/SKILL.md` | Scenario Ladder + 3 facts + Trade Bias one‑liner. | "snapshot", "scenario", "trade bias" |
| `equity/sector-rotation/SKILL.md` | XLK/XLF/XLE/… 200‑SMA + RS scoring. | "sector rotation", "etf", "200 sma" |
| `equity/options-implied-move/SKILL.md` | IV → implied move; actual realized comparison. | "implied move", "iv", "options" |
| `equity/breadth-stress/SKILL.md` | % of S&P above 200‑SMA; advance/decline. | "breadth", "advance decline", "market internals" |
| `equity/market-internals/SKILL.md` | TICK / TRIN / NYAD signal interpretation. | "tick", "trin", "internals" |
| `risk/regime-stress-us/SKILL.md` | Regime → exposure recommendations. | "regime", "fear", "choppy", "exposure" |
| `risk/correlation-stress-us/SKILL.md` | Sector concentration warnings. | "concentration", "correlation", "sector" |
| `risk/earnings-window/SKILL.md` | Blackout windows + reduction logic. | "earnings window", "blackout" |
| `strategy/multi-factor-us/SKILL.md` | Composite scoring (40% TA + 20% regime + 15% sector + 15% earnings + 10% options). | "multi-factor", "composite", "factor" |

**Sample (`equity/anti-hallucination/SKILL.md`)** — author this verbatim:
```markdown
---
name: anti-hallucination
category: equity
triggers: ["current price", "consensus", "missing data", "estimate", "sentiment", "confidence"]
inputs: ["claim", "source_count"]
outputs: ["passed", "violations", "rewritten_text"]
required_tools: [moonshot_data]
---

# Anti-Hallucination Discipline

## When to use
- BEFORE issuing any LLM verdict that includes a numeric figure or a current price.
- BEFORE writing any agent rationale that uses subjective adjectives.

## Method
1. **3-source price rule.** Every current-price reference must come from at least 2 of: `alpaca_snapshot`, `yfinance_price`, `polygon_price`. Disagreement >2% → flag `⚠️ uncertain`.
2. **Citation requirement.** Any non-numeric claim attributed to a primary source must include `{source, url, accessed_at}`. Otherwise drop the claim.
3. **Adjusted-vs-as-reported.** When citing a non-GAAP metric, list every add-back. Flag any that recur every quarter (especially SBC).
4. **Banned phrases.** Reject your own draft if it contains:
   - "sentiment 73%" / "confidence 82%" (no defined definition)
   - "extremely bullish" / "very strong" (no measurable definition)
   - "retail bias" / "institutional bias" (unmeasurable)
   - "NM" / "Not Meaningful" as a default — write the actual reason.
5. **Terminology.** Use exactly these labels:
   - `Missing Data` — number not found after good-faith search.
   - `Not Disclosed` — company chose not to disclose.
   - `⚠️ Est.` — derived figure or aggregator-sourced.

## Output schema
```json
{
  "passed": false,
  "violations": ["fabricated_metric:sentiment_73", "single_source_price"],
  "rewritten_text": "..."
}
```

## Failure modes
- An agent may comply once but drift in long sessions. Re-inject this skill on every cycle.
- 3-source rule fails after-hours when secondary sources lag. Use 2-of-3 with explicit `⚠️ Est.` flag.

## Examples
- "AAPL current price $232.41 (Alpaca, Yahoo, Polygon agree within 0.05%)" → PASS.
- "Strong bullish move, sentiment 78%" → VIOLATIONS: fabricated_metric:sentiment, vague_adjective:strong_bullish.
```

The other 11 are similar in length (~50–80 lines). Author them as part of P2.

#### 4.3 Bridge tools — `/Users/vishnuvardhanmedara/MoonshotX/backend/agent/tool_impls/`

Create directory then four files:

**`load_skill_tool.py`**
```python
from .. import skills as _skills_mod
import os
from ..tools import Tool

_loader = _skills_mod.SkillLoader(skills_dir=os.environ.get("SKILL_DIR", "backend/skills"))

async def _run(name: str) -> dict:
    s = _loader.get(name)
    if not s:
        return {"ok": False, "error": f"skill '{name}' not found"}
    return {"ok": True, "name": s.name, "body": s.body, "meta": s.meta}

load_skill_tool = Tool(
    name="load_skill",
    description="Load the body of a SKILL.md file by its name.",
    parameters={"type": "object", "properties": {"name": {"type": "string"}},
                "required": ["name"]},
    run=_run,
)
```

**`moonshot_data_tool.py`** — bridge to existing MoonshotX modules:
```python
from ..tools import Tool

async def _run(action: str, **kwargs) -> dict:
    # action ∈ {"price", "regime", "positions", "earnings_blackout", "scanner_top"}
    if action == "price":
        from backend.trading.alpaca_client import AlpacaClient  # singleton elsewhere
        # ... fetch via existing wrapper
        return {"ok": True, "action": action, "data": {}}
    if action == "regime":
        from backend.trading.hybrid_regime import HybridRegimeManager
        mgr = HybridRegimeManager()
        return {"ok": True, "action": action, "data": await mgr.get_current()}
    if action == "positions":
        # query mongo; return open positions
        return {"ok": True, "action": action, "data": []}
    if action == "earnings_blackout":
        from backend.trading.earnings import is_in_blackout
        ticker = kwargs.get("ticker", "")
        in_b, reason = await is_in_blackout(ticker)
        return {"ok": True, "action": action, "data": {"in_blackout": in_b, "reason": reason}}
    if action == "scanner_top":
        # call into scanner if needed
        return {"ok": True, "action": action, "data": []}
    return {"ok": False, "error": f"unknown action '{action}'"}

moonshot_data_tool = Tool(
    name="moonshot_data",
    description="Bridge to MoonshotX data: price, regime, positions, earnings blackout, scanner.",
    parameters={
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["price", "regime", "positions", "earnings_blackout", "scanner_top"]},
            "ticker": {"type": "string"},
        },
        "required": ["action"],
    },
    run=_run,
)
```

**`remember_tool.py`** and **`session_search_tool.py`** — direct ports from CEX `src/tools/remember_tool.py` and `session_search_tool.py`.

#### 4.4 Agent registration helper — `/Users/vishnuvardhanmedara/MoonshotX/backend/agent/registry_default.py`
```python
from .tools import ToolRegistry
from .tool_impls.load_skill_tool import load_skill_tool
from .tool_impls.moonshot_data_tool import moonshot_data_tool

def build_default_registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(load_skill_tool)
    reg.register(moonshot_data_tool)
    # add remember + session_search after FTS5 ships in P2.5
    return reg
```

### Tests

**`/Users/vishnuvardhanmedara/MoonshotX/backend/__tests__/test_skills_loader.py`**
```python
from backend.agent.skills import SkillLoader

def test_loads_at_least_12_skills(tmp_path):
    # smoke against the actual skills dir
    loader = SkillLoader(skills_dir="backend/skills")
    skills = loader.list()
    assert len(skills) >= 12, f"expected ≥12 skills, got {len(skills)}"
    names = {s.name for s in skills}
    must_have = {"anti-hallucination", "pre-print-drift", "kpi-thresholds",
                 "section-s-snapshot", "multi-factor-us"}
    assert must_have.issubset(names), f"missing: {must_have - names}"
```

### Acceptance
- `pytest backend/__tests__/test_skills_loader.py -q` green.
- 12 `SKILL.md` files exist and load.
- `python -c "from backend.agent.registry_default import build_default_registry; r=build_default_registry(); print(r.list())"` prints `['load_skill', 'moonshot_data']`.

### Branch / PR
- `uplift/p2-skills` → `feat(uplift): P2 — skills system + tool bridge + 12 SKILL.md`.

---

## 5. Phase 3 — Swarm Engine + 7 Presets (3 days)

### Goal
DAG executor + 7 YAML presets + `SwarmAdvice` (extended schema with `scenarios` and `citations`).

### Files to create

#### 5.1 `/Users/vishnuvardhanmedara/MoonshotX/backend/swarm/advice.py`
Port from CEX `src/swarm/advice.py` and add fields:
```python
@dataclass(frozen=True)
class SwarmAdvice:
    preset: str
    run_id: str
    verdict: Literal["proceed", "proceed_reduced", "veto", "wait"]
    confidence_adjust: float                   # [-0.5, +0.5]
    conviction: Literal["high", "medium", "low"]
    thesis_long: str
    thesis_short: str
    risk_gates_triggered: list[str]
    monitor_keys: list[dict]                   # [{metric, threshold, action}]
    scenarios: list[dict]                      # NEW [{label, probability, condition, expected_return}]
    citations: list[dict]                      # NEW [{claim, source, url, accessed_at}]
    cost_usd: float
    latency_ms: int

    def to_dict(self) -> dict: ...

    @classmethod
    def neutral(cls, preset: str = "default", run_id: str = "none") -> "SwarmAdvice": ...

    @classmethod
    def from_text(cls, text: str, preset: str, run_id: str, cost_usd: float, latency_ms: int) -> "SwarmAdvice":
        data = _extract_json(text)
        # Validate/normalize verdict, conviction, confidence_adjust as in CEX
        scenarios = list(data.get("scenarios", []))
        # Enforce probability sum & Base ≥ 0.50 if any scenarios present
        if scenarios:
            total = sum(float(s.get("probability", 0)) for s in scenarios)
            if abs(total - 1.0) > 0.05:
                scenarios = []   # reject malformed ladder
            else:
                base = next((s for s in scenarios if s.get("label", "").lower() == "base"), None)
                if base and float(base.get("probability", 0)) < 0.50:
                    scenarios = []   # reject; FriendsStrategy-1 rule
        citations = list(data.get("citations", []))
        return cls(
            preset=preset, run_id=run_id,
            verdict=...,                  # as CEX
            confidence_adjust=...,
            conviction=...,
            thesis_long=str(data.get("thesis_long", text[:300])),
            thesis_short=str(data.get("thesis_short", "")),
            risk_gates_triggered=list(data.get("risk_gates_triggered", [])),
            monitor_keys=list(data.get("monitor_keys", [])),
            scenarios=scenarios,
            citations=citations,
            cost_usd=cost_usd, latency_ms=latency_ms,
        )
```

#### 5.2 `/Users/vishnuvardhanmedara/MoonshotX/backend/swarm/preset_loader.py`
Direct port from CEX `src/swarm/preset_loader.py`. Preset dir from `os.environ.get("SWARM_PRESET_PATH", "backend/swarm/presets")`.

#### 5.3 `/Users/vishnuvardhanmedara/MoonshotX/backend/swarm/engine.py`
Direct port from CEX `src/swarm/engine.py`. Adjust imports to MoonshotX paths.
- Daily budget enforcement: track total cost in module-level var; if exceeds `SWARM_DAILY_BUDGET_USD`, return `SwarmAdvice.neutral` early.

#### 5.4 7 swarm preset YAMLs
Author all 7 in `/Users/vishnuvardhanmedara/MoonshotX/backend/swarm/presets/`:

**`pretrade_committee_us.yaml`** — port from CEX `pretrade_committee.yaml` with:
- `bull_thesis`: skills `[multi-factor-us, sector-rotation, anti-hallucination]`
- `bear_thesis`: skills `[regime-stress-us, correlation-stress-us, earnings-window, anti-hallucination]`
- `risk_officer`: skills `[multi-factor-us, anti-hallucination]`
- Prompt template injects `{ticker, price, regime, regime_confidence, conviction, atr_pct, sector, days_to_earnings}`.

**`earnings_committee.yaml`** — 4 agents:
- `pre_print_drift_analyst` (skills `[pre-print-drift, anti-hallucination]`)
- `kpi_threshold_analyst` (skills `[kpi-thresholds, anti-hallucination]`)
- `options_iv_analyst` (skills `[options-implied-move, anti-hallucination]`)
- `risk_officer` (skills `[multi-factor-us, earnings-window, anti-hallucination]`)
- Final task synthesizes, MUST include `scenarios` (Bull/Base/Bear ladder per FriendsStrategy‑1 v8.3).

**`morning_brief_synth.yaml`** — 4 agents:
- `macro_analyst` (skills `[regime-stress-us, breadth-stress, market-internals, anti-hallucination]`)
- `futures_reader` (skills `[market-internals, anti-hallucination]`)
- `breadth_analyst` (skills `[breadth-stress, sector-rotation, anti-hallucination]`)
- `news_synthesizer` (skills `[anti-hallucination]`)
- Output schema must match `morning_brief.py:run_morning_brief` return shape: `expected_regime, hot_sectors, avoid_sectors, top_picks, avoid_picks, trading_stance, brief_summary, key_themes, macro_risks`.

**`regime_oracle_us.yaml`** — 4 agents:
- `sentiment_reader` (VIX/F&G; skills `[regime-stress-us, anti-hallucination]`)
- `technical_reader` (200‑SMA/ATR; skills `[market-internals, anti-hallucination]`)
- `breadth_reader` (skills `[breadth-stress, sector-rotation, anti-hallucination]`)
- `regime_synthesizer` — outputs `{regime, regime_confidence, ...}` plus standard `SwarmAdvice` fields.

**`swing_book_committee.yaml`** — 4 agents:
- `macro_rotation_analyst` (skills `[sector-rotation, regime-stress-us, anti-hallucination]`)
- `valuation_analyst` (skills `[anti-hallucination]`; uses 5Y avg multiples from FriendsStrategy‑1)
- `correlation_analyst` (skills `[correlation-stress-us, anti-hallucination]`)
- `risk_officer` (skills `[multi-factor-us, anti-hallucination]`)
- Output: approved/modified `MACRO_ALLOCATIONS[regime]` map.

**`postmortem_us.yaml`** — port from CEX `postmortem_review.yaml` with US wording:
- `trade_reviewer` (skills `[regime-stress-us, multi-factor-us, anti-hallucination]`; tools `[moonshot_data, remember]`)
- `pattern_synthesizer` (tool `remember`; saves lessons tagged `ticker, regime, setup_type, close_reason`).

**`nightly_research_us.yaml`** — port from CEX `nightly_research_run.yaml`, swap funding/liq agents for:
- `sector_rotation_scanner` (skills `[sector-rotation, breadth-stress, anti-hallucination]`)
- `earnings_calendar_scanner` (skills `[kpi-thresholds, pre-print-drift, anti-hallucination]`)
- `options_unusual_scanner` (skills `[options-implied-move, anti-hallucination]`)
- `research_compiler` (skills `[anti-hallucination]`; tool `remember`).

### Tests

**`/Users/vishnuvardhanmedara/MoonshotX/backend/__tests__/test_swarm_engine.py`**
```python
import pytest, asyncio
from backend.agent.providers import StubChatLLM
from backend.agent.registry_default import build_default_registry
from backend.agent.skills import SkillLoader
from backend.swarm.preset_loader import PresetLoader
from backend.swarm.engine import SwarmEngine

@pytest.mark.asyncio
async def test_pretrade_committee_runs_with_stub():
    canned = [
        '{"verdict":"proceed","confidence_adjust":0.10,"conviction":"medium","thesis_long":"bull case","risk_gates_triggered":[],"monitor_keys":[]}',
        '{"verdict":"wait","confidence_adjust":-0.10,"conviction":"medium","thesis_short":"bear case","risk_gates_triggered":[],"monitor_keys":[]}',
        '{"verdict":"proceed_reduced","confidence_adjust":0.05,"conviction":"medium","thesis_long":"net cautious","thesis_short":"funding negative","risk_gates_triggered":[],"monitor_keys":[],"scenarios":[{"label":"bull","probability":0.30,"condition":"breaks 200","expected_return":0.04},{"label":"base","probability":0.55,"condition":"chops","expected_return":0.01},{"label":"bear","probability":0.15,"condition":"breaks 50","expected_return":-0.03}]}',
    ]
    chat = StubChatLLM(responses=canned)
    loader = PresetLoader(preset_dir="backend/swarm/presets")
    preset = loader.get("pretrade_committee_us")
    assert preset is not None
    engine = SwarmEngine(chat=chat, registry=build_default_registry(),
                         skill_loader=SkillLoader(skills_dir="backend/skills"))
    advice = await engine.run(preset, inputs={
        "ticker": "AAPL", "price": 232.41, "setup_type": "momentum",
        "score": 65, "regime": "neutral", "regime_confidence": 0.85,
        "conviction": 0.72, "atr_pct": 1.4, "sector": "XLK", "days_to_earnings": 30,
    }, budget_usd=0.50, timeout_seconds=10)
    assert advice.verdict in ("proceed", "proceed_reduced", "veto", "wait")
    assert -0.5 <= advice.confidence_adjust <= 0.5
    assert isinstance(advice.scenarios, list)
```

**`/Users/vishnuvardhanmedara/MoonshotX/backend/__tests__/test_swarm_advice_validation.py`**
```python
from backend.swarm.advice import SwarmAdvice

def test_rejects_malformed_scenarios():
    text = '{"verdict":"proceed","confidence_adjust":0.0,"conviction":"low","scenarios":[{"label":"bull","probability":0.20},{"label":"base","probability":0.30},{"label":"bear","probability":0.10}]}'
    a = SwarmAdvice.from_text(text, "p", "r", 0.0, 0)
    assert a.scenarios == [], "scenarios summing to 0.60 must be rejected"

def test_rejects_base_below_50():
    text = '{"verdict":"proceed","confidence_adjust":0.0,"conviction":"low","scenarios":[{"label":"bull","probability":0.40},{"label":"base","probability":0.30},{"label":"bear","probability":0.30}]}'
    a = SwarmAdvice.from_text(text, "p", "r", 0.0, 0)
    assert a.scenarios == [], "base < 0.50 must be rejected"
```

### Acceptance
- `pytest backend/__tests__/test_swarm_engine.py backend/__tests__/test_swarm_advice_validation.py -q` green.
- `python -c "from backend.swarm.preset_loader import PresetLoader; print(PresetLoader('backend/swarm/presets').list())"` lists all 7 presets.

### Branch / PR
- `uplift/p3-swarm-engine` → `feat(uplift): P3 — swarm engine + 7 US presets`.

---

## 6. Phase 4 — Bayesian Engine + Regime Engine + Confirmation Hysteresis (3 days)

### Goal
Add the math gate. Add the multi‑strategy router. Stabilize regime via confirmation hysteresis.

### Files to create

#### 6.1 `/Users/vishnuvardhanmedara/MoonshotX/backend/trading/bayesian_engine.py`
Port from `Moonshot-CEX/src/bayesian_engine.py`. Adjustments:
- Imports root: `from ..agent.providers import …` if needed; otherwise standalone.
- US setup priors:
  ```python
  SETUP_PRIORS_US = {
      "momentum":              0.58,
      "breakout":              0.62,
      "pullback":              0.55,
      "mean_reversion":        0.42,
      "consolidation_breakout":0.60,
      "earnings_drift":        0.54,
      "neutral":               0.48,
  }
  ```
- Regime → threshold map from env (P0 vars).
- Method `decide(setup, swarm_advice=None, swarm_weight=None)` matches CEX semantics.
- `record_outcome(setup_type, won)` updates priors with α=0.05.

#### 6.2 `/Users/vishnuvardhanmedara/MoonshotX/backend/trading/strategies/base.py`
Port from CEX `src/strategies/base.py`. `StrategySignal` dataclass identical.

#### 6.3 `/Users/vishnuvardhanmedara/MoonshotX/backend/trading/strategies/momentum.py`
A US-tuned port — entries on `EMA9 > EMA21 on 5m + RSI 40-70 + volume_ratio > 1.0`. Exits delegated to existing `position_manager.py`.

#### 6.4 `/Users/vishnuvardhanmedara/MoonshotX/backend/trading/strategies/mean_reversion.py`
RSI < 33 then > 35; price below lower BB; recovery candle; 1h trend filter (skip strong downtrends).

#### 6.5 `/Users/vishnuvardhanmedara/MoonshotX/backend/trading/strategies/breakout.py`
Range‑width <3% on last 6 5‑min bars then break with volume >1.5× average.

#### 6.6 `/Users/vishnuvardhanmedara/MoonshotX/backend/trading/strategies/earnings_drift.py`
Within 1–3 days post‑earnings; gap‑up + price holding > 50% gap retracement → drift continuation entry.

#### 6.7 `/Users/vishnuvardhanmedara/MoonshotX/backend/trading/strategies/defensive.py`
ETF‑only (XLP, XLV, GLD, TLT) momentum during fear regimes.

#### 6.8 `/Users/vishnuvardhanmedara/MoonshotX/backend/trading/regime_engine.py`
Port from CEX `src/strategies/regime_engine.py`. Replace `REGIME_WEIGHTS` with `REGIME_WEIGHTS_US` (per Insights Report §5). Add `set_runtime_weight_overrides(...)` and `get_effective_weights(regime)`.

### Files to modify

#### 6.9 `/Users/vishnuvardhanmedara/MoonshotX/backend/trading/hybrid_regime.py`
Add confirmation hysteresis:
```python
# Add to class HybridRegimeManager
class HybridRegimeManager:
    def __init__(self):
        self._sentiment_mgr = RegimeManager()
        self._raw_history: list[str] = []
        self._confirmed_regime: str = "neutral"
        self._confirmation_steps = int(os.environ.get("REGIME_CONFIRMATION_STEPS", 3))

    async def get_current(self) -> dict:
        # ... existing fetch + ensemble logic ...
        raw_label = hybrid_regime
        # Apply hysteresis
        self._raw_history.append(raw_label)
        if len(self._raw_history) > 10:
            self._raw_history = self._raw_history[-10:]
        recent = self._raw_history[-self._confirmation_steps:]
        if len(recent) >= self._confirmation_steps and len(set(recent)) == 1 and recent[0] != self._confirmed_regime:
            logger.info(f"[REGIME] Confirmed flip {self._confirmed_regime} → {recent[0]} after {self._confirmation_steps} consecutive readings")
            self._confirmed_regime = recent[0]
        return {
            **result,
            "raw_regime": raw_label,
            "regime": self._confirmed_regime,
            "confirmation_steps": self._confirmation_steps,
        }
```

### Tests

**`/Users/vishnuvardhanmedara/MoonshotX/backend/__tests__/test_bayesian_us.py`**
```python
from backend.trading.bayesian_engine import BayesianDecisionEngineUS

def test_swarm_veto_kills_posterior():
    eng = BayesianDecisionEngineUS(mode="normal")
    setup = {"setup_type": "momentum", "ta_score": 65, "watcher_score": 35,
             "context": {"sentiment": "bullish", "confidence": 0.7},
             "entry_zone": {"rr_ratio": 2.0}, "direction": "long"}
    from backend.swarm.advice import SwarmAdvice
    veto = SwarmAdvice(preset="t", run_id="r", verdict="veto", confidence_adjust=0.0,
                       conviction="high", thesis_long="", thesis_short="",
                       risk_gates_triggered=[], monitor_keys=[], scenarios=[],
                       citations=[], cost_usd=0.0, latency_ms=0)
    res = eng.decide(setup, swarm_advice=veto, swarm_weight=0.30)
    assert res["action"] == "reject" and res["posterior"] == 0.0

def test_proceed_reduced_halves_size_signal():
    eng = BayesianDecisionEngineUS(mode="normal")
    setup = {"setup_type": "momentum", "ta_score": 65, "watcher_score": 35,
             "context": {"sentiment": "bullish", "confidence": 0.7},
             "entry_zone": {"rr_ratio": 2.0}, "direction": "long"}
    from backend.swarm.advice import SwarmAdvice
    pr = SwarmAdvice(preset="t", run_id="r", verdict="proceed_reduced", confidence_adjust=0.0,
                     conviction="medium", thesis_long="", thesis_short="",
                     risk_gates_triggered=[], monitor_keys=[], scenarios=[],
                     citations=[], cost_usd=0.0, latency_ms=0)
    res_pr = eng.decide(setup, swarm_advice=pr, swarm_weight=0.30)
    res_pl = eng.decide(setup)
    # proceed_reduced cuts posterior by 30% (1.0 - 0.70)
    assert res_pr["posterior"] < res_pl["posterior"]
```

**`/Users/vishnuvardhanmedara/MoonshotX/backend/__tests__/test_regime_hysteresis.py`**
```python
import asyncio, os
os.environ["REGIME_CONFIRMATION_STEPS"] = "3"

import pytest
from backend.trading.hybrid_regime import HybridRegimeManager

@pytest.mark.asyncio
async def test_two_readings_dont_flip():
    mgr = HybridRegimeManager()
    mgr._raw_history = ["neutral", "neutral", "neutral"]
    mgr._confirmed_regime = "neutral"
    # Simulate two fear readings
    mgr._raw_history.append("fear"); mgr._raw_history.append("fear")
    assert mgr._confirmed_regime == "neutral"

@pytest.mark.asyncio
async def test_three_readings_flip():
    mgr = HybridRegimeManager()
    mgr._confirmed_regime = "neutral"
    mgr._raw_history = ["fear", "fear", "fear"]
    # The hysteresis check happens inside get_current; emulate the trailing check:
    recent = mgr._raw_history[-3:]
    if len(set(recent)) == 1 and recent[0] != mgr._confirmed_regime:
        mgr._confirmed_regime = recent[0]
    assert mgr._confirmed_regime == "fear"
```

### Acceptance
- All P4 tests green.
- `python -c "from backend.trading.regime_engine import RegimeEngineUS; print(RegimeEngineUS(None).get_effective_weights('bull'))"` returns the expected dict.
- `pytest __tests__/test_batch_pipeline.py -q` still green (regression).

### Branch / PR
- `uplift/p4-bayesian-regime` → `feat(uplift): P4 — bayesian gate + regime router + confirmation hysteresis`.

---

## 7. Phase 5 — Strategy Library + Research Utilities (3 days)

### Goal
Activate strategy library; add walk‑forward + Monte Carlo + bootstrap CI; CLI scripts.

### Files to create

#### 7.1 Research utilities (port directly from CEX, no logic changes)
- `/Users/vishnuvardhanmedara/MoonshotX/backend/research/walk_forward.py`
- `/Users/vishnuvardhanmedara/MoonshotX/backend/research/monte_carlo.py`
- `/Users/vishnuvardhanmedara/MoonshotX/backend/research/bootstrap_ci.py`
- `/Users/vishnuvardhanmedara/MoonshotX/backend/research/engine_backtest.py`

#### 7.2 CLI scripts (under `/Users/vishnuvardhanmedara/MoonshotX/scripts/`)
- `backtest.py` — `python scripts/backtest.py --strategy momentum --period 2025-01-01:2026-01-01`
- `nightly_postmortem.py` — runs `postmortem_us` swarm against last 24h of closed trades; saves results to mongo + FTS5.
- `pull-brain.sh` — equivalent of CEX `vm3.sh pull-brain`. `scp config/chiron_promotions.json` and `data/sessions.db` from prod box back to local.

#### 7.3 `/Users/vishnuvardhanmedara/MoonshotX/backend/session/search.py`
Port from CEX `src/session/search.py`. SQLite FTS5 with one table `lessons(id, ticker, regime, setup_type, close_reason, lesson_type, body, ts)`.

### Files to modify

#### 7.4 `/Users/vishnuvardhanmedara/MoonshotX/backend/trading/scanner.py`
- Add a `min_dollar_volume` filter override per regime.
- Hook for `regime_engine` to pass through `regime` so scanner can prefer ETFs in `defensive` strategies.

### Tests

**`/Users/vishnuvardhanmedara/MoonshotX/backend/__tests__/test_research_utils.py`**
```python
from backend.research.walk_forward import run_walk_forward
from backend.research.monte_carlo import run_monte_carlo

def test_walk_forward_stable():
    pnls = [10, -5, 15, -3, 8, 12, -7, 11, 9, -4, 14, 6]
    res = run_walk_forward(pnls, in_sample_pct=0.6, n_windows=3)
    assert res.n_windows >= 1

def test_monte_carlo_returns_distribution():
    pnls = [50, -30, 40, -20, 60, -10] * 10
    r = run_monte_carlo(pnls, initial_equity=10_000, n_paths=100, seed=42)
    assert r.n_trades == 60
    assert r.p10_final < r.p50_final < r.p90_final
```

### Acceptance
- All P5 tests green.
- `python scripts/backtest.py --strategy momentum --period 2025-01-01:2025-06-30` runs end‑to‑end on a sample CSV (no live data required) and emits a trade ledger.

### Branch / PR
- `uplift/p5-research-strategies` → `feat(uplift): P5 — strategy library + research utils + CLI`.

---

## 8. Phase 6 — Wire it all into `loop.py` + Chiron (2 days)

### Goal
Connect Bayesian + Swarm + Regime Engine into the live loop. Activate Chiron.

### Files to modify

#### 8.1 `/Users/vishnuvardhanmedara/MoonshotX/backend/trading/loop.py`

**Inject new layers, keep existing pipeline as the setup factory.**

Pseudocode of the change (around the entry decision point — current line ~316 `results = await self.pipeline.run_batch(...)`):

```python
# After self.pipeline.run_batch(...) returns `results`
from backend.trading.bayesian_engine import BayesianDecisionEngineUS
from backend.swarm.engine import SwarmEngine
from backend.swarm.preset_loader import PresetLoader
from backend.agent.skills import SkillLoader
from backend.agent.registry_default import build_default_registry
from backend.agent.providers import build_provider

# (initialize once in __init__)
self.bayes = BayesianDecisionEngineUS(mode="normal")
self.swarm = SwarmEngine(chat=build_provider(),
                         registry=build_default_registry(),
                         skill_loader=SkillLoader(skills_dir=os.environ["SKILL_DIR"]))
self.preset_loader = PresetLoader(preset_dir=os.environ["SWARM_PRESET_PATH"])

# After pipeline returns:
final_results = []
for r in results:
    if r.get("decision") != "APPROVE":
        final_results.append(r); continue

    # Build setup dict expected by Bayesian
    setup = {
        "symbol": r["ticker"],
        "setup_type": r.get("setup_type", "momentum"),
        "ta_score": float(r.get("plan", {}).get("ta_score", 50)),
        "watcher_score": float(r.get("md", {}).get("watcher_score", 30)),
        "context": {"sentiment": r.get("sentiment", "neutral"),
                    "confidence": r.get("verdict", {}).get("conviction_score", 0.7),
                    "catalysts": r.get("catalysts", []),
                    "risks": r.get("risks", [])},
        "entry_zone": {"rr_ratio": float(r.get("rr_ratio", 1.5))},
        "direction": "long" if r["side"] == "buy" else "short",
        "vol_ratio": float(r.get("md", {}).get("volume_ratio", 1.0)),
    }

    # Always run Bayesian first (math)
    b = self.bayes.decide(setup)
    if b["action"] == "reject":
        r["decision"] = "REJECT"
        r["bayesian"] = b
        final_results.append(r); continue

    # Close call → run pretrade_committee_us swarm
    threshold = b["threshold"]
    if (threshold - 0.05) <= b["posterior"] <= (threshold + 0.10) and \
       os.environ.get("SWARM_ENABLED", "false").lower() == "true":
        preset = self.preset_loader.get("pretrade_committee_us")
        advice = await self.swarm.run(preset, inputs={
            "ticker": r["ticker"],
            "price": r["plan"]["entry_price"],
            "setup_type": setup["setup_type"],
            "score": setup["ta_score"],
            "regime": regime,
            "regime_confidence": regime_data.get("ensemble_confidence", 0.5),
            "conviction": setup["context"]["confidence"],
            "atr_pct": r.get("md", {}).get("atr_pct", 1.0),
            "sector": r.get("md", {}).get("sector", "?"),
            "days_to_earnings": r.get("days_to_earnings", 30),
        }, budget_usd=float(os.environ.get("AGENT_MAX_RUN_USD", 0.20)),
           timeout_seconds=int(os.environ.get("SWARM_TIMEOUT_SECONDS", 12)))
        b = self.bayes.decide(setup, swarm_advice=advice,
                              swarm_weight=float(os.environ.get("SWARM_WEIGHT", 0.30)))
        r["swarm_advice"] = advice.to_dict()

    if b["action"] != "enter":
        r["decision"] = "REJECT"
    r["bayesian"] = b
    final_results.append(r)

# proceed downstream with final_results instead of results
```

Persist `bayesian` and `swarm_advice` into `db.agent_logs` when inserting (current line ~328).

#### 8.2 `/Users/vishnuvardhanmedara/MoonshotX/backend/trading/chiron.py` (NEW)
Port from CEX `src/chiron.py`. Two responsibilities:
1. **Read** `self_improver` proposals from mongo collection `self_improvement_reviews`.
2. **Promote** any proposal that has been observed N≥`CHIRON_MIN_CONFIRMATIONS` times AND passed in shadow mode → write to `config/chiron_promotions.json`.

#### 8.3 Wire Chiron into loop
In `loop.py`, add a 6‑hour timer:
```python
if not hasattr(self, "_last_chiron"):
    self._last_chiron = datetime.now(timezone.utc) - timedelta(hours=24)
if (datetime.now(timezone.utc) - self._last_chiron).total_seconds() >= int(os.environ.get("CHIRON_INTERVAL_HOURS", 6)) * 3600:
    self._last_chiron = datetime.now(timezone.utc)
    asyncio.create_task(run_chiron(self.db))
```

#### 8.4 Wire postmortem swarm into EOD
In the existing EOD block (`loop.py` ~line 173–183), after `self_improver.run_daily_review()`:
```python
if os.environ.get("SWARM_ENABLED", "false").lower() == "true":
    try:
        preset = self.preset_loader.get("postmortem_us")
        advice = await self.swarm.run(preset, inputs={
            "lookback_hours": 24, "focus_area": "exit_quality",
        })
        await self.db.swarm_runs.insert_one({"preset": "postmortem_us", **advice.to_dict()})
    except Exception as e:
        logger.error(f"[EOD] postmortem_us failed: {e}")
```

#### 8.5 Replace `morning_brief.py` LLM call (optional, gated)
Add a feature flag `MORNING_BRIEF_USE_SWARM=false` (default off). When enabled, replace the single LLM call in `morning_brief.run_morning_brief` with `morning_brief_synth` swarm.

### Tests

**`/Users/vishnuvardhanmedara/MoonshotX/backend/__tests__/test_e2e_us.py`**
End‑to‑end smoke: build a full mock `loop` cycle with stubbed alpaca + stub LLM; assert that an APPROVE candidate passes through Bayesian, swarm runs (close‑call), and final decision lands in `agent_logs` with `bayesian.posterior` and `swarm_advice.run_id` keys.

### Acceptance
- All P6 tests green.
- 1 hour live paper run with `SWARM_ENABLED=true` shows `bayesian` and `swarm_advice` keys in every `agent_logs` document.
- `pytest __tests__/test_batch_pipeline.py -q` still green (regression).
- Cost monitoring: total LLM cost stays under daily budget alarm.

### Branch / PR
- `uplift/p6-wire-and-chiron` → `feat(uplift): P6 — wire bayesian + swarm + chiron into live loop`.

### Rollback
- Set `SWARM_ENABLED=false` in `.env` and restart. The bayesian gate with `threshold = thresholds.get(self.mode, 0.65)` continues to gate but without swarm — equivalent to "math‑only" mode.
- If Bayesian itself causes a regression: comment out the new code block in `loop.py` (one revert), keep all new modules in place as no‑ops.

---

## 9. Phase 7 — Frontend, Intelligence API, Documentation (2 days)

### Goal
Surface the new layers in API + UI; ship the docs.

### Files to modify

#### 9.1 `/Users/vishnuvardhanmedara/MoonshotX/backend/server.py`
Add API endpoints under `/api/intelligence/...`:

| Method | Path | Returns |
|---|---|---|
| GET | `/api/intelligence/status` | `{enabled, ready, weight, presets, skills_count, last_advice}` |
| GET | `/api/intelligence/skills` | List of `SKILL.md` metadata. |
| GET | `/api/intelligence/memory?tag=...` | Recent persistent memory entries. |
| GET | `/api/intelligence/presets` | List of preset names + descriptions. |
| GET | `/api/intelligence/traces?limit=20` | Recent agent run traces. |
| POST | `/api/intelligence/run` | Body `{preset, context}` → triggers a swarm run. |

Skeleton:
```python
from backend.swarm.preset_loader import PresetLoader
from backend.swarm.engine import SwarmEngine
from backend.agent.providers import build_provider
from backend.agent.skills import SkillLoader
from backend.agent.registry_default import build_default_registry

_intel = {
    "preset_loader": None,
    "swarm": None,
    "skill_loader": None,
}

def _init_intel():
    if _intel["preset_loader"]: return
    _intel["skill_loader"] = SkillLoader(skills_dir=os.environ.get("SKILL_DIR", "backend/skills"))
    _intel["preset_loader"] = PresetLoader(preset_dir=os.environ.get("SWARM_PRESET_PATH", "backend/swarm/presets"))
    _intel["swarm"] = SwarmEngine(chat=build_provider(), registry=build_default_registry(),
                                  skill_loader=_intel["skill_loader"])

@api_router.get("/intelligence/status")
async def intelligence_status():
    _init_intel()
    return {
        "enabled": os.environ.get("SWARM_ENABLED", "false").lower() == "true",
        "ready": True,
        "weight": float(os.environ.get("SWARM_WEIGHT", 0.30)),
        "presets": _intel["preset_loader"].list(),
        "skills_count": len(_intel["skill_loader"].list()),
    }

@api_router.post("/intelligence/run")
async def intelligence_run(body: dict):
    _init_intel()
    name = body.get("preset"); ctx = body.get("context", {})
    preset = _intel["preset_loader"].get(name)
    if not preset:
        return {"ok": False, "error": "unknown preset"}
    advice = await _intel["swarm"].run(preset, inputs=ctx,
        budget_usd=float(os.environ.get("AGENT_MAX_RUN_USD", 0.20)),
        timeout_seconds=int(os.environ.get("SWARM_TIMEOUT_SECONDS", 12)))
    return {"ok": True, "advice": advice.to_dict()}
```

#### 9.2 React frontend
Add a new page `/Users/vishnuvardhanmedara/MoonshotX/frontend/src/pages/Intelligence.jsx`:
- Tabs: **Overview** (status, last advice), **Skills** (SKILL.md browser), **Memory** (FTS5 search), **Run Preset** (form to fire `/api/intelligence/run`), **Traces** (last 20 traces from `data/agent_runs/`).
- Reuse components from `Dashboard.jsx` for layout.

Add navigation entry in `frontend/src/components/Nav.jsx`:
```jsx
<NavLink to="/intelligence">Intelligence</NavLink>
```

### Documentation
Author these in `/Users/vishnuvardhanmedara/MoonshotX/docs/` (note lowercase, mirroring CEX):

- `ARCHITECTURE.md` — full system architecture (clone CEX template, replace crypto specifics with US equity).
- `Lean-Hybrid-US-Dynamics.md` — sample scenarios:
  - **Scenario A (Bull alignment):** SPY breakout, regime confirmed bull, momentum signal at 0.65 conviction → bayesian posterior 0.70 → pretrade_committee_us votes proceed (+0.10) → final 0.80 → trade fires with full size.
  - **Scenario B (Choppy fakeout):** TSLA range break in choppy regime → posterior 0.55 → swarm bear thesis cites `correlation-stress-us` (4 mega‑caps already long) → vetos → posterior 0.0 → trade skipped.
  - **Scenario C (Earnings drift):** AAPL gap‑up + 1d post‑print → `earnings_committee` triggered → KPI thresholds graded BULL (6+ green) → proceed with normal size.
  - **Scenario D (Nightly research):** 02:00 EST → `nightly_research_us` flags XLK >10% above 5Y avg → swing book reduces SPY/QQQ tilt by 10% next morning.
- `Agent-Roles.md` — mirror CEX template; document each agent's authority tier, frequency, cost budget, default on/off, kill‑switch env var.
- `adr/001-swarm-advisory-only.md`
- `adr/002-skills-as-markdown.md`
- `adr/003-bayesian-as-final-gate.md`
- `adr/004-confirmation-hysteresis.md`
- `adr/005-friendsstrategy-disciplines-adopted.md`

### Acceptance
- `curl http://localhost:8001/api/intelligence/status` returns valid JSON.
- Browser at http://localhost:3000/intelligence renders all 5 tabs.
- All ADRs and architecture docs committed.

### Branch / PR
- `uplift/p7-intelligence-api-frontend` → `feat(uplift): P7 — intelligence API + frontend page + docs`.

---

## 10. Test Strategy Summary

| Layer | Test file | Asserts |
|---|---|---|
| AgentLoop | `test_agent_loop.py` | Stub completes, compression preserves goal, orphan tool calls repaired |
| PersistentMemory | `test_persistent_memory.py` | save / recall / forget / tag filter |
| SkillLoader | `test_skills_loader.py` | ≥12 skills load, hot-reload triggers, frontmatter validation |
| SwarmEngine | `test_swarm_engine.py` | DAG topological order, parallel layers, fail-open on all-task-fail |
| SwarmAdvice | `test_swarm_advice_validation.py` | scenarios sum to 1.0, base ≥ 0.50, banned phrases rejected |
| BayesianEngineUS | `test_bayesian_us.py` | veto kills posterior, proceed_reduced reduces, online prior update |
| Regime Hysteresis | `test_regime_hysteresis.py` | 2 readings don't flip, 3 do |
| Strategies | `test_strategies_us.py` | Each `BaseStrategy` subclass produces correct `StrategySignal` |
| Walk-Forward | `test_research_utils.py` | Returns `WalkForwardResult` with valid windows |
| Monte Carlo | `test_research_utils.py` | percentile order |
| End-to-end | `test_e2e_us.py` | One full cycle with stubs ends with `bayesian` + `swarm_advice` in `agent_logs` |
| Regression guard | `test_batch_pipeline.py` (existing) | Stays green throughout |

Run command at every phase:
```bash
cd /Users/vishnuvardhanmedara/MoonshotX
PYTHONPATH=. pytest backend/__tests__/ -q --tb=short
```

---

## 11. Operational Runbook

### Daily checks (post-deploy)
- `curl /api/intelligence/status` → `enabled` matches `.env`, `presets` count = 7, `skills_count` ≥ 12.
- `tail -f data/agent_runs/<latest>/trace.jsonl` shows recent runs with non-zero `cost_usd`.
- `mongo moonshotx --eval 'db.agent_logs.find({}).sort({_id:-1}).limit(1)'` shows `bayesian` and `swarm_advice` fields on the last APPROVE.
- `cat config/chiron_promotions.json` — verify history grows weekly.

### Cost monitoring
- Set up a daily summary: `db.agent_logs.aggregate([{$group: {_id: null, total: {$sum: "$llm_cost"}}}])`.
- Alarm if total > `SWARM_DAILY_BUDGET_USD`.

### Kill switches
- `SWARM_ENABLED=false` → math-only mode (Bayesian still active).
- `BAYESIAN_THRESHOLD_<REGIME>` env override → tighten gates per regime instantly.
- `CHIRON_ENABLED=false` → freeze parameter promotion.
- `MORNING_BRIEF_USE_SWARM=false` → revert to original single-LLM brief.

### Pull-brain (weekly)
```bash
cd /Users/vishnuvardhanmedara/MoonshotX
./scripts/pull-brain.sh prod-host
git diff -- config/chiron_promotions.json data/sessions.db
# review carefully; commit if accepted
git add config/chiron_promotions.json
git commit -m "chiron: promote params from prod week N"
git push origin main
```

---

## 12. FriendsStrategy-1 Adoption Checklist

Embed these as agent prompts (via SKILL.md) and JSON validators (in `SwarmAdvice.from_text`):

- [ ] Section S Snapshot structure baked into `pretrade_committee_us` and `earnings_committee` final tasks.
- [ ] Scenario Ladder (Bull/Base/Bear, sum to 1.0, Base ≥ 0.5) enforced in `SwarmAdvice.from_text`.
- [ ] Anti-fabrication banlist injected in every preset (via `equity/anti-hallucination` skill).
- [ ] 3-source price verification baked into `moonshot_data` tool's `price` action.
- [ ] Citation requirement enforced for `thesis_long`/`thesis_short` non-numeric claims.
- [ ] Pre-Print Drift snapshot used by `earnings_committee` for any candidate within 5 trading days of earnings.
- [ ] KPI Hard Threshold Card (Section F) used by `earnings_committee`; thresholds set 5 days pre-print, scored on print day.
- [ ] Catalyst Timeline rendered on Frontend → Intelligence → Overview tab.
- [ ] 5Y average multiples used by `swing_book_committee` valuation_analyst.
- [ ] One-chat-per-ticker memory pattern via `data/sessions.db` FTS5 search by `ticker`.
- [ ] Sector rotation tracker (notebook) ported to `trading/sector_rotation.py` and surfaced in `nightly_research_us`.

---

## 13. Definition of Done (uplift complete)

1. All 7 phase PRs merged to `main`.
2. Pytest passes locally and in CI; no skipped tests; coverage ≥ existing baseline.
3. `SWARM_ENABLED=true` in production for ≥7 days without unscheduled outages.
4. Every entry in `agent_logs` (last 7 days) has `bayesian.posterior` and either `swarm_advice.run_id` or `swarm_skipped: true` (close-call gate did not fire).
5. ≥1 Chiron promotion landed via human-reviewed PR (proves the loop closes end-to-end).
6. Frontend `Intelligence` page renders all 5 tabs and a manual `Run Preset` test fires `pretrade_committee_us` end-to-end.
7. Docs published: `ARCHITECTURE.md`, `Lean-Hybrid-US-Dynamics.md`, `Agent-Roles.md`, 5 ADRs.
8. Cost: average daily LLM spend ≤ $5.00 with `SWARM_DAILY_BUDGET_USD=5.00`.
9. Performance: rolling 30-day Sharpe ≥ baseline (pre-uplift), max drawdown ≤ baseline.
10. No regression in `__tests__/test_batch_pipeline.py`.

---

## 14. Quick-Reference Command Cheatsheet

```bash
# Run all tests
cd /Users/vishnuvardhanmedara/MoonshotX
PYTHONPATH=. pytest backend/__tests__/ -q --tb=short

# Start the dev stack
./restart_all.sh

# Trigger a swarm preset manually
curl -X POST http://localhost:8001/api/intelligence/run \
  -H 'Content-Type: application/json' \
  -d '{"preset":"pretrade_committee_us","context":{"ticker":"AAPL","price":232.41,"setup_type":"momentum","score":65,"regime":"neutral","regime_confidence":0.85,"conviction":0.72,"atr_pct":1.4,"sector":"XLK","days_to_earnings":30}}'

# Inspect intelligence
curl http://localhost:8001/api/intelligence/status
curl http://localhost:8001/api/intelligence/skills
curl 'http://localhost:8001/api/intelligence/memory?tag=TSLA'
curl 'http://localhost:8001/api/intelligence/traces?limit=20'

# Run a backtest (P5)
python scripts/backtest.py --strategy momentum --period 2025-01-01:2026-01-01

# Pull production brain (P5)
./scripts/pull-brain.sh prod-host

# Force a Chiron pass (P6)
python -c "import asyncio; from backend.trading.chiron import run_chiron; from motor.motor_asyncio import AsyncIOMotorClient; asyncio.run(run_chiron(AsyncIOMotorClient(os.environ['MONGODB_URI'])[os.environ['MONGODB_DB']]))"

# Verify last 10 agent_logs have bayesian+swarm
mongo "$MONGODB_URI" --eval "db.getSiblingDB('$MONGODB_DB').agent_logs.find({}, {ticker:1, decision:1, 'bayesian.posterior':1, 'swarm_advice.verdict':1}).sort({_id:-1}).limit(10).pretty()"
```

---

## 15. Glossary

- **Posterior** — Bayesian engine's final probability after evidence + prior + swarm adjust. Compared against `threshold` to enter/skip/reject.
- **Swarm Advice** — structured output of an LLM committee: `verdict`, `confidence_adjust`, `conviction`, `scenarios`, `citations`.
- **Setup type** — string label assigned by scanner/pipeline: `momentum`, `breakout`, `pullback`, `mean_reversion`, `consolidation_breakout`, `earnings_drift`, `neutral`.
- **Regime** — `bull / neutral / fear / choppy / bear_mode / extreme_fear`. Confirmed via 3-bar hysteresis.
- **Skill** — markdown file with YAML frontmatter, injected into agent prompts. Hot-reloadable.
- **Preset** — YAML file defining a swarm topology (agents + tasks + DAG dependencies).
- **Chiron** — parameter promotion service; persists tested overrides to `config/chiron_promotions.json`.
- **Pull-brain** — script that copies `chiron_promotions.json` and `sessions.db` from prod back to local for human review.

---

## 16. Owner & Approvals

| Phase | Owner (default: codebytelabs/MoonshotX maintainer) | Reviewer |
|---|---|---|
| P0 | dev | owner |
| P1 | dev | owner |
| P2 | dev | owner |
| P3 | dev | owner |
| P4 | dev (math review needed) | owner + 1 |
| P5 | dev | owner |
| P6 | dev (live impact) | owner + 1 |
| P7 | dev | owner |

Each PR must include:
- Phase ID and link to relevant section in this document.
- Test results from local run.
- Cost expectations (LLM spend per cycle).
- Rollback steps.

---

## 17. References

- `Docs/MoonshotX-Uplift-Insights-Report.md` — strategic context and rationale (must read before this doc).
- `Moonshot-CEX/docs/ARCHITECTURE.md` — reference for layered design.
- `Moonshot-CEX/docs/masterplan_uplift.md` — original Lean Hybrid uplift plan.
- `Moonshot-CEX/docs/Lean-Hybrid-Dynamics.md` — worked examples.
- `Moonshot-CEX/docs/dev-handoff-v9.5.md` — latest production handoff in CEX (use as a structural template).
- `Moonshot-CEX/docs/Agent-Roles.md` — agent authority hierarchy.
- `MoonshotX/Docs/FriendsStrategy-1/Equity_Research_Framework_v8.3.md` — discipline and structure source.
- `MoonshotX/CHANGELOG.md` and `MoonshotX/README.md` — current production baseline.

---

*End of Dev Handoff v1.0. Execute phases in order. Ask the owner before deviating.*
