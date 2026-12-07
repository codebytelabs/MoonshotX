# MoonshotX Repo Audit, Dec 2026 Market Fit & Dual-Repo Fork Playbook

> **Date:** 2026-12-07
> **Scope:** Full technical audit of `/Users/vishnuvardhanmedara/MoonshotX`, December 2026 macro/regulatory alignment, teardown of `Jakeschincariol/trader-skill` + `day-trader-skill`, and step-by-step non-destructive fork playbook.
> **Verdict:** **Repurpose, do NOT scrap.** Split cleanly into two independent repositories (**`MoonshotX` Intraday** + **`MoonshotX-HedgeFund`**) sharing a slim `moonshot-core` package, and run both live as a Core-Satellite Capital Barbell.

---

## 1. Ground-Truth Repo Audit (217 Files · 2,647 Graph Nodes · 3,499 Edges)

The repo already holds ~80% of the hard engineering required for institutional-grade autonomous trading. Most retail bots lack broker abstraction, crash-safe cooldown persistence, and statistical walk-forward harnesses. MoonshotX has them, alongside 7 critical bugs/stubs created during rapid mid-2026 pivots.

### 1.1 Assets Worth Keeping (The 80% Gold)

| Subsystem | Exact Files | What Works Today |
|---|---|---|
| **Broker & Multi-Account Chassis** | `backend/server.py` (`get_components()`, L85–160), `backend/trading/alpaca_client.py`, `backend/trading/ibkr_client.py`, `backend/trading/moomoo_client.py` | Clean separation between `_data_broker` (`AlpacaClient`) and `_execution_broker` (`Alpaca`, `IBKR`, `Moomoo` via `BROKER` env var). |
| **Leader/Consumer Signal Bus** | `backend/trading/signal_bus.py` (`SignalBus`) | Shared MongoDB `moonshotx_shared` publishes regime snapshots, morning briefs, and 10-min TTL trade signals from 1 `BRAIN_MODE=leader` to N `BRAIN_MODE=consumer` accounts at zero duplicate LLM cost. |
| **Hard Deterministic Risk Rails** | `backend/trading/risk.py` (`RiskManager`), `backend/trading/correlation.py`, `backend/trading/earnings.py` | Portfolio-scaled $\log_2$ max positions, 3% daily loss circuit breaker (`max_daily_loss_pct`), 15% drawdown kill switch (`max_drawdown_pct`), sector concentration guard, earnings blackout, pending-buy order dedup (`backend/trading/loop.py:414`). |
| **Crash-Safe Position Manager** | `backend/trading/position_manager.py` (`PositionManager`) | MongoDB-persisted 2h re-entry cooldowns (`load_cooldowns`), breakeven stop (`+2.0% -> +0.3%`), trailing HWM stop (`+3.0%` / `2.5%` trail), quick-reversal exit (`-2.2%` in `30m`), momentum-fade exit, EOD force-flat at 15:45 ET. |
| **Zero-Framework Agent & Swarm** | `backend/agent/loop.py`, `backend/agent/providers.py`, `backend/agent/skills.py`, `backend/swarm/engine.py`, `backend/trading/chiron.py` | Pure `httpx` LLM abstraction (OpenRouter/Ollama/Stub), 5-layer context compaction, hot-reloading `SkillLoader` (12 `SKILL.md` rulebooks from `FriendsStrategy-1` v8.3), SQLite FTS5 episodic search (`backend/session/search.py`), topological DAG `SwarmEngine`, and `Chiron` promotion to `config/chiron_promotions.json`. |
| **Statistical Research Harness** | `backend/research/{walk_forward,monte_carlo,bootstrap_ci,engine_backtest,stats}.py` | Includes Bailey & López de Prado `deflated_sharpe()` and `probabilistic_sharpe()` (`stats.py`) to catch overfitting before live capital touches a strategy. |
| **Hedge Fund Prototype** | `backend/fund/{engine,sleeves,scoring,allocator,rebalancer,monitor,routes}.py` | Multi-sleeve factor ranking, cross-sectional z-scoring (`scoring.py`), PyPortfolioOpt `HRPOpt` + inverse-vol fallback (`allocator.py`), notional drift-band rebalancer (`rebalancer.py`), and thesis-decay monitor (`monitor.py`). |

### 1.2 Critical Bugs, Stubs & Split-Brain Hazards Found

