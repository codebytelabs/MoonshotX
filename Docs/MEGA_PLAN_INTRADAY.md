# Mega Plan 1: `MoonshotX-Pulse v2.0` — Multi-Agent Intraday Automation System

> **Repository:** `codebytelabs/MoonshotX` (pure intraday fork)
> **Target Runtime:** VM3 (`Alpaca Leader`, `:8001`) + VM4 (`IBKR Singapore / Moomoo Consumer`, `:8002`)
> **Mission:** Autonomous US equity intraday trading, 100% flat before market close, engineered for December 2026 hawkish-Fed volatility, sector rotation, and post-PDT (`FINRA 26-10`) small-to-medium capital efficiency.

---

## 1. Executive Pitch & Core Thesis

Intraday trading fails when LLMs try to pick entries from raw candles or when one rigid strategy (long-only 5-min ORB) gets ground down in choppy, rate-sensitive sessions.

**`MoonshotX-Pulse v2.0` splits intelligence cleanly by latency and authority:**
1. **Deterministic Math & Empirical Replay Own Signal Generation (<100ms):** 5 specialized strategy pods routed by a 3-bar hysteresis Regime Engine generate candidate setups, then pass through **`TimeMachine`** (`Jakeschincariol/day-trader-skill` ported onto cached Alpaca 60d x 5m bars) to run 10,000 time-of-day bootstrap paths + 59-session historical replay before risking a cent.
2. **Adversarial Multi-Agent Swarm Owns Catalyst Veto (<4s SLA):** Only setups clearing `TimeMachine` expectancy and true Beta-Bayesian log-odds hit a parallel 2-layer Swarm (`Bull_Tape` || `Bear_Trap` || `SEC_8K_Sentinel` -> `CRO_Synthesizer`). Agents can veto or halve size; they can never invent unverified trades or bypass risk caps.
3. **ATR / R-Multiple Physics Own Exits & EOD Flat:** Fixed `+5% / +10% / +20%` targets are replaced with `1.0R / 2.0R` partial scaling and `1.5x ATR` trailing stops, enforced deterministically in `PositionManager` with guaranteed flat liquidation at 15:45 ET (12:45 ET on NYSE early-close days).

---

## 2. System Architecture

```mermaid
flowchart TD
    S0["Stage 0: Funnel Scanner (Nasdaq-5900 -> Pre-Market Watchlist -> Top 30 RVOL/Gap)"] --> S1
    REG["HybridRegimeManager + 3-Bar Hysteresis + Macro Event Freeze"] --> S1
    S1["Stage 1: 5 Strategy Pods via RegimeEngineUS (ORB-15m, VWAP/EMA, Mean-Rev, PEAD, Short)"] --> S2
    S2["Stage 2: TimeMachine Empirical Gate (10,000 Slot Paths + 59-Session History <80ms)"] -->|E[R] >= +0.15R| S3
    S2 -->|Negative Edge| DROP1["Reject & Log"]
    S3["Stage 3: Beta-Bernoulli Bayesian Engine (MongoDB-Persisted Log-Odds Priors)"] -->|Post >= Thresh| S4
    S4["Stage 4: Adversarial 2-Layer Swarm (Bull || Bear || 8-K Sentinel -> CRO, <4s)"] -->|Proceed / Reduced| S5
    S4 -->|Veto| DROP2["Vetoed & Logged to FTS5"]
    S5["Stage 5: RiskManager + Marketable Limit Collar Execution + SignalBus"] --> PM["ATR/R-Multiple PositionManager -> 15:45 ET Flat"]
    PM --> S6["Stage 6: Nightly FinCon Postmortem -> SQLite FTS5 + Chiron Walk-Forward Gate"]
    S6 -.->|Updates Priors & Thresholds| S3
```

### Authority Hierarchy (Non-Executive LLM Contract)
`BrokerOrder <- RiskManager <- PositionManager <- BetaBayesianGate <- TimeMachine <- (5 Strategy Pods +/- Adversarial Swarm Veto)`

