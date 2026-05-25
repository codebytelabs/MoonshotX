# MoonshotX Uplift — Insights Report

> **Codename:** `MOONSHOTX-VIBE-FUSION`
> **Date:** 2026-05-25
> **Author:** Cascade
> **Owner:** @vishnuvardhanmedara (codebytelabs)
> **Companion document:** `MoonshotX-Uplift-DevHandoff.md` (implementation playbook)
> **Scope:** Architectural uplift of MoonshotX (US equities) inspired by 2 months of evolution in Moonshot-CEX (crypto), plus a review of `Docs/FriendsStrategy-1` for adoptable patterns.

---

## 0. TL;DR

1. **MoonshotX is one good agent. Moonshot-CEX is now a layered swarm with deterministic math at the core.** The core uplift is **adopting the layered architecture**, not the crypto specifics.
2. **The 99% LLM cost win in MoonshotX (`run_batch`, 2 calls per N candidates) is sacred. Keep it.** Wrap it, don't replace it.
3. **What MoonshotX is missing vs Moonshot-CEX:** a deterministic Bayesian gate, a YAML‑driven multi‑agent **Swarm** with bull/bear/risk debate, a **Skill** system (markdown rulebooks injected into agent prompts), **persistent memory** with FTS5 search, **walk‑forward + Monte Carlo** research utilities, a **regime → strategy router** with multiple strategies, and a **Chiron** parameter‑promotion pipeline.
4. **What MoonshotX already has that CEX does not have a clean equivalent of:** a structured **morning intelligence brief**, a **hybrid sentiment+technical regime ensemble**, an **EOD self‑improver**, an optional **macro ETF swing book**, and an **Alpaca‑grade execution layer with re‑entry cooldowns and earnings blackouts**. These are real assets, do not delete them — wire them into the new layers.
5. **Regime‑based dynamic gear shifting** in MoonshotX today is _systemic only_ (regime → risk caps, position counts, screener thresholds in `pipeline.py:_SCREEN_CONF_THRESHOLDS`). The CEX bot also adds a **cognitive** gear (regime injected into agent prompts + skills) and a **strategy** gear (regime → strategy weights in `regime_engine.py:REGIME_WEIGHTS`). MoonshotX should adopt both.
6. **`Docs/FriendsStrategy-1` is not a bot.** It is a Claude‑project framework for disciplined **fundamental + swing‑trade research**. Its DNA is anti‑hallucination discipline (Section S/A/C/D, KPI Hard Threshold Card, Pre‑Print Drift, Scenario Ladder, 3‑source price verification). **Highly adoptable as agent prompting standards** for our Bull/Bear/Risk LLMs and the Morning Brief — not as a strategy to clone.
7. **Recommended target version: MoonshotX v1.0 "Lean Hybrid US"**, mirroring Moonshot‑CEX `v8.1` Lean Hybrid Intelligence but tuned for US equity microstructure (intraday + optional swing book, earnings calendar, options, sector rotation, FINRA short data).

---

## 1. Current State — MoonshotX (US Equities)

### Architecture in one paragraph
A 60‑second async loop in `backend/trading/loop.py` orchestrates: regime detection (`trading/regime.py` → VIX + CNN F&G + sector breadth, also overlaid by `trading/hybrid_regime.py` SPY/200‑SMA/ATR), portfolio sync via `trading/alpaca_client.py`, position management (trailing stops, partials, breakeven, EOD force‑close in `trading/position_manager.py`), pre‑market intelligence (`trading/morning_brief.py` → 1 DEEP LLM call → trading stance + top picks), and a batched 2‑call LLM pipeline (`agents/pipeline.py` → Phase A QUICK screen + Phase B DEEP plan) that emits APPROVE/REJECT decisions. Risk is regime‑adaptive (`trading/risk.py:REGIME_PROFILES`). EOD triggers `agents/self_improver.py` for daily review. An optional `trading/swing_manager.py` rotates SPY/QQQ/GLD/TLT/UUP overnight (disabled by default).

### Strengths
- **Cost discipline.** `pipeline.py:run_batch` collapses N×12 calls to 2 calls per cycle (~$0.40/day at $138K AUM). Documented and tested.
- **Hard execution layer.** Re‑entry cooldown, pending‑order dedup, earnings blackout, sector concentration guard, EOD force‑close at 15:45 EST.
- **Regime‑adaptive sizing.** `risk.py:calculate_position_size` is portfolio‑scaled (log₂) and conviction‑tiered (0.3×–2.0×).
- **Hybrid regime ensemble** (`hybrid_regime.py`) reduces false signals via sentiment + technical agreement.
- **Self‑improver** (`self_improver.py`) classifies issues, proposes adjustments, persists to MongoDB.
- **Morning brief** is a real macro intelligence layer — better than what CEX has.