1. **Git & Runtime Split-Brain Hazard (`HIGHEST RISK`):**
   - Local git points to two remotes: `origin` (`codebytelabs/MoonshotX.git`, `fa9ada0`, pure intraday) and `hedge` (`codebytelabs/MoonshotX-HedgeFund.git`, `aa12c79`, plus 18 uncommitted modified/untracked files).
   - `backend/trading/loop.py` (L134–250, L333–338, L386–398, L434–442) branches on `FUND_MODE` / `DISABLE_INTRADAY` inside the same loop. Intraday **must** liquidate 100% by 15:45 ET (`_force_close_all_eod`); Hedge Fund **must** hold ~95% overnight. One bad `.env` fallback (`except Exception: _fund = True` at L336 and L391) can accidentally hold day-trade positions overnight or liquidate core fund holdings at 15:45 ET.
2. **Hardcoded Summer Timezone Bug (`UTC-4`) in Strategies:**
   - `backend/trading/strategies/breakout.py:9` and `backend/trading/strategies/vwap_reclaim.py:8` hardcode `_ET = timezone(timedelta(hours=-4))` (`# July = EDT`).
   - In winter (`EST = UTC-5`, November through March, including December 2026), 9:30 AM ET open detection and the `10:00-14:30` VWAP reclaim window fire **1 full hour off** from the actual NYSE tape. Fix: `ZoneInfo("America/New_York")` plus an explicit NYSE holiday/early-close calendar.
3. **4 of 6 Intraday Strategies Are Empty Stubs & `RegimeEngineUS` Is Orphaned:**
   - `backend/trading/strategies/mean_reversion.py` (7 lines), `momentum.py`, `earnings_drift.py`, and `defensive.py` return `None`. Only `breakout.py` (1-bar 5m ORB, long-only) and `vwap_reclaim.py` (long-only) emit signals.
   - `backend/trading/regime_engine.py` (`RegimeEngineUS`, 20 lines) is never imported or invoked by `loop.py`.
4. **Single-Agent "Fake Swarm" & Legacy Regime Wiring:**
   - `backend/swarm/presets/pretrade_committee_us.yaml` defines **1 single agent** (`lead_analyst`) roleplaying both bull and bear inside one prompt (`timeout_ms: 90000`, clipped by `SwarmEngine.run(..., timeout_seconds=30)`), eliminating adversarial isolation.
   - `backend/server.py:130` instantiates legacy `RegimeManager` instead of `HybridRegimeManager` (`backend/trading/hybrid_regime.py`), missing SPY 200-SMA + ATR percentile ensemble and 3-bar confirmation hysteresis.
5. **Non-Bayesian Math & Ephemeral Priors:**
   - `backend/trading/bayesian_engine.py:28-30` computes `posterior = prior * (ta_score / 50.0)`, which is linear scaling capped at `0.99`, not a log-odds Bayesian update.
   - `self.priors` lives only in RAM and resets on every process restart or deploy.
6. **Hedge Fund Factors Are 50% Heuristic / Proxy Stubs:**
   - `backend/trading/loop.py:180` calls `FundEngine(self.db, data_broker=self.data_broker)` with `llm_fn=None`. As a result, `backend/fund/narrative.py` **always** hits `_heuristic()`, scoring `narrative`, `innovation`, `partnerships`, and `relative_market` solely from `news_count` and `mcap > 50B`.
   - `backend/fund/fundamentals.py` uses `yfinance` `heldPercentInstitutions` as a fake proxy for `institutional_political` (explicitly documented on line 34 as "NOT true political/13F flow"), and `_edgar_fundamentals()` merely adds `min(1.5, count_of_10Q * 0.15)` without parsing revenue, margins, or cash flow from XBRL.
7. **Cross-Sleeve Ticker Collision & Budget Leak in `allocator.py`:**
   - `backend/fund/sleeves.py` duplicates 8 mega-caps (`BRK-B`, `JPM`, `XOM`, `UNH`, `COST`, `WMT`, `V`, `MA`) across both `CORE_UNIVERSE` and `VALUE_UNIVERSE`.
   - `backend/fund/allocator.py:124-137` runs `HRPOpt` per 3–5 stock sleeve independently and merges via `merged[t] = max(merged.get(t, 0.0), wt)`. That ignores cross-sleeve covariance and silently leaks the overwritten sleeve budget into unallocated `CASH`.