---

## 3. Exact Algorithm Tweaks & Bug Fixes (File-by-File)

### 3.1 Fix Winter Timezone Bug & Add NYSE / Macro Event Freeze
**New file:** `backend/trading/timezone_calendar.py`
- **Bug Fixed:** `breakout.py:9` and `vwap_reclaim.py:8` hardcode `_ET = timezone(timedelta(hours=-4))`, shifting all open/VWAP checks by 1 hour during winter EST (`UTC-5`, Nov–Mar).
- **Implementation (port calendar tables from `day-trader-skill/trader-exit/exit.py`):**
  - Replace fixed offset with `ZoneInfo("America/New_York")`.
  - Include 2026–2027 `NYSE_HOLIDAYS` and `NYSE_EARLY_CLOSE` (`13:00 ET` close on day after Thanksgiving and Christmas Eve -> move `no_entries_after` to `12:30 ET` and `force_close` to `12:45 ET`).
  - **Macro Event Freeze (Dec 2026 Protection):** Block new entries `08:25–08:45 ET` on CPI/NFP/PCE release mornings and `13:55–14:45 ET` on FOMC rate-decision days (Fed tightening surprises create fake stop-run wicks).
  - **Closed-Bar Grid Guard (from `day-trader-skill/trader-entry/entry.py`):** Drop incomplete live bars where `bar_start + interval > now_et` so triggers evaluate strictly on closed 5-minute candles.

### 3.2 Replace 4 Empty Stubs with 5 Concrete Strategy Pods (`backend/trading/strategies/`)
Wire `backend/trading/regime_engine.py` (`RegimeEngineUS`) directly into `loop.py` so every regime deploys active, edge-tested setups:

| Pod File | Target Regimes | Entry Logic & Filters | Stop & Target Physics |
|---|---|---|---|
| `breakout.py` (**Upgrade**) | `bull`, `neutral` | Upgrade from 1-bar to **15-min ORB** (high/low of 09:30, 09:35, 09:40 closed bars). Trigger on first closed 5m bar above `OR_high` with `RVOL >= 1.5x` vs OR mean volume and `price > session_VWAP`. | Stop = `max(or_mid, entry - 1.2 * ATR14_5m)` (enforce `risk >= 0.05%` price spread floor). Target = `2.0R` / trail. |
| `vwap_reclaim.py` + `momentum.py` (**Implement**) | `bull`, `neutral` | Price dips below session VWAP (`<3` bars), reclaims VWAP with green candle (`close > open`) + `9 EMA > 20 EMA` on 5m + higher-timeframe 15m uptrend (`15m close > 15m EMA20`). | Stop = `min(recent3_low, vwap * 0.998)`. Target = `1.5R–2.0R`. |
| `mean_reversion.py` (**Implement**) | `choppy`, `fear`, `neutral` | **Dec 2026 chop workhorse.** 5m `RSI(14)` dips `< 28` then crosses `> 32` + price `> 2.2 * VWAP_stddev` below session VWAP + green reversal bar (`volume >= 1.3x` avg) + 1h trend not in freefall. | Stop = `swing_low - 0.5 * ATR14_5m`. Target = `session_VWAP` (or `1.5R`). |
| `earnings_drift.py` (**Implement**) | `bull`, `neutral`, `choppy` | Day-1 / Day-2 **Post-Earnings Announcement Drift (PEAD)**. Triggered when `sec-8k-news` (`news.py`) detects Item 2.02 filing + `facts.py` confirms revenue/EPS beat + gap holds above 15m OR low after 09:50 ET. | Stop = `OR_low`. Target = `2.0R` + ATR trail. |
| `short_breakdown.py` (**New**) | `fear`, `bear_mode`, `choppy` | Symmetric **15m OR Breakdown** or failed VWAP rejection (`close < VWAP` after weak bounce). Gated by `broker.check_shortable(ticker)` (ETB), `VIX < 35` squeeze guard, and no SSR active. | Stop = `min(or_mid, entry + 1.2 * ATR14_5m)`. Target = `1.8R–2.0R`. |

