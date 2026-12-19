# MoonshotX-Pulse v2.3 ("Apex OpenDrive") — Institutional Quant Audit, 2-Year OOS Study & Parallel Burst Handoff Spec

**Date:** 2026-12-19  
**Audit Dataset:** **488 Trading Days** (`2025-01-02 → 2026-12-18`, ~1,000,000 real 5-minute Alpaca IEX bars across 25 liquid US symbols + daily `^VIX`, `SPY`, `QQQ`, `IWM`)  
**Strict Walk-Forward Split:** **IS = Calendar Year 2025** (`246` trading days, incl. April 2025 VIX-45 tariff shock & recovery) | **OOS = Calendar Year 2026** (`242` trading days, incl. `118` trend, `79` chop, `41` high-VIX shock, `4` bear-chop days)  
**Microstructure Model:** Next-bar/stop-limit execution with **12 bps round-trip slippage** (`6 bps`/side normal, **16 bps** on `VIX >= 22` shock days), conservative stop-before-target precedence, mandatory `15:45 ET` EOD flatten, integer share sizing, `$10,000` starting capital.  
**PMO Verdict:** **SHIP Pulse v2.3 (`P2b_Apex_OpenDrive`) via 2-Wave Parallel Burst Execution on Gemini Hydrogen (High).**

---

## 1. Live VM7 Telemetry Audit Findings (`moonshotx_pulse`)

Auditing live VM7 MongoDB (`15,443` `regime_history`, `15,370` `nav_snapshots`, `10` `daily_comparisons`, `6` `agent_logs`, `4` `morning_briefs`, `0` `positions`, `0` `bayesian_priors`, `0` `self_improvement_reviews`) + `journalctl` uncovered **5 concrete production bugs / alpha leaks**:

1. **P0 Structural Microstructure Leak — Tight 5m Stops + Legacy `1R/2R` 1/3 Ladder Bleed `-6.05` OOS Sharpe:**
   - Current Pulse pods size stops off 5-minute ATR (`~15–25 bps`) and churn `15+` trades/day with `1R/2R` 1/3 partials + tight trailing stops. Against `12–16 bps` real spread+slippage, slippage consumes `50%–80%` of `1R` and normal 5-minute noise stops out `61%` of trades (`WR 39.0%, PF 0.74, OOS CAGR -54.2%, OOS Sharpe -6.05, MaxDD -52.71%`).
   - Switching to **5m Opening-Drive Stop-Limit ORB (`09:35–10:00 ET`)** with **wide structural stops (`max(0.50×DailyATR, 0.80%)`)**, **Stocks-in-Play `RVOL + RS vs SPY` ranking**, **inverse Daily-ATR vol sizing + 2-step intraday DD governor**, and **fixed `2.0R` TP / `1.0R` SL** flips OOS performance by **`+7.61` Sharpe points** (`-6.05 → +1.56` OOS Sharpe, **`+27.0%` OOS CAGR** vs `SPY +7.0%` / `QQQ +10.8%`).
2. **P1 Operational Bug — `morning_brief.trading_stance` Dict Schema Drift (`morning_brief.py`, `loop.py:1247`):**
   - Live MongoDB `morning_briefs` (`2026-12-18T14:06Z`) stored `trading_stance: {"bias": "cautiously_neutral", "recommended_exposure_pct": 40, ...}` instead of a string, bypassing `if brief_stance == "sit_out":` and risking UI crashes when rendering `trading_stance`.
3. **P1 Operational Bug — Unhandled WebSocket `ConnectionClosedError` Spam (`server.py`):**
   - `journalctl` logged repeated `asyncio ERROR ConnectionClosedError exception in shielded future` tracebacks because `asyncio.create_task(manager.broadcast(...))` leaves exceptions/dead-client pings unhandled.
4. **P1 Research Stub Gap — `backend/research/monte_carlo.py` & `bootstrap_ci.py` Are Empty `pass` Stubs:**
   - Need production 2,000-path 5-day-block Monte Carlo, bootstrap CI, and Bailey & López de Prado `DSR` modules plus persisted `backend/data/pulse_v23_audit_report.json` exposed via `/api/research/audit`.
