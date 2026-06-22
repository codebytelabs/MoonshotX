"""Main trading loop — orchestrates all components."""
import asyncio
import logging
import os
from datetime import datetime, timezone, date
from trading.position_manager import PositionManager
from trading.correlation import can_add_to_sector, get_concentration_summary
from trading.earnings import is_in_blackout
from trading.momentum import confirm_intraday_momentum, confirm_short_momentum
from trading.morning_brief import run_morning_brief, normalize_pick_tickers, picks_to_set
from trading.market_compare import log_daily_comparison
from trading.reversal import update_reversal_state, REVERSAL_MAX_DAILY_ENTRIES, MIN_REVERSAL_CONVICTION
from trading.scanner import BROAD_WATCHLIST
from trading.chiron import run_chiron
from swarm.preset_loader import PresetLoader

logger = logging.getLogger("moonshotx.loop")

PRE_MARKET_WINDOW_MINS = 25   # minutes before open to run pre-market scan (includes morning brief)
PRE_MARKET_CANDIDATES = 10    # how many tickers to pre-analyze
EOD_CLOSE_MINS = 15           # force-close all positions within 15 min of market close
EOD_NO_ENTRY_MINS = 30        # block new entries within 30 min of market close
ENTRY_SCAN_INTERVAL_MINS = 5  # only scan for new entries every 5 min (PM runs every 60s)
MIN_ENTRY_PRICE = 10.0          # final gate — sub-$10 movers have high quick-reversal loss rate
SWAP_MIN_CONVICTION = 0.92      # high-grade swap only for exceptional picks
SWAP_MIN_LOSS_PCT = -0.005      # only swap out positions down >= 0.5%
SWAP_MIN_HOLD_MIN = 45          # position must be open 45+ min before swap candidate
MIN_ENTRY_CONVICTION = 0.60     # minimum Swarm conviction for all long entries