**Regime Routing Matrix (`RegimeEngineUS`):**
- `bull`: `breakout: 0.45`, `momentum: 0.35`, `earnings_drift: 0.20`
- `neutral`: `breakout: 0.25`, `vwap_reclaim: 0.25`, `mean_reversion: 0.30`, `earnings_drift: 0.20`
- `choppy`: `mean_reversion: 0.65`, `earnings_drift: 0.20`, `short_breakdown: 0.15`
- `fear`: `mean_reversion: 0.45`, `short_breakdown: 0.45`, `earnings_drift: 0.10`
- `bear_mode`: `short_breakdown: 0.80`, `mean_reversion: 0.20`
- `extreme_fear`: `{}` (all cash, zero new entries)

### 3.3 `TimeMachine` Empirical Expectancy Gate (`backend/trading/timemachine.py`)
Port the core replay math from `Jakeschincariol/day-trader-skill/trader-timemachine/timemachine.py` onto `AlpacaClient` historical bars (cached in memory/Redis/disk per ticker per day, 0 Yahoo rate-limit risk) and vectorize with `numpy`:
1. Fetch trailing **60 sessions of 5-min bars** (`78 bars/session`, `09:30–16:00 ET`), keeping full clean sessions (`>= 20` minimum).
2. Build slot ratio pool `pool[slot]` (`slot = 1..77`) of `(open, high, low, close) / prev_close`.
3. Run **10,000 simulated paths** from `entry_time` to `15:45 ET` (or `12:45 ET` early close), drawing from `slot +/- window` (`window=3`). Evaluate **stop before target** on every bar (conservative fill rule).
4. Also replay the exact setup rule on all **59 historical sessions** for empirical out-of-sample hit rate.
5. **Hard Gate Rule:** Compute `target_share = hits_target / (hits_target + hits_stop)` vs break-even share `1 / (1 + R)`.
   - Reject setup immediately if `expected_R < +0.15` OR `(target_share - breakeven_share) < +0.05` (prevents taking coin-flip ORBs).
   - Output `tm_win_prob`, `tm_expected_R`, `tm_p10_p90_close`, and `tm_hist_trades` to both the Swarm prompt and `agent_logs`.

### 3.4 Rewrite `BayesianDecisionEngineUS` (`backend/trading/bayesian_engine.py`)
Replace linear `prior * (ta_score / 50.0)` with true conjugate **Beta-Bernoulli** updating persisted to MongoDB `bayesian_priors`:
- Store `alpha`, `beta` per `(setup_type, regime, time_bucket)` (`morning` 09:45–11:30, `midday` 11:30–14:00, `power_hour` 14:00–15:30).
- Prior win probability: $p_0 = \frac{\alpha}{\alpha + \beta}$.
- Convert to log-odds $\ell_0 = \ln\frac{p_0}{1 - p_0}$, add bounded evidence log-likelihood ratios from `TimeMachine` edge (`LLR_tm`) and `SwarmAdvice.confidence_adjust` (`LLR_swarm`):
  $$\ell_{\text{post}} = \ell_0 + w_{\text{tm}}\cdot\text{LLR}_{\text{tm}} + w_{\text{swarm}}\cdot\text{LLR}_{\text{swarm}}, \qquad p_{\text{post}} = \sigma(\ell_{\text{post}})$$
- On trade close (`record_outcome(setup_type, regime, time_bucket, won, realized_R)`): update `alpha += 1` (win) or `beta += 1` (loss) with exponential decay (`decay=0.985`) so the engine adapts continuously across shifting market regimes without forgetting restarts.

