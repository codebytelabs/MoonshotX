"""Main trading loop — orchestrates all components."""
import asyncio
import inspect
import json
import logging
import os
import time
from dataclasses import asdict
from datetime import datetime, timezone, date, timedelta
from trading import timemachine, timezone_calendar
from trading.bayesian_engine import time_bucket_for
from trading.position_manager import PositionManager
from trading.correlation import can_add_to_sector, get_concentration_summary, get_sector
from trading.earnings import is_in_blackout
try:
    from trading.earnings import get_days_to_earnings
except ImportError:
    get_days_to_earnings = None
try:
    from trading import catalysts
except ImportError:
    catalysts = None
try:
    from trading import buzz
except ImportError:
    buzz = None
try:
    from trading.fill_reconciler import reconcile_closed_fills_from_broker
except ImportError:
    reconcile_closed_fills_from_broker = None
from trading.momentum import confirm_intraday_momentum, confirm_short_momentum
from trading.morning_brief import (
    run_morning_brief,
    normalize_pick_tickers,
    picks_to_set,
    normalize_trading_stance,
    normalize_brief_doc,
)
from trading.market_compare import log_daily_comparison
from trading.reversal import update_reversal_state, REVERSAL_MAX_DAILY_ENTRIES, MIN_REVERSAL_CONVICTION
from trading.risk import marketable_limit_price
from trading.scanner import BROAD_WATCHLIST
from trading.chiron import run_chiron
from trading.strategies.mechanical import find_mechanical_signal
from swarm.preset_loader import PresetLoader

logger = logging.getLogger("moonshotx.loop")

PRE_MARKET_WINDOW_MINS = 25   # minutes before open to run pre-market scan (includes morning brief)
PRE_MARKET_CANDIDATES = 10    # how many tickers to pre-analyze
EOD_CLOSE_MINS = 15           # force-close all positions within 15 min of market close
EOD_NO_ENTRY_MINS = 30        # block new entries within 30 min of market close
ENTRY_SCAN_INTERVAL_MINS = 3  # Phase1 rocket: scan every 3 min (was 5)
MIN_ENTRY_PRICE = 10.0          # final gate — sub-$10 movers have high quick-reversal loss rate
SWAP_MIN_CONVICTION = 0.95      # high-grade swap only for exceptional picks
SWAP_MIN_LOSS_PCT = -0.005      # only swap out positions down >= 0.5%
SWAP_MIN_HOLD_MIN = 45          # position must be open 45+ min before swap candidate
MIN_ENTRY_CONVICTION = 0.58     # Phase1 rocket: lower floor; mechanical setups carry own conf
MECH_BAYESIAN_MIN = 0.55        # mechanical setups skip the invent wall
MECH_CHOPPY_CONV = 0.68         # choppy/fear: mechanical OK at setup conf (not 0.75 invent gate)
MECH_SHORT_CONV = {             # align mechanical short gates with ShortBreakdown output (0.69-0.74)
    "bear_mode": 0.68,
    "fear": 0.68,
    "choppy": 0.70,
    "neutral": 0.72,
}


def is_open_drive_window(now_et: datetime) -> bool:
    """Return True iff ET time is within the Opening-Drive window [09:35, 10:00]."""
    dt = timezone_calendar.to_et(now_et) if now_et.tzinfo is not None else now_et
    return (9, 35) <= (dt.hour, dt.minute) <= (10, 0)


def _passes_v23_rvol_rs_gate(md: dict, direction: str = "LONG") -> tuple[bool, str]:
    """Stocks-in-Play gate: RVOL/gap activity + relative strength vs SPY."""
    try:
        from trading import scanner as _scanner_mod
        gate_fn = getattr(_scanner_mod, "passes_rvol_rs_gate", None)
    except ImportError:
        gate_fn = None
    md = md or {}
    if callable(gate_fn):
        try:
            md_norm = dict(md)
            if md_norm.get("rvol") is None and md_norm.get("volume_ratio") is not None:
                md_norm["rvol"] = md_norm["volume_ratio"]
            res = gate_fn(md_norm, direction)
            if isinstance(res, tuple) and len(res) >= 2:
                return bool(res[0]), str(res[1])
            if isinstance(res, bool):
                return res, "scanner_gate_ok" if res else "scanner_rvol_rs_reject"
        except Exception:
            pass
    bar0_rvol = float(md.get("bar0_rvol") or 0.0)
    rvol = float(md.get("rvol") if md.get("rvol") is not None else (md.get("volume_ratio") or 0.0))
    gap_pct = float(md.get("gap_pct") or 0.0)
    rs_raw = md.get("rs_vs_spy")
    if rs_raw is None:
        rs_raw = md.get("rs_vs_spy_1d")
    rs_vs_spy = float(rs_raw or 0.0)

    if not (bar0_rvol >= 1.25 or rvol >= 1.25 or abs(gap_pct) >= 1.5):
        return False, f"rvol_low(bar0={bar0_rvol:.2f},rvol={rvol:.2f},gap={gap_pct:+.2f}%)"

    is_short = str(direction or "LONG").strip().upper() == "SHORT"
    if is_short:
        if rs_vs_spy > -0.2:
            return False, f"rs_vs_spy_too_strong({rs_vs_spy:+.2f}>-0.20)"
    elif rs_vs_spy < 0.2:
        return False, f"rs_vs_spy_too_weak({rs_vs_spy:+.2f}<+0.20)"

    return True, f"ok(bar0={bar0_rvol:.2f},rvol={rvol:.2f},gap={gap_pct:+.2f}%,rs={rs_vs_spy:+.2f})"


def _eval_intraday_dd_governor(equity: float, sod_equity: float) -> dict:
    """Evaluate 2-step intraday DD governor via risk.py with inline fallback."""
    try:
        from trading import risk as _risk_mod
        gov_fn = getattr(_risk_mod, "evaluate_intraday_dd_governor", None)
    except ImportError:
        gov_fn = None

    if callable(gov_fn):
        try:
            res = gov_fn(equity, sod_equity)
            if isinstance(res, dict):
                return {
                    "state": str(res.get("state") or "NORMAL"),
                    "size_mult": float(res.get("size_mult") if res.get("size_mult") is not None else 1.0),
                    "intraday_dd_pct": float(
                        res.get("intraday_dd_pct")
                        if res.get("intraday_dd_pct") is not None
                        else res.get("dd_pct", 0.0)
                    ),
                }
            if isinstance(res, (tuple, list)) and len(res) >= 3:
                return {
                    "state": str(res[0]),
                    "size_mult": float(res[1]),
                    "intraday_dd_pct": float(res[2]),
                }
        except Exception:
            pass

    if sod_equity <= 0 or equity <= 0:
        return {"state": "NORMAL", "size_mult": 1.0, "intraday_dd_pct": 0.0}
    dd_pct = round(((equity - sod_equity) / sod_equity) * 100.0, 4)
    if dd_pct <= -2.25:
        return {"state": "HALT_ENTRIES", "size_mult": 0.0, "intraday_dd_pct": dd_pct}
    if dd_pct <= -1.25:
        return {"state": "CAUTION", "size_mult": 0.5, "intraday_dd_pct": dd_pct}
    return {"state": "NORMAL", "size_mult": 1.0, "intraday_dd_pct": dd_pct}


def _call_with_accepted_kwargs(fn, **kwargs):
    """Invoke fn passing only kwargs accepted by its signature (handles legacy mocks)."""
    try:
        sig = inspect.signature(fn)
        params = sig.parameters
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            return fn(**kwargs)
        return fn(**{k: v for k, v in kwargs.items() if k in params})
    except (TypeError, ValueError):
        return fn(**kwargs)