---

## 2. December 2026 Market Regime & Regulatory Fit

| Dimension | Dec 2026 Reality | Why Old MoonshotX Fails | Required Adaptation |
|---|---|---|---|
| **Monetary Policy** | Fed resumed tightening (+25 bps FOMC hike priced in amid sticky inflation and resilient GDP). Higher discount rates. | Hedge Fund `swing_manager` / defensive logic assumes `TLT` hedges `fear`/`bear_mode`. Long-duration bonds lose money during rate hikes. | Gate `TLT` above its 200-SMA; default defensive ballast to `BIL`/`SHY` (short T-bills ~4.5–5% yield) + `GLD` + `XLE`. Filter `disrupt` sleeve for positive FCF / Rule-of-40. |
| **Volatility & Tape** | S&P 500 consolidating ~17x fwd P/E after Q4 correction; VIX bouncing between high teens and 20s+ after >40 autumn spikes. Violent FOMC/CPI/NFP intraday swings. | Intraday relies on long-only 1-bar 5m ORB (`breakout.py`), getting whipsawed on range/fade days; `mean_reversion.py` is empty; no macro event freeze. | Upgrade to 15m ORB + `TimeMachine` empirical filter + implement `mean_reversion.py` (RSI/VWAP-sigma) + add `short_breakdown.py` + freeze new entries +/-15m around CPI/NFP and 14:00–14:45 ET on FOMC days. |
| **Sector Rotation** | Capital rotating out of crowded mega-cap AI/semis into **Financials (`XLF`)**, **Industrials (`XLI`)**, **Energy (`XLE`)**, **Staples (`XLP`)**, and Equal-Weight (`RSP`). | Intraday `BROAD_WATCHLIST` and `CORE_UNIVERSE` skew heavily mega-cap tech; Hedge Fund `rebalancer` only compares against cap-weighted assumptions. | Weight `value` + `smart_money_catalyst` pods alongside `core`; benchmark Hedge Fund against both `SPY` and `RSP` (Equal-Weight S&P 500). |
| **FINRA PDT Rule Change** | **FINRA Regulatory Notice 26-10 (effective June 4, 2026)** removed the $25,000 Pattern Day Trader minimum (brokers phasing in through Oct 20, 2027). | `risk.py` hard-caps `<$25k` accounts rigidly without broker-level PDT toggle. | Support agile small-capital intraday pods ($1k–$25k) cleanly while keeping a configurable `pdt_guard` boolean for legacy brokers still phasing in Notice 26-10. |

---

## 3. Teardown: `Jakeschincariol/trader-skill` & `day-trader-skill`

### 3.1 Honest Verdict on "4% in 2 Days ($50 -> $52)"

Reviewers citing "$50 -> $52 (+4% in 2 days)" are reporting a **1–2 trade discretionary sample ($2 profit)**, not an automated alpha engine. Two days of compounding at 2%/day is statistically indistinguishable from coin-flip variance and fails `deflated_sharpe()`. Neither repo places orders autonomously ("no trade goes through until you say yes" via manual chat confirmation + Alpaca MCP).

### 3.2 Why Both Repos Are Still High-Leverage Engineering Gold

1. **Architecture Validation:** The author independently reached the exact two-repo split you are asking about: **`trader-skill`** (v1: fundamental research, 13F copycat, Congress PTRs, tax-lot harvesting, drift rebalancing) and **`day-trader-skill`** (v2: universe scanner, ORB entry timer, ATR/R-multiple exit planner, 10,000-run intraday `TimeMachine`).
2. **Zero-Dependency Public Data Adapters:** Every tool is pure Python standard library hitting free public APIs (SEC EDGAR CompanyFacts XBRL, SEC 13F XML, SEC 8-K Atom feeds, House Clerk PTR PDFs/index, Nasdaq Trader `nasdaqlisted.txt`, Yahoo v8/spark) with built-in rate-limit politeness and offline test fixtures.
3. **5 Modules Already Installed Locally:** `/Users/vishnuvardhanmedara/skills/` already contains `sec-13f-copycat` (`edgar13f.py`), `sec-xbrl-analyst` (`facts.py`), `congress-ptr-tracker` (`ptr.py`), `sec-8k-news` (`news.py`), and `tax-lot-harvester` (`lots.py`).