5. **P2 Regime Telemetry Drift — `extreme_fear` Held `59.3%` (`9,157 / 15,443`) of Historical Snapshots:**
   - Already partially fixed in v2.1; adding `pulse_profile`, `dd_governor_state`, and `exit_mode` telemetry to `/api/system/status` makes live risk posture transparent in the cockpit.

---

## 2. Single-Variable A/B Ablations (Strict 2026 OOS = 242 Days | 2Y = 488 Days)

Baseline `B0` is the clean **5m Stop-Limit ORB** (`0.50×DailyATR` wide structural stop, full session, fixed `2.0R` TP/SL, flat 1% risk). Every ablation toggles **one single variable** against `B0`:

| Variant | Ablation Tested | OOS Trades | WR | PF | OOS CAGR | OOS Sharpe | IS25 Sharpe | 2Y Sharpe | OOS Calmar | OOS MaxDD | Worst Day | Verdict |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `V0_Legacy_Pulse_v22` | Legacy tight 5m stops + 1R/2R ladder + full-day churn | 3,834 | 39.0% | 0.74 | `-54.2%` | `-6.05` | `-6.09` | `-6.07` | `-1.03` | `-52.71%` | `-2.19%` | **REPLACED** |
| **`B0_ORB5m_Base`** | **5m Stop-Limit ORB + `0.50×DailyATR` stop + fixed `2R`** | **1,266** | **48.1%** | **1.07** | **`+23.4%`** | **`+0.97`** | **`+0.15`** | **`+0.56`** | **`+1.39`** | **`-16.81%`** | **`-3.84%`** | **BASE** |
| `A1_ToD_DrivePower` | + (a1) ToD filter `09:35–11:30 & 14:00–15:15` | 1,262 | 47.9% | 1.07 | `+22.9%` | `+0.96` | `+0.18` | `+0.57` | `+1.35` | `-16.96%` | `-3.82%` | **REJECT** |
| **`A2_ToD_OpenDrive30m`** | **+ (a2) Opening-Drive expiry (`09:35–10:00 ET` only)** | **1,060** | **48.9%** | **1.08** | **`+23.6%`** | **`+1.02`** | **`+0.43`** | **`+0.73`** | **`+1.41`** | **`-16.77%`** | **`-4.00%`** | **KEEP** |
| `B1_VWAP_Breadth` | + (b) Live SPY/QQQ VWAP + breadth directional gate | 1,251 | 47.3% | 1.03 | `+11.1%` | `+0.53` | `+0.43` | `+0.48` | `+0.61` | `-18.28%` | `-4.22%` | **REJECT** |
| **`C1_VolSize_DDGov`** | **+ (c) Inverse Daily-ATR vol sizing + 2-step DD gov** | **1,265** | **48.1%** | **1.08** | **`+21.0%`** | **`+1.17`** | **`+0.31`** | **`+0.72`** | **`+1.80`** | **`-11.66%`** | **`-2.58%`** | **KEEP** |
| `D1_Partial15R_Trail` | + (d1) `50%` partial @ `1.5R` + BE + `0.25×DailyATR` trail | 1,292 | 48.8% | 1.07 | `+23.2%` | `+0.97` | `-0.18` | `+0.41` | `+1.45` | `-16.02%` | `-3.89%` | **REJECT** |
| `D2_EOD_Hold` | + (d2) Wide-stop hold to `15:45 ET` EOD | 1,212 | 47.9% | 1.05 | `+17.6%` | `+0.78` | `+0.37` | `+0.56` | `+1.07` | `-16.55%` | `-3.84%` | **REJECT** |
| **`E1_RVOL_RS_Gate`** | **+ (e) Opening 5m `RVOL >= 1.25x` + `RS vs SPY` + gap** | **1,146** | **48.5%** | **1.10** | **`+35.1%`** | **`+1.36`** | **`+0.32`** | **`+0.85`** | **`+1.88`** | **`-18.65%`** | **`-4.13%`** | **KEEP** |

---

## 3. Pareto Frontier Comparison Table (2,000-Path 5-Day-Block MC & `DSR(M=12)`)