class TradingLoop:
    def __init__(self, db, broker, data_broker, pipeline, regime_manager, scanner, risk_manager, swarm_engine, bayesian_engine, broadcast_fn):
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

    async def run(self, state):
        """Main loop — runs every 60s while state.is_running is True."""
        logger.info("Trading loop started")
        await self.position_mgr.load_cooldowns()
        while state.is_running:
            try:
                await self._cycle(state)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Loop cycle error: {e}")
            await asyncio.sleep(60)
        logger.info("Trading loop stopped")

    def _min_long_conviction(self, ticker: str) -> float:
        """Minimum conviction for long entries — higher bar on reversal days."""
        if self._reversal_active:
            return max(MIN_ENTRY_CONVICTION, MIN_REVERSAL_CONVICTION)
        return MIN_ENTRY_CONVICTION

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

        # Update regime in DB
        await self.db.regime_history.insert_one({
            "timestamp": datetime.now(timezone.utc).isoformat(),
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
            "llm_cost_today": round(self.pipeline.llm_cost_today, 4),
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

        # ── 5a-ii. Capture start-of-day equity (first open cycle each day) ─
        today = datetime.now(timezone.utc).date()
        if self._sod_date != today:
            self._sod_date = today
            self._sod_equity = float(account.get("last_equity", portfolio_value))
            self._reset_daily_entry_tracking(today)
            logger.info(f"[SOD] Start-of-day equity captured: ${self._sod_equity:,.2f}")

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
        if next_close_str:
            next_close_dt = datetime.fromisoformat(next_close_str.replace("Z", "+00:00"))
            mins_to_close = (next_close_dt - datetime.now(timezone.utc)).total_seconds() / 60

        if mins_to_close is not None and mins_to_close <= EOD_CLOSE_MINS:
            await self._force_close_all_eod(mins_to_close)
            await self._run_daily_comparison_if_needed(regime, portfolio_value, account)
            return

        # ── 5c. Manage open positions (trailing stops, partials, stale) ──
        await self.position_mgr.manage_positions(regime)

        # ── 6. Risk check ──────────────────────────────────────────
        can_trade, reason = self.risk.can_trade(regime)
        if not can_trade:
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
        if mins_to_close is not None and mins_to_close <= EOD_NO_ENTRY_MINS:
            logger.info(f"[EOD] {mins_to_close:.0f}min to close — no new entries")
            return

        max_pos = self.risk.max_positions(regime, portfolio_value, reversal_day=self._reversal_active)
        high_grade_mode = False
        if not self.risk.can_add_position(regime, open_count, portfolio_value, reversal_day=self._reversal_active):
            high_grade_mode = True
            logger.info(f"Max positions ({max_pos}) for regime {regime}: {open_count} open. Entering High-Grade Mode.")

        # ── 7b. Entry scan rate limiter: only scan every 5 min ────────────────
        now_utc = datetime.now(timezone.utc)
        if self._last_scan_time is not None:
            mins_since_scan = (now_utc - self._last_scan_time).total_seconds() / 60
            if mins_since_scan < ENTRY_SCAN_INTERVAL_MINS:
                logger.info(f"Entry scan skipped — {mins_since_scan:.1f}min since last scan (gate={ENTRY_SCAN_INTERVAL_MINS}min)")
                return

        # ── 7b. Fire pre-market queue first (entries pre-approved before open) ──
        if self._premarket_queue:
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
        if self._brief_avoid_date != today:
            brief_doc = await self.db.morning_briefs.find_one({}, sort=[("created_at", -1)])
            if brief_doc:
                self._brief_avoid = picks_to_set(brief_doc.get("avoid_picks", []))
                self._brief_top_picks = picks_to_set(brief_doc.get("top_picks", []))
                self._brief_avoid_date = today
                if self._brief_avoid:
                    logger.info(f"[BRIEF] Avoid list loaded: {sorted(self._brief_avoid)}")
                if self._brief_top_picks:
                    logger.info(f"[BRIEF] Top picks loaded: {sorted(self._brief_top_picks)}")

        # ── 8b. Scan universe (dynamic count based on regime + portfolio) ─
        n_candidates = self.risk.candidates_to_scan(regime, portfolio_value, reversal_day=self._reversal_active)
        if high_grade_mode:
            n_candidates = min(4 if self._reversal_active else 3, n_candidates)
        candidates = await self.scanner.get_top_candidates(n=n_candidates, min_bayesian=0.45)
        rev_tag = " REVERSAL" if self._reversal_active else ""
        logger.info(f"Scanning {len(candidates)}/{n_candidates} candidates (max_pos={max_pos}, regime={regime}, pv=${portfolio_value:,.0f}, high_grade={high_grade_mode}{rev_tag})")

        can_trade, trade_reason = self.risk.can_trade(regime)
        if not can_trade:
            logger.info(f"Risk block: {trade_reason}")
            return

        # ── 9. Pre-filter candidates (NO LLM calls — fast local checks) ──
        batch_payload = []
        for ticker in candidates:
            if ticker in open_tickers:
                continue
            if ticker in self._brief_avoid:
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
            
            # Map scanner's composite score (0.0 - 1.2) to ta_score (0 - 100) for Bayesian Engine
            composite = md.get("composite_score", 0.5)
            md["ta_score"] = min(100, max(0, int(composite * 100)))
            
            # Local Bayesian pre-filter: skip expensive LLM calls if the technical setup is weak
            prelim_dec = self.bayesian.decide(md)
            min_post = 0.85 if high_grade_mode else 0.70
            if self._reversal_active:
                min_post = max(min_post, MIN_REVERSAL_CONVICTION)
            if prelim_dec.get("posterior", 0.5) < min_post:
                logger.info(f"Bayesian block {ticker}: posterior {prelim_dec.get('posterior'):.2f} < {min_post} (TA: {md['ta_score']}) — skipping LLM")
                continue

            batch_payload.append({
                "ticker": ticker,
                "md": md,
                "bayesian_score": md.get("bayesian_score", 0.5),
            })

        if not batch_payload:
            logger.info("No candidates passed pre-filter")
            return
            
        # Cost Optimization: Sort by bayesian score descending and cap at top 3
        batch_payload.sort(key=lambda x: x["bayesian_score"], reverse=True)
        batch_cap = 4 if self._reversal_active else 3
        if len(batch_payload) > batch_cap:
            logger.info(f"Cost optimization: trimming batch from {len(batch_payload)} to top {batch_cap}")
            batch_payload = batch_payload[:batch_cap]

        logger.info(f"Pre-filter passed {len(batch_payload)} candidates — sending to SwarmEngine")

        # ── 10. Swarm Evaluation (Parallel execution via Swarm Engine) ─────────
        preset = self.preset_loader._presets.get("pretrade_committee_us")
        results = []
        if preset:
            async def _eval_candidate(c_payload):
                inputs = {
                    "ticker": c_payload["ticker"],
                    "price": c_payload["md"].get("price", 0),
                    "regime": regime,
                    "regime_confidence": regime_data.get("confidence", 0.5),
                    "conviction": c_payload["bayesian_score"],
                    "atr_pct": c_payload["md"].get("atr_pct", 0),
                    "sector": c_payload["md"].get("sector", "unknown"),
                    "days_to_earnings": c_payload["md"].get("days_to_earnings", 99),
                }
                advice = await self.swarm.run(preset=preset, inputs=inputs)
                
                # Merge SwarmAdvice into Bayesian prior
                dec = self.bayesian.decide(c_payload["md"], swarm_advice=advice)
                final_decision = "APPROVE" if dec.get("action") in ("proceed", "proceed_reduced") else "REJECT"
                final_conviction = dec.get("posterior", 0.5)
                
                return {
                    "decision": final_decision,
                    "ticker": c_payload["ticker"],
                    "plan": {},  # Default to empty plan, stop_loss will be calculated dynamically via ATR
                    "verdict": {"conviction_score": final_conviction},
                    "decision_id": advice.run_id,
                }
            
            # Run all swarm evaluations in parallel
            results = await asyncio.gather(*[_eval_candidate(c) for c in batch_payload], return_exceptions=True)
            results = [r for r in results if not isinstance(r, Exception)]
        else:
            logger.warning("Preset 'pretrade_committee_us' not found, skipping Swarm evaluation")

        self._last_scan_time = datetime.now(timezone.utc)   # update scan gate timestamp

        # ── 11. Save logs + execute approved entries (capped per loop) ────
        max_new = self.risk.max_new_per_loop(regime, reversal_day=self._reversal_active)
        new_this_loop = 0
        for result in results:
            await self.db.agent_logs.insert_one({
                **result,
                "created_at": datetime.now(timezone.utc).isoformat(),
            })
            if result.get("decision") == "APPROVE":
                if new_this_loop >= max_new:
                    logger.info(f"Per-loop cap reached ({max_new} in {regime}) — deferring remaining approvals")
                    break
                ticker = result["ticker"]
                conviction = result.get("verdict", {}).get("conviction_score", 0.7)
                min_conv = self._min_long_conviction(ticker)
                if conviction < min_conv:
                    logger.info(
                        f"Entry BLOCKED for {ticker}: conviction {conviction:.2f} < min {min_conv:.2f}"
                        f"{' (brief pick)' if ticker in self._brief_top_picks else ''}"
                    )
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
                md = next((c["md"] for c in batch_payload if c["ticker"] == ticker), {})
                entry_data = {
                    "ticker": ticker,
                    "result": result,
                    "md": md,
                    "portfolio_value": portfolio_value,
                    "regime": regime,
                }
                executed = await self._execute_entry(entry_data, open_count, open_positions, portfolio_value, regime)
                if executed:
                    open_count += 1
                    open_tickers.add(ticker)
                    new_this_loop += 1

    async def _execute_entry(self, entry_data: dict, open_count: int, open_positions: list, portfolio_value: float, regime: str) -> bool:
        """Submit a market order + stop for an approved entry. Returns True if order placed."""
        ticker = entry_data["ticker"]
        result = entry_data.get("result", {})
        md = entry_data.get("md", {})
        plan = result.get("plan", {})
        side = result.get("side", "buy")
        direction = result.get("direction", "LONG")
        is_short = side == "sell"

        conviction = result.get("verdict", {}).get("conviction_score", 0.7)

        today = datetime.now(timezone.utc).date()
        self._reset_daily_entry_tracking(today)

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
            min_conv = self._min_long_conviction(ticker)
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

            # Min conviction for shorts (regime-specific)
            min_short_conv = self.risk.short_conf_threshold(regime)
            if conviction < min_short_conv:
                logger.info(f"Short BLOCKED for {ticker}: conviction {conviction:.2f} < min {min_short_conv:.2f} for {regime}")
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
            confirmed, mom_reason = await confirm_intraday_momentum(
                self.data_broker, ticker, regime, conviction=conviction, reversal_day=self._reversal_active,
            )
            if not confirmed:
                logger.info(f"Entry BLOCKED for {ticker}: intraday momentum failed — {mom_reason}")
                return False

        entry_price = float(plan.get("entry_price", md.get("price", 0)))
        if entry_price < MIN_ENTRY_PRICE:
            logger.info(f"Entry BLOCKED for {ticker}: price ${entry_price:.2f} below minimum ${MIN_ENTRY_PRICE:.2f}")
            return False

        stop_loss = float(plan.get("stop_loss", 0))
        take_profit = float(plan.get("take_profit", 0))

        atr = float(md.get("atr", 0))
        atr_pct = float(md.get("atr_pct", 0))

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

            size = self.risk.calculate_short_size(
                portfolio_value=portfolio_value,
                entry_price=entry_price,
                stop_price=stop_loss,
                regime=regime,
                confidence=conviction,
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

            size = self.risk.calculate_position_size(
                portfolio_value=portfolio_value,
                entry_price=entry_price,
                stop_price=stop_loss,
                regime=regime,
                confidence=conviction,
            )

        if size <= 0:
            logger.info(f"Entry BLOCKED for {ticker}: position size 0 (px=${entry_price:.2f}, sl=${stop_loss:.2f}, conv={conviction:.2f}, {'short' if is_short else 'long'})")
            return False

        order = await self.broker.submit_market_order(symbol=ticker, qty=size, side=side)
        if not order.get("id"):
            return False

        # ── Cancel existing orphan stop orders for this ticker ───────────
        existing_stops = await self.broker.get_orders_for_symbol(ticker, status="open")
        stop_side = "buy" if is_short else "sell"
        for old_order in existing_stops:
            if old_order.get("type") == "stop" and old_order.get("side") == stop_side:
                cancelled = await self.broker.cancel_order(old_order["id"])
                if cancelled:
                    logger.info(f"{ticker}: cancelled orphan stop order {old_order['id'][:8]}")

        # Brief pause so Alpaca paper API registers the market order fill
        # before accepting a protective stop (avoids 403 Forbidden race condition)
        await asyncio.sleep(1)

        stop_order = {}
        if is_short:
            if stop_loss > 0 and stop_loss > entry_price:
                stop_order = await self.broker.submit_stop_order(symbol=ticker, qty=size, stop_price=stop_loss, side="buy")
        else:
            if stop_loss > 0 and stop_loss < entry_price:
                stop_order = await self.broker.submit_stop_order(symbol=ticker, qty=size, stop_price=stop_loss)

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
            "regime": regime,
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
        logger.info("[PRE-MARKET] Morning intelligence brief + candidate scan starting")
        self.broadcast({"type": "premarket_scan_start", "ts": datetime.now(timezone.utc).isoformat()})
        try:
            open_positions = await self.broker.get_positions()
            open_tickers = {p.get("symbol", "") for p in open_positions}
            open_count = len(open_positions)
            max_pos = self.risk.max_positions(regime, portfolio_value)
            slots_available = max(0, max_pos - open_count)
            if slots_available == 0:
                logger.info("[PRE-MARKET] No slots available — skipping scan")
                return

            brief = await run_morning_brief(
                data_broker=self.data_broker,
                swarm_engine=self.swarm,
                preset_loader=self.preset_loader,
                regime_data=regime_data,
                watchlist=BROAD_WATCHLIST,
            )

            # Persist brief to DB for frontend display
            if brief:
                await self.db.morning_briefs.insert_one({
                    **{k: v for k, v in brief.items() if k != "raw_intel"},
                    "raw_intel_summary": {
                        "futures_count": len(brief.get("raw_intel", {}).get("us_futures", {})),
                        "headlines_count": len(brief.get("raw_intel", {}).get("headlines", [])),
                        "movers_count": len(brief.get("raw_intel", {}).get("pre_market_movers", [])),
                    },
                    "created_at": datetime.now(timezone.utc).isoformat(),
                })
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
            brief_stance      = brief.get("trading_stance", "normal") if brief else "normal"
            brief_top_picks   = picks_to_set(brief.get("top_picks", [])) if brief else set()
            brief_avoid       = picks_to_set(brief.get("avoid_picks", [])) if brief else set()
            brief_hot_sectors = brief.get("hot_sectors", []) if brief else []

            # If brief says sit_out, don't queue anything
            if brief_stance == "sit_out":
                logger.warning("[PRE-MARKET] Morning brief says SIT OUT — no entries queued")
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

            # ── STEP 3: Pre-filter (no LLM) ──────────────────────────────────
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
                batch_payload.append({
                    "ticker": ticker,
                    "md": md,
                    "bayesian_score": md.get("bayesian_score", 0.5),
                })
                if len(batch_payload) >= PRE_MARKET_CANDIDATES:
                    break

            if not batch_payload:
                logger.info("[PRE-MARKET] No candidates passed pre-filter")
                return

            # ── STEP 4: Swarm Evaluation (Parallel execution via Swarm Engine) ──
            preset = self.preset_loader._presets.get("pretrade_committee_us")
            results = []
            if preset:
                async def _eval_pm_candidate(c_payload):
                    inputs = {
                        "ticker": c_payload["ticker"],
                        "price": c_payload["md"].get("price", 0),
                        "regime": regime,
                        "regime_confidence": regime_data.get("confidence", 0.5),
                        "conviction": c_payload["bayesian_score"],
                        "atr_pct": c_payload["md"].get("atr_pct", 0),
                        "sector": c_payload["md"].get("sector", "unknown"),
                        "days_to_earnings": c_payload["md"].get("days_to_earnings", 99),
                    }
                    advice = await self.swarm.run(preset=preset, inputs=inputs)
                    
                    # Merge SwarmAdvice into Bayesian prior
                    dec = self.bayesian.decide(c_payload["md"], swarm_advice=advice)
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
                logger.warning("Preset 'pretrade_committee_us' not found, skipping Swarm evaluation")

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
                    min_conv = self._min_long_conviction(ticker)
                    if conv < min_conv:
                        logger.info(
                            f"[PRE-MARKET] Skipped {ticker}: conviction {conv:.2f} < min {min_conv:.2f}"
                        )
                        continue
                    md = next((c["md"] for c in batch_payload if c["ticker"] == ticker), {})
                    approved.append({"ticker": ticker, "result": result, "md": md})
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
        """Flatten positions left open after market close (missed EOD or failed close)."""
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
        logger.warning(f"[EOD-CATCHUP] Market closed with {len(positions)} open positions — flattening")
        await self.broker.close_all_positions(cancel_orders=True)
        for pos in positions:
            await self.db.positions.update_one(
                {"ticker": pos.get("symbol"), "status": "open"},
                {"$set": {"close_reason": "eod_catchup_close"}},
            )
        await asyncio.sleep(2)
        await self._sync_positions()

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

        # Mark closed positions and record realized PnL
        open_db_positions = await self.db.positions.find({"status": "open"}).to_list(None)
        for db_pos in open_db_positions:
            if db_pos["ticker"] not in alpaca_symbols:
                await self.db.positions.update_one(
                    {"_id": db_pos["_id"]},
                    {"$set": {
                        "status": "closed",
                        "closed_at": datetime.now(timezone.utc).isoformat(),
                        "realized_pnl": round(db_pos.get("unrealized_pnl", 0), 2)
                    }}
                )

        self.broadcast({
            "type": "position_update",
            "positions": alpaca_positions,
            "ts": datetime.now(timezone.utc).isoformat(),
        })