### 3.3 Module Harvest Matrix (Zero Reinvention via Ponytail Ladder)

| External Module | Source Repo | Target Repo | Exact Integration Role |
|---|---|---|---|
| `trader-timemachine/timemachine.py` | `day-trader-skill` | **Intraday** | Port core algorithm into `backend/trading/timemachine.py`: 10,000-path intraday slot bootstrap + 59-session historical rule replay using cached Alpaca 5m bars (`<80ms` vectorized) as mandatory pre-trade expectancy gate. |
| `trader-scanner/scan.py` | `day-trader-skill` | **Intraday** | Port Nasdaq Trader `nasdaqlisted.txt` + `otherlisted.txt` filter (strips SPACs/warrants/ETNs/preferreds) and pre-market daily setups (`breakout_20d`, `bull_flag`, `reclaim_ma20`, `oversold_bounce`). |
| `trader-entry/entry.py` & `trader-exit/exit.py` | `day-trader-skill` | **Intraday** | Port NYSE 2026–2027 holiday/early-close calendar, closed-bar interval grid validation (never trade half-formed ticks), `MIN_RISK_PCT = 0.05%` spread guard, and R-multiple target math (`1R` / `2R` / `or-mid` / `atr:1.5`). |
| `trader-analyst/facts.py` | `trader-skill` (installed) | **Hedge Fund** | Replace fake `yfinance` proxy in `fund/fundamentals.py` with exact SEC EDGAR XBRL CompanyFacts (quarterly revenue, operating income, diluted EPS, margins, YoY/QoQ growth). |
| `trader-copycat/edgar13f.py` | `trader-skill` (installed) | **Hedge Fund** | Replace fake `heldPercentInstitutions` in `fund/fundamentals.py` with real 13F-HR XML QoQ diffs across curated institutional managers (new initiations, adds, trims, exits). |
| `trader-pelosi/ptr.py` | `trader-skill` (installed) | **Hedge Fund** | Add real House Clerk PTR filing tracker feeding `smart_money_catalyst` pod and `institutional_political` factor score. |
| `trader-news/news.py` | `trader-skill` (installed) | **Both** | Feed real-time SEC 8-K Atom filings (Item 2.02 earnings, Item 5.02 exec exits, Item 1.01 M&A) into Intraday `earnings_drift` / risk veto and Hedge Fund `monitor.py`. |
| `trader-tax/lots.py` | `trader-skill` (installed) | **Hedge Fund** | Upgrade `fund/rebalancer.py` with HIFO tax-lot selection, 30-day IRS wash-sale blocking, and year-end tax-loss harvesting. |

---

## 4. The Fork Decision: Split Into Two Repos + Run Both Live

| Option | Pros | Cons | Verdict |
|---|---|---|---|
| **A. Single Repo w/ `FUND_MODE` Flag (Current)** | One codebase to deploy | Split-brain EOD liquidation risk (`loop.py` fallback `_fund = True`), cluttered React routes, slow tests, intraday & tax-lot wash-sale collisions if sharing an account. | **Reject** |
| **B. Two Clean Repos + Shared Core + Capital Barbell** | Zero accidental EOD/hold cross-contamination; clean product UX per mission; separate broker accounts & VMs; orthogonal return streams (intraday cash flow + multi-month compounding). | Requires maintaining a thin shared `moonshot_core` package (broker clients, `SwarmEngine`, `AgentLoop`, `research/`). | **RECOMMENDED** |
| **C. Sunset One Route Completely** | Half the engineering surface | Leaves either daily volatility harvesting (Intraday) or secular/13F/fundamental compounding (Hedge Fund) idle; single-strategy drawdown risk. | **Reject** |

### Recommended Capital & Infrastructure Barbell
- **Core Book (75–85% capital) -> `MoonshotX-HedgeFund` on VM5 (`http://212.147.232.52:8889`):** Dedicated Alpaca/IBKR Account A. Weekly IC research, monthly tax-aware rebalance, daily 8-K thesis monitoring.
- **Satellite Book (15–25% capital) -> `MoonshotX` (`MoonshotX-Pulse` Intraday) on VM3 / VM4:** Dedicated Alpaca Leader (`BRAIN_MODE=leader` on `:8001`) + IBKR Singapore / Moomoo Consumer (`BRAIN_MODE=consumer` on `:8002`) via `SignalBus`. Flat 100% by 15:45 ET daily.
- **Never run both bots on the same brokerage sub-account** (prevents intraday sells from triggering 30-day wash sales or margin collisions on core fund holdings).