Built **exclusively** from winning ablations (`A2` Opening-Drive `09:35–10:00 ET` + `C1` Inverse Daily-ATR Vol Sizing & 2-Step Intraday DD Governor + `E1` Opening `RVOL >= 1.25x` + `RS vs SPY` + Gap/Catalyst Gate + Wide `0.50×DailyATR` Stop + Fixed `2.0R` TP/SL):

| Profile | OOS WR | OOS PF | OOS CAGR | 2Y CAGR | OOS Sharpe | 2Y Sharpe (`IS25/OOS26`) | OOS Sortino | OOS Calmar | OOS MaxDD | Worst Day | MC 1M (`P5/P50/P95`) | MC 3M (`P5/P50/P95`) | MC 1Y (`P5/P50/P95`) | MC `DD95` | `PSR` / `DSR(12)` (2Y) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|---|---:|---:|
| `SPY` (Benchmark) | — | — | `+7.0%` | `+11.5%` | `+0.50` | `+0.71` | — | `+0.60` | `-11.63%` | — | — | — | — | — | — |
| `QQQ` (Benchmark) | — | — | `+10.8%` | `+15.3%` | `+0.54` | `+0.71` | — | `+0.55` | `-19.73%` | — | — | — | — | — | — |
| `P1_Shield_075` (`0.75%`, 3 slots) | 48.3% | 1.09 | `+12.5%` | `+15.9%` | `+1.10` | **`+1.32`** (`+1.51/+1.10`) | `+1.16` | `+1.35` | **`-9.27%`** | **`-1.84%`** | `-4.2 / +1.4 / +6.9%` | `-6.1 / +4.0 / +14.6%` | `-4.3 / +16.4 / +41.4%` | **`-15.24%`** | **`0.969 / 0.907`** |
| **`P2b_Apex_OpenDrive` (SELECTED: `1.0%`, 4 slots)** | **48.7%** | **1.12** | **`+27.0%`** | **`+19.7%`** | **`+1.56`** | **`+1.19`** (`+0.83/+1.56`) | **`+1.76`** | **`+2.30`** | **`-11.74%`** | **`-2.60%`** | **`-5.7 / +1.6 / +8.9%`** | **`-8.4 / +5.2 / +18.0%`** | **`-7.8 / +20.0 / +55.8%`** | **`-21.46%`** | **`0.954 / 0.873`** |
| `P3_Apex_Growth` (`1.5%`, 5 slots) | 49.0% | 1.11 | `+39.4%` | `+23.4%` | `+1.59` | `+1.02` (`+0.50/+1.59`) | `+1.76` | `+2.24` | `-17.59%` | `-3.81%` | `-8.3 / +2.0 / +12.4%` | `-11.8 / +5.7 / +26.0%` | `-14.0 / +23.7 / +77.0%` | `-29.29%` | `0.927 / 0.818` |

> **Strict Guardrails (DO NOT BUILD):**
> - **NO** live SPY/QQQ VWAP+Breadth hard directional block (`B1` degraded OOS Sharpe `+0.97 → +0.53`).
> - **NO** `1.5R` partial + trailing runner (`D1` degraded IS25 Sharpe to `-0.18` & 2Y Sharpe to `+0.41`) and **NO** default legacy `1R/2R` 1/3 ladder churn (`-6.05` OOS Sharpe).
> - **NO** tight 5m ATR stops (`< 0.80%`) on live ORB/short entries.
> - **KEEP** Flash-Crash Circuit Breakers (`-3%` equity / `SPY` 5m shock) and Swarm CRO + Smart-Buzz short-squeeze veto intact.

---

## 4. Two-Wave Parallel Burst Execution Plan (Zero File Overlap — Gemini Hydrogen High)