### 3.5 Overhaul `PositionManager` Exit Physics (`backend/trading/position_manager.py`)
Current `PARTIAL_THRESHOLDS` (`+5%`, `+10%`, `+20%`) rarely trigger intraday on liquid $100B+ stocks like `MSFT` or `XLF` names, forcing positions to wait for stale exits or reversals.
- **New R-Multiple + ATR Exit Ladder:**
  - **Partial 1 (`1/3` shares):** Sell at **`+1.0R`** -> automatically ratchet stop to **`entry + 0.15R`** (true fee-adjusted breakeven).
  - **Partial 2 (`1/3` shares):** Sell at **`+2.0R`** -> tighten trail to **`1.0x ATR14_5m`**.
  - **Runner (`1/3` shares):** Trail **`1.5x ATR14_5m`** below High Watermark (`low_watermark` for shorts) until hit or **15:45 ET EOD flat**.
- **Execution Collar:** Replace blind `submit_market_order` with **marketable limit orders** (`ask * 1.0015` on buy, `bid * 0.9985` on sell, 15s fill timeout -> fallback market on emergency EOD close) to eliminate thin-book slippage spikes.
- **PDT Toggle (`FINRA Reg Notice 26-10`):** Add `PDT_GUARD=false` (default off for brokers implementing Notice 26-10, `true` for legacy brokers enforcing 3 day-trades / 5 business days under `$25k`).

### 3.6 Wire `HybridRegimeManager` + Confirmation Hysteresis (`backend/trading/hybrid_regime.py`)
- Switch `backend/server.py:130` from `RegimeManager()` to `HybridRegimeManager()`.
- Add **3-bar confirmation hysteresis** (`confirmation_steps=3`): a new regime label only becomes active after 3 consecutive cycles agree (prevents single-tick VIX spike whipsaws).
- Add **Intraday Breadth Overlay**: compare `RSP` (Equal-Weight S&P 500) vs `SPY` 15-min intraday return + sector ETF (`XLF/XLK/XLE/XLP`) advance ratio so narrow megacap pops don't mask broad market distribution.

---

## 4. Multi-Agent Swarm Topology & Cost Control

### 4.1 Upgrade `pretrade_committee_v2.yaml` (True Parallel Adversarial Debate)
Replace the 1-agent `pretrade_committee_us.yaml` with a **2-Layer Parallel DAG** that fires **only** on candidates that already passed Strategy Pod + `TimeMachine` + `BetaBayesian` (keeps LLM cost `< $0.75/day`):

```yaml
name: "pretrade_committee_v2"
tasks:
  # Layer 0 — Parallel independent specialists (max 2.5s)
  - id: "bull_tape"
    agent_id: "bull_tape_agent"      # Evaluates ORB/VWAP tape, RVOL, TimeMachine p75, morning brief fit
  - id: "bear_trap"
    agent_id: "bear_trap_agent"      # Hunts bull traps, overhead daily resistance, sector correlation, FOMC/VIX risk
  - id: "news_8k"
    agent_id: "news_sentinel_agent"  # Scans sec-8k-news + headlines from past 12h for binary/halt/offering traps
  # Layer 1 — CRO synthesis (max 1.5s)
  - id: "risk_decision"
    agent_id: "cro_synthesizer"
    depends_on: ["bull_tape", "bear_trap", "news_8k"]
    # Emits strict SwarmAdvice JSON: verdict (proceed|proceed_reduced|veto|wait), confidence_adjust [-0.35,+0.35], citations
```

### 4.2 Complete Preset Suite & Cost Budget

| Preset | Cadence | Model Tier | Est. Cost / Day |
|---|---|---|---|
| `morning_brief_synth.yaml` | 09:05 ET daily | Deep (`claude-haiku-4-5` / `deepseek`) | ~$0.03 |
| `pretrade_committee_v2.yaml` | Top 1–4 setups passing `TimeMachine` | Quick (`gemini-2.5-flash-lite`) + CRO (`haiku`) | ~$0.40–$0.60 |
| `postmortem_us.yaml` (`FinCon`) | 16:15 ET daily | Deep | ~$0.05 |
| **Total Daily LLM Spend** | — | — | **< $0.75/day** |