### Gaps (exposed by 2 months of CEX evolution)
| # | Gap | What's missing | Impact |
|---|-----|----------------|--------|
| G1 | **No deterministic decision gate.** | LLM pipeline is the only authority; a single bad model output can drive a trade. | One bad LLM JSON = real money risk. CEX places `BayesianDecisionEngine` _ahead_ of the LLM as a math gate. |
| G2 | **No multi‑agent debate.** | `pipeline.py` already has 12 agent prompts but they're collapsed into 2 batched calls; there is no Bull/Bear/Risk‑Officer **debate** that produces a structured `SwarmAdvice`. | LLM agreement is hidden. Veto signals from "the Bear" can't override "the Bull" with provenance. |
| G3 | **No Skill system.** | All domain knowledge is hardcoded in Python prompts inside `pipeline.py`. | Cannot tune agent reasoning without editing code; cannot ship "earnings_window" or "options_pin" knowledge as a markdown file. |
| G4 | **No persistent agent memory.** | `MongoDB` stores trades + agent_logs but agents do not _remember_ specific episodes ("we got chopped in TSLA last week — be more cautious today"). | No cross‑session learning beyond `self_improver` aggregates. |
| G5 | **One strategy per regime.** | The pipeline approves intraday momentum candidates only. There is no equivalent to CEX's `regime_engine.py:REGIME_WEIGHTS` that routes between **multiple strategies** (mean‑reversion, breakout, VWAP momentum, BB squeeze, trend‑following). | Many regimes (choppy, fear) have no good strategy and the bot effectively sits out. |
| G6 | **No backtesting / research utilities.** | No walk‑forward, Monte Carlo, bootstrap CI. | No way to validate parameter changes other than live A/B. |
| G7 | **No parameter‑promotion (Chiron).** | `self_improver` _proposes_, but nothing _persists tested overrides_ to a tracked artifact. | Improvements are advisory only and live on Slack/Mongo, not in a file under git. |
| G8 | **Regime detection lag is sentiment‑heavy.** | F&G updates daily; VIX intraday but blunt. No equivalent to CEX `RegimeOracleV2` confirmation hysteresis (3‑bar persistence required). | False regime flips on noisy days. |
| G9 | **No earnings‑aware strategy router.** | Earnings = blackout (binary). FriendsStrategy‑1 framework shows there is real edge in Pre‑Print Drift, KPI thresholds, Section F scenario ladder. | Missing a profitable pre/post‑earnings vertical. |
| G10 | **No swarm presets, no DAG executor.** | Cannot define a "morning_committee" or "earnings_committee" without writing async Python. | Can't iterate on agent topologies without engineering. |
| G11 | **Single LLM provider abstraction.** | `emergentintegrations/llm/chat.py` supports OpenRouter + Ollama but has no Anthropic / OpenAI / Stub variants. CEX has 5 providers + a `StubChatLLM` for tests. | Vendor lock and weak testability. |
| G12 | **No anti‑hallucination discipline.** | Pipeline prompts allow free‑form JSON, no "Missing Data" / "Not Disclosed" labels, no 3‑source price verification, no fabricated‑metric ban. | Spurious "sentiment 73%" type answers in `agent_logs`. |

---

## 2. Current State — Moonshot‑CEX (Crypto Reference)

### Layered architecture (`v8.1` Lean Hybrid Intelligence)
```
                     ┌──────────────────────┐
   live exchange ← │  Execution + PositionMgr │  ← Authority Tier 1 (deterministic only)
                     └────────▲─────────────┘
                              │ approved intent
                     ┌────────┴─────────────┐
                     │ RiskManager (Kelly,  │
                     │ regime caps, kill    │  ← Authority Tier 2
                     │ switches)            │
                     └────────▲─────────────┘
                              │ posterior ≥ threshold
                     ┌────────┴─────────────┐
                     │ BayesianDecisionEngine│  ← Authority Tier 3
                     │ + Swarm synthesis    │
                     └────▲────────▲────────┘
                          │        │
            ┌─────────────┘        └────────────┐
            │                                    │
   ┌────────┴───────────┐         ┌─────────────┴──────────┐
   │ Setup pipeline     │         │ SwarmEngine (DAG)       │  ← Advisory
   │ Watcher → Analyzer │         │ pretrade / funding /    │     (LLM committee
   │ → ContextAgent     │         │ regime / postmortem     │      can adjust ±0.5
   │ + RegimeEngine     │         │ + Skills + Memory       │      or veto only)
   │ (multi‑strategy)   │         └─────────────────────────┘
   └────────────────────┘
```

### Key observations to copy
- **Math first, LLM second.** `BayesianDecisionEngine.decide(setup, swarm_advice, swarm_weight)` (`src/bayesian_engine.py`) consumes a structured `SwarmAdvice` and either uses `confidence_adjust ∈ [-0.5, +0.5]` to nudge posterior, or the LLM committee can `veto` (forces posterior to 0). It cannot _create_ a trade — only block or scale one math already approved.
- **Strategies are first‑class objects** (`src/strategies/base.py:BaseStrategy` + `StrategySignal`) with their own `scan` and `check_exit` methods. `regime_engine.py:REGIME_WEIGHTS` routes per regime: e.g. `bull → vwap_momentum=1.0`, `sideways → vwap_momentum=1.0 + bb_mean_rev=1.0`, `bear/choppy → all 0.0` (sit out, run carry engine instead).
- **Skills are markdown.** `src/skills/**/SKILL.md` files have YAML frontmatter (`name, category, triggers, inputs, outputs, required_tools`) and a body that is injected into agent system prompts via `src/agent/skills.py:SkillLoader.system_prompt_for(skill_names)`. Hot‑reloads on `mtime` change.
- **Swarm presets are YAML.** `src/swarm/presets/*.yaml` defines `agents` (id, role, prompt, tools, skills, max_iterations) and `tasks` (id, agent_id, prompt_template, depends_on, input_from). The DAG executor (`src/swarm/engine.py:SwarmEngine.run`) builds topological layers and runs them in `asyncio.gather`. Final task's text is parsed into `SwarmAdvice` by `src/swarm/advice.py:SwarmAdvice.from_text`.
- **6 trading‑relevant presets ship today:** `pretrade_committee`, `crypto_funding_desk`, `regime_oracle_v2`, `stat_arb_validator`, `postmortem_review`, `nightly_research_run`.
- **Persistent memory + session search.** `src/agent/persistent_memory.py` (JSONL by tag) plus `src/session/search.py` (SQLite **FTS5**). Postmortem swarm distills lessons into FTS5; pre‑trade committee searches FTS5 before voting.
- **5‑layer context compression in the agent loop** (`src/agent/loop.py`): microcompact, context_collapse, auto_compact, compact_tool, iterative_update — survives 10k+ token sessions.
- **Provider abstraction** (`src/agent/providers.py`): `ChatLLM` Protocol + `OpenRouterChatLLM`, `OllamaChatLLM`, `StubChatLLM` — pure `httpx`, no SDK lock.
- **Research utilities.** `src/research/{walk_forward,monte_carlo,bootstrap_ci,engine_backtest}.py` are used by the nightly research preset to flag strategy decay (`>30% out‑of‑sample degradation → propose threshold raise`).
- **Chiron promotion.** `src/chiron.py` + `config/chiron_promotions.json` — consistently good parameter overrides are persisted as a tracked file. `pull-brain` script `scp`s `chiron_promotions.json` and `data/sessions.db` back to local for human approval before merging.
- **Regime Oracle V2** (`src/portfolio/regime_oracle.py`) classifies into 8 finer regimes (`risk_on_bull, controlled_uptrend, sideways_carry, high_dispersion_rotation, dead_chop, liquidation_stress, bear_deleveraging, transition`) and applies **3‑bar confirmation hysteresis** (`backtest_labels(confirmation_steps=3)`) before changing the active regime label. This is the antidote to whipsaw.
- **Promotion gates** (`src/portfolio/promotion_gates.py`) define hard rules for paper → micro → small → half → full → growth_leverage rollout, including reconciliation checks and human‑in‑the‑loop approval.