---

## 5. Step-by-Step Non-Destructive Git Separation Playbook

> **Safety Rule:** Execute Steps 1–3 only after inspecting `git diff` on the current uncommitted files so zero in-progress `fund/` or `research/` work is lost.

### Step 1: Snapshot & Push Current Hedge Fund Work to `hedge` Remote
```bash
cd /Users/vishnuvardhanmedara/MoonshotX
git checkout -b feat/hedgefund-sleeves-mvp
git add backend/fund/ backend/research/ backend/tests/test_fund_*.py backend/tests/test_research_harness.py \
        frontend/src/components/Layout.jsx frontend/src/pages/Allocation.jsx frontend/src/pages/Dashboard.jsx \
        scripts/vm5.sh backend/env.account3.example Docs/
git commit -m "feat(fund): multi-sleeve allocator, rebalancer, and deflated Sharpe harness"
git push hedge feat/hedgefund-sleeves-mvp:main
```

### Step 2: Materialize Standalone `MoonshotX-HedgeFund` Repo
```bash
cd /Users/vishnuvardhanmedara
git clone https://github.com/codebytelabs/MoonshotX-HedgeFund.git MoonshotX-HedgeFund
cd MoonshotX-HedgeFund
# Strip intraday-only files once verified:
# - backend/trading/position_manager.py (intraday scalping)
# - backend/trading/strategies/{breakout,vwap_reclaim,mechanical,reversal}.py
# - replace TradingLoop intraday branches with dedicated backend/fund/scheduler.py
```

### Step 3: Clean `MoonshotX` (Intraday Repo) Back to Pure Intraday Chassis
```bash
cd /Users/vishnuvardhanmedara/MoonshotX
# Save Docs/ and ibkr work cleanly first, then switch back to main
git checkout main
# Preserve research/stats.py and ibkr_client.py + start_ibkr.sh + Docs/ on an intraday uplift branch
git checkout -b feat/intraday-v2-prep origin/main
git checkout feat/hedgefund-sleeves-mvp -- backend/research/stats.py backend/trading/ibkr_client.py start_ibkr.sh Docs/
# Remove fund-mode contamination once MoonshotX-HedgeFund is verified:
# - Remove hedge remote: git remote remove hedge
# - Remove FUND_MODE / DISABLE_INTRADAY branches from backend/trading/loop.py
# - Keep backend/agent/, backend/swarm/, backend/research/, backend/trading/
```

### Step 4: Extract `moonshot-core` (Shared Package — Ponytail Rule: No Duplicated Broker/Swarm Code)
Once both repos pass tests independently, move only stable cross-repo primitives into a slim installable package (`pip install -e ../moonshot-core` locally or pinned Git tag in `requirements.txt`):
- `moonshot_core/brokers/`: `alpaca_client.py`, `ibkr_client.py`, `moomoo_client.py`
- `moonshot_core/agents/`: `providers.py`, `loop.py`, `skills.py`, `persistent_memory.py`, `trace.py`, `swarm/engine.py`, `swarm/advice.py`
- `moonshot_core/research/`: `walk_forward.py`, `monte_carlo.py`, `bootstrap_ci.py`, `stats.py`
- `moonshot_core/edgar/`: shared `news.py` (SEC 8-K Atom + RSS adapter)

### Step 5: VM & Port Allocation Matrix

| VM | Repo | Process | Port | Broker / Role |
|---|---|---|---|---|
| **VM3** | `MoonshotX` (Intraday) | `uvicorn` + `nginx` | `:8001` / `:8889` | Alpaca Paper/Live (`BRAIN_MODE=leader`) |
| **VM4** | `MoonshotX` (Intraday) | `start_ibkr.sh` + IB Gateway | `:8002` (API), `:4002` (GW) | IBKR Singapore (`BRAIN_MODE=consumer`, data from Alpaca) |
| **VM5** | `MoonshotX-HedgeFund` | `uvicorn` + `nginx` | `:8001` / `:8889` | Alpaca Account 2 / IBKR Fund Account (Core Book) |