### 4.3 `FinCon` Closed-Loop Learning (`postmortem_us.yaml` -> `sessions.db` -> `Chiron`)
After 15:45 ET EOD flat, `postmortem_us` inspects every closed trade's `entry_reason`, `TimeMachine` forecast vs realized `R`, and `exit_reason`. Repeating mistakes (e.g., `"losing on choppy 15m ORBs after 11:30 ET"`) write verbal-reinforcement rules into SQLite FTS5 (`data/sessions.db`), queried automatically by `bear_trap_agent` before the next morning's entries, while numeric threshold adjustments queue for `Chiron` (`config/chiron_promotions.json`) after `N >= 3` walk-forward confirmations.

---

## 5. Frontend Intraday Cockpit Upgrades

1. **Dashboard (`Dashboard.jsx`):** Add **TimeMachine Forecast Badge** per candidate (`E[R]`, `Win% vs BE%`, `10k paths`), live **Macro Freeze Banner** (countdown to CPI/NFP/FOMC freeze), and **Regime Hysteresis Gauge** (`raw` vs `confirmed` regime).
2. **Positions (`Positions.jsx`):** Replace `%`-only view with live **R-Multiple Ladder** (`Entry`, `Stop`, `1R Partial`, `2R Partial`, `ATR Trail`, `Current R`).
3. **Performance (`Performance.jsx`):** Add **Strategy Pod Attribution Table** (Win Rate, Avg R, Profit Factor, Total PnL split by `ORB-15m`, `VWAP`, `MeanRev`, `PEAD`, `Short`) and **Leader vs Consumer Slippage Monitor** (Alpaca vs IBKR Singapore fill delta).

---

## 6. 4-Week Build & Go-Live Roadmap

| Week | Deliverables | Hard Verification Gate |
|---|---|---|
| **Week 1: Clean Fork & Core Fixes** | Separate `MoonshotX` from `fund/`, add `timezone_calendar.py` (`ZoneInfo`), port `timemachine.py` + `scan.py` (Nasdaq 5900), wire `HybridRegimeManager` (3-bar hysteresis). | `pytest` green; `timemachine.py` runs 10k paths in `<80ms` on 60d Alpaca cache; zero `UTC-4` hardcodes. |
| **Week 2: 5 Strategy Pods + Beta-Bayes + Walk-Forward** | Implement `breakout.py` (15m ORB), `vwap_reclaim.py`/`momentum.py`, `mean_reversion.py`, `earnings_drift.py`, `short_breakdown.py`; wire `RegimeEngineUS` + MongoDB-persisted `BetaBayesian`; run `scripts/backtest.py` across 2025–2026 minute bars. | Walk-forward `avg_degradation > -0.25`, `Deflated Sharpe >= 0.70`, `Profit Factor >= 1.35`. |
| **Week 3: Adversarial Swarm + ATR/R-Multiple Exits** | Deploy `pretrade_committee_v2.yaml` (parallel bull/bear/8-K), update `PositionManager` to `1R/2R/1.5x ATR` + marketable limit collars, test `SignalBus` leader -> IBKR consumer sync. | Swarm latency `< 4.0s` p95; EOD flat test verifies 0 open positions at `15:46 ET` (and `12:46 ET` simulated early close). |
| **Week 4: Paper Burn-In -> Micro Live** | Run 10–15 trading days live on Alpaca Leader + IBKR Singapore Consumer paper (`VM3` + `VM4`), audit fill parity + `FinCon` postmortem logs, promote via `promotion_gates.py` (`paper -> micro $2k -> small $10k`). | `>= 50` paper trades, `0` reconciliation breaks, `Max Daily DD <= 3.0%`, `Max Total DD <= 8.0%`. |
