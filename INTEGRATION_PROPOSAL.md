# MoonshotX + Claude Code Trading Stack: Integration Proposal

## Executive Summary

After a deep analysis of both systems, **MoonshotX should remain the primary execution engine**. It is production-ready, battle-tested on Alpaca paper trading (~$138K portfolio), and has a complete React dashboard with real-time WebSocket feeds. The Claude Code `trading-system` modules should be **absorbed into MoonshotX** as enhancement layers — not run as a separate system.

---

## Architecture Comparison

| Capability | MoonshotX (Current) | trading-system (New) | Integration |
|------------|---------------------|---------------------|-------------|
| **Trading Style** | Intraday only (flat by EOD) | Swing/multi-day (holds overnight) | Add optional swing book |
| **Regime Detection** | Sentiment: VIX + F&G + breadth → 6 regimes | Technical: 200-SMA + ATR → 5 regimes | **Hybrid ensemble** |
| **LLM Pipeline** | 12 agents batched to 2 calls ($0.40/day) | None (manual via Claude Code) | Keep MoonshotX pipeline |
| **Position Management** | Advanced (trailing, partials, breakeven, reversal, fade) | Basic (submit + close) | Keep MoonshotX PM |
| **Risk Management** | Portfolio-scaled, regime-adaptive, log₂ sizing | Config-file limits, manual validation | Keep MoonshotX risk |
| **Self-Improvement** | None | Weekly review + mistake classification | **Port to MoonshotX** |
| **CIO Allocation** | None (single intraday strategy) | Regime → strategy allocation weights | **Port to MoonshotX** |
| **Morning Brief** | Full macro intelligence (futures, intl, news) | None | Keep MoonshotX brief |
| **Frontend** | React dashboard (6 pages, WebSocket) | None | Keep MoonshotX frontend |
| **Database** | MongoDB (Motor async) | JSONL files | Keep MongoDB |
| **API** | FastAPI with 20+ endpoints | None | Extend FastAPI |
| **Claude Code Commands** | None | 6 role-based commands | **Add to MoonshotX** |

---

## What MoonshotX Gains

### 1. Hybrid Regime Detection (`trading/hybrid_regime.py`)
MoonshotX currently uses **sentiment signals only** (VIX + Fear & Greed + sector breadth). The trading-system adds **technical/trend signals** (SPY vs 200-day SMA + ATR percentile). Combining both creates a more robust classifier:

- **Sentiment regime** catches mood shifts fast (VIX spikes, F&G crashes)
- **Technical regime** catches structural trend changes (SMA crossovers, volatility expansions)
- **Ensemble** reduces false signals: a regime change requires agreement from both, or strong conviction from one

**New regime states** (superset):
| Regime | Sentiment Signal | Technical Signal |
|--------|-----------------|-----------------|
| `bull` | F&G > 60, VIX < 15 | SPY > SMA200, low ATR |
| `neutral` | F&G 45-60 | SPY near SMA200 |
| `fear` | F&G < 35, VIX > 22 | SPY < SMA200 |
| `choppy` | Mixed signals, VIX 18-25 | High ATR, ambiguous trend |
| `bear_mode` | F&G < 25, VIX > 28 | SPY well below SMA200 |
| `extreme_fear` | VIX > 35 | Extreme ATR spike |

### 2. Self-Improvement Agent (`agents/self_improver.py`)
Automated performance analysis that runs daily after EOD close:

- **Trade Attribution**: P&L by strategy, regime, sector, time-of-day
- **Mistake Classification**: Signal error, execution error, regime misread, whipsaw
- **Strategy Decay Detection**: Rolling Sharpe ratio monitoring, win rate trends
- **Parameter Proposals**: Data-driven suggestions for threshold adjustments
- **MongoDB persistence**: All reviews stored for long-term trend analysis

### 3. Swing/Multi-Day Strategy Manager (`trading/swing_manager.py`)
New **optional** capability — MoonshotX currently closes flat every night. Adding a "swing book" allows:

- **Macro rotation plays**: Monthly ETF allocation (SPY, QQQ, GLD, TLT, UUP) based on regime
- **High-conviction overnight holds**: When morning brief + regime + LLM all agree strongly
- **Separate risk budget**: Swing book gets its own position limits (max 20% of portfolio)
- **Gradual rollout**: Disabled by default, enabled via `.env` flag

### 4. Claude Code Integration
Custom commands that treat MoonshotX as the execution backend:
- `/trade` — Execute via MoonshotX Alpaca client
- `/regime` — Query MoonshotX hybrid regime
- `/risk` — Pull MoonshotX risk stats
- `/market-brief` — Read latest morning brief from MongoDB
- `/review-trades` — Trigger self-improvement review
- `/quant` — Research mode using MoonshotX data

---

## What Does NOT Change

- **Core trading loop** (`trading/loop.py`) — untouched
- **Batched LLM pipeline** (`agents/pipeline.py`) — untouched
- **Position manager** (`trading/position_manager.py`) — untouched
- **Scanner** (`trading/scanner.py`) — untouched
- **Momentum gate** (`trading/momentum.py`) — untouched
- **Frontend dashboard** — untouched (new endpoints are additive)
- **All existing API routes** — untouched

---

## Implementation Files

### New files added to MoonshotX:
1. `backend/trading/hybrid_regime.py` — Enhanced ensemble regime detector
2. `backend/agents/self_improver.py` — Weekly/daily performance review agent
3. `backend/trading/swing_manager.py` — Optional swing/multi-day strategy book

### Modified files:
4. `backend/server.py` — Add 4 new API endpoints (non-breaking, additive only)
5. `backend/trading/loop.py` — Wire hybrid regime + self-improvement EOD trigger (minimal change)

### Files in `trading-system/` that become reference-only:
- `trading-system/` remains as a **Claude Code skill library** and reference implementation
- Claude Code commands in `trading-system/commands/` now point to MoonshotX APIs

---

## Risk Assessment

| Risk | Mitigation |
|------|-----------|
| Breaking existing MoonshotX | All changes are additive; existing code untouched |
| Hybrid regime disagreement | Ensemble uses weighted voting; falls back to sentiment if technical data unavailable |
| Swing book losses | Disabled by default; separate risk budget (max 20% portfolio); needs explicit opt-in |
| Self-improver false positives | Proposals are advisory only; no auto-parameter changes without human review |

---

## Rollout Plan

1. **Phase 1 (Now)**: Add hybrid_regime.py, self_improver.py, swing_manager.py + API endpoints
2. **Phase 2 (This Week)**: Run hybrid regime alongside existing regime, compare in logs
3. **Phase 3 (Next Week)**: Enable hybrid regime as primary if it proves more accurate
4. **Phase 4 (Week 3+)**: Enable swing book with small allocation, monitor performance