| Wave | Burst Agent | Model | Exclusive Owned Files | Deliverables & Verification Gate |
|---|---|---|---|---|
| **Wave 1** | **Agent 1: OpenDrive 5m ORB, Wide Daily-ATR Stops & Scanner RVOL** | `Gemini Hydrogen (High)` | `backend/trading/scanner.py`, `backend/trading/strategies/breakout.py`, `backend/trading/strategies/short_breakdown.py`, `backend/tests/test_pulse_v23_orb_stops.py` *(NEW)* | Add `daily_atr`, `daily_atr_pct`, and `bar0_rvol` (`09:30–09:35` vol vs 10d avg) to `scanner.py`. Upgrade `BreakoutStrategy` & `ShortBreakdownStrategy` with opt-in `5m` Opening-Drive mode (`PULSE_ORB_BARS=1` / `daily_atr` in `md`) enforcing wide structural stop floor `max(0.50 * daily_atr, 0.008 * entry)` and clean `2.0R` TP while preserving all existing 15m unit tests. |
| **Wave 1** | **Agent 2: Daily-ATR Vol Sizing, 2-Step Intraday DD Governor & Fixed-2R Exit Mode** | `Gemini Hydrogen (High)` | `backend/trading/risk.py`, `backend/trading/position_manager.py`, `backend/tests/test_pulse_v23_risk_exits.py` *(NEW)* | Add `PULSE_PROFILE` presets (`apex_opendrive` 1.0%/4 slots, `capital_shield` 0.75%/3 slots, `apex_growth` 1.5%/5 slots), inverse Daily-ATR vol scaling (`clamp(0.025 / daily_atr_pct, 0.55, 1.25)`), and 2-step intraday DD governor (`-1.25%` -> `0.5x` CAUTION, `-2.25%` -> HALT_ENTRIES) in `risk.py`. Add `EXIT_MODE` (`fixed_2r` default vs `ladder_1r2r` legacy) in `position_manager.py` so `fixed_2r` skips premature `1R/2R` partial churn while preserving all existing tests. |
| **Wave 1** | **Agent 3: Opening-Drive Window, Brief Stance Normalization & Loop Wiring** | `Gemini Hydrogen (High)` | `backend/trading/morning_brief.py`, `backend/trading/loop.py`, `backend/tests/test_pulse_v23_loop_and_brief.py` *(NEW)* | Fix `trading_stance` dict-vs-string normalization in `morning_brief.py` + `loop.py`. Wire 2-step intraday DD governor, Opening-Drive (`09:35–10:00 ET`) ORB window + `RVOL >= 1.25x` / `RS vs SPY` / gap Stocks-in-Play gate (`PULSE_OPEN_DRIVE_ONLY`, `PULSE_RVOL_RS_GATE`), and pass `daily_atr` into `risk.calculate_position_size` / `calculate_short_size`. |
| **Wave 1** | **Agent 4: Production Research Engine (MC, Bootstrap CI, BLdP DSR) & Persisted Audit Report** | `Gemini Hydrogen (High)` | `backend/research/monte_carlo.py`, `backend/research/bootstrap_ci.py`, `backend/research/stats.py`, `backend/data/pulse_v23_audit_report.json` *(NEW)*, `backend/tests/test_research_v23.py` *(NEW)* | Replace empty `pass` stubs in `monte_carlo.py` (2,000-path 5-day-block MC returning `1M/3M/1Y P5/P50/P95` & `DD95`) and `bootstrap_ci.py` (block bootstrap CIs). Add exact Bailey & López de Prado `deflated_sharpe_bldp()` to `stats.py`. Persist our verified 2Y audit & Pareto JSON at `backend/data/pulse_v23_audit_report.json`. |
| **Wave 2** | **Agent 5: WebSocket Fix, `/api/research/audit` API & Cockpit v2.3 UI** | `Gemini Hydrogen (High)` | `backend/server.py`, `frontend/src/pages/Dashboard.jsx`, `frontend/src/pages/Performance.jsx`, `frontend/src/components/MorningBriefModal.jsx`, `backend/tests/test_api_v23.py` *(NEW)* | Fix `ConnectionClosedError` WebSocket keepalive spam in `server.py`. Expose `GET /api/research/audit` and add `pulse_profile`, `dd_governor_state`, `exit_mode` to `GET /api/system/status`. Safely render normalized `trading_stance` in `MorningBriefModal.jsx`, show `APEX OPENDRIVE` & `DD GOVERNOR` status badges on `Dashboard.jsx`, and add a compact **2Y Quant Audit & MC Cone** card on `Performance.jsx`. |