class TradingLoop:
    _passes_v23_rvol_rs_gate = staticmethod(_passes_v23_rvol_rs_gate)
    def __init__(
        self,
        db,
        broker,
        data_broker,
        pipeline,
        regime_manager,
        scanner,
        risk_manager,
        swarm_engine,
        bayesian_engine,
        broadcast_fn,
        signal_bus=None,
    ):
        self.db = db
        self.broker = broker
        self.data_broker = data_broker
        self.pipeline = pipeline
        self.regime = regime_manager
        self.scanner = scanner
        self.risk = risk_manager
        self.swarm = swarm_engine
        self.bayesian = bayesian_engine
        self.broadcast = broadcast_fn
        self.signal_bus = signal_bus
        self._brain_mode = os.environ.get("BRAIN_MODE", "standalone").lower()
        self._account_id = os.environ.get("ACCOUNT_LABEL", "default")
        self.preset_loader = PresetLoader()
        self.position_mgr = PositionManager(broker, db, broadcast_fn)
        self.loop_count = 0
        self._premarket_queue: list = []   # pre-approved entries ready to fire at open
        self._premarket_date: date = None  # date we last ran pre-market scan
        self._last_scan_time = None        # last time we ran entry scanning (5-min gate)
        self._eod_compare_date: date = None  # date we last ran daily market comparison
        self._sod_equity: float = 0.0        # start-of-day equity for comparison
        self._sod_date: date = None          # date SOD equity was captured
        self._brief_avoid: set = set()       # morning brief avoid list (refreshed daily)
        self._brief_top_picks: set = set()   # morning brief top picks (refreshed daily)
        self._brief_avoid_date: date = None  # date the avoid list was last loaded
        self._prior_regime: str = "neutral"
        self._reversal_active: bool = False
        self._reversal_until = None
        self._daily_entered_tickers: set = set()
        self._daily_entered_date: date = None
        self._reversal_entries_today: int = 0
        self._overnight_review_date: date = None
        self._swarm_verdict_cache: dict = {}
        self._swarm_cost_today: float = 0.0
        self._swarm_cost_date: date = None
        self._swarm_budget_logged_date: date = None
        self._flash_halt_until = None
        self._flash_halt_last_log = None
        self._last_intel_refresh = None
        self._intel_refresh_task = None
        self._last_fill_reconcile = None
        self.pulse_profile_name: str = os.getenv("PULSE_PROFILE", "apex_opendrive")
        self.exit_mode: str = os.getenv("PULSE_EXIT_MODE", "ladder_1r2r")
        self.dd_governor_state: str = "NORMAL"
        self.dd_size_mult: float = 1.0
        self.intraday_dd_pct: float = 0.0

    async def run(self, state):
        """Main loop — runs every 60s while state.is_running is True."""
        logger.info("Trading loop started")
        await self.position_mgr.load_cooldowns()
        if hasattr(self.bayesian, "load_priors"):
            try:
                await self.bayesian.load_priors(self.db)
            except Exception as e:
                logger.warning(f"Failed to load Bayesian priors: {e}")
        while state.is_running:
            try:
                await self._cycle(state)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Loop cycle error: {e}")
            await asyncio.sleep(60)
        logger.info("Trading loop stopped")

    def _build_swarm_inputs(
        self,
        ticker: str,
        md: dict,
        regime: str,
        regime_data: dict,
        conviction: float,
        direction: str = "LONG",
        setup_type: str = "invent",
        mech=None,
        tm=None,
    ) -> dict:
        price = float(md.get("price") or (getattr(mech, "entry_price", 0.0) if mech else 0.0) or 0.0)
        entry_p = float(getattr(mech, "entry_price", price) if mech else price)
        stop_p = float(getattr(mech, "stop_loss", 0.0) if mech else 0.0)
        tp_p = float(getattr(mech, "take_profit", 0.0) if mech else 0.0)
        risk = abs(entry_p - stop_p) if stop_p > 0 else 0.0
        reward = abs(tp_p - entry_p) if tp_p > 0 else 0.0
        rr = f"{reward / risk:.2f}R" if (risk > 0 and reward > 0) else "ATR-managed"

        if tm is not None and getattr(tm, "ok", False):
            tm_summary = (
                f"passed={tm.passed}, E[R]={tm.expected_r:+.2f}, edge={tm.edge_pp:+.1%}, "
                f"target_prob={tm.target_prob:.0%}, stop_prob={tm.stop_prob:.0%}, sessions={tm.n_sessions}"
            )
        else:
            tm_summary = "n/a (fail-open)"

        sector = md.get("sector") or get_sector(ticker)
        if ticker in self._brief_top_picks:
            brief_bias = "top_pick"
        elif ticker in self._brief_avoid:
            brief_bias = "avoid_longs"
        else:
            brief_bias = "neutral"

        ens_conf = regime_data.get("ensemble_confidence", regime_data.get("confidence", 0.75))

        raw_dte = md.get("days_to_earnings")
        if raw_dte is None:
            dte_fn = get_days_to_earnings
            if dte_fn is None:
                try:
                    from trading.earnings import get_days_to_earnings as _dte_fn
                    dte_fn = _dte_fn
                except ImportError:
                    dte_fn = None
            if dte_fn is not None and not inspect.iscoroutinefunction(dte_fn):
                try:
                    raw_dte = dte_fn(ticker)
                except Exception:
                    raw_dte = None
        days_to_earnings = int(raw_dte) if raw_dte is not None else 99

        sec_catalysts = md.get("sec_catalysts")
        if not sec_catalysts:
            sec_parts = []
            if md.get("has_8k"):
                items = md.get("items_8k") or []
                tag = f"8-K({','.join(str(x) for x in items)})" if items else "8-K"
                if md.get("negative_8k"):
                    tag += "[NEG]"
                sec_parts.append(tag)
            if md.get("has_13d"):
                sec_parts.append("13D")
            sec_catalysts = "+".join(sec_parts) if sec_parts else "none"

        pead_raw = md.get("pead_catalyst")
        if isinstance(pead_raw, str) and pead_raw:
            pead_catalyst = pead_raw
        elif pead_raw or md.get("earnings_beat"):
            surp = md.get("eps_surprise_pct")
            pead_catalyst = f"beat({float(surp):+.1f}%)" if surp is not None else "yes"
        else:
            pead_catalyst = "none"

        buzz_z = round(float(md.get("buzz_z", 0.0) or 0.0), 2)
        buzz_gate = str(md.get("buzz_gate") or "normal")
        rs_vs_spy_1d = round(float(md.get("rs_vs_spy_1d", 0.0) or 0.0), 2)
        rs_vs_spy_5d = round(float(md.get("rs_vs_spy_5d", 0.0) or 0.0), 2)

        return {
            "ticker": ticker,
            "price": round(price, 2),
            "entry_price": round(entry_p, 2),
            "stop_loss": round(stop_p, 2) if stop_p > 0 else "ATR",
            "take_profit": round(tp_p, 2) if tp_p > 0 else "2.0R",
            "rr_ratio": rr,
            "regime": regime,
            "regime_confidence": round(float(ens_conf or 0.75), 2),
            "vix": round(float(md.get("vix", regime_data.get("vix", 20.0)) or 20.0), 2),
            "fear_greed": round(float(md.get("fear_greed", regime_data.get("fear_greed", 50.0)) or 50.0), 1),
            "conviction": round(float(conviction or 0.5), 3),
            "ta_score": int(md.get("ta_score", 50) or 50),
            "rsi": round(float(md.get("rsi", 50.0) or 50.0), 1),
            "ema_bullish": bool(md.get("ema_bullish", False)),
            "vol_ratio": round(float(md.get("volume_ratio", 1.0) or 1.0), 2),
            "mom5": round(float(md.get("momentum_5d", 0.0) or 0.0), 2),
            "atr_pct": round(float(md.get("atr_pct", 0.0) or 0.0), 2),
            "sector": sector,
            "days_to_earnings": days_to_earnings,
            "setup_type": setup_type,
            "direction": direction,
            "timemachine_summary": tm_summary,
            "brief_bias": brief_bias,
            "sec_catalysts": sec_catalysts,
            "pead_catalyst": pead_catalyst,
            "buzz_z": buzz_z,
            "buzz_gate": buzz_gate,
            "rs_vs_spy_1d": rs_vs_spy_1d,
            "rs_vs_spy_5d": rs_vs_spy_5d,
        }

    def _get_pretrade_preset(self):
        preferred = os.environ.get("SWARM_PRETRADE_PRESET", "").strip()
        presets = getattr(self.preset_loader, "_presets", None)
        if isinstance(presets, dict):
            if preferred and preferred in presets:
                return presets[preferred]
            return presets.get("pretrade_committee_v2") or presets.get("pretrade_committee_us")
        if hasattr(self.preset_loader, "get"):
            if preferred:
                chosen = self.preset_loader.get(preferred)
                if chosen:
                    return chosen
            return self.preset_loader.get("pretrade_committee_v2") or self.preset_loader.get("pretrade_committee_us")
        return None

    async def _run_swarm(self, preset, inputs: dict, timeout_seconds: int | None = None):
        from swarm.advice import SwarmAdvice

        if os.environ.get("SWARM_ENABLED", "true").lower() == "false":
            return SwarmAdvice.neutral(preset=preset.name, run_id="disabled")

        today = datetime.now(timezone.utc).date()
        if self._swarm_cost_date != today:
            self._swarm_cost_date = today
            self._swarm_cost_today = 0.0
            self._swarm_budget_logged_date = None

        daily_budget = float(os.environ.get("SWARM_DAILY_BUDGET_USD", "1.50") or "1.50")
        if daily_budget > 0 and self._swarm_cost_today >= daily_budget:
            if self._swarm_budget_logged_date != today:
                self._swarm_budget_logged_date = today
                logger.warning(f"[swarm] Daily budget ${daily_budget:.2f} reached (${self._swarm_cost_today:.4f}) — failing open")
            return SwarmAdvice.neutral(preset=preset.name, run_id="budget_cap")

        # TTL + price-drift cache for pre-trade checks (avoids 3-min repeat LLM bursts on unchanged setups)
        preset_name = getattr(preset, "name", "")
        cache_ttl = int(os.environ.get("SWARM_CACHE_TTL_SECONDS", "900") or "900")
        cache_key = None
        cur_price = float(inputs.get("price") or 0.0)
        if cache_ttl > 0 and preset_name.startswith("pretrade"):
            cache_key = (
                str(inputs.get("ticker", "")).upper(),
                str(inputs.get("direction", "LONG")).upper(),
                str(inputs.get("setup_type", "invent")),
                str(inputs.get("regime", "")),
            )
            cached = self._swarm_verdict_cache.get(cache_key)
            if cached is not None:
                cached_ts, cached_px, cached_advice = cached
                drift = abs(cur_price - cached_px) / cached_px if cached_px > 0 and cur_price > 0 else 1.0
                if (time.monotonic() - cached_ts) < cache_ttl and drift < 0.0075:
                    logger.info(f"[swarm] Cache hit {cache_key[0]} ({cache_key[1]}/{cache_key[2]}) drift={drift:.2%} — $0 LLM call")
                    return cached_advice

        eff_timeout = timeout_seconds if timeout_seconds is not None else int(os.environ.get("SWARM_TIMEOUT_SECONDS", "20") or "20")
        run_fn = self.swarm.run
        try:
            sig = inspect.signature(run_fn)
            params = sig.parameters
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            if has_var_kw or "timeout_seconds" in params:
                advice = await run_fn(preset=preset, inputs=inputs, timeout_seconds=eff_timeout)
            else:
                advice = await run_fn(preset=preset, inputs=inputs)
        except (TypeError, ValueError):
            advice = await run_fn(preset=preset, inputs=inputs)

        self._swarm_cost_today += float(getattr(advice, "cost_usd", 0.0) or 0.0)
        gates = getattr(advice, "risk_gates_triggered", None) or []
        parse_ok = getattr(advice, "parse_ok", True) is not False
        if (
            cache_key is not None
            and parse_ok
            and "swarm_api_unavailable" not in gates
            and "swarm_timeout" not in gates
            and "swarm_parse_error" not in gates
        ):
            self._swarm_verdict_cache[cache_key] = (time.monotonic(), cur_price, advice)
        return advice

    def _get_catalysts_mod(self):
        if catalysts is not None:
            return catalysts
        try:
            from trading import catalysts as _cat
            return _cat
        except ImportError:
            return None

    def _get_buzz_mod(self):
        if buzz is not None:
            return buzz
        try:
            from trading import buzz as _buzz
            return _buzz
        except ImportError:
            return None

    async def _refresh_intel_caches(self, tickers: list[str]) -> None:
        cat_mod = self._get_catalysts_mod()
        buzz_mod = self._get_buzz_mod()
        if cat_mod is not None and hasattr(cat_mod, "refresh_intraday_catalysts"):
            try:
                res = cat_mod.refresh_intraday_catalysts(tickers)
                if inspect.isawaitable(res):
                    await asyncio.wait_for(res, timeout=10.0)
            except Exception as exc:
                logger.debug(f"[INTEL] Catalyst cache refresh error: {exc}")
        if buzz_mod is not None and hasattr(buzz_mod, "refresh_buzz_cache"):
            try:
                res = buzz_mod.refresh_buzz_cache(tickers)
                if inspect.isawaitable(res):
                    await asyncio.wait_for(res, timeout=10.0)
            except Exception as exc:
                logger.debug(f"[INTEL] Buzz cache refresh error: {exc}")

    async def _maybe_refresh_intel_caches(self, tickers: list[str], wait: bool = False) -> None:
        """Throttled non-blocking catalyst & buzz cache refresh (blocking when wait=True in premarket)."""
        if not tickers:
            return
        now = time.monotonic()
        throttle_s = int(os.environ.get("INTEL_REFRESH_INTERVAL_SECONDS", "300") or "300")
        if not wait and self._last_intel_refresh is not None and (now - self._last_intel_refresh) < throttle_s:
            return
        self._last_intel_refresh = now
        ticker_list = list(tickers)
        if wait:
            try:
                await asyncio.wait_for(self._refresh_intel_caches(ticker_list), timeout=15.0)
            except Exception as exc:
                logger.debug(f"[INTEL] Premarket refresh timeout/error: {exc}")
            return
        if self._intel_refresh_task is not None and not self._intel_refresh_task.done():
            return

        def _on_done(t: asyncio.Task) -> None:
            self._intel_refresh_task = None
            if not t.cancelled():
                t.exception()

        self._intel_refresh_task = asyncio.create_task(self._refresh_intel_caches(ticker_list))
        self._intel_refresh_task.add_done_callback(_on_done)
        await asyncio.sleep(0)

    async def _enrich_md_with_intel(self, ticker: str, md: dict) -> dict:
        """Merge cached catalyst (8-K/13D/PEAD), buzz Z-score, and days_to_earnings into md."""
        cat_mod = self._get_catalysts_mod()
        if cat_mod is not None and hasattr(cat_mod, "get_ticker_catalyst"):
            try:
                cat = cat_mod.get_ticker_catalyst(ticker)
                if inspect.isawaitable(cat):
                    cat = await cat
                if isinstance(cat, dict):
                    for key in (
                        "pead_catalyst",
                        "earnings_beat",
                        "eps_surprise_pct",
                        "has_8k",
                        "items_8k",
                        "has_13d",
                        "negative_8k",
                        "sec_catalysts",
                        "catalyst_summary",
                    ):
                        if key in cat and cat[key] is not None:
                            md[key] = cat[key]
                    cat_dte = cat.get("days_to_earnings")
                    if cat_dte is not None and (md.get("days_to_earnings") is None or cat_dte != 99):
                        md["days_to_earnings"] = cat_dte
            except Exception as exc:
                logger.debug(f"[INTEL] get_ticker_catalyst({ticker}) failed: {exc}")

        buzz_mod = self._get_buzz_mod()
        if buzz_mod is not None and hasattr(buzz_mod, "get_ticker_buzz"):
            try:
                bz = buzz_mod.get_ticker_buzz(ticker)
                if inspect.isawaitable(bz):
                    bz = await bz
                if isinstance(bz, dict):
                    for key in ("buzz_z", "buzz_gate", "buzz_score", "buzz_tag"):
                        if key in bz and bz[key] is not None:
                            md[key] = bz[key]
            except Exception as exc:
                logger.debug(f"[INTEL] get_ticker_buzz({ticker}) failed: {exc}")

        if md.get("days_to_earnings") is None:
            dte_fn = get_days_to_earnings
            if dte_fn is None:
                try:
                    from trading.earnings import get_days_to_earnings as _dte_fn
                    dte_fn = _dte_fn
                except ImportError:
                    dte_fn = None
            if dte_fn is not None:
                try:
                    dte = dte_fn(ticker)
                    if inspect.isawaitable(dte):
                        dte = await dte
                    if dte is not None:
                        md["days_to_earnings"] = int(dte)
                except Exception:
                    pass
        return md

    def _check_smart_buzz_gate(self, ticker: str, md: dict, direction: str) -> tuple[bool, float, str]:
        """Run apply_smart_buzz_gate when available; returns (allow_entry, bounded_delta, reason)."""
        buzz_mod = self._get_buzz_mod()
        gate_fn = getattr(buzz_mod, "apply_smart_buzz_gate", None) if buzz_mod is not None else None
        if gate_fn is None:
            return True, 0.0, str(md.get("buzz_gate") or "normal")
        try:
            buzz_z = float(md.get("buzz_z", 0.0) or 0.0)
            has_catalyst = bool(
                md.get("pead_catalyst") or md.get("earnings_beat") or md.get("has_8k") or md.get("has_13d")
            )
            negative_8k = bool(md.get("negative_8k", False))
            rsi = float(md.get("rsi", 50.0) or 50.0)
            res = gate_fn(buzz_z, has_catalyst, negative_8k, rsi, direction)
            if isinstance(res, dict):
                allow = bool(res.get("allow_entry", True))
                delta = float(res.get("score_delta", 0.0) or 0.0)
                gate_name = str(res.get("gate") or res.get("reason") or "normal")
                reason = str(res.get("reason") or gate_name)
            else:
                allow = bool(getattr(res, "allow_entry", True))
                delta = float(getattr(res, "score_delta", 0.0) or 0.0)
                gate_name = str(getattr(res, "gate", None) or getattr(res, "reason", None) or "normal")
                reason = str(getattr(res, "reason", None) or gate_name)
            delta = max(-0.06, min(0.06, delta))
            md["buzz_gate"] = gate_name
            return allow, delta, reason
        except Exception as exc:
            logger.debug(f"[BUZZ GATE] Error evaluating {ticker}: {exc} — fail-open")
            return True, 0.0, str(md.get("buzz_gate") or "normal")

    async def _reconcile_closed_fills(self) -> None:
        """Reconcile exact broker exit fills & realized R-multiples into MongoDB."""
        fn = reconcile_closed_fills_from_broker
        if fn is None:
            try:
                from trading.fill_reconciler import reconcile_closed_fills_from_broker as _fn
                fn = _fn
            except ImportError:
                fn = None
        if fn is None:
            return
        try:
            await fn(self.broker, self.db)
        except Exception as exc:
            logger.warning(f"[RECONCILE] Broker fill reconciliation failed: {exc}")

    async def _batch_filter_candidates(
        self,
        batch_payload: list[dict],
        regime: str,
        regime_data: dict,
        max_keep: int,
    ) -> list[dict]:
        """Use 1 batched LLM screen when multiple candidates exist, avoiding N×Swarm bursts."""
        batch_payload.sort(key=lambda x: x["bayesian_score"], reverse=True)
        if (
            os.environ.get("BATCH_PREFILTER_SCREEN", "false").lower() != "true"
            or len(batch_payload) <= 1
            or not hasattr(self.pipeline, "_batch_screen")
            or not callable(getattr(self.pipeline, "_compact_ticker_data", None))
        ):
            return batch_payload[:max_keep]
        try:
            compact = [self.pipeline._compact_ticker_data(c["ticker"], c["md"]) for c in batch_payload[:10]]
            shortlist = await self.pipeline._batch_screen(compact, regime, regime_data)
            passed_syms = [s.get("sym") for s in (shortlist or []) if s.get("sym")]
            if passed_syms:
                by_sym = {c["ticker"]: c for c in batch_payload}
                filtered = [by_sym[sym] for sym in passed_syms if sym in by_sym]
                if filtered:
                    logger.info(f"[BATCH GATE] Screened {len(batch_payload)} → {len(filtered)} finalists: {[c['ticker'] for c in filtered[:max_keep]]}")
                    return filtered[:max_keep]
        except Exception as exc:
            logger.warning(f"[BATCH GATE] _batch_screen failed ({exc}) — falling back to Bayesian top-{max_keep}")
        return batch_payload[:max_keep]

    def _bayesian_decide(
        self,
        md: dict,
        swarm_advice=None,
        timemachine_res=None,
        mechanical: bool = False,
    ) -> dict:
        decide_fn = self.bayesian.decide
        try:
            sig = inspect.signature(decide_fn)
            params = sig.parameters
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            kwargs = {}
            if has_var_kw or "swarm_advice" in params:
                kwargs["swarm_advice"] = swarm_advice
            if has_var_kw or "timemachine" in params:
                kwargs["timemachine"] = timemachine_res
            if has_var_kw or "mechanical" in params:
                kwargs["mechanical"] = mechanical
            return decide_fn(md, **kwargs)
        except (TypeError, ValueError):
            try:
                return decide_fn(
                    md,
                    swarm_advice=swarm_advice,
                    timemachine=timemachine_res,
                    mechanical=mechanical,
                )
            except TypeError:
                try:
                    return decide_fn(md, swarm_advice=swarm_advice, timemachine=timemachine_res)
                except TypeError:
                    try:
                        return decide_fn(md, swarm_advice=swarm_advice)
                    except TypeError:
                        return decide_fn(md)

    def _min_long_conviction(self, ticker: str, regime: str | None = None, mechanical: bool = False) -> float:
        """Minimum conviction for long entries — regime-aware floors."""
        if mechanical:
            if regime in ("choppy", "fear"):
                return MECH_CHOPPY_CONV
            return MIN_ENTRY_CONVICTION
        if self._reversal_active:
            return max(MIN_ENTRY_CONVICTION, MIN_REVERSAL_CONVICTION)
        if regime in ("choppy", "fear"):
            return 0.68
        if regime == "neutral":
            return 0.62
        if regime == "bull":
            return MIN_ENTRY_CONVICTION
        return MIN_ENTRY_CONVICTION

    def _passes_choppy_entry_gate(
        self, ticker: str, conviction: float, regime: str, mechanical: bool = False,
    ) -> bool:
        """In choppy/fear: brief pick, high invent conv, or mechanical setup conf."""
        if regime not in ("choppy", "fear"):
            return True
        in_picks = ticker in self._brief_top_picks
        thresh = MECH_CHOPPY_CONV if mechanical else 0.75
        if in_picks or conviction >= thresh:
            return True
        logger.info(
            f"[ENTRY] Skipped {ticker}: choppy gate (conv={conviction:.2f}, "
            f"brief_pick={in_picks}, mech={mechanical})"
        )
        return False

    def _reset_daily_entry_tracking(self, today: date):
        if self._daily_entered_date != today:
            self._daily_entered_date = today
            self._daily_entered_tickers = set()
            self._reversal_entries_today = 0

    async def _cycle(self, state):
        self.loop_count += 1
        state.loop_count = self.loop_count
        logger.info(f"Loop #{self.loop_count} starting")
        
        from datetime import timedelta
        if not hasattr(self, "_last_chiron"):
            self._last_chiron = datetime.now(timezone.utc) - timedelta(hours=24)
        if (datetime.now(timezone.utc) - self._last_chiron).total_seconds() >= int(os.environ.get("CHIRON_INTERVAL_HOURS", 6)) * 3600:
            self._last_chiron = datetime.now(timezone.utc)
            asyncio.create_task(run_chiron(self.db))

        # ── 1. Market clock check ──────────────────────────────────────────
        clock = await self.data_broker.get_clock()
        is_open = clock.get("is_open", False)

        # ── 2. Get regime ──────────────────────────────────────────────────
        regime_data = await self.regime.get_current()
        regime = regime_data.get("regime", "neutral")
        state.regime = regime
        if hasattr(state, "raw_regime"):
            state.raw_regime = regime_data.get("raw_regime", regime)
        if hasattr(state, "confirmation_steps"):
            state.confirmation_steps = regime_data.get("confirmation_steps", 3)

        # Update regime in DB
        await self.db.regime_history.insert_one({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "regime": regime,
            **{k: v for k, v in regime_data.items() if k not in ("updated_at",)},
        })
        if self._brain_mode == "leader" and self.signal_bus:
            await self.signal_bus.publish_regime_snapshot({
                "regime": regime,
                **{k: v for k, v in regime_data.items() if k not in ("updated_at",)},
            })

        # ── 3. Update account info ─────────────────────────────────────────
        account = await self.broker.get_account()
        portfolio_value = float(account.get("portfolio_value", 0))
        equity = float(account.get("equity", 0))
        if portfolio_value > 0:
            self.risk.set_capital(
                initial=float(account.get("last_equity", portfolio_value)),
                current=equity,
            )

        # ── 3b. Store portfolio NAV snapshot ──────────────────────────────
        if portfolio_value > 0:
            await self.db.nav_snapshots.insert_one({
                "ts": datetime.now(timezone.utc).isoformat(),
                "value": portfolio_value,
                "equity": equity,
                "regime": regime,
            })

        # ── 4. Sync positions from Alpaca ─────────────────────────────────
        await self._sync_positions()

        # ── 5. Broadcast loop tick ─────────────────────────────────────────
        self.broadcast({
            "type": "loop_tick",
            "loop_count": self.loop_count,
            "regime": regime,
            "is_market_open": is_open,
            "portfolio_value": portfolio_value,
            "regime_data": regime_data,
            "risk_stats": self.risk.get_stats(),
            "reversal_day": self._reversal_active,
            "llm_cost_today": round(float(self.pipeline.llm_cost_today) + float(self._swarm_cost_today), 4),
            "ts": datetime.now(timezone.utc).isoformat(),
        })

        if not is_open:
            # ── Pre-market scan (T-20 min before open) ───────────────────────
            next_open_str = clock.get("next_open", "")
            if next_open_str:
                next_open_dt = datetime.fromisoformat(next_open_str.replace("Z", "+00:00"))
                mins_to_open = (next_open_dt - datetime.now(timezone.utc)).total_seconds() / 60
                today = datetime.now(timezone.utc).date()
                if 0 < mins_to_open <= PRE_MARKET_WINDOW_MINS and self._premarket_date != today:
                    await self._pre_market_scan(regime, regime_data, portfolio_value)
                    self._premarket_date = today
            # Flatten orphan positions that survived a missed EOD close
            await self._flatten_orphan_positions()
            if self._is_post_market_catchup_window():
                await self._run_daily_comparison_if_needed(regime, portfolio_value, account)
            logger.info(f"Market closed — regime={regime}, skipping trade entry")
            return

        # ── 5a-ii. Capture start-of-day equity (first open cycle each ET day) ─
        et_now = timezone_calendar.now_et()
        et_today = et_now.date()
        if self._sod_date != et_today:
            self._sod_date = et_today
            self._sod_equity = 0.0
            self._reset_daily_entry_tracking(et_today)
        if self._sod_equity <= 0:
            last_eq_fallback = float(account.get("last_equity") or 0.0)
            sod_candidate = equity if equity > 0 else (portfolio_value if portfolio_value > 0 else last_eq_fallback)
            if sod_candidate > 0:
                self._sod_equity = sod_candidate
                logger.info(f"[SOD] Start-of-day equity captured: ${self._sod_equity:,.2f}")

        # ── 5a-ii-gov. Evaluate 2-step Intraday Drawdown Governor ─────────
        gov_res = _eval_intraday_dd_governor(equity, self._sod_equity)
        prev_gov_state = self.dd_governor_state
        self.dd_governor_state = gov_res["state"]
        self.dd_size_mult = float(gov_res["size_mult"])
        self.intraday_dd_pct = float(gov_res["intraday_dd_pct"])
        if self.dd_governor_state != prev_gov_state:
            logger.warning(
                f"[DD GOV] State {prev_gov_state} -> {self.dd_governor_state} "
                f"(dd={self.intraday_dd_pct:+.2f}%, size_mult={self.dd_size_mult:.2f}x, "
                f"eq=${equity:,.2f}, sod=${self._sod_equity:,.2f})"
            )

        # ── 5a-ii-b. Selective overnight carry review (first 35 min after open) ─
        if self._overnight_review_date != et_today:
            reviewed, review_actions = await self.position_mgr.review_overnight_carries(
                self.data_broker, regime,
            )
            if review_actions:
                await self._sync_positions()
            if reviewed:
                self._overnight_review_date = et_today

        # ── 5a-iii. Reversal-day detection (SPY bounce / regime upgrade) ─
        active_until = None
        if self._reversal_until:
            try:
                active_until = datetime.fromisoformat(self._reversal_until)
            except ValueError:
                active_until = None
        rev_state = await update_reversal_state(
            self.data_broker, regime, self._prior_regime, active_until,
        )
        self._reversal_active = rev_state.get("active", False)
        self._reversal_until = rev_state.get("active_until")
        self._prior_regime = regime

        # ── 5b. EOD force-close check ────────────────────────────────────
        next_close_str = clock.get("next_close", "")
        mins_to_close = None
        force_close_hit = False
        no_entry_hit = False
        if next_close_str:
            next_close_dt = datetime.fromisoformat(next_close_str.replace("Z", "+00:00"))
            mins_to_close = (next_close_dt - datetime.now(timezone.utc)).total_seconds() / 60
            force_close_hit = mins_to_close <= EOD_CLOSE_MINS
            no_entry_hit = mins_to_close <= EOD_NO_ENTRY_MINS
        elif timezone_calendar.is_trading_day(et_now.date()):
            open_dt = timezone_calendar.session_open_et(et_now.date())
            close_dt = timezone_calendar.session_close_et(et_now.date())
            if open_dt <= et_now <= close_dt:
                mins_to_close = (close_dt - et_now).total_seconds() / 60
                force_close_hit = et_now >= timezone_calendar.eod_force_close_et(et_now.date())
                no_entry_hit = et_now >= timezone_calendar.eod_no_entry_et(et_now.date())

        if force_close_hit:
            await self._force_close_all_eod(mins_to_close if mins_to_close is not None else 0.0)
            await self._run_daily_comparison_if_needed(regime, portfolio_value, account)
            return

        # ── 5b-ii. Flash-crash emergency circuit breaker ──────────────────
        last_eq = float(account.get("last_equity", portfolio_value) or portfolio_value)
        flash_tripped, flash_reason = await self._check_flash_crash(regime, equity, last_eq)
        if flash_tripped:
            already_halted = bool(self._flash_halt_until and datetime.now(timezone.utc) < self._flash_halt_until)
            if already_halted:
                open_pos = await self.broker.get_positions()
                has_longs = any(p.get("side", "long") != "short" for p in (open_pos or []))
                if has_longs:
                    await self._handle_flash_crash(flash_reason)
                else:
                    now_ts = time.monotonic()
                    if self._flash_halt_last_log is None or (now_ts - self._flash_halt_last_log) >= 900:
                        self._flash_halt_last_log = now_ts
                        logger.warning(f"[FLASH HALT] Still active ({flash_reason}) — flat on longs, managing positions only")
                    await self.position_mgr.manage_positions(regime)
            else:
                await self._handle_flash_crash(flash_reason)
            return
        if self._flash_halt_until and datetime.now(timezone.utc) < self._flash_halt_until:
            now_ts = time.monotonic()
            if self._flash_halt_last_log is None or (now_ts - self._flash_halt_last_log) >= 900:
                self._flash_halt_last_log = now_ts
                logger.warning(f"[FLASH HALT] Active until {self._flash_halt_until.strftime('%H:%M')} UTC — managing existing positions only")
            await self.position_mgr.manage_positions(regime)
            return

        # ── 5c. Manage open positions (trailing stops, partials, stale) ──
        await self.position_mgr.manage_positions(regime)

        # ── 5d. Macro freeze check (CPI/NFP/FOMC blackout window) ────────
        frozen, freeze_reason = timezone_calendar.is_macro_freeze()
        if frozen:
            logger.info(f"[MACRO FREEZE] {freeze_reason}")
            self.broadcast({"type": "macro_freeze", "reason": freeze_reason})
            return

        # ── 6. Risk check ──────────────────────────────────────────
        if self.dd_governor_state == "HALT_ENTRIES":
            logger.warning(
                f"[DD GOV] HALT_ENTRIES active (dd={self.intraday_dd_pct:+.2f}%) — blocking new entries"
            )
            return
        can_long, reason = self.risk.can_trade(regime)
        can_short, _ = self.risk.can_short(regime)
        daily_cap_ok = (
            not hasattr(self.risk, "max_daily_trades")
            or self.risk.daily_trades < self.risk.max_daily_trades(regime)
        )
        if not can_long and not (can_short and daily_cap_ok):
            logger.info(f"Risk block: {reason}")
            return

        # ── 7. Get open positions + pending orders (prevent duplicate buys) ───
        open_positions = await self.broker.get_positions()
        open_count = len(open_positions)
        open_tickers = {p.get("symbol", "") for p in open_positions}
        # Also block tickers with any open/pending buy orders (race condition guard)
        pending_orders = await self.broker.get_orders(status="open")
        for o in pending_orders:
            if o.get("side") == "buy":
                open_tickers.add(o.get("symbol", ""))
        if pending_orders:
            pending_buys = [o.get("symbol") for o in pending_orders if o.get("side") == "buy"]
            if pending_buys:
                logger.info(f"Pending buy orders blocking re-entry: {pending_buys}")

        # ── 7a. Block new entries near EOD ────────────────────────────────
        if no_entry_hit:
            logger.info(f"[EOD] {(mins_to_close or 0):.0f}min to close — no new entries")
            return

        orb_only = os.getenv("PULSE_ORB_ONLY", "false").lower() == "true"
        open_drive_only = os.getenv("PULSE_OPEN_DRIVE_ONLY", "false").lower() == "true"
        if orb_only and open_drive_only and not is_open_drive_window(et_now):
            logger.info(
                f"[OPEN-DRIVE] Entry scan skipped — outside 09:35-10:00 ET ({et_now.strftime('%H:%M')} ET, orb_only=True)"
            )
            return

        max_pos = self.risk.max_positions(regime, portfolio_value, reversal_day=self._reversal_active)
        if orb_only:
            try:
                from trading.risk import get_pulse_profile
                prof = get_pulse_profile(getattr(self, "pulse_profile_name", None))
                max_pos = max(max_pos, int(prof.get("max_positions", max_pos)))
            except Exception:
                pass
        high_grade_mode = False
        if open_count >= max_pos or (
            not orb_only
            and not self.risk.can_add_position(regime, open_count, portfolio_value, reversal_day=self._reversal_active)
        ):
            high_grade_mode = True
            logger.info(f"Max positions ({max_pos}) for regime {regime}: {open_count} open. Entering High-Grade Mode.")

        # ── 7b. Entry scan rate limiter: 1min during OpenDrive, else 3min ────
        scan_interval = 1 if (orb_only and is_open_drive_window(et_now)) else ENTRY_SCAN_INTERVAL_MINS
        now_utc = datetime.now(timezone.utc)
        if self._brain_mode != "consumer" and self._last_scan_time is not None:
            mins_since_scan = (now_utc - self._last_scan_time).total_seconds() / 60
            if mins_since_scan < scan_interval:
                logger.info(f"Entry scan skipped — {mins_since_scan:.1f}min since last scan (gate={scan_interval}min)")
                return

        # ── 7b. Fire pre-market queue first (entries pre-approved before open) ──
        if self._brain_mode == "consumer" and self.signal_bus:
            open_count, open_tickers = await self._fire_shared_premarket_signals(
                regime, open_count, open_positions, portfolio_value, open_tickers,
            )
        elif self._premarket_queue:
            logger.info(f"[PRE-MARKET] Executing {len(self._premarket_queue)} pre-approved entries")
            fired = []
            for entry in list(self._premarket_queue):
                if not self.risk.can_add_position(regime, open_count, portfolio_value, reversal_day=self._reversal_active):
                    break
                ticker = entry["ticker"]
                if ticker in open_tickers:
                    continue
                sector_ok, _ = can_add_to_sector(ticker, open_positions, regime)
                if not sector_ok:
                    continue
                in_blackout, _ = await is_in_blackout(ticker)
                if in_blackout:
                    continue
                executed = await self._execute_entry(entry, open_count, open_positions, portfolio_value, regime)
                if executed:
                    open_count += 1
                    open_tickers.add(ticker)
                    fired.append(ticker)
            self._premarket_queue = [r for r in self._premarket_queue if r["ticker"] not in fired]
            if fired:
                logger.info(f"[PRE-MARKET] Fired entries: {fired}")

        if not self.risk.can_add_position(regime, open_count, portfolio_value, reversal_day=self._reversal_active) and not high_grade_mode:
            return

        # ── 8. Load today's morning brief avoid list (once per day) ──────
        today = datetime.now(timezone.utc).date()
        await self._load_brief_lists(today)

        # ── 8a. Consumer: execute shared signals (skip Swarm) ────────────
        if self._brain_mode == "consumer":
            if not self.signal_bus:
                logger.warning("[CONSUMER] No signal_bus configured — skipping entry scan")
                return
            self._last_scan_time = datetime.now(timezone.utc)
            open_count, open_tickers = await self._process_consumer_entry_signals(
                regime, regime_data, open_count, open_positions, portfolio_value,
                open_tickers, high_grade_mode,
            )
            return

        # ── 8b. Scan universe (dynamic count based on regime + portfolio) ─
        n_candidates = self.risk.candidates_to_scan(regime, portfolio_value, reversal_day=self._reversal_active)
        if orb_only:
            n_candidates = max(n_candidates, 25)
        if high_grade_mode:
            n_candidates = min(4 if self._reversal_active else 3, n_candidates)
        min_bayes_scan = 0.0 if orb_only else 0.45
        candidates = await self.scanner.get_top_candidates(n=n_candidates, min_bayesian=min_bayes_scan)
        await self._maybe_refresh_intel_caches(candidates)
        rev_tag = " REVERSAL" if self._reversal_active else ""
        logger.info(f"Scanning {len(candidates)}/{n_candidates} candidates (max_pos={max_pos}, regime={regime}, pv=${portfolio_value:,.0f}, high_grade={high_grade_mode}{rev_tag})")

        can_long, trade_reason = self.risk.can_trade(regime)
        can_short, _ = self.risk.can_short(regime)
        daily_cap_ok = (
            not hasattr(self.risk, "max_daily_trades")
            or self.risk.daily_trades < self.risk.max_daily_trades(regime)
        )
        if not can_long and not (can_short and daily_cap_ok):
            logger.info(f"Risk block: {trade_reason}")
            return

        # ── 9. Pre-filter + mechanical setups (ORB/VWAP) then Swarm invent ──
        batch_payload = []
        mechanical_results = []
        for ticker in candidates:
            if ticker in open_tickers:
                continue
            is_brief_avoid = ticker in self._brief_avoid
            if is_brief_avoid and not can_short and not orb_only:
                logger.info(f"Brief avoid {ticker}: on today's morning brief avoid list")
                continue
            sector_ok, sector_reason = can_add_to_sector(ticker, open_positions, regime)
            if not sector_ok:
                logger.info(f"Sector block {ticker}: {sector_reason}")
                continue
            in_blackout, blackout_reason = await is_in_blackout(ticker)
            if in_blackout:
                logger.info(f"Earnings blackout {ticker}: {blackout_reason}")
                continue
            md = await self.scanner.get_ticker_data(ticker)
            if md.get("error"):
                continue
            md["regime"] = regime
            md["vix"] = regime_data.get("vix", 20)
            md["fear_greed"] = regime_data.get("fear_greed", 50)

            composite = md.get("composite_score", 0.5)
            md["ta_score"] = min(100, max(0, int(composite * 100)))
            await self._enrich_md_with_intel(ticker, md)

            # Mechanical pods first — owns entry (LONG or SHORT); TimeMachine + Swarm v2 + Bayesian gate
            mech = await find_mechanical_signal(ticker, self.data_broker, md, regime)
            if mech is not None:
                mech_setup = str(getattr(mech, "setup_type", "") or "").lower()
                if orb_only and mech_setup not in ("breakout", "short_breakdown"):
                    logger.debug(f"[ORB-ONLY] Skipping {ticker} {mech_setup} (non-ORB pod disabled)")
                    continue
                if (
                    open_drive_only
                    and mech_setup in ("breakout", "short_breakdown")
                    and not is_open_drive_window(et_now)
                ):
                    logger.info(
                        f"[OPEN-DRIVE] Skipping {ticker} {mech_setup}: outside 09:35-10:00 ET window "
                        f"({et_now.strftime('%H:%M')} ET)"
                    )
                    continue
                mech_dir = (getattr(mech, "direction", "long") or "long").lower()
                is_short_mech = mech_dir == "short"
                if is_short_mech and not can_short:
                    continue
                if not is_short_mech and (not can_long or (is_brief_avoid and not orb_only)):
                    if is_brief_avoid and not orb_only:
                        logger.info(f"Brief avoid {ticker}: blocking LONG mechanical signal")
                    continue

                side = "sell" if is_short_mech else "buy"
                direction = "SHORT" if is_short_mech else "LONG"
                if os.getenv("PULSE_RVOL_RS_GATE", "false").lower() == "true":
                    sip_ok, sip_reason = self._passes_v23_rvol_rs_gate(md, direction)
                    if not sip_ok:
                        logger.info(
                            f"[RVOL-RS GATE] BLOCK {ticker} ({direction} {mech.setup_type}): {sip_reason}"
                        )
                        continue
                allow_buzz, buzz_delta, buzz_reason = self._check_smart_buzz_gate(ticker, md, direction)
                if not allow_buzz:
                    logger.info(
                        f"[BUZZ GATE] BLOCK {ticker} ({direction} {mech.setup_type}): "
                        f"{buzz_reason} (buzz_z={float(md.get('buzz_z', 0.0) or 0.0):.2f})"
                    )
                    continue
                if buzz_delta != 0.0:
                    mech.confidence = max(0.05, min(0.95, float(mech.confidence) + buzz_delta))

                if ticker in self._brief_top_picks:
                    mech.confidence = min(0.95, mech.confidence + 0.03)
                md["setup_type"] = mech.setup_type
                md["ta_score"] = mech.ta_score

                if orb_only and mech_setup in ("breakout", "short_breakdown"):
                    tm = None
                    tm_dict = {"ok": False, "skipped": True, "reason": "orb_only_bypass"}
                    logger.info(
                        f"[TM] Bypass {ticker} ({mech_setup}): PULSE_ORB_ONLY=true"
                    )
                else:
                    tm = await timemachine.evaluate_signal_timemachine(self.data_broker, mech)
                    if tm.ok and not tm.passed:
                        logger.info(
                            f"[TM] REJECT {ticker} E[R]={tm.expected_r:+.2f} edge={tm.edge_pp:+.1%}"
                        )
                        continue
                    tm_dict = asdict(tm)
                md["timemachine"] = tm_dict

                # Swarm veto-only for mechanical (prefer compact/v2 with full quant context)
                vetoed = False
                advice_or_none = None
                preset = self._get_pretrade_preset()
                if preset and self.swarm is not None:
                    try:
                        advice_or_none = await self._run_swarm(
                            preset=preset,
                            inputs=self._build_swarm_inputs(
                                ticker=ticker,
                                md=md,
                                regime=regime,
                                regime_data=regime_data,
                                conviction=mech.confidence,
                                direction=direction,
                                setup_type=mech.setup_type,
                                mech=mech,
                                tm=tm,
                            ),
                            timeout_seconds=None,
                        )
                        if getattr(advice_or_none, "verdict", None) == "veto":
                            vetoed = True
                            logger.info(f"[MECH] Swarm VETO {ticker} {mech.setup_type}")
                    except Exception as e:
                        logger.warning(f"[MECH] Swarm veto check failed {ticker}: {e} — fail-open")

                bayesian_dec = self._bayesian_decide(
                    md,
                    swarm_advice=advice_or_none,
                    timemachine_res=tm,
                    mechanical=True,
                )
                bayesian_action = bayesian_dec.get("action", "proceed")
                bayesian_posterior = float(bayesian_dec.get("posterior", mech.confidence) or 0.0)
                if bayesian_action == "wait" or (
                    bayesian_action == "reject" and bayesian_posterior < MECH_BAYESIAN_MIN
                ):
                    vetoed = True
                    logger.info(
                        f"[MECH] Bayesian BLOCK {ticker} action={bayesian_action} post={bayesian_posterior:.2f}"
                    )

                if not vetoed:
                    mechanical_results.append({
                        "decision": "APPROVE",
                        "ticker": ticker,
                        "side": side,
                        "direction": direction,
                        "plan": {
                            "entry_price": mech.entry_price,
                            "stop_loss": mech.stop_loss,
                            "take_profit": mech.take_profit,
                        },
                        "verdict": {"conviction_score": mech.confidence},
                        "decision_id": getattr(advice_or_none, "run_id", None) or f"mech_{mech.setup_type}",
                        "setup_type": mech.setup_type,
                        "mechanical": True,
                        "bayesian_score": bayesian_posterior,
                        "timemachine": tm_dict,
                        "md": md,
                    })
                    logger.info(
                        f"[MECH] {mech.setup_type} ({direction}) signal {ticker} "
                        f"conf={mech.confidence:.2f} entry={mech.entry_price} sl={mech.stop_loss}"
                    )
                continue  # mechanical path handled — skip invent queue

            if orb_only:
                continue  # Pure Apex OpenDrive mode: ORB breakout/short_breakdown only, no invent LLM churn

            if not can_long or is_brief_avoid:
                continue

            if os.getenv("PULSE_RVOL_RS_GATE", "false").lower() == "true":
                sip_ok, sip_reason = self._passes_v23_rvol_rs_gate(md, "LONG")
                if not sip_ok:
                    logger.info(f"[RVOL-RS GATE] BLOCK {ticker} (LONG invent): {sip_reason}")
                    continue

            allow_buzz, buzz_delta, buzz_reason = self._check_smart_buzz_gate(ticker, md, "LONG")
            if not allow_buzz:
                logger.info(
                    f"[BUZZ GATE] BLOCK {ticker} (LONG invent): {buzz_reason} "
                    f"(buzz_z={float(md.get('buzz_z', 0.0) or 0.0):.2f})"
                )
                continue
            if buzz_delta != 0.0:
                md["bayesian_score"] = max(0.05, min(0.95, float(md.get("bayesian_score", 0.5) or 0.5) + buzz_delta))
                md["buzz_score_delta"] = buzz_delta

            # Invent path: boost TA score for positive catalysts / strong RS, then Bayesian pre-filter
            ta_adj = int(md.get("ta_score", 50) or 50)
            if float(md.get("rs_vs_spy_1d", 0.0) or 0.0) >= 1.0:
                ta_adj += 4
            if md.get("pead_catalyst") or (md.get("has_8k") and not md.get("negative_8k")):
                ta_adj += 6
            md["ta_score"] = min(100, max(0, ta_adj))

            prelim_md = {**md, "setup_type": md.get("setup_type") or "invent"}
            prelim_dec = self._bayesian_decide(prelim_md)
            min_post = 0.65 if high_grade_mode else 0.57
            if self._reversal_active:
                min_post = max(min_post, MIN_REVERSAL_CONVICTION)
            if prelim_dec.get("posterior", 0.5) < min_post:
                logger.info(f"Bayesian block {ticker}: posterior {prelim_dec.get('posterior'):.2f} < {min_post} (TA: {md['ta_score']}) — skipping LLM")
                continue

            batch_payload.append({
                "ticker": ticker,
                "md": prelim_md,
                "bayesian_score": md.get("bayesian_score", 0.5),
            })

        if not batch_payload and not mechanical_results:
            logger.info("No candidates passed pre-filter")
            return

        # Cost Optimization: Sort by bayesian score + single batched LLM screen for multi-candidate batches
        batch_cap = 4 if self._reversal_active else 3
        if len(batch_payload) > 1:
            batch_payload = await self._batch_filter_candidates(batch_payload, regime, regime_data, batch_cap)
        else:
            batch_payload = batch_payload[:batch_cap]

        results = list(mechanical_results)
        if batch_payload:
            logger.info(f"Pre-filter passed {len(batch_payload)} invent candidates — sending to SwarmEngine")
            preset = self._get_pretrade_preset()
            if preset:
                async def _eval_candidate(c_payload):
                    inputs = self._build_swarm_inputs(
                        ticker=c_payload["ticker"],
                        md=c_payload["md"],
                        regime=regime,
                        regime_data=regime_data,
                        conviction=c_payload["bayesian_score"],
                        direction="LONG",
                        setup_type="invent",
                    )
                    advice = await self._run_swarm(preset=preset, inputs=inputs, timeout_seconds=None)
                    dec = self._bayesian_decide(c_payload["md"], swarm_advice=advice)
                    final_decision = "APPROVE" if dec.get("action") in ("proceed", "proceed_reduced") else "REJECT"
                    final_conviction = dec.get("posterior", 0.5)
                    return {
                        "decision": final_decision,
                        "ticker": c_payload["ticker"],
                        "plan": {},
                        "verdict": {"conviction_score": final_conviction},
                        "decision_id": advice.run_id,
                        "mechanical": False,
                        "md": c_payload["md"],
                    }

                invent = await asyncio.gather(*[_eval_candidate(c) for c in batch_payload], return_exceptions=True)
                results.extend(r for r in invent if not isinstance(r, Exception))
            else:
                logger.warning("Preset 'pretrade_committee_v2'/'pretrade_committee_us' not found, skipping Swarm invent")

        self._last_scan_time = datetime.now(timezone.utc)

        # ── 11. Save logs + execute approved entries (capped per loop) ────
        max_new_longs = self.risk.max_new_per_loop(regime, reversal_day=self._reversal_active)
        max_new_shorts = (
            self.risk.max_new_shorts_per_loop(regime)
            if hasattr(self.risk, "max_new_shorts_per_loop")
            else max_new_longs
        )
        new_longs_this_loop = 0
        new_shorts_this_loop = 0
        for result in results:
            await self.db.agent_logs.insert_one({
                **{k: v for k, v in result.items() if k != "md"},
                "created_at": datetime.now(timezone.utc).isoformat(),
            })
            if result.get("decision") == "APPROVE":
                is_short_res = result.get("side") == "sell"
                if is_short_res:
                    if new_shorts_this_loop >= max_new_shorts:
                        logger.info(f"Per-loop short cap reached ({max_new_shorts} in {regime}) — deferring")
                        continue
                else:
                    if new_longs_this_loop >= max_new_longs:
                        logger.info(f"Per-loop cap reached ({max_new_longs} in {regime}) — deferring remaining approvals")
                        continue
                ticker = result["ticker"]
                is_mech = bool(result.get("mechanical"))
                conviction = result.get("verdict", {}).get("conviction_score", 0.7)
                if not is_short_res:
                    min_conv = self._min_long_conviction(ticker, regime, mechanical=is_mech)
                    if conviction < min_conv:
                        logger.info(
                            f"Entry BLOCKED for {ticker}: conviction {conviction:.2f} < min {min_conv:.2f}"
                            f"{' (brief pick)' if ticker in self._brief_top_picks else ''}"
                            f"{' [MECH]' if is_mech else ''}"
                        )
                        continue
                    if not self._passes_choppy_entry_gate(ticker, conviction, regime, mechanical=is_mech):
                        continue
                if not self.risk.can_add_position(regime, open_count, portfolio_value, reversal_day=self._reversal_active):
                    swap_ticker = result.get("ticker", "")
                    if conviction >= SWAP_MIN_CONVICTION:
                        logger.warning(f"HIGH GRADE SWAP TRIGGERED for {swap_ticker} (conviction: {conviction})")
                        current_positions = await self.broker.get_positions()
                        if not current_positions:
                            break
                        weakest_pos = None
                        min_unrealized = 999.0
                        now_utc = datetime.now(timezone.utc)
                        for pos in current_positions:
                            sym = pos.get("symbol")
                            db_pos = await self.db.positions.find_one({"ticker": sym, "status": "open"})
                            
                            is_mature = True
                            if db_pos and "created_at" in db_pos:
                                try:
                                    created_at = datetime.fromisoformat(db_pos["created_at"])
                                    minutes_open = (now_utc - created_at).total_seconds() / 60
                                    if minutes_open < SWAP_MIN_HOLD_MIN:
                                        is_mature = False
                                except Exception as e:
                                    logger.warning(f"Failed to parse created_at for {sym} during swap check: {e}")
                            
                            if not is_mature:
                                continue
                                
                            unrealized = float(pos.get("unrealized_plpc", 0))
                            if unrealized >= SWAP_MIN_LOSS_PCT:
                                continue
                            if unrealized < min_unrealized:
                                min_unrealized = unrealized
                                weakest_pos = pos
                        if weakest_pos:
                            weakest_sym = weakest_pos.get("symbol")
                            logger.warning(f"Closing weakest position {weakest_sym} (unrealized {min_unrealized*100:.2f}%) to fund {swap_ticker}")
                            try:
                                await self.broker.close_position(weakest_sym)
                                
                                # Fetch the last known unrealized_pl for the db update
                                db_weak_pos = await self.db.positions.find_one({"ticker": weakest_sym, "status": "open"})
                                realized = db_weak_pos.get("unrealized_pnl", 0) if db_weak_pos else 0
                                
                                await self.db.positions.update_one(
                                    {"ticker": weakest_sym, "status": "open"},
                                    {"$set": {
                                        "status": "closed",
                                        "close_reason": "high_grade_swap",
                                        "closed_at": datetime.now(timezone.utc).isoformat(),
                                        "realized_pnl": realized
                                    }}
                                )
                                open_count -= 1
                                open_tickers.discard(weakest_sym)
                            except Exception as e:
                                logger.error(f"Failed to close weakest position {weakest_sym}: {e}")
                                break
                        else:
                            logger.info(f"Could not find a valid losing position to swap out for {swap_ticker}")
                            break
                    else:
                        logger.info(f"Max positions reached and {swap_ticker} conviction ({conviction}) < {SWAP_MIN_CONVICTION}. Skipping.")
                        break
                ticker = result["ticker"]
                md = result.get("md") or next((c["md"] for c in batch_payload if c["ticker"] == ticker), {})
                if self._brain_mode == "leader" and self.signal_bus:
                    await self._publish_approved_signal(
                        ticker, result, md, regime, regime_data, signal_type="entry",
                    )
                entry_data = {
                    "ticker": ticker,
                    "result": result,
                    "md": md,
                    "portfolio_value": portfolio_value,
                    "regime": regime,
                    "mechanical": is_mech,
                }
                executed = await self._execute_entry(entry_data, open_count, open_positions, portfolio_value, regime)
                if executed:
                    open_count += 1
                    open_tickers.add(ticker)
                    if is_short_res:
                        new_shorts_this_loop += 1
                    else:
                        new_longs_this_loop += 1

    async def _execute_entry(self, entry_data: dict, open_count: int, open_positions: list, portfolio_value: float, regime: str) -> bool:
        """Submit a market order + stop for an approved entry. Returns True if order placed."""
        ticker = entry_data["ticker"]
        result = entry_data.get("result", {})
        md = entry_data.get("md", {})
        plan = result.get("plan", {})
        side = result.get("side", "buy")
        direction = result.get("direction", "LONG")
        is_short = side == "sell"
        is_mech = bool(entry_data.get("mechanical") or result.get("mechanical"))

        conviction = result.get("verdict", {}).get("conviction_score", 0.7)

        today = timezone_calendar.now_et().date()
        self._reset_daily_entry_tracking(today)

        dd_state = getattr(self, "dd_governor_state", "NORMAL")
        dd_mult = float(getattr(self, "dd_size_mult", 1.0))
        dd_pct = float(getattr(self, "intraday_dd_pct", 0.0))
        if dd_state == "HALT_ENTRIES" or dd_mult <= 0:
            logger.warning(
                f"Entry BLOCKED for {ticker}: DD governor {dd_state} (dd={dd_pct:+.2f}%)"
            )
            return False

        setup_type_str = str(result.get("setup_type") or md.get("setup_type") or "").lower()
        if (
            os.getenv("PULSE_OPEN_DRIVE_ONLY", "false").lower() == "true"
            and setup_type_str in ("breakout", "short_breakdown")
            and not is_open_drive_window(timezone_calendar.now_et())
        ):
            logger.info(f"[OPEN-DRIVE] Entry BLOCKED for {ticker} ({setup_type_str}): outside 09:35-10:00 ET")
            return False

        # ── One entry per ticker per day ─────────────────────────────────
        if ticker in self._daily_entered_tickers:
            logger.info(f"Entry BLOCKED for {ticker}: already entered today (one-per-ticker rule)")
            return False

        if self._reversal_active and self._reversal_entries_today >= REVERSAL_MAX_DAILY_ENTRIES:
            logger.info(
                f"Entry BLOCKED for {ticker}: reversal-day cap reached "
                f"({self._reversal_entries_today}/{REVERSAL_MAX_DAILY_ENTRIES})"
            )
            return False

        # ── Re-entry cooldown ────────────────────────────────────────────────
        in_cooldown, cooldown_reason = self.position_mgr.is_in_cooldown(ticker)
        if in_cooldown:
            logger.info(f"Entry BLOCKED for {ticker}: {cooldown_reason}")
            return False

        if not is_short:
            min_conv = self._min_long_conviction(ticker, regime, mechanical=is_mech)
            if conviction < min_conv:
                logger.info(
                    f"Entry BLOCKED for {ticker}: conviction {conviction:.2f} < min {min_conv:.2f}"
                    f"{' (brief pick)' if ticker in self._brief_top_picks else ''}"
                )
                return False

        if is_short:
            # ── SHORT path ────────────────────────────────────────────────
            can, reason = self.risk.can_short(regime)
            if not can:
                logger.info(f"Short BLOCKED for {ticker}: {reason}")
                return False

            # Cap on concurrent shorts
            short_positions = [p for p in open_positions if p.get("side") == "short"]
            max_shorts = self.risk.max_short_positions(regime)
            if len(short_positions) >= max_shorts:
                logger.info(f"Short BLOCKED for {ticker}: already at max {max_shorts} short positions")
                return False

            # Min conviction for shorts (mechanical shorts already cleared TimeMachine + Swarm CRO)
            min_short_conv = self.risk.short_conf_threshold(regime)
            eff_short_conv = conviction
            if is_mech:
                min_short_conv = min(min_short_conv, MECH_SHORT_CONV.get(regime, 0.72))
                eff_short_conv = max(conviction, float(result.get("bayesian_score") or 0.0))
            if eff_short_conv < min_short_conv:
                logger.info(
                    f"Short BLOCKED for {ticker}: conviction {eff_short_conv:.2f} < min {min_short_conv:.2f} for {regime}"
                )
                return False

            # Alpaca shortable/ETB check
            shortable = await self.broker.is_asset_shortable(ticker)
            if not shortable:
                logger.info(f"Short BLOCKED for {ticker}: not shortable or not easy-to-borrow")
                return False

            # Intraday short momentum gate
            confirmed, mom_reason = await confirm_short_momentum(
                self.data_broker, ticker, regime, conviction=conviction, reversal_day=self._reversal_active,
            )
            if not confirmed:
                logger.info(f"Short BLOCKED for {ticker}: short momentum failed — {mom_reason}")
                return False
        else:
            # ── LONG path ─────────────────────────────────────────────────
            # Mechanical ORB/VWAP already encodes momentum — skip redundant gate
            if not is_mech:
                confirmed, mom_reason = await confirm_intraday_momentum(
                    self.data_broker, ticker, regime, conviction=conviction, reversal_day=self._reversal_active,
                )
                if not confirmed:
                    logger.info(f"Entry BLOCKED for {ticker}: intraday momentum failed — {mom_reason}")
                    return False
            else:
                logger.info(f"[MECH] Skipping momentum gate for {ticker} (setup={result.get('setup_type')})")

        entry_price = float(plan.get("entry_price", md.get("price", 0)))
        if entry_price < MIN_ENTRY_PRICE:
            logger.info(f"Entry BLOCKED for {ticker}: price ${entry_price:.2f} below minimum ${MIN_ENTRY_PRICE:.2f}")
            return False

        stop_loss = float(plan.get("stop_loss", 0))
        take_profit = float(plan.get("take_profit", 0))

        atr = float(md.get("atr", 0))
        atr_pct = float(md.get("atr_pct", 0))

        daily_atr_pct = md.get("daily_atr_pct")
        parkinson_vol_pct = md.get("parkinson_vol_pct")
        try:
            from trading.risk import compute_vol_regime_mult
            vol_regime_mult = compute_vol_regime_mult(md.get("spy_pk_vol_ratio"))
        except Exception:
            vol_regime_mult = 1.0
        if vol_regime_mult < 1.0:
            logger.info(
                f"{ticker}: SPY Parkinson vol expansion throttle active "
                f"(ratio={md.get('spy_pk_vol_ratio')} > 1.30 → {vol_regime_mult:.2f}x size)"
            )
        if is_short:
            # ── Short stop: ABOVE entry (buy-to-cover stop) ──────────────
            if stop_loss <= 0 or stop_loss <= entry_price:
                if atr > 0:
                    stop_loss = round(entry_price + 2.0 * atr, 2)
                elif atr_pct > 0:
                    stop_loss = round(entry_price * (1 + 2.0 * atr_pct / 100), 2)
                else:
                    stop_loss = round(entry_price * 1.05, 2)   # 5% above
                logger.info(f"{ticker}: SHORT stop missing/invalid, using ATR-based default SL=${stop_loss:.2f}")

            size = _call_with_accepted_kwargs(
                self.risk.calculate_short_size,
                portfolio_value=portfolio_value,
                entry_price=entry_price,
                stop_price=stop_loss,
                regime=regime,
                confidence=conviction,
                daily_atr_pct=daily_atr_pct,
                dd_size_mult=dd_mult,
                parkinson_vol_pct=parkinson_vol_pct,
                vol_regime_mult=vol_regime_mult,
            )
        else:
            # ── Long stop: BELOW entry ────────────────────────────────────
            if stop_loss <= 0 or stop_loss >= entry_price:
                if atr > 0:
                    stop_loss = round(entry_price - 2.0 * atr, 2)
                elif atr_pct > 0:
                    stop_loss = round(entry_price * (1 - 2.0 * atr_pct / 100), 2)
                else:
                    stop_loss = round(entry_price * 0.95, 2)   # 5% default
                logger.info(f"{ticker}: LLM stop missing, using ATR-based default SL=${stop_loss:.2f}")

            size = _call_with_accepted_kwargs(
                self.risk.calculate_position_size,
                portfolio_value=portfolio_value,
                entry_price=entry_price,
                stop_price=stop_loss,
                regime=regime,
                confidence=conviction,
                daily_atr_pct=daily_atr_pct,
                dd_size_mult=dd_mult,
                parkinson_vol_pct=parkinson_vol_pct,
                vol_regime_mult=vol_regime_mult,
            )

        if size <= 0:
            logger.info(f"Entry BLOCKED for {ticker}: position size 0 (px=${entry_price:.2f}, sl=${stop_loss:.2f}, conv={conviction:.2f}, {'short' if is_short else 'long'})")
            return False

        # Ensure clean 2.0R take_profit when missing so bracket + fixed_2r backstop always have a target
        if take_profit <= 0 and stop_loss > 0 and entry_price > 0:
            r_dist = abs(entry_price - stop_loss)
            if r_dist > 0:
                take_profit = round(entry_price - 2.0 * r_dist, 2) if is_short else round(entry_price + 2.0 * r_dist, 2)

        use_native_bracket = os.getenv("PULSE_EXIT_MODE", "ladder_1r2r").strip().lower() == "fixed_2r"
        order = {}
        used_bracket = False
        submit_limit = getattr(self.broker, "submit_limit_order", None)
        if callable(submit_limit) and entry_price > 0:
            try:
                collar_px = marketable_limit_price(side, entry_price)
                limit_kwargs = {
                    "symbol": ticker,
                    "qty": size,
                    "side": side,
                    "limit_price": collar_px,
                }
                bracket_valid = (
                    use_native_bracket
                    and stop_loss > 0
                    and take_profit > 0
                    and (
                        (is_short and stop_loss > collar_px + 0.01 and take_profit < collar_px - 0.01)
                        or (not is_short and take_profit > collar_px + 0.01 and stop_loss < collar_px - 0.01)
                    )
                )
                if bracket_valid:
                    limit_kwargs["take_profit_price"] = round(take_profit, 2)
                    limit_kwargs["stop_loss_price"] = round(stop_loss, 2)
                order = await _call_with_accepted_kwargs(submit_limit, **limit_kwargs) or {}
                if order.get("id") and bracket_valid and (
                    order.get("order_class") == "bracket" or order.get("legs")
                ):
                    used_bracket = True
            except Exception as e:
                logger.warning(f"{ticker}: marketable limit order failed ({e}) — falling back to market order")
                order = {}
        if not order.get("id"):
            mkt_kwargs = {"symbol": ticker, "qty": size, "side": side}
            if use_native_bracket and stop_loss > 0 and take_profit > 0 and (
                (is_short and stop_loss > entry_price + 0.01 and take_profit < entry_price - 0.01)
                or (not is_short and take_profit > entry_price + 0.01 and stop_loss < entry_price - 0.01)
            ):
                mkt_kwargs["take_profit_price"] = round(take_profit, 2)
                mkt_kwargs["stop_loss_price"] = round(stop_loss, 2)
            order = await _call_with_accepted_kwargs(self.broker.submit_market_order, **mkt_kwargs) or {}
            if order.get("id") and (order.get("order_class") == "bracket" or order.get("legs")):
                used_bracket = True
        if not order.get("id"):
            return False

        stop_order = {}
        if used_bracket:
            for leg in (order.get("legs") or []):
                if isinstance(leg, dict) and str(leg.get("type") or "").lower() in ("stop", "stop_limit"):
                    stop_order = leg
                    break
            logger.info(f"{ticker}: native bracket order attached (SL=${stop_loss:.2f}, TP=${take_profit:.2f})")
        else:
            # ── Cancel existing orphan stop orders for this ticker ───────────
            existing_stops = await self.broker.get_orders_for_symbol(ticker, status="open")
            stop_side = "buy" if is_short else "sell"
            for old_order in existing_stops:
                if old_order.get("type") == "stop" and old_order.get("side") == stop_side:
                    cancelled = await self.broker.cancel_order(old_order["id"])
                    if cancelled:
                        logger.info(f"{ticker}: cancelled orphan stop order {old_order['id'][:8]}")

            # Brief pause so Alpaca paper API registers the fill before accepting standalone stop
            await asyncio.sleep(1)

            if is_short:
                if stop_loss > 0 and stop_loss > entry_price:
                    stop_order = await self.broker.submit_stop_order(symbol=ticker, qty=size, stop_price=stop_loss, side="buy")
            else:
                if stop_loss > 0 and stop_loss < entry_price:
                    stop_order = await self.broker.submit_stop_order(symbol=ticker, qty=size, stop_price=stop_loss)

        atr_5m = float(md.get("atr", 0) or 0)
        initial_risk = round(abs(entry_price - stop_loss), 4) if stop_loss > 0 else 0.0
        trade_doc = {
            "ticker": ticker,
            "direction": direction,
            "side": side,
            "decision_id": result.get("decision_id"),
            "order_id": order.get("id"),
            "stop_order_id": stop_order.get("id"),
            "entry_price": entry_price,
            "shares": size,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "atr_5m": atr_5m,
            "initial_risk": initial_risk,
            "regime": regime,
            "setup_type": result.get("setup_type") or md.get("setup_type", "neutral"),
            "mechanical": is_mech,
            "conviction": conviction,
            "status": "open",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        await self.db.positions.insert_one(trade_doc)
        self.risk.record_trade(0)
        if not is_short:
            self._daily_entered_tickers.add(ticker)
            if self._reversal_active:
                self._reversal_entries_today += 1
        label = "Short entered" if is_short else "Trade entered"
        logger.info(f"{label}: {ticker} x{size} @ ~${entry_price:.2f} (SL=${stop_loss:.2f}, TP=${take_profit:.2f}, conv={conviction:.2f}, dir={direction})")
        self.broadcast({
            "type": "trade_executed",
            "ticker": ticker,
            "direction": direction,
            "side": side,
            "size": size,
            "price": entry_price,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "conviction": conviction,
            "decision_id": result.get("decision_id"),
            "ts": datetime.now(timezone.utc).isoformat(),
        })
        return True

    async def _pre_market_scan(self, regime: str, regime_data: dict, portfolio_value: float):
        """Run T-25min before open: gather overnight intel, analyze macro, queue best candidates."""
        logger.info("[PRE-MARKET] ══════════════════════════════════════════════")
        logger.info(f"[PRE-MARKET] Morning intelligence brief + candidate scan starting (brain={self._brain_mode})")
        self.broadcast({"type": "premarket_scan_start", "ts": datetime.now(timezone.utc).isoformat()})
        try:
            open_positions = await self.broker.get_positions()
            open_tickers = {p.get("symbol", "") for p in open_positions}
            open_count = len(open_positions)
            max_pos = self.risk.max_positions(regime, portfolio_value)
            slots_available = max(0, max_pos - open_count)

            today = datetime.now(timezone.utc).date()

            if self._brain_mode == "consumer":
                if not self.signal_bus:
                    logger.warning("[PRE-MARKET] Consumer mode without signal_bus — skipping")
                    return
                brief = normalize_brief_doc(await self.signal_bus.get_latest_morning_brief())
                if not brief or brief.get("brief_date") != today.isoformat():
                    logger.info("[PRE-MARKET] Consumer: waiting for leader's shared morning brief")
                    return
                self._brief_avoid = picks_to_set(brief.get("avoid_picks", []))
                self._brief_top_picks = picks_to_set(brief.get("top_picks", []))
                self._brief_avoid_date = today
                self.broadcast({
                    "type": "morning_brief",
                    "stance": brief.get("trading_stance", "normal"),
                    "expected_regime": brief.get("expected_regime", regime),
                    "hot_sectors": brief.get("hot_sectors", []),
                    "top_picks": normalize_pick_tickers(brief.get("top_picks", [])),
                    "brief_summary": brief.get("brief_summary", ""),
                    "ts": datetime.now(timezone.utc).isoformat(),
                })
                logger.info("[PRE-MARKET] Consumer: loaded shared brief — premarket entries come from signal bus at open")
                return

            await self._maybe_refresh_intel_caches(list(BROAD_WATCHLIST), wait=True)
            brief = await run_morning_brief(
                data_broker=self.data_broker,
                swarm_engine=self.swarm,
                preset_loader=self.preset_loader,
                regime_data=regime_data,
                watchlist=BROAD_WATCHLIST,
            )
            brief = normalize_brief_doc(brief)

            # Persist brief to DB for frontend display
            if brief:
                brief_doc = normalize_brief_doc({
                    **{k: v for k, v in brief.items() if k != "raw_intel"},
                    "brief_date": today.isoformat(),
                    "raw_intel_summary": {
                        "futures_count": len(brief.get("raw_intel", {}).get("us_futures", {})),
                        "headlines_count": len(brief.get("raw_intel", {}).get("headlines", [])),
                        "movers_count": len(brief.get("raw_intel", {}).get("pre_market_movers", [])),
                    },
                    "created_at": datetime.now(timezone.utc).isoformat(),
                })
                await self.db.morning_briefs.insert_one(brief_doc)
                if self._brain_mode == "leader" and self.signal_bus:
                    await self.signal_bus.publish_morning_brief(brief_doc)
                self.broadcast({
                    "type": "morning_brief",
                    "stance": brief.get("trading_stance", "normal"),
                    "expected_regime": brief.get("expected_regime", regime),
                    "hot_sectors": brief.get("hot_sectors", []),
                    "top_picks": normalize_pick_tickers(brief.get("top_picks", [])),
                    "brief_summary": brief.get("brief_summary", ""),
                    "ts": datetime.now(timezone.utc).isoformat(),
                })

            # Extract brief signals
            brief_stance, _   = normalize_trading_stance(brief.get("trading_stance", "normal") if brief else "normal")
            brief_top_picks   = picks_to_set(brief.get("top_picks", [])) if brief else set()
            brief_avoid       = picks_to_set(brief.get("avoid_picks", [])) if brief else set()
            brief_hot_sectors = brief.get("hot_sectors", []) if brief else []
            self._brief_top_picks = brief_top_picks
            self._brief_avoid = brief_avoid
            self._brief_avoid_date = today

            # If brief says sit_out or no slots are open, stop after persisting Morning Brief
            if brief_stance == "sit_out":
                logger.warning("[PRE-MARKET] Morning brief says SIT OUT — no entries queued")
                return
            if slots_available == 0:
                logger.info("[PRE-MARKET] Morning brief saved; 0 slots available — skipping candidate queue")
                return

            # ── STEP 2: Get candidates (boost top_picks, cap list) ────────────
            # Pull more candidates than usual so brief's top_picks are included
            n_candidates = max(PRE_MARKET_CANDIDATES, len(brief_top_picks) + 5)
            candidates = await self.scanner.get_top_candidates(
                n=n_candidates, min_bayesian=0.45
            )

            # Merge brief top picks into candidate list (front of queue = higher priority)
            all_candidates = list(brief_top_picks) + [c for c in candidates if c not in brief_top_picks]
            # Remove avoid picks
            all_candidates = [c for c in all_candidates if c not in brief_avoid]

            # ── STEP 3: Pre-filter (Bayesian gate + single batch LLM screen) ──
            batch_payload = []
            for ticker in all_candidates:
                if ticker in open_tickers:
                    continue
                sector_ok, _ = can_add_to_sector(ticker, open_positions, regime)
                if not sector_ok:
                    continue
                in_blackout, _ = await is_in_blackout(ticker)
                if in_blackout:
                    continue
                md = await self.scanner.get_ticker_data(ticker)
                if md.get("error"):
                    continue
                md["regime"] = regime
                md["vix"] = regime_data.get("vix", 20)
                md["fear_greed"] = regime_data.get("fear_greed", 50)
                # Tag brief top picks for pipeline awareness
                md["brief_top_pick"] = ticker in brief_top_picks
                await self._enrich_md_with_intel(ticker, md)
                bay_dec = self._bayesian_decide(md)
                bay_post = float(bay_dec.get("posterior", md.get("bayesian_score", 0.5)) or 0.5)
                min_pm_post = 0.50 if ticker in brief_top_picks else 0.58
                if bay_post < min_pm_post:
                    continue
                batch_payload.append({
                    "ticker": ticker,
                    "md": md,
                    "bayesian_score": bay_post,
                })
                if len(batch_payload) >= PRE_MARKET_CANDIDATES:
                    break

            if not batch_payload:
                logger.info("[PRE-MARKET] No candidates passed pre-filter")
                return

            pm_cap = min(max(1, slots_available), int(os.environ.get("PRE_MARKET_SWARM_CAP", "3") or "3"))
            batch_payload = await self._batch_filter_candidates(batch_payload, regime, regime_data, pm_cap)

            # ── STEP 4: Swarm Evaluation (Only shortlisted finalists) ──
            preset = self._get_pretrade_preset()
            results = []
            if preset:
                async def _eval_pm_candidate(c_payload):
                    inputs = self._build_swarm_inputs(
                        ticker=c_payload["ticker"],
                        md=c_payload["md"],
                        regime=regime,
                        regime_data=regime_data,
                        conviction=c_payload["bayesian_score"],
                        direction="LONG",
                        setup_type="premarket",
                    )
                    advice = await self._run_swarm(preset=preset, inputs=inputs, timeout_seconds=None)
                    
                    # Merge SwarmAdvice into Bayesian prior
                    dec = self._bayesian_decide(c_payload["md"], swarm_advice=advice)
                    final_decision = "APPROVE" if dec.get("action") in ("proceed", "proceed_reduced") else "REJECT"
                    final_conviction = dec.get("posterior", 0.5)
                        
                    return {
                        "decision": final_decision,
                        "ticker": c_payload["ticker"],
                        "plan": {},
                        "verdict": {"conviction_score": final_conviction},
                        "decision_id": advice.run_id,
                    }
                    
                results = await asyncio.gather(*[_eval_pm_candidate(c) for c in batch_payload], return_exceptions=True)
                results = [r for r in results if not isinstance(r, Exception)]
            else:
                logger.warning("Preset 'pretrade_committee_v2'/'pretrade_committee_us' not found, skipping Swarm evaluation")

            approved = []
            for result in results:
                await self.db.agent_logs.insert_one({
                    **result,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "context": "premarket",
                })
                if result.get("decision") == "APPROVE" and len(approved) < slots_available:
                    ticker = result["ticker"]
                    conv = result.get("verdict", {}).get("conviction_score", 0.0)
                    min_conv = self._min_long_conviction(ticker, regime)
                    if conv < min_conv:
                        logger.info(
                            f"[PRE-MARKET] Skipped {ticker}: conviction {conv:.2f} < min {min_conv:.2f}"
                        )
                        continue
                    if not self._passes_choppy_entry_gate(ticker, conv, regime):
                        continue
                    md = next((c["md"] for c in batch_payload if c["ticker"] == ticker), {})
                    approved.append({"ticker": ticker, "result": result, "md": md})
                    if self._brain_mode == "leader" and self.signal_bus:
                        await self._publish_approved_signal(
                            ticker, result, md, regime, regime_data, signal_type="premarket",
                        )
                    source = "📌 brief pick" if ticker in brief_top_picks else "scanner"
                    logger.info(f"[PRE-MARKET] Queued: {ticker} ({source}, conv={result.get('verdict', {}).get('conviction_score', '?')})")

            self._premarket_queue = approved
            logger.info(f"[PRE-MARKET] Complete — {len(approved)} entries queued | "
                        f"stance={brief_stance} | {len(batch_payload)} candidates, 3 LLM calls total")
            self.broadcast({
                "type": "premarket_scan_complete",
                "queued": [e["ticker"] for e in approved],
                "scanned": len(all_candidates),
                "stance": brief_stance,
                "top_picks": list(brief_top_picks),
                "ts": datetime.now(timezone.utc).isoformat(),
            })
        except Exception as e:
            logger.error(f"[PRE-MARKET] Scan error: {e}")

    async def _load_brief_lists(self, today: date):
        if self._brief_avoid_date == today:
            return
        brief_doc = None
        if self._brain_mode == "consumer" and self.signal_bus:
            brief_doc = normalize_brief_doc(await self.signal_bus.get_latest_morning_brief())
            if brief_doc and brief_doc.get("brief_date") != today.isoformat():
                logger.info("[BRIEF] Shared brief not from today — deferring avoid/top lists")
                return
        else:
            brief_doc = normalize_brief_doc(await self.db.morning_briefs.find_one({}, sort=[("created_at", -1)]))
        if brief_doc:
            self._brief_avoid = picks_to_set(brief_doc.get("avoid_picks", []))
            self._brief_top_picks = picks_to_set(brief_doc.get("top_picks", []))
            self._brief_avoid_date = today
            if self._brief_avoid:
                logger.info(f"[BRIEF] Avoid list loaded: {sorted(self._brief_avoid)}")
            if self._brief_top_picks:
                logger.info(f"[BRIEF] Top picks loaded: {sorted(self._brief_top_picks)}")

    def _signal_to_entry_data(self, signal: dict, portfolio_value: float, regime: str) -> dict:
        conviction = signal.get("conviction", 0.7)
        ticker = signal.get("ticker", "")
        md = dict(signal.get("md") or {})
        if not md.get("price") and signal.get("ref_price"):
            md["price"] = signal.get("ref_price")
        plan = dict(signal.get("plan") or {})
        is_mech = bool(signal.get("mechanical"))
        return {
            "ticker": ticker,
            "result": {
                "verdict": {"conviction_score": conviction},
                "decision_id": signal.get("swarm_run_id"),
                "plan": plan,
                "direction": signal.get("direction", "LONG"),
                "side": "buy",
                "setup_type": signal.get("setup_type") or md.get("setup_type"),
                "mechanical": is_mech,
            },
            "md": md,
            "portfolio_value": portfolio_value,
            "regime": regime,
            "signal_id": signal.get("signal_id"),
            "mechanical": is_mech,
        }

    async def _publish_approved_signal(self, ticker, result, md, regime, regime_data, signal_type="entry"):
        conviction = result.get("verdict", {}).get("conviction_score", 0.7)
        plan = result.get("plan") or {}
        payload = {
            "ticker": ticker,
            "direction": result.get("direction", "LONG"),
            "signal_type": signal_type,
            "conviction": conviction,
            "regime": regime,
            "ref_price": md.get("price") or plan.get("entry_price", 0),
            "swarm_run_id": result.get("decision_id"),
            "rationale": result.get("rationale", ""),
            "mechanical": bool(result.get("mechanical")),
            "setup_type": result.get("setup_type") or md.get("setup_type"),
            "plan": {
                k: plan[k]
                for k in ("entry_price", "stop_loss", "take_profit")
                if k in plan
            },
            "md": {
                k: md[k]
                for k in ("price", "atr", "atr_pct", "sector", "bayesian_score", "composite_score", "setup_type")
                if k in md
            },
        }
        # Premarket signals are published ~25 min before open — need TTL past the bell
        if signal_type == "premarket":
            payload["valid_until"] = (
                datetime.now(timezone.utc) + timedelta(minutes=90)
            ).isoformat()
        await self.signal_bus.publish_signal(payload)

    async def _prepare_signal_md(self, signal: dict, regime: str, regime_data: dict) -> dict:
        md = dict(signal.get("md") or {})
        ticker = signal.get("ticker", "")
        if not md.get("price"):
            fresh = await self.scanner.get_ticker_data(ticker)
            if not fresh.get("error"):
                md = fresh
        md.setdefault("price", signal.get("ref_price", 0))
        md["regime"] = regime
        md["vix"] = regime_data.get("vix", 20)
        md["fear_greed"] = regime_data.get("fear_greed", 50)
        return md

    async def _try_execute_shared_signal(
        self,
        signal: dict,
        regime: str,
        regime_data: dict,
        open_count: int,
        open_positions: list,
        portfolio_value: float,
        open_tickers: set,
        high_grade_mode: bool,
    ) -> tuple:
        signal_id = signal.get("signal_id", "")
        ticker = signal.get("ticker", "")
        if not signal_id or not ticker:
            return False, open_count, open_tickers
        if await self.signal_bus.was_executed(self._account_id, signal_id):
            return False, open_count, open_tickers
        if ticker in open_tickers:
            await self.signal_bus.mark_execution(
                self._account_id, signal_id, "skipped", "already_open",
            )
            return False, open_count, open_tickers
        if ticker in self._brief_avoid:
            await self.signal_bus.mark_execution(
                self._account_id, signal_id, "skipped", "brief_avoid",
            )
            return False, open_count, open_tickers
        sector_ok, sector_reason = can_add_to_sector(ticker, open_positions, regime)
        if not sector_ok:
            await self.signal_bus.mark_execution(
                self._account_id, signal_id, "skipped", f"sector:{sector_reason}",
            )
            return False, open_count, open_tickers
        in_blackout, blackout_reason = await is_in_blackout(ticker)
        if in_blackout:
            await self.signal_bus.mark_execution(
                self._account_id, signal_id, "skipped", f"earnings:{blackout_reason}",
            )
            return False, open_count, open_tickers

        md = await self._prepare_signal_md(signal, regime, regime_data)
        conviction = float(signal.get("conviction", 0.7))
        is_mech = bool(signal.get("mechanical"))
        min_conv = self._min_long_conviction(ticker, regime, mechanical=is_mech)
        if conviction < min_conv:
            await self.signal_bus.mark_execution(
                self._account_id, signal_id, "skipped",
                f"conviction:{conviction:.2f}<{min_conv:.2f}",
            )
            return False, open_count, open_tickers
        if not self._passes_choppy_entry_gate(ticker, conviction, regime, mechanical=is_mech):
            await self.signal_bus.mark_execution(
                self._account_id, signal_id, "skipped", "choppy_gate",
            )
            return False, open_count, open_tickers

        if not self.risk.can_add_position(regime, open_count, portfolio_value, reversal_day=self._reversal_active):
            await self.signal_bus.mark_execution(
                self._account_id, signal_id, "skipped", "max_positions",
            )
            return False, open_count, open_tickers

        entry_data = self._signal_to_entry_data(signal, portfolio_value, regime)
        entry_data["md"] = md
        executed = await self._execute_entry(entry_data, open_count, open_positions, portfolio_value, regime)
        if executed:
            await self.signal_bus.mark_execution(
                self._account_id, signal_id, "executed", "filled",
            )
            return True, open_count + 1, open_tickers | {ticker}
        await self.signal_bus.mark_execution(
            self._account_id, signal_id, "skipped", "execute_entry_failed",
        )
        return False, open_count, open_tickers

    async def _fire_shared_premarket_signals(
        self, regime, open_count, open_positions, portfolio_value, open_tickers,
    ) -> tuple:
        signals = await self.signal_bus.get_active_signals()
        pm_signals = [s for s in signals if s.get("signal_type") == "premarket"]
        if not pm_signals:
            return open_count, open_tickers
        logger.info(f"[PRE-MARKET] Consumer executing {len(pm_signals)} shared premarket signals")
        fired = []
        regime_data = await self.regime.get_current()
        for signal in pm_signals:
            if not self.risk.can_add_position(regime, open_count, portfolio_value, reversal_day=self._reversal_active):
                break
            executed, open_count, open_tickers = await self._try_execute_shared_signal(
                signal, regime, regime_data, open_count, open_positions,
                portfolio_value, open_tickers, high_grade_mode=False,
            )
            if executed:
                fired.append(signal.get("ticker"))
        if fired:
            logger.info(f"[PRE-MARKET] Consumer fired: {fired}")
        return open_count, open_tickers

    async def _process_consumer_entry_signals(
        self, regime, regime_data, open_count, open_positions, portfolio_value,
        open_tickers, high_grade_mode,
    ) -> tuple:
        signals = await self.signal_bus.get_active_signals()
        entry_signals = [
            s for s in signals
            if s.get("signal_type") in ("entry", "intraday")
        ]
        if not entry_signals:
            logger.info("[CONSUMER] No active entry signals on bus")
            return open_count, open_tickers
        logger.info(f"[CONSUMER] Processing {len(entry_signals)} shared entry signals")
        max_new = self.risk.max_new_per_loop(regime, reversal_day=self._reversal_active)
        new_this_loop = 0
        for signal in entry_signals:
            if new_this_loop >= max_new:
                break
            executed, open_count, open_tickers = await self._try_execute_shared_signal(
                signal, regime, regime_data, open_count, open_positions,
                portfolio_value, open_tickers, high_grade_mode,
            )
            if executed:
                new_this_loop += 1
        return open_count, open_tickers

    async def _run_daily_comparison_if_needed(self, regime: str, portfolio_value: float, account: dict):
        """Log daily performance vs indices once per trading day (EOD or catch-up)."""
        try:
            from zoneinfo import ZoneInfo
            trade_date = datetime.now(ZoneInfo("America/New_York")).date()
        except ImportError:
            trade_date = datetime.now(timezone.utc).date()
        if self._eod_compare_date == trade_date:
            return
        self._eod_compare_date = trade_date
        try:
            eod_account = await self.broker.get_account()
            end_equity = float(eod_account.get("equity", portfolio_value))
            start_eq = self._sod_equity if self._sod_equity > 0 else float(eod_account.get("last_equity", end_equity))
            summary = await log_daily_comparison(
                start_equity=start_eq,
                end_equity=end_equity,
                regime=regime,
            )
            await self.db.daily_comparisons.insert_one(summary)
            self.broadcast({"type": "daily_comparison", **summary})
            logger.info(f"[EOD] Daily market comparison logged: MoonshotX={summary.get('portfolio_return_pct')}%")
        except Exception as e:
            logger.error(f"[EOD] Daily market comparison failed: {e}")
            self._eod_compare_date = None

        try:
            from agents.self_improver import SelfImproverAgent
            improver = SelfImproverAgent(self.db)
            review = await improver.run_daily_review()
            issues = review.get("issues", [])
            if issues:
                logger.warning(f"[SELF-IMPROVE] {len(issues)} issues detected: {[i['type'] for i in issues]}")
            self.broadcast({"type": "self_improvement_review", **review})
        except Exception as e:
            logger.error(f"[EOD] Self-improvement review failed: {e}")

        # Reconcile exact broker exit fills before reading closed_today for Bayesian + postmortem
        await self._reconcile_closed_fills()

        # Update Beta-Bayesian priors from today's closed trades & run postmortem_us once/day
        closed_today = []
        try:
            today_prefix = trade_date.isoformat()
            docs = await self.db.positions.find({"status": "closed"}, {"_id": 0}).to_list(500)
            for doc in docs or []:
                closed_at = str(doc.get("closed_at") or "")
                parsed_closed = timezone_calendar.parse_ts(closed_at)
                if closed_at.startswith(today_prefix) or (
                    parsed_closed is not None and timezone_calendar.to_et(parsed_closed).date() == trade_date
                ):
                    closed_today.append(doc)
        except Exception as e:
            logger.warning(f"[EOD] Failed loading closed trades for Bayesian update: {e}")

        for doc in closed_today:
            try:
                setup_type = str(doc.get("setup_type") or "neutral")
                pos_regime = str(doc.get("regime") or regime or "neutral")
                pnl = float(doc.get("realized_pnl") if doc.get("realized_pnl") is not None else (doc.get("unrealized_pnl") or 0.0))
                won = pnl > 0
                created_dt = timezone_calendar.parse_ts(doc.get("created_at"))
                tb = time_bucket_for(created_dt) if created_dt else time_bucket_for()
                risk = float(doc.get("initial_risk") or 0.0)
                shares = abs(float(doc.get("shares") or doc.get("qty") or 0.0))
                if doc.get("realized_r") is not None:
                    realized_r = float(doc["realized_r"])
                elif risk > 0 and shares > 0:
                    realized_r = pnl / (risk * shares)
                else:
                    realized_r = 0.0
                if hasattr(self.bayesian, "record_outcome"):
                    self.bayesian.record_outcome(
                        setup_type, won=won, regime=pos_regime, time_bucket=tb, realized_r=realized_r,
                    )
                if hasattr(self.bayesian, "save_prior"):
                    await self.bayesian.save_prior(self.db, setup_type, regime=pos_regime, time_bucket=tb)
            except Exception as e:
                logger.warning(f"[EOD] Bayesian prior update failed for {doc.get('ticker')}: {e}")

        if closed_today and self.swarm is not None:
            try:
                pm_presets = getattr(self.preset_loader, "_presets", None)
                pm_preset = (
                    pm_presets.get("postmortem_us")
                    if isinstance(pm_presets, dict)
                    else (self.preset_loader.get("postmortem_us") if hasattr(self.preset_loader, "get") else None)
                )
                if pm_preset:
                    tickers_str = ", ".join(str(d.get("ticker", "?")) for d in closed_today[:10])
                    summary_rows = [
                        {
                            "ticker": d.get("ticker"),
                            "direction": d.get("direction", "LONG"),
                            "setup_type": d.get("setup_type", "neutral"),
                            "regime": d.get("regime", regime),
                            "realized_pnl": d.get("realized_pnl", 0),
                            "close_reason": d.get("close_reason", ""),
                        }
                        for d in closed_today[:20]
                    ]
                    await self._run_swarm(
                        preset=pm_preset,
                        inputs={"ticker": tickers_str, "trade_data": json.dumps(summary_rows)},
                        timeout_seconds=15,
                    )
            except Exception as e:
                logger.warning(f"[EOD] postmortem_us swarm failed: {e}")

    async def _check_flash_crash(self, regime: str, equity: float, last_equity: float) -> tuple[bool, str]:
        """Detect live unrealized equity plunges, extreme_fear, or sudden SPY 5m crashes."""
        if regime == "extreme_fear":
            return True, "regime_extreme_fear"

        max_eq_drop = float(os.environ.get("FLASH_EQUITY_DROP_PCT", "0.03") or "0.03")
        if equity > 0 and last_equity > 0:
            eq_ret = (equity - last_equity) / last_equity
            if eq_ret <= -max_eq_drop:
                return True, f"intraday_equity_drop:{eq_ret:.1%}"

        try:
            bars = await self.data_broker.get_bars("SPY", "5Min", limit=3)
            if bars and len(bars) >= 1:
                last_b = bars[-1]
                b_open = float(last_b.get("o", last_b.get("open", 0)) or 0)
                b_close = float(last_b.get("c", last_b.get("close", 0)) or 0)
                bar_drop = float(os.environ.get("FLASH_SPY_5M_DROP_PCT", "0.022") or "0.022")
                if b_open > 0 and b_close > 0 and (b_close - b_open) / b_open <= -bar_drop:
                    return True, f"spy_5m_shock:{(b_close - b_open) / b_open:.1%}"
                if len(bars) >= 3:
                    first_open = float(bars[0].get("o", bars[0].get("open", 0)) or 0)
                    cascade_drop = float(os.environ.get("FLASH_SPY_15M_DROP_PCT", "0.030") or "0.030")
                    if first_open > 0 and b_close > 0 and (b_close - first_open) / first_open <= -cascade_drop:
                        return True, f"spy_15m_cascade:{(b_close - first_open) / first_open:.1%}"
        except Exception as exc:
            logger.debug(f"[FLASH CHECK] SPY bars check skipped: {exc}")

        return False, ""

    async def _handle_flash_crash(self, reason: str):
        """Emergency circuit breaker: flatten open longs, cancel pending buys, pause new entries."""
        halt_mins = int(os.environ.get("FLASH_HALT_MINUTES", "60") or "60")
        self._flash_halt_until = datetime.now(timezone.utc) + timedelta(minutes=halt_mins)
        logger.error(f"[FLASH CRASH GUARD] Triggered ({reason}) — closing open longs & halting {halt_mins}m")

        try:
            open_orders = await self.broker.get_orders(status="open")
            for o in open_orders or []:
                if o.get("side") == "buy" and o.get("id"):
                    await self.broker.cancel_order(o["id"])
        except Exception as exc:
            logger.warning(f"[FLASH CRASH GUARD] Failed cancelling buy orders: {exc}")

        positions = await self.broker.get_positions()
        closed_syms = []
        for pos in positions or []:
            sym = pos.get("symbol", "")
            if sym and pos.get("side", "long") != "short":
                try:
                    await self.broker.close_position(sym)
                    await self.db.positions.update_one(
                        {"ticker": sym, "status": "open"},
                        {"$set": {"close_reason": f"flash_crash:{reason}"}},
                    )
                    closed_syms.append(sym)
                except Exception as exc:
                    logger.error(f"[FLASH CRASH GUARD] Failed closing {sym}: {exc}")

        self.broadcast({
            "type": "flash_crash_halt",
            "reason": reason,
            "closed_longs": closed_syms,
            "halt_minutes": halt_mins,
            "ts": datetime.now(timezone.utc).isoformat(),
        })

    async def _force_close_all_eod(self, mins_to_close: float):
        """Force-close all open positions every cycle in the EOD window until flat."""
        positions = await self.broker.get_positions()
        if not positions:
            return
        logger.warning(
            f"[EOD] {mins_to_close:.0f}min to close — force-closing {len(positions)} positions"
        )
        await self.broker.close_all_positions(cancel_orders=True)
        for pos in positions:
            await self.db.positions.update_one(
                {"ticker": pos.get("symbol"), "status": "open"},
                {"$set": {"close_reason": "eod_force_close"}},
            )
        self.broadcast({
            "type": "eod_close",
            "count": len(positions),
            "ts": datetime.now(timezone.utc).isoformat(),
        })
        await asyncio.sleep(2)
        await self._sync_positions()
        remaining = await self.broker.get_positions()
        if remaining:
            logger.error(f"[EOD] {len(remaining)} positions still open after force-close — will retry next cycle")

    async def _flatten_orphan_positions(self):
        """Log overnight carries — selective review runs at market open, not blind flatten."""
        positions = await self.broker.get_positions()
        if not positions:
            return
        try:
            from zoneinfo import ZoneInfo
            now_et = datetime.now(ZoneInfo("America/New_York"))
        except ImportError:
            now_et = datetime.now(timezone.utc)
        if now_et.weekday() >= 5:
            return
        logger.info(
            f"[OVERNIGHT-CARRY] {len(positions)} positions held while market closed "
            f"— selective review at open (keep winners, cut gap losers)"
        )

    @staticmethod
    def _is_post_market_catchup_window() -> bool:
        """True on US weekdays after 16:00 ET — safe window for missed EOD logging."""
        try:
            from zoneinfo import ZoneInfo
            now_et = datetime.now(ZoneInfo("America/New_York"))
        except ImportError:
            now_et = datetime.now(timezone.utc)
        return now_et.weekday() < 5 and now_et.hour >= 16

    async def _dedupe_open_positions(self, symbol: str):
        """Close duplicate open DB records for a symbol (keep most recent)."""
        opens = await self.db.positions.find(
            {"ticker": symbol, "status": "open"}
        ).sort("created_at", -1).to_list(None)
        if len(opens) <= 1:
            return
        for dup in opens[1:]:
            await self.db.positions.update_one(
                {"_id": dup["_id"]},
                {"$set": {
                    "status": "closed",
                    "close_reason": "duplicate_sync",
                    "closed_at": datetime.now(timezone.utc).isoformat(),
                }},
            )
        logger.warning(f"[SYNC] Closed {len(opens) - 1} duplicate open records for {symbol}")

    async def _sync_positions(self):
        """Sync Alpaca positions with MongoDB."""
        alpaca_positions = await self.broker.get_positions()
        alpaca_symbols = {p.get("symbol") for p in alpaca_positions}

        # Update or close positions in DB
        for pos in alpaca_positions:
            symbol = pos.get("symbol")
            await self._dedupe_open_positions(symbol)
            unrealized_pl = float(pos.get("unrealized_pl", 0))
            current_price = float(pos.get("current_price", 0))
            avg_entry = float(pos.get("avg_entry_price", 0))
            qty = int(pos.get("qty", 0))

            await self.db.positions.update_one(
                {"ticker": symbol, "status": "open"},
                {"$set": {
                    "current_price": current_price,
                    "unrealized_pnl": round(unrealized_pl, 2),
                    "shares": qty,
                    "entry_price": avg_entry,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }},
                upsert=True,
            )

        # Guard against closing newly submitted limit orders that haven't filled yet
        pending_entry_symbols: set[str] = set()
        try:
            open_orders = await self.broker.get_orders(status="open")
            for o in (open_orders or []):
                if not isinstance(o, dict):
                    continue
                otype = str(o.get("type") or "").lower()
                sym = o.get("symbol")
                if sym and otype in ("limit", "market"):
                    pending_entry_symbols.add(sym)
        except Exception:
            pending_entry_symbols = set()

        # Mark closed positions and record realized PnL
        open_db_positions = await self.db.positions.find({"status": "open"}).to_list(None)
        today_et = timezone_calendar.now_et().date()
        closed_any = False
        for db_pos in open_db_positions:
            if db_pos["ticker"] not in alpaca_symbols and db_pos["ticker"] not in pending_entry_symbols:
                closed_any = True
                await self.db.positions.update_one(
                    {"_id": db_pos["_id"]},
                    {"$set": {
                        "status": "closed",
                        "closed_at": datetime.now(timezone.utc).isoformat(),
                        "realized_pnl": round(db_pos.get("unrealized_pnl", 0), 2)
                    }}
                )
                created_dt = timezone_calendar.parse_ts(db_pos.get("created_at"))
                if created_dt and timezone_calendar.to_et(created_dt).date() == today_et:
                    if hasattr(self.risk, "record_day_trade"):
                        self.risk.record_day_trade()

        now_mono = time.monotonic()
        reconcile_due = self._last_fill_reconcile is None or (now_mono - self._last_fill_reconcile) >= 300
        if closed_any or reconcile_due:
            self._last_fill_reconcile = now_mono
            await self._reconcile_closed_fills()

        self.broadcast({
            "type": "position_update",
            "positions": alpaca_positions,
            "ts": datetime.now(timezone.utc).isoformat(),
        })