### What CEX got wrong & is still working through
- **Static regime weights, repeatedly zeroed.** The bot now silences bear and choppy entirely (`REGIME_WEIGHTS["choppy"] = all 0`). This is honest but means MoonshotX has the same risk if it copies the static map without the dynamic `runtime_weight_mult` and `set_runtime_weight_overrides` mechanism on `RegimeEngine`.
- **The W/L ratio inversion** that v9.5 just fixed (Tier1 20%→15%, ATR trail 1×→1.5×, BE ratchet at +0.5%) is a textbook lesson: **the exit design dominates the win rate**. MoonshotX position manager already has many of these mechanics (trailing, partial profit, breakeven) — but the parameters need an analogous regime‑aware audit.
- **Paper/live data contamination** (CEX still has it). MoonshotX should tag every trade `is_paper: bool` from day 1 of any uplift.

---

## 3. `Docs/FriendsStrategy-1` Review

### What it is
- A **Claude project framework**, not a bot. Lives in `Docs/FriendsStrategy-1/` with five files plus a v7 bundle.
- The current head is **v8.3 (`Equity_Research_Framework_v8.3.md`)**. Versions track from v1 → v8.3 with documented motivations per release.
- Operational model: **one Claude project, one chat per ticker, rolling 4‑quarter context**. Every quarterly print produces the same fixed 12‑section output: **S → Header → A → B → C → D → Catalyst Timeline → J → F → K → Pre‑Print Drift → Trade Bias**.
- Sister artefact: `sector-rotation-tracker-v5_2.ipynb` — a Jupyter notebook for sector rotation tracking, and an `AI for Stock Markets` PowerPoint pitch.

### What it does well (anti‑hallucination discipline)
1. **Section S Snapshot** — TL;DR with profitability + valuation tables, KPI scorecard, **Scenario Ladder (Bull/Base/Bear, probabilities sum to 100%, Base ≥ 50%)**, three key facts, trade bias one‑liner. Every cell traces to a section below via `(→ §X)` reference.
2. **Section F KPI Hard Threshold Card.** Thresholds are SET PRE‑PRINT (3–5 days before earnings) and scored against actuals. Pure threshold‑counting (X green / Y neutral / Z red), no weighted composite scores ("anyone can argue weights").
3. **9 anti‑hallucination controls** with explicit failure modes:
   - Real‑time price 3‑source verification before any current price quoted.
   - Citation requirements for every primary‑source reference (URL + access date).
   - Adjusted vs as‑reported reconciliation (every add‑back listed).
   - Consensus must include source + analyst count + pull date.
   - Whisper number distinction (published vs Estimize vs buy‑side from drift).
   - Short interest sourcing rule (FINRA primary, 2‑week staleness flag).
   - Terminology: `Missing Data`, `Not Disclosed`, `Not Meaningful`, `⚠️ Est.` — with very specific definitions. **Banned:** "NM" as a default, fabricated "sentiment %", "confidence %", "sustainability %", "retail/institutional bias".
   - Stop‑and‑ask trigger: 4 conditions that force the agent to halt before publishing.
   - Final Verification block (post‑output cell‑tracing pass).
4. **Catalyst Timeline** with explicit source labels: 📌 Confirmed Fact / 🎯 Mgmt‑Guided / ⚠️ Estimate; filled vs hollow dots; color by recency.
5. **Pre‑Print Drift snapshot** (21‑day + 30‑day) — quantifies what the market already priced in before the catalyst.
6. **Section K Options‑Implied Move** — one‑line implied move and actual realized move comparison; no mechanism narrative.
7. **5Y average reference** for the 4 anchor multiples (Fwd P/E Non‑GAAP, Fwd P/FCF, EV/Sales Fwd, FCF Yield TTM) — discounts/premiums vs history.
8. **Audience defensibility** — outputs may be republished to non‑context‑holders (a 1,024‑member group). Forces every Section S number to stand alone.

### What it doesn't do (and shouldn't)
- It is **not a real‑time decision maker**. It is a deliberate quarterly‑cadence research framework.
- It is **not a strategy.** It is a structure for thinking. The actual trades in the friend's group are ad‑hoc swing trades.
- It does not handle intraday flow, options Greeks, or microstructure.

### What we adopt from FriendsStrategy‑1
| FriendsStrategy‑1 element | Where it goes in MoonshotX | Rationale |
|---|---|---|
| **Section S Snapshot structure** | New skill `skills/equity/section-s-snapshot/SKILL.md`. Used by `pretrade_committee_us` and `swing_book_committee` to produce a 1‑screen verdict per ticker. | Forces curated output, kills LLM verbosity. |
| **Section F KPI Hard Threshold Card** | New skill `skills/equity/kpi-thresholds/SKILL.md`. Used by an `earnings_committee` swarm preset (new). Thresholds are set 5 days pre‑print, scored on print day. | Gives our bot a way to play earnings without random LLM chatter. |
| **Scenario Ladder** | Schema added to `SwarmAdvice` for any pre‑trade LLM output: `scenarios: [{label: bull|base|bear, probability, condition, expected_return}]`. Probabilities must sum to 100%, Base ≥ 50%. | Makes LLM outputs testable post‑hoc against realized outcomes. |
| **Pre‑Print Drift snapshot** | New skill `skills/equity/pre-print-drift/SKILL.md`. Auto‑computed in `agents/pipeline.py` for any candidate within 5 trading days of earnings. | Eliminates buying into already‑priced‑in news. |
| **3‑source price verification** | Already partially in `morning_brief.py`. Promote to a hard rule: any current price quoted in agent output must come from `alpaca_snapshot_price` AND `yfinance_price` AND `polygon_price` (or any 2/3) within 2% tolerance. | Catches stale data + LLM hallucination. |
| **Anti‑fabricated‑metric ban** | New skill `skills/equity/anti-hallucination/SKILL.md` injected into every LLM prompt. Explicit list of banned phrases. Pre‑Publication Self‑Check block as a JSON requirement. | Cleans up `agent_logs`. |
| **Citation discipline** | Update `pipeline.py` JSON output schema to require `citations: [{claim, source, url, accessed_at}]` for any non‑numeric statement. Lint in `__tests__/test_batch_pipeline.py`. | Auditability. |
| **Catalyst Timeline (📌🎯⚠️ labels)** | Surface in `Frontend → AgentBrain` page; auto‑built from earnings calendar + FOMC dates + product launch DB. | Fills the frontend; gives traders the "next event" view. |
| **Sector‑rotation tracker (notebook)** | Convert to `trading/sector_rotation.py` (deterministic). Fires every 4h. Outputs a `sector_rotation_score` per ETF that the swing book uses for tilts. | Makes the friend's notebook into a service. |
| **5Y average multiples** | Add to swing book's allocation logic. If SPY P/E is >10% above 5Y avg, reduce SPY weight in `MACRO_ALLOCATIONS["bull"]`. | Long‑horizon valuation context. |
| **One‑chat‑per‑ticker pattern** | Mirror via `data/sessions.db` (FTS5). Each ticker gets a thread of accumulated lessons. Pre‑trade committee searches by ticker before voting. | Per‑name memory parity with friend's framework. |

### What we explicitly do NOT adopt
- The 12‑section quarterly output as a literal report. We cherry‑pick the disciplines, not the cadence.
- Manual one‑chat‑per‑ticker (we automate via persistent memory).
- Section J class‑action exclusion default (US equity bot doesn't need litigation tracking baseline).

---

## 4. Recommended Target Architecture — MoonshotX v1.0 "Lean Hybrid US"

### Layered model (mirrors CEX `v8.1`, tuned for US equities)

```
┌──────────────────────────────────────────────────────────────────────┐
│                    DETERMINISTIC EXECUTION (Tier 1)                  │
│  Alpaca client  ·  Position Manager  ·  EOD Force-Close  ·  Stops    │
└───────────────────────────────▲──────────────────────────────────────┘
                                │ approved intent
┌───────────────────────────────┴──────────────────────────────────────┐
│                       RISK MANAGER (Tier 2)                          │
│  Portfolio-scaled sizing · Regime caps · Cooldown · Earnings blackout│
│  Sector concentration · Per-symbol daily-loss cap · Drawdown halts   │
└───────────────────────────────▲──────────────────────────────────────┘
                                │ posterior ≥ threshold
┌───────────────────────────────┴──────────────────────────────────────┐
│              BAYESIAN DECISION ENGINE (Tier 3) — NEW                 │
│  Per-setup priors update online · Regime-aware thresholds            │
│  consumes SwarmAdvice → veto / proceed_reduced / confidence_adjust   │
└───────────────────────────────▲──────────────────────────────────────┘
                                │
┌───────────────────────────────┴──────────────────────────────────────┐
│                     SETUP PIPELINE                                   │
│  Scanner → Pre-filter (sector, blackout, cooldown, brief avoid)      │
│  → BATCHED LLM PIPELINE (existing, 2 calls)                          │
│  → REGIME ENGINE (NEW) routes to multiple StrategySignals:           │
│    bull   → momentum + breakout                                       │
│    neutral→ momentum + mean_reversion + earnings_drift                │
│    fear   → defensive + mean_reversion (size halved)                  │
│    choppy → mean_reversion only OR sit-out                            │
│    bear   → swing book inverse (TLT/UUP/GLD) + opportunistic shorts   │
└───────────────────────────────▲──────────────────────────────────────┘
                                │ context
┌───────────────────────────────┴──────────────────────────────────────┐
│              SWARM ENGINE — ADVISORY (Tier "0" + skills)             │
│  pretrade_committee_us       earnings_committee                       │
│  morning_brief_synth         postmortem_us                            │
│  regime_oracle_us            nightly_research_us                      │
│  swing_book_committee                                                 │
│                                                                       │
│  Each preset is YAML; agents read SKILL.md files.                     │
│  Each swarm run produces a SwarmAdvice consumed by the Bayesian gate. │
└───────────────────────────────▲──────────────────────────────────────┘
                                │
┌───────────────────────────────┴──────────────────────────────────────┐
│                    LEARNING & EVOLUTION                              │
│  Persistent Memory (JSONL by tag)                                    │
│  Session Search (SQLite FTS5)                                         │
│  Walk-Forward / Monte Carlo / Bootstrap CI                            │
│  Chiron parameter promotion (config/chiron_promotions.json)          │
│  Self-Improver EOD (kept) → escalates to Chiron weekly                │
└──────────────────────────────────────────────────────────────────────┘
```

### Folder layout to add
```
backend/
  agent/                    # NEW — ReAct loop, providers, skills, memory, trace
    loop.py
    providers.py            # OpenRouter / OpenAI / Anthropic / Ollama / Stub
    skills.py               # SKILL.md loader
    persistent_memory.py    # JSONL by tag
    tools.py                # ToolRegistry + Tool base
    context.py
    memory.py
    trace.py
  swarm/                    # NEW
    engine.py
    advice.py
    preset_loader.py
    presets/
      pretrade_committee_us.yaml
      earnings_committee.yaml
      morning_brief_synth.yaml
      regime_oracle_us.yaml
      swing_book_committee.yaml
      postmortem_us.yaml
      nightly_research_us.yaml
  skills/                   # NEW — markdown rulebooks
    equity/
      anti-hallucination/SKILL.md
      pre-print-drift/SKILL.md
      kpi-thresholds/SKILL.md
      section-s-snapshot/SKILL.md
      sector-rotation/SKILL.md
      options-implied-move/SKILL.md
      breadth-stress/SKILL.md
      market-internals/SKILL.md
    risk/
      regime-stress-us/SKILL.md
      correlation-stress-us/SKILL.md
      earnings-window/SKILL.md
    strategy/
      multi-factor-us/SKILL.md
      mean-reversion-us/SKILL.md
      momentum-us/SKILL.md
  research/                 # NEW
    walk_forward.py         # ported from CEX
    monte_carlo.py          # ported from CEX
    bootstrap_ci.py         # ported from CEX
    engine_backtest.py
  session/                  # NEW
    search.py               # SQLite FTS5 ported from CEX
  trading/
    bayesian_engine.py      # NEW (per-setup priors, online learning)
    regime_engine.py        # NEW (multi-strategy router)
    sector_rotation.py      # NEW (from FriendsStrategy-1 notebook)
    chiron.py               # NEW (parameter promoter)
    strategies/             # NEW
      __init__.py
      base.py               # BaseStrategy + StrategySignal
      momentum.py           # ports of CEX vwap_momentum tuned to US bars
      mean_reversion.py
      breakout.py
      earnings_drift.py     # NEW US-specific
    # existing files unchanged: loop.py, position_manager.py, regime.py,
    # hybrid_regime.py, swing_manager.py, scanner.py, alpaca_client.py,
    # earnings.py, momentum.py, correlation.py, market_compare.py,
    # morning_brief.py, risk.py
  agents/                   # existing — pipeline.py + self_improver.py kept
config/
  chiron_promotions.json    # NEW (tracked artifact)
data/
  agent_runs/               # NEW (JSONL traces)
  memory/                   # NEW (JSONL persistent memory)
  sessions.db               # NEW (SQLite FTS5)
docs/
  ARCHITECTURE.md           # rewrite from CEX template
  Lean-Hybrid-US-Dynamics.md
  Agent-Roles.md
  adr/                      # ADR-1..ADR-7 mirrored from CEX
```

### Authority hierarchy (mirrors CEX `Agent-Roles.md`)
```
AlpacaOrder ← Execution ← RiskManager ← Bayesian ← (Setup + ContextAgent +/- Swarm advisory)
```
**Non-Executive Contract**: LLM agents never directly place/cancel orders or mutate hard risk limits. They advise, suggest, or veto only; execution and risk enforcement remain deterministic.

### How `pipeline.py:run_batch` survives the uplift
- `run_batch` becomes the **setup factory**, not the final decision. Its output (one row per candidate) becomes input to:
  1. `BayesianDecisionEngine.decide(setup, swarm_advice, swarm_weight)` — math gate.
  2. `SwarmEngine.run("pretrade_committee_us", inputs={ticker, price, conviction, regime, …})` — LLM debate.
- The Bayesian engine's posterior, after `swarm_advice.confidence_adjust`, must clear the regime‑aware threshold to enter the **risk** tier.
- Cost stays low because the swarm only runs on shortlist (post‑Phase A), and the swarm itself is small (3–4 agents × ~1k tokens × Haiku).

---

## 5. Regime‑Aware Dynamic Gear Shifting

Three orthogonal gears, all driven by the same regime label:

### Gear 1 — Systemic (math). Already partially in MoonshotX.
- `risk.py:REGIME_PROFILES` already adapts: `size_mult`, `target_pos_pct`, `max_pos_cap`, `daily_trade_mult`, `max_new_per_loop`, shorts gate. **Keep & extend.**
- Add: regime → Bayesian threshold map (`bull=0.45, neutral=0.50, fear=0.55, choppy=0.58, bear=0.60, extreme_fear=blocked`). Mirrors CEX `MODE_THRESHOLDS`.
- Add: regime → max simultaneous shorts (already in `risk.py`, but wire to new bayesian engine).

### Gear 2 — Strategy (router). NEW.
- `trading/regime_engine.py:REGIME_WEIGHTS_US` (tunable via runtime overrides) routes to multiple strategies:
  ```python
  REGIME_WEIGHTS_US = {
      "bull":         {"momentum": 0.60, "breakout": 0.25, "mean_reversion": 0.10, "earnings_drift": 0.05},
      "neutral":      {"momentum": 0.40, "mean_reversion": 0.30, "earnings_drift": 0.20, "breakout": 0.10},
      "fear":         {"momentum": 0.20, "mean_reversion": 0.50, "earnings_drift": 0.10, "defensive": 0.20},
      "choppy":       {"mean_reversion": 0.70, "defensive": 0.30},
      "bear_mode":    {"defensive": 0.70, "swing_inverse": 0.30},   # uses swing book TLT/UUP/GLD
      "extreme_fear": {},                                            # all-cash
  }
  ```
- Strategies live as `StrategySignal` emitters (`backend/trading/strategies/base.py`), each with their own `scan` and `check_exit`. The pipeline merges signals from active strategies, weights by regime weight, dedupes per symbol.

### Gear 3 — Cognitive (agents). NEW.
- Every agent prompt (in YAML preset and `pipeline.py`) is enriched with:
  - `current_regime` (string)
  - `regime_confidence` (from hybrid ensemble)
  - `regime_dwell_minutes` (how long we've been in this regime)
  - `recent_pnl_by_regime` (last 7 days, from `self_improver`)
  - `relevant_skills` (loaded from `SkillLoader.matching_skills(setup_text)`)
- Skills like `regime-stress-us/SKILL.md` instruct the agent to be:
  - Skeptical of momentum in `choppy` (require >0.85 conviction).
  - Lenient with breakouts in `bull` (allow 0.55+ conviction).
  - Aggressive about exit speed in `fear` (recommend tighter trails in agent rationale).

### Confirmation hysteresis (port from `RegimeOracleV2`)
- Add `confirmation_steps` (default 3) to `hybrid_regime.py:HybridRegimeManager.get_current()`. A new regime label only replaces the live one after 3 consecutive cycles agree. This is the antidote to the v9.5 whipsaw lesson from CEX.
- Persist regime transitions to `db.regime_history` with `confirmed_at` and `raw_label` for audit.

---

## 6. Multi‑Agent Skill + Swarm Design (US‑specific)

### 7 swarm presets to ship in v1.0

| Preset | Trigger | Agents | Output |
|---|---|---|---|
| **`pretrade_committee_us`** | Bayesian posterior between [threshold − 0.05, threshold + 0.10] (close‑call zone). | bull_thesis, bear_thesis, risk_officer | `SwarmAdvice` with `verdict ∈ {proceed, proceed_reduced, veto, wait}`, `confidence_adjust ∈ [-0.5, +0.5]`, `scenarios` ladder, `monitor_keys`. |
| **`earnings_committee`** | Any candidate within ±5 trading days of earnings. | pre_print_drift, kpi_thresholds, options_implied, risk_officer | Same schema; can hard‑veto or set `proceed_reduced` (50% size). |
| **`morning_brief_synth`** | T‑25 min before market open, every trading day. | macro_analyst, futures_reader, breadth_analyst, news_synthesizer | Replaces the single‑LLM call in `morning_brief.py` with a 4‑agent debate; output is the same brief schema (`expected_regime, hot_sectors, top_picks, avoid_picks, trading_stance`). |
| **`regime_oracle_us`** | Every regime cycle when sentiment vs technical disagree (CEX: ~30% of the time). | sentiment_reader (VIX/F&G), technical_reader (200‑SMA/ATR), breadth_reader, regime_synthesizer | Final regime label + confidence; bypasses the static `_ensemble_regime` rules when LLM debate has high conviction. |
| **`swing_book_committee`** | Before any swing book rebalance (regime change or monthly timer). | macro_rotation_analyst, valuation_analyst (5Y avg multiples), correlation_analyst, risk_officer | Approves / modifies `MACRO_ALLOCATIONS[regime]`. |
| **`postmortem_us`** | Daily 21:00 EST after EOD. Reads closed trades. | trade_reviewer, pattern_synthesizer | Saves lessons to FTS5; flags strategy decay; can _propose_ Chiron promotion. |
| **`nightly_research_us`** | Daily 02:00 EST. | sector_rotation_scanner, earnings_calendar_scanner, options_unusual_scanner, research_compiler | Saves a markdown brief to `data/agent_runs/` and FTS5; populates next morning's brief seeds. |

### 12 SKILL.md files to ship in v1.0
- `equity/anti-hallucination` — banned phrases, citation discipline, 3‑source price verification.
- `equity/pre-print-drift` — 21d + 30d drift snapshot logic.
- `equity/kpi-thresholds` — Section F card structure (set thresholds pre‑print, score on print day).
- `equity/section-s-snapshot` — TL;DR with Scenario Ladder.
- `equity/sector-rotation` — XLK/XLF/XLE/… 200‑SMA + relative strength.
- `equity/options-implied-move` — IV‑based implied move + actual realized.
- `equity/breadth-stress` — % of S&P 500 components above 200‑SMA, advance/decline line.
- `equity/market-internals` — TICK, TRIN, NYAD signals.
- `risk/regime-stress-us` — regime → exposure recommendations.
- `risk/correlation-stress-us` — sector concentration warnings.
- `risk/earnings-window` — blackout windows, partial reduction logic.
- `strategy/multi-factor-us` — composite factor scoring (40% TA, 20% regime, 15% sector‑relative, 15% earnings/macro, 10% options flow).

Each SKILL.md follows the CEX template: YAML frontmatter (`name, category, triggers, inputs, outputs, required_tools`) + body with `When to use`, `Method`, `Output schema`, `Failure modes`, `Examples`.

### `SwarmAdvice` schema (US extension)
Keep CEX `SwarmAdvice` and add a `scenarios` field (FriendsStrategy‑1 inspired):
```python
@dataclass(frozen=True)
class SwarmAdvice:
    preset: str
    run_id: str
    verdict: Literal["proceed", "proceed_reduced", "veto", "wait"]
    confidence_adjust: float                     # [-0.5, +0.5]
    conviction: Literal["high", "medium", "low"]
    thesis_long: str
    thesis_short: str
    risk_gates_triggered: list[str]
    monitor_keys: list[dict]                     # [{metric, threshold, action}]
    scenarios: list[dict]                        # NEW [{label, probability, condition, expected_return}]
    citations: list[dict]                        # NEW [{claim, source, url, accessed_at}]
    cost_usd: float
    latency_ms: int
```

`scenarios` and `citations` are validated in `SwarmAdvice.from_text()` to enforce the FriendsStrategy‑1 disciplines.

---

## 7. Backtesting & Research Harness

Port from CEX `src/research/`:
- `walk_forward.py` — `run_walk_forward(pnls, in_sample_pct=0.6, n_windows=5)` returns `WalkForwardResult` with `avg_degradation`, `stable: bool`, `recommendation`.
- `monte_carlo.py` — `run_monte_carlo(pnls, initial_equity=100k, n_paths=1000)` returns p10/25/50/75/90 final equity, max DD, ruin probability, Sharpe.
- `bootstrap_ci.py` — confidence intervals on win rate, expectancy.
- `engine_backtest.py` — replay historical bars through a `StrategySignal` emitter, simulate position manager, output trade ledger.

US‑specific additions:
- **Polygon S3 historical data ingest** (`research/ingest_polygon.py`) — minute bars + corporate actions for backtesting. Equivalent to CEX `ingest_binance.py`.
- **Earnings ledger** — historical earnings beats/misses + price reaction map. Used by `earnings_drift` strategy.
- **Sector‑relative backtest** — for any candidate, also backtest "buy ticker, short sector ETF" pair to estimate alpha.

CLI entrypoints (mirror CEX `scripts/`):
- `scripts/backtest.py --strategy momentum_us --period 2024-01-01:2025-12-31`
- `scripts/run_engine_backtests.py` — runs all strategies for a period.
- `scripts/nightly_postmortem.py` — invoked by cron at 21:30 EST.
- `scripts/refresh_warehouse.py` — daily Polygon pull.

---

## 8. Self‑Evolution Loop

### Two parallel loops, one human gate (mirror CEX)

**Loop 1 — Hard math (runtime only)**
- `BayesianDecisionEngine.update_prior(setup_type, won)` after every closed trade.
- `QuantMutator` (NEW) — adjusts Bayesian threshold and minimum TA score based on rolling WR / PnL. Bounded ±0.05 around defaults.

**Loop 2 — Cognitive memory (persistent)**
- After every closed trade, `postmortem_us` swarm distills lessons into `data/sessions.db` (FTS5) tagged by `ticker, regime, setup_type, close_reason, lesson_type`.
- Pre‑trade committee searches FTS5 by `ticker` AND `regime` before voting. If a relevant lesson exists, the bear thesis gets a head‑start.

**Human‑in‑the‑loop sync (Chiron promotion)**
- `chiron.py` runs every 6 hours. Looks at parameter‑proposal queue from `self_improver` and `nightly_research_us`. If a proposal has been confirmed by N≥3 successful applications in shadow mode, **promotes** it to `config/chiron_promotions.json` (tracked artifact).
- A `scripts/pull-brain.sh` mirrors CEX `vm3.sh pull-brain`: scp's `chiron_promotions.json` and `data/sessions.db` from production back to the developer's laptop. Human reviews `git diff` and decides whether to commit.

### Promotion gates (port `portfolio/promotion_gates.py`)
For any new strategy or parameter set, the rollout ladder:
- `paper` → `micro (5% AUM)` → `small (10%)` → `half (50%)` → `full (100%)` → `growth_leverage (margin)`.
- Each step requires:
  - ≥7 days runtime, ≥20 events.
  - 0 reconciliation errors.
  - Drawdown within expected envelope (computed from backtest p90).
  - Human approval (script asks).

---

## 9. Roadmap (8 phases, ~6 weeks)

> Detailed steps, file diffs, tests, and acceptance criteria are in `MoonshotX-Uplift-DevHandoff.md`.

| Phase | Days | Goal | Gate |
|---|---|---|---|
| **P0 — Foundation** | 1 | Add empty `agent/`, `swarm/`, `skills/`, `research/`, `session/` packages. New env vars (`AGENT_PROVIDER`, `SWARM_ENABLED=false`, …). `pyyaml`, `httpx` deps. | `pytest` green, no behavioral change. |
| **P1 — Provider abstraction + AgentLoop** | 2 | `agent/providers.py` (5 backends + Stub), `agent/loop.py` (5‑layer compression), `agent/trace.py`, `agent/persistent_memory.py`. | `tests/test_agent_loop.py` green; 200‑message conversation compresses without losing goal. |
| **P2 — Skills system** | 2 | `agent/skills.py` SkillLoader. Author 12 SKILL.md files. Bridge tools (`load_skill_tool`, `moonshot_data_tool`, `remember_tool`, `session_search_tool`). | `tests/test_skills_loader.py` green; ≥12 skills loaded; hot‑reload works. |
| **P3 — Swarm engine + 7 presets** | 3 | `swarm/engine.py`, `swarm/advice.py`, `swarm/preset_loader.py`, 7 YAML presets. | `tests/test_swarm_engine.py` and `test_swarm_pretrade_us.py` green via `StubChatLLM`. |
| **P4 — Bayesian engine + regime engine** | 3 | `trading/bayesian_engine.py` ported & tuned for US setups. `trading/regime_engine.py` with `REGIME_WEIGHTS_US`. Confirmation hysteresis added to `hybrid_regime.py`. | `tests/test_bayesian_us.py` green; pipeline still produces same output for the dominant momentum case. |
| **P5 — Strategy library + research utils** | 3 | `trading/strategies/{momentum, mean_reversion, breakout, earnings_drift, defensive}.py`. `research/{walk_forward, monte_carlo, bootstrap_ci, engine_backtest}.py`. CLI scripts. | `tests/test_strategies_us.py` green; `scripts/backtest.py momentum_us` runs end‑to‑end on 1y minute data. |
| **P6 — Wire it all into `loop.py` + Chiron** | 2 | `trading/loop.py` calls `regime_engine.scan(...)` for additional StrategySignals; pipeline output goes through Bayesian → Swarm → Risk → Execute. `chiron.py` promotion runs every 6h. | `tests/test_e2e_us.py` green; live paper run for 24h matches expected behavior; `agent_logs` show `bayesian_posterior`, `swarm_run_id`, `swarm_verdict` per trade. |
| **P7 — Frontend + Intelligence API + Documentation** | 2 | `/api/intelligence/{status, skills, memory, presets, traces, run}` endpoints. New `Intelligence` page in React frontend. `ARCHITECTURE.md`, `Lean-Hybrid-US-Dynamics.md`, `Agent-Roles.md` docs. | Frontend renders skill list, memory entries, preset runs; manual swarm trigger works. |

**Total elapsed:** ~18 working days. Compatible with running production trading throughout because all changes are additive until P6.

---

## 10. Risks & Mitigations

| Risk | Mitigation |
|---|---|
| **Swarm latency adds time to entries.** | Cap swarm runs at `pretrade_committee_us`; only trigger on close‑call posteriors (~10–15% of candidates). Hard 5s timeout per agent; preset's `pretrade_committee_us` only has 3 agents → ≤7s. |
| **LLM hallucinations cost money.** | (a) Every agent has the `equity/anti-hallucination` skill in its system prompt. (b) `SwarmAdvice.from_text` validates JSON schema and rejects fabricated metrics. (c) Math gate (Bayesian) is the only authority — a perfect veto from agents costs nothing, a perfect proceed cannot bypass risk caps. |
| **Cost blowout.** | Per‑swarm‑run budget `AGENT_MAX_RUN_USD=0.20`. Daily ceiling alarm at $5/day. Stub provider in tests. Every preset has `max_iterations` and `timeout_seconds`. |
| **Whipsaws on regime change.** | Confirmation hysteresis (3 consecutive cycles) before label flips. Per‑regime cooldowns (don't enter for first 5 min after regime flip). |
| **Strategy decay invisible.** | Nightly `walk_forward` runs with alarms when `avg_degradation < -0.30`. `postmortem_us` flags issues. |
| **Production drift between local and live.** | `pull-brain` script every Friday + git diff before merge. `chiron_promotions.json` is the only mutable config artifact in the repo (tracked). |
| **Existing batched pipeline regressions.** | All current `__tests__/test_batch_pipeline.py` tests stay green throughout. Add regression guard: any cycle that approves a trade must record `bayesian_posterior >= threshold` AND `swarm_run_id != None`. |
| **MongoDB collection sprawl.** | Pre‑declare collections: `swarm_runs`, `swarm_advice`, `regime_history`, `chiron_promotions`, `walk_forward_runs`, `monte_carlo_runs`. Compact via TTL on `swarm_runs` (90 days). |

---

## 11. Success Metrics

### Operational (week 4)
- ≥99% of trade decisions logged with `bayesian_posterior`, `swarm_advice.verdict`, `regime`, `setup_type`.
- 0 unscheduled outages from swarm path; swarm fail‑open works.
- `agent_logs` query returns full audit trail per trade (LLM cost, latency, agents, citations).

### Quality (week 8)
- ≥30% reduction in close‑call false positives (trades that hit stop within 30 min): measured by `quick_reversal` close reason in `self_improver`.
- ≥1 Chiron promotion per week applied successfully via human review.
- Pre‑print drift skill prevents ≥80% of "buying tops" trades within 5 days of earnings.

### Strategy (week 12)
- Multi‑strategy regime engine fills >50% of cycles in `neutral`/`fear`/`choppy` that previously sat idle.
- `walk_forward.avg_degradation > -0.20` for every active strategy.
- Sharpe (rolling 30d) ≥ 1.0; max DD < 8%.

### Anti‑hallucination (continuous)
- 0 fabricated metrics in `agent_logs` (lint by `tests/test_agent_log_lint.py`).
- 100% of LLM JSON outputs valid against `SwarmAdvice` schema.
- 100% of Section S snapshots have `Σ scenario.probability == 1.0` and `base.probability >= 0.50`.

---

## 12. Final Recommendations (Priority Order)

1. **Do P0 + P1 + P2 this week.** They are pure additions, zero behavioral risk, and unlock everything downstream.
2. **Don't touch `pipeline.py:run_batch` until P6.** It is the single biggest cost win in the codebase. Wrap it; don't replace it.
3. **Adopt FriendsStrategy‑1 disciplines first as `equity/anti-hallucination` + `equity/section-s-snapshot` + `equity/kpi-thresholds` SKILL.md files.** They cost almost nothing to author, immediately raise the floor on every LLM call.
4. **Keep `morning_brief.py` working unchanged through P3.** Replace its single LLM call with `morning_brief_synth` swarm in P4 only after the swarm engine is proven.
5. **Run the swing book on the new infrastructure first** (`swing_book_committee`). It's lower‑frequency, easier to validate, and the ETF universe is small. Treat it as the "rehearsal stage" for the full uplift.
6. **Defer real shorts beyond `bear_mode`** until walk‑forward stabilizes. CEX's bear regime is currently 0% weight after 1,069 shadow signals — be skeptical of US bear shorts too without validation.
7. **Tag every trade `is_paper` AND `is_canary` from day 1.** CEX still suffers from paper/live data contamination — don't repeat this.
8. **Mirror `Agent-Roles.md` in your repo** so every agent has a documented `Authority Tier`, `Cost Budget`, `Default On/Off`, and `Kill‑Switch Env Var`.

---

## Appendix A — Mapping table (CEX → MoonshotX)

| Moonshot‑CEX file | MoonshotX equivalent | Notes |
|---|---|---|
| `src/bayesian_engine.py` | `backend/trading/bayesian_engine.py` (NEW) | Same online‑learning prior + threshold pattern. |
| `src/strategies/regime_engine.py` | `backend/trading/regime_engine.py` (NEW) | `REGIME_WEIGHTS_US` map; merge with `pipeline.py:run_batch` output. |
| `src/strategies/base.py` | `backend/trading/strategies/base.py` (NEW) | `BaseStrategy` + `StrategySignal`. |
| `src/agent/loop.py` | `backend/agent/loop.py` (NEW) | 5‑layer compression. |
| `src/agent/providers.py` | `backend/agent/providers.py` (NEW) | Replaces `emergentintegrations/llm/chat.py` long‑term, but coexist short‑term. |
| `src/agent/skills.py` | `backend/agent/skills.py` (NEW) | SkillLoader. |
| `src/swarm/engine.py` | `backend/swarm/engine.py` (NEW) | DAG executor. |
| `src/swarm/advice.py` | `backend/swarm/advice.py` (NEW) | Add `scenarios`, `citations`. |
| `src/swarm/presets/*.yaml` | `backend/swarm/presets/*.yaml` (NEW) | 7 US‑tuned presets. |
| `src/research/walk_forward.py` | `backend/research/walk_forward.py` (NEW) | Direct port. |
| `src/research/monte_carlo.py` | `backend/research/monte_carlo.py` (NEW) | Direct port. |
| `src/portfolio/regime_oracle.py` (`classify_v2` + `backtest_labels` w/ confirmation) | Extension to `backend/trading/hybrid_regime.py` | Add `confirmation_steps=3`. |
| `src/chiron.py` + `config/chiron_promotions.json` | `backend/trading/chiron.py` + `config/chiron_promotions.json` (NEW) | Parameter promoter. |
| `src/agent/persistent_memory.py` | `backend/agent/persistent_memory.py` (NEW) | JSONL by tag. |
| `src/session/search.py` | `backend/session/search.py` (NEW) | SQLite FTS5. |
| `scripts/vm3.sh pull-brain` | `scripts/pull-brain.sh` (NEW) | Mirror for MoonshotX deployment box. |
| `docs/Agent-Roles.md` | `docs/Agent-Roles.md` (NEW) | Document authority tiers. |
| `docs/ARCHITECTURE.md` | `docs/ARCHITECTURE.md` (rewrite) | Replace with Lean Hybrid US version. |

## Appendix B — What MoonshotX keeps unchanged (do not touch)

- `backend/agents/pipeline.py:run_batch` — the cost win.
- `backend/trading/morning_brief.py` — until P4.
- `backend/trading/position_manager.py` — battle‑tested exit logic.
- `backend/trading/alpaca_client.py` — broker layer.
- `backend/trading/correlation.py`, `earnings.py`, `market_compare.py`, `momentum.py`, `scanner.py` — all kept.
- `backend/trading/risk.py:REGIME_PROFILES` — extend with shorts gate, do not rewrite.
- `backend/trading/hybrid_regime.py` — extend with confirmation hysteresis.
- `backend/agents/self_improver.py` — kept; postmortem swarm augments, doesn't replace.
- `backend/server.py` — additive endpoints only.
- React frontend — additive `Intelligence` page only.

---

*End of Insights Report. See `MoonshotX-Uplift-DevHandoff.md` for the implementation playbook.*
