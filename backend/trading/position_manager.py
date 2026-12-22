"""Position manager — trailing stops, partial profits, stop tightening, stale exits."""
import inspect
import logging
import os
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional

logger = logging.getLogger("moonshotx.position_mgr")

# ── Trailing stop config ─────────────────────────────────────────────────────
# Once a position is up >= TRAIL_ACTIVATE_PCT, start trailing the stop
# at TRAIL_DISTANCE_PCT below the high watermark.
TRAIL_ACTIVATE_PCT = 0.03        # activate trailing once +3% from entry
TRAIL_DISTANCE_PCT = 0.025       # trail 2.5% below high watermark

# ── Breakeven stop config ────────────────────────────────────────────────────
BREAKEVEN_ACTIVATE_PCT = 0.02    # move stop to breakeven once +2%
BREAKEVEN_BUFFER_PCT = 0.003     # breakeven + 0.3% buffer (cover commissions)

# ── Partial profit config ────────────────────────────────────────────────────
# At each threshold, sell PARTIAL_PCT of remaining shares
PARTIAL_THRESHOLDS = [
    {"pct": 0.05, "sell_frac": 0.33},  # at +5%, sell 1/3
    {"pct": 0.10, "sell_frac": 0.33},  # at +10%, sell 1/3 of remaining
    {"pct": 0.20, "sell_frac": 0.50},  # at +20%, sell 1/2 of remaining
]

# ── Regime-adaptive max loss (hard stop) ──────────────────────────────────────
# In fear/choppy markets, cut losers much faster. "Ride waves, get off fast."
MAX_LOSS_BY_REGIME = {
    "bull":          0.06,   # 6% max loss
    "neutral":       0.04,   # 4% max loss
    "fear":          0.035,  # 3.5% — Phase1 rocket breathing room
    "choppy":        0.035,  # 3.5% — Phase1 rocket breathing room
    "bear_mode":     0.02,   # 2% max loss
    "extreme_fear":  0.015,  # 1.5% max loss
}
MAX_LOSS_PCT = 0.06  # fallback

# ── Quick reversal exit (thesis-is-wrong detector) ────────────────────────────
# If a trade drops this much within the first N minutes, the entry was bad — exit.
QUICK_REVERSAL_PCT = 0.022       # -2.2% drop
QUICK_REVERSAL_WINDOW_MIN = 30   # within first 30 minutes

# ── Momentum fade exit ────────────────────────────────────────────────────────
# If position is underwater after a reasonable holding period, momentum is gone.
MOMENTUM_FADE_LOSS_PCT = 0.01    # down >= 1% from entry
MOMENTUM_FADE_MIN_HOLD_MIN = 45  # after holding for 45+ minutes
MOMENTUM_FADE_HWM_DROP_PCT = 0.02  # AND price dropped 2%+ from high watermark

# ── Stale position config ────────────────────────────────────────────────────
STALE_HOURS_BY_REGIME = {
    "bull": 8, "neutral": 6, "fear": 3, "choppy": 3,
    "bear_mode": 2, "extreme_fear": 1,
}
STALE_HOURS = 8  # fallback
STALE_MOVE_PCT = 0.005           # "meaningful movement" = ±0.5%

# ── Regime downgrade exit config ─────────────────────────────────────────────
REGIME_SEVERITY = {
    "bull": 0, "neutral": 1, "fear": 2, "choppy": 3,
    "bear_mode": 4, "extreme_fear": 5,
}
REGIME_EXIT_JUMP = 3             # close positions if regime jumps >= 3 severity levels


# Re-entry cooldown: don't re-buy a stock we just dumped for losing money
REENTRY_COOLDOWN_MIN = 120  # 2-hour cooldown after a loss exit
QUICK_REVERSAL_COOLDOWN_EOD = True  # block same ticker rest-of-day after quick_reversal
LOSS_EXIT_REASONS = ("max_loss", "quick_reversal", "momentum_fade", "overnight_exit")

# ── Overnight carry review (market open) ─────────────────────────────────────
# Positions that missed EOD flat are evaluated selectively — keep winners, cut losers.
OVERNIGHT_WINNER_KEEP_PCT = 0.008    # +0.8% unrealized → keep (thesis working)
OVERNIGHT_STRONG_KEEP_PCT = 0.020    # +2% → always keep, protect with trail
OVERNIGHT_HARD_EXIT_PCT = -0.012     # -1.2% gap → cut (damaged thesis)
OVERNIGHT_SOFT_EXIT_PCT = -0.004     # -0.4% → cut unless open momentum confirms
OPEN_REVIEW_WINDOW_MIN = 35          # only run selective review in first N min after open


def get_exit_mode() -> str:
    """Resolve active exit mode ('fixed_2r' or 'ladder_1r2r', default 'ladder_1r2r')."""
    mode = os.getenv("PULSE_EXIT_MODE", "ladder_1r2r").strip().lower()
    return mode if mode in ("fixed_2r", "ladder_1r2r") else "ladder_1r2r"


class PositionManager:
    """Manages open positions: trailing stops, partial exits, stale detection."""

    def __init__(self, broker, db, broadcast_fn, exit_mode: str | None = None):
        self.broker = broker
        self.db = db
        self.broadcast = broadcast_fn
        raw_mode = (exit_mode or get_exit_mode()).strip().lower()
        self.exit_mode = raw_mode if raw_mode in ("fixed_2r", "ladder_1r2r") else "ladder_1r2r"
        # In-memory tracking: {symbol: {high_watermark, entry_price, entry_time, partials_taken, entry_regime, trailing_active, stop_order_id}}
        self._tracking: Dict[str, dict] = {}
        # Cooldown expiry per symbol — persisted to DB so restarts don't wipe them
        self._cooldown_expires: Dict[str, datetime] = {}

    @staticmethod
    def _market_open_utc_today() -> datetime:
        """Today's US regular session open (9:30 ET) in UTC."""
        try:
            from zoneinfo import ZoneInfo
            et = ZoneInfo("America/New_York")
        except ImportError:
            et = timezone(timedelta(hours=-4))
        now_et = datetime.now(et)
        open_et = now_et.replace(hour=9, minute=30, second=0, microsecond=0)
        return open_et.astimezone(timezone.utc)

    @staticmethod
    def _parse_ts(ts: str) -> Optional[datetime]:
        if not ts:
            return None
        try:
            return datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            return None

    @staticmethod
    def _market_close_utc() -> datetime:
        """US market close (16:00 ET) as UTC datetime for today."""
        try:
            from zoneinfo import ZoneInfo
            et = ZoneInfo("America/New_York")
        except ImportError:
            et = timezone(timedelta(hours=-4))
        now_et = datetime.now(et)
        close_et = now_et.replace(hour=16, minute=0, second=0, microsecond=0)
        return close_et.astimezone(timezone.utc)

    async def load_cooldowns(self):
        """Load active cooldowns from DB on startup (survives process restarts)."""
        now = datetime.now(timezone.utc)
        docs = await self.db.cooldowns.find(
            {"expires_at": {"$gt": now.isoformat()}}, {"_id": 0}
        ).to_list(500)
        loaded = 0
        for doc in docs:
            sym = doc.get("symbol")
            exp_str = doc.get("expires_at")
            if sym and exp_str:
                try:
                    self._cooldown_expires[sym] = datetime.fromisoformat(exp_str)
                    loaded += 1
                except Exception:
                    pass
        if loaded:
            logger.info(f"[PM] Loaded {loaded} active cooldowns from DB")

    def is_in_cooldown(self, symbol: str) -> tuple[bool, str]:
        """Check if a ticker is in re-entry cooldown after a losing exit."""
        if symbol not in self._cooldown_expires:
            return False, ""
        expires = self._cooldown_expires[symbol]
        now = datetime.now(timezone.utc)
        if now < expires:
            remaining = int((expires - now).total_seconds() / 60)
            return True, f"cooldown: {remaining}min remaining"
        del self._cooldown_expires[symbol]
        return False, ""

    async def _init_tracking(
        self, symbol: str, regime: str, entry_price: float, current_price: float, is_short: bool,
    ) -> dict:
        entry_time = datetime.now(timezone.utc)
        entry_regime = regime
        stop_loss = 0.0
        take_profit = 0.0
        atr_5m = 0.0
        setup_type = "neutral"

        db_pos = None
        try:
            res = self.db.positions.find_one(
                {"ticker": symbol, "status": "open"},
                sort=[("created_at", -1)],
            )
            if inspect.isawaitable(res):
                res = await res
            if isinstance(res, dict):
                db_pos = res
        except Exception:
            db_pos = None

        if db_pos:
            parsed = self._parse_ts(db_pos.get("created_at", ""))
            if parsed:
                entry_time = parsed
            entry_regime = db_pos.get("regime", regime)
            stop_loss = float(db_pos.get("stop_loss") or 0.0)
            take_profit = float(db_pos.get("take_profit") or 0.0)
            atr_5m = float(db_pos.get("atr_5m") or 0.0)
            setup_type = str(db_pos.get("setup_type") or "neutral")

        valid_stop = (
            entry_price > 0
            and stop_loss > 0
            and ((is_short and stop_loss > entry_price) or (not is_short and stop_loss < entry_price))
        )
        initial_risk = abs(entry_price - stop_loss) if valid_stop else 0.0

        return {
            "high_watermark": current_price,
            "low_watermark": current_price,
            "entry_price": entry_price,
            "entry_time": entry_time,
            "partials_taken": [],
            "entry_regime": entry_regime,
            "trailing_active": False,
            "stop_order_id": None,
            "breakeven_set": False,
            "is_short": is_short,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "initial_risk": initial_risk,
            "atr_5m": atr_5m,
            "setup_type": setup_type,
            "r_partials_taken": [],
            "current_r": 0.0,
        }

    def get_tracking_snapshot(self) -> dict:
        """Return live R-multiple and stop state snapshot for all tracked positions."""
        snapshot = {}
        for symbol, t in self._tracking.items():
            entry = t["entry_price"]
            risk = float(t.get("initial_risk", 0.0) or 0.0)
            is_short = t.get("is_short", False)
            if risk > 0:
                sign = -1.0 if is_short else 1.0
                target_1r = round(entry + sign * risk, 2)
                target_2r = round(entry + sign * 2.0 * risk, 2)
            else:
                target_1r = 0.0
                target_2r = 0.0
            snapshot[symbol] = {
                "current_r": t.get("current_r", 0.0),
                "initial_risk": risk,
                "target_1r": target_1r,
                "target_2r": target_2r,
                "stop_loss": t.get("stop_loss", 0.0),
                "trailing_active": t.get("trailing_active", False),
                "breakeven_set": t.get("breakeven_set", False),
                "setup_type": t.get("setup_type", "neutral"),
            }
        return snapshot

    async def _is_overnight_carry(self, symbol: str) -> bool:
        """True if position was opened before today's regular session open."""
        db_pos = await self.db.positions.find_one(
            {"ticker": symbol, "status": "open"},
            sort=[("created_at", -1)],
        )
        if not db_pos:
            return False
        entry_time = self._parse_ts(db_pos.get("created_at", ""))
        if not entry_time:
            return False
        return entry_time < self._market_open_utc_today()

    async def _decide_overnight_long(
        self, data_broker, symbol: str, pnl_pct: float, regime: str, conviction: float,
    ) -> tuple[str, str]:
        """Return ('keep'|'close', reason)."""
        from trading.momentum import confirm_intraday_momentum

        if pnl_pct >= OVERNIGHT_STRONG_KEEP_PCT:
            return "keep", f"strong_winner:{pnl_pct * 100:.1f}%"
        if pnl_pct >= OVERNIGHT_WINNER_KEEP_PCT:
            return "keep", f"winner:{pnl_pct * 100:.1f}%"
        if pnl_pct <= OVERNIGHT_HARD_EXIT_PCT:
            return "close", f"gap_loser:{pnl_pct * 100:.1f}%"

        momentum_ok, mom_reason = await confirm_intraday_momentum(
            data_broker, symbol, regime, conviction=conviction, reversal_day=False,
        )

        if pnl_pct >= 0:
            if momentum_ok:
                return "keep", f"flat_green_momentum:{mom_reason}"
            return "close", f"flat_fading:{mom_reason}"

        if pnl_pct >= OVERNIGHT_SOFT_EXIT_PCT:
            if momentum_ok and regime in ("bull", "neutral"):
                return "keep", f"soft_dip_recovery:{mom_reason}"
            if momentum_ok and pnl_pct >= OVERNIGHT_SOFT_EXIT_PCT + 0.002:
                return "keep", f"dip_momentum_ok:{mom_reason}"
            return "close", f"soft_loser_no_momentum:{pnl_pct * 100:.1f}%/{mom_reason}"

        if momentum_ok and regime in ("bull", "neutral") and pnl_pct > OVERNIGHT_HARD_EXIT_PCT:
            return "keep", f"moderate_dip_bull_momentum:{mom_reason}"
        return "close", f"underwater_no_thesis:{pnl_pct * 100:.1f}%/{mom_reason}"

    async def review_overnight_carries(self, data_broker, regime: str) -> tuple[bool, List[dict]]:
        """At market open: keep overnight winners, cut gap losers / failed momentum only.

        Returns (review_ran, actions). review_ran is False if outside the open window.
        """
        try:
            from zoneinfo import ZoneInfo
            now_et = datetime.now(ZoneInfo("America/New_York"))
        except ImportError:
            now_et = datetime.now(timezone.utc)

        if now_et.weekday() >= 5:
            return True, []

        mins_since_open = (now_et.hour - 9) * 60 + (now_et.minute - 30)
        if mins_since_open < 0 or mins_since_open > OPEN_REVIEW_WINDOW_MIN:
            return False, []

        positions = await self.broker.get_positions()
        if not positions:
            return True, []

        actions: List[dict] = []
        for pos in positions:
            symbol = pos.get("symbol", "")
            if not symbol or not await self._is_overnight_carry(symbol):
                continue

            current_price = float(pos.get("current_price", 0))
            entry_price = float(pos.get("avg_entry_price", 0))
            qty = abs(int(float(pos.get("qty", 0))))
            unrealized_pnl = float(pos.get("unrealized_pl", 0))
            is_short = pos.get("side", "long") == "short"

            if current_price <= 0 or entry_price <= 0 or qty <= 0:
                continue

            if is_short:
                pnl_pct = (entry_price - current_price) / entry_price
            else:
                pnl_pct = (current_price - entry_price) / entry_price

            db_pos = await self.db.positions.find_one(
                {"ticker": symbol, "status": "open"}, sort=[("created_at", -1)],
            )
            conviction = 0.7
            if db_pos:
                # Use stored regime at entry for downgrade check context
                entry_regime = db_pos.get("regime", regime)
                track = self._tracking.get(symbol) or await self._init_tracking(
                    symbol, entry_regime, entry_price, current_price, is_short,
                )
                self._tracking[symbol] = track
                track["last_price"] = current_price
                jump = (
                    REGIME_SEVERITY.get(regime, 1) - REGIME_SEVERITY.get(entry_regime, 1)
                )
                if jump >= REGIME_EXIT_JUMP and pnl_pct < OVERNIGHT_WINNER_KEEP_PCT:
                    decision, reason = "close", f"regime_downgrade:{entry_regime}->{regime}"
                elif is_short:
                    from trading.momentum import confirm_short_momentum
                    if pnl_pct >= OVERNIGHT_WINNER_KEEP_PCT:
                        decision, reason = "keep", f"short_winner:{pnl_pct * 100:.1f}%"
                    elif pnl_pct <= OVERNIGHT_HARD_EXIT_PCT:
                        decision, reason = "close", f"short_gap_loser:{pnl_pct * 100:.1f}%"
                    else:
                        ok, mom = await confirm_short_momentum(
                            data_broker, symbol, regime, conviction=conviction,
                        )
                        decision = "keep" if ok else "close"
                        reason = f"short_momentum:{mom}" if ok else f"short_no_momentum:{mom}"
                else:
                    decision, reason = await self._decide_overnight_long(
                        data_broker, symbol, pnl_pct, regime, conviction,
                    )
            else:
                decision, reason = await self._decide_overnight_long(
                    data_broker, symbol, pnl_pct, regime, conviction,
                )

            if decision == "keep":
                logger.info(
                    f"[OVERNIGHT] KEEP {symbol}: {reason} (pnl={pnl_pct * 100:+.1f}%, regime={regime})"
                )
                actions.append({
                    "symbol": symbol, "action": "overnight_keep",
                    "reason": reason, "pnl_pct": round(pnl_pct * 100, 2),
                })
                if pnl_pct >= OVERNIGHT_WINNER_KEEP_PCT and symbol in self._tracking:
                    self._tracking[symbol]["high_watermark"] = max(
                        self._tracking[symbol]["high_watermark"], current_price,
                    )
                continue

            logger.warning(
                f"[OVERNIGHT] CLOSE {symbol}: {reason} (pnl={pnl_pct * 100:+.1f}%, regime={regime})"
            )
            await self._close_full_position(
                symbol, qty, f"overnight_exit:{reason}", unrealized_pnl,
            )
            actions.append({
                "symbol": symbol, "action": "overnight_exit",
                "reason": reason, "pnl_pct": round(pnl_pct * 100, 2),
            })

        if actions:
            self.broadcast({
                "type": "overnight_review",
                "actions": actions,
                "ts": datetime.now(timezone.utc).isoformat(),
            })
        return True, actions

    async def manage_positions(self, regime: str):
        """Run every loop cycle — manage all open positions."""
        positions = await self.broker.get_positions()
        if not positions:
            return

        managed_symbols = set()
        actions_taken = []

        for pos in positions:
            symbol = pos.get("symbol", "")
            if not symbol:
                continue
            managed_symbols.add(symbol)

            current_price = float(pos.get("current_price", 0))
            entry_price = float(pos.get("avg_entry_price", 0))
            qty = abs(int(float(pos.get("qty", 0))))  # Alpaca may return negative qty for shorts
            unrealized_pnl = float(pos.get("unrealized_pl", 0))
            is_short = pos.get("side", "long") == "short"

            if current_price <= 0 or entry_price <= 0 or qty <= 0:
                continue

            # Correct P&L direction for shorts: profit when price falls
            if is_short:
                pnl_pct = (entry_price - current_price) / entry_price
            else:
                pnl_pct = (current_price - entry_price) / entry_price

            # Initialize tracking if new position (prefer DB entry time for overnight carries)
            if symbol not in self._tracking:
                self._tracking[symbol] = await self._init_tracking(
                    symbol, regime, entry_price, current_price, is_short,
                )

            track = self._tracking[symbol]
            track["is_short"] = is_short  # keep in sync with live Alpaca position
            track["last_price"] = current_price

            initial_risk = float(track.get("initial_risk", 0.0) or 0.0)
            if initial_risk > 0:
                if is_short:
                    raw_r = (entry_price - current_price) / initial_risk
                else:
                    raw_r = (current_price - entry_price) / initial_risk
                track["current_r"] = round(raw_r, 2)
            else:
                raw_r = 0.0
                track["current_r"] = 0.0

            # Update watermarks
            if current_price > track["high_watermark"]:
                track["high_watermark"] = current_price
            if current_price < track["low_watermark"]:
                track["low_watermark"] = current_price

            hold_min = (datetime.now(timezone.utc) - track["entry_time"]).total_seconds() / 60
            hwm = track["high_watermark"]
            lwm = track["low_watermark"]
            # Momentum-fade metric: for longs = drop from hwm; for shorts = rise from lwm
            if is_short:
                watermark_reversion_pct = (current_price - lwm) / lwm if lwm > 0 else 0
            else:
                watermark_reversion_pct = (hwm - current_price) / hwm if hwm > 0 else 0
            regime_max_loss = MAX_LOSS_BY_REGIME.get(regime, MAX_LOSS_PCT)
            regime_stale_hrs = STALE_HOURS_BY_REGIME.get(regime, STALE_HOURS)

            # ── 0. Hard stop (regime-adaptive max loss) ──────────────
            if pnl_pct <= -regime_max_loss:
                logger.warning(f"[PM] {'SHORT' if is_short else 'LONG'} {symbol}: MAX LOSS hit ({pnl_pct*100:.1f}% <= -{regime_max_loss*100:.1f}% for {regime}) — closing")
                await self._close_full_position(symbol, qty, f"max_loss:{pnl_pct*100:.1f}%", unrealized_pnl)
                actions_taken.append({"symbol": symbol, "action": "max_loss", "pnl_pct": round(pnl_pct * 100, 2)})
                continue

            # ── 0b. Quick reversal exit (skip in fixed_2r — let wide Daily-ATR stops breathe) ─
            if self.exit_mode != "fixed_2r" and hold_min <= QUICK_REVERSAL_WINDOW_MIN and pnl_pct <= -QUICK_REVERSAL_PCT:
                logger.warning(f"[PM] {'SHORT' if is_short else 'LONG'} {symbol}: QUICK REVERSAL ({pnl_pct*100:.1f}% in {hold_min:.0f}min) — thesis wrong, closing")
                await self._close_full_position(symbol, qty, f"quick_reversal:{pnl_pct*100:.1f}%@{hold_min:.0f}min", unrealized_pnl)
                actions_taken.append({"symbol": symbol, "action": "quick_reversal", "pnl_pct": round(pnl_pct * 100, 2), "hold_min": round(hold_min)})
                continue

            # ── 0c. Momentum fade exit (skip in fixed_2r — let wide Daily-ATR stops breathe) ──
            if (self.exit_mode != "fixed_2r"
                    and hold_min >= MOMENTUM_FADE_MIN_HOLD_MIN
                    and pnl_pct <= -MOMENTUM_FADE_LOSS_PCT
                    and watermark_reversion_pct >= MOMENTUM_FADE_HWM_DROP_PCT):
                logger.warning(f"[PM] {'SHORT' if is_short else 'LONG'} {symbol}: MOMENTUM FADE ({pnl_pct*100:.1f}%, wm_reversion={watermark_reversion_pct*100:.1f}%, held {hold_min:.0f}min) — closing")
                await self._close_full_position(symbol, qty, f"momentum_fade:{pnl_pct*100:.1f}%", unrealized_pnl)
                actions_taken.append({"symbol": symbol, "action": "momentum_fade", "pnl_pct": round(pnl_pct * 100, 2), "wm_reversion": round(watermark_reversion_pct * 100, 2)})
                continue

            # ── 1. Regime downgrade check ─────────────────────────────
            if not is_short:  # regime exit only for longs (shorts benefit from bear regimes)
                action = self._check_regime_exit(symbol, regime, track, pnl_pct)
                if action:
                    logger.info(f"[PM] {symbol}: regime exit — {action}")
                    await self._close_full_position(symbol, qty, f"regime_exit:{action}", unrealized_pnl)
                    actions_taken.append({"symbol": symbol, "action": "regime_exit", "detail": action})
                    continue

            if self.exit_mode == "fixed_2r":
                # Software TP/SL backstop in fixed_2r mode (protects if broker bracket leg missing).
                tp_target = float(track.get("take_profit") or 0.0)
                if tp_target <= 0 and initial_risk > 0:
                    tp_target = entry_price - 2.0 * initial_risk if is_short else entry_price + 2.0 * initial_risk
                sl_target = float(track.get("stop_loss") or 0.0)
                tp_hit = tp_target > 0 and (current_price <= tp_target if is_short else current_price >= tp_target)
                sl_hit = sl_target > 0 and (current_price >= sl_target if is_short else current_price <= sl_target)
                if tp_hit:
                    logger.info(
                        f"[PM] {'SHORT' if is_short else 'LONG'} {symbol}: FIXED_2R TP hit "
                        f"(px=${current_price:.2f}, tp=${tp_target:.2f}, r={raw_r:+.2f}R) — closing"
                    )
                    await self._close_full_position(symbol, qty, f"fixed_2r_tp:{raw_r:+.2f}R", unrealized_pnl)
                    actions_taken.append({"symbol": symbol, "action": "fixed_2r_tp", "r": round(raw_r, 2)})
                    continue
                if sl_hit:
                    logger.warning(
                        f"[PM] {'SHORT' if is_short else 'LONG'} {symbol}: FIXED_2R SL hit "
                        f"(px=${current_price:.2f}, sl=${sl_target:.2f}, r={raw_r:+.2f}R) — closing"
                    )
                    await self._close_full_position(symbol, qty, f"fixed_2r_sl:{raw_r:+.2f}R", unrealized_pnl)
                    actions_taken.append({"symbol": symbol, "action": "fixed_2r_sl", "r": round(raw_r, 2)})
                    continue
                logger.debug(
                    f"[PM] {symbol}: fixed_2r mode — holding cleanly for TP/SL/EOD (current_r={raw_r:.2f})"
                )
            elif initial_risk > 0:
                r_actions = await self._manage_r_exits(
                    symbol, current_price, entry_price, qty, track, raw_r, initial_risk, is_short,
                )
                actions_taken.extend(r_actions)
            else:
                # ── 2. Trailing stop logic (legacy % fallback) ────────
                trail_action = await self._manage_trailing_stop(symbol, current_price, entry_price, qty, track, pnl_pct, is_short)
                if trail_action:
                    actions_taken.append(trail_action)

                # ── 3. Breakeven stop (legacy % fallback) ─────────────
                if not track["breakeven_set"] and pnl_pct >= BREAKEVEN_ACTIVATE_PCT:
                    be_action = await self._set_breakeven_stop(symbol, entry_price, qty, track, is_short)
                    if be_action:
                        actions_taken.append(be_action)

                # ── 4. Partial profit taking (legacy % fallback) ──────
                partial_action = await self._check_partial_profit(symbol, current_price, entry_price, qty, track, pnl_pct, is_short)
                if partial_action:
                    actions_taken.append(partial_action)

            # ── 5. Stale position check (regime-adaptive) ────────────────
            stale_action = self._check_stale(symbol, pnl_pct, track, regime_stale_hrs)
            if stale_action:
                logger.info(f"[PM] {symbol}: stale position ({regime_stale_hrs}h in {regime}) — closing")
                await self._close_full_position(symbol, qty, f"stale_exit:{regime}", unrealized_pnl)
                actions_taken.append({"symbol": symbol, "action": "stale_exit", "pnl_pct": round(pnl_pct * 100, 2)})
                continue

        # Cleanup tracking for closed positions
        closed = set(self._tracking.keys()) - managed_symbols
        for sym in closed:
            del self._tracking[sym]

        if actions_taken:
            self.broadcast({
                "type": "position_management",
                "actions": actions_taken,
                "ts": datetime.now(timezone.utc).isoformat(),
            })

    async def _manage_r_exits(
        self,
        symbol: str,
        current_price: float,
        entry_price: float,
        qty: int,
        track: dict,
        current_r: float,
        initial_risk: float,
        is_short: bool,
    ) -> List[dict]:
        """R-multiple partial ladder + breakeven (+0.15R) + ATR trailing stop."""
        if self.exit_mode == "fixed_2r":
            logger.debug(
                f"[PM] {symbol}: fixed_2r mode — skipping 1R/2R partial ladder & stop ratchets (current_r={current_r:.2f})"
            )
            return []
        actions: List[dict] = []
        r_taken = track.setdefault("r_partials_taken", [])
        remaining_qty = qty
        close_side = "buy" if is_short else "sell"
        stop_side = "buy" if is_short else "sell"
        be_price = round(
            entry_price - 0.15 * initial_risk if is_short else entry_price + 0.15 * initial_risk,
            2,
        )
        atr_5m = float(track.get("atr_5m", 0.0) or 0.0)
        stop_cancelled_for_partial = False

        for r_level in (1.0, 2.0):
            if r_level in r_taken:
                continue
            if current_r < r_level:
                break

            cover_qty = max(1, int(remaining_qty / 3))
            if cover_qty >= remaining_qty:
                cover_qty = remaining_qty - 1

            r_taken.append(r_level)

            if cover_qty > 0:
                existing_stop_id = track.get("stop_order_id")
                if existing_stop_id:
                    await self.broker.cancel_order(existing_stop_id)
                    track["stop_order_id"] = None
                    stop_cancelled_for_partial = True

                order = await self.broker.partial_close(symbol, cover_qty, side=close_side)
                if order and order.get("id"):
                    remaining_qty -= cover_qty
                    profit = round(
                        ((entry_price - current_price) if is_short else (current_price - entry_price)) * cover_qty,
                        2,
                    )
                    action_label = "partial_cover_r" if is_short else "partial_profit_r"
                    logger.info(
                        f"[PM] {'SHORT' if is_short else 'LONG'} {symbol}: {action_label} @ {r_level:.1f}R — "
                        f"{'covered' if is_short else 'sold'} {cover_qty} shares (${profit:+.2f})"
                    )
                    actions.append({
                        "symbol": symbol,
                        "action": action_label,
                        "threshold": f"{r_level:.1f}R",
                        "covered_qty": cover_qty,
                        "profit": profit,
                    })

            if r_level == 1.0:
                track["breakeven_set"] = True

        if current_r < 1.0 or remaining_qty <= 0:
            return actions

        if not track.get("breakeven_set"):
            track["breakeven_set"] = True

        if atr_5m > 0:
            mult = 1.0 if 2.0 in r_taken else 1.5
            if is_short:
                lwm = track["low_watermark"]
                raw_stop = round(lwm + mult * atr_5m, 2)
                trail_stop = min(raw_stop, be_price)
                if track.get("trailing_active") and track.get("stop_loss", 0.0) > 0:
                    trail_stop = min(trail_stop, track["stop_loss"])
            else:
                hwm = track["high_watermark"]
                raw_stop = round(hwm - mult * atr_5m, 2)
                trail_stop = max(raw_stop, be_price)
                if track.get("trailing_active") and track.get("stop_loss", 0.0) > 0:
                    trail_stop = max(trail_stop, track["stop_loss"])

            was_active = track.get("trailing_active", False)
            should_submit = (
                not was_active
                or stop_cancelled_for_partial
                or trail_stop != track.get("stop_loss")
            )
            if should_submit:
                if track.get("stop_order_id"):
                    await self.broker.cancel_order(track["stop_order_id"])
                    track["stop_order_id"] = None
                elif not stop_cancelled_for_partial:
                    await self._cancel_existing_stops(symbol)

                order = await self.broker.submit_stop_order(symbol, remaining_qty, trail_stop, side=stop_side)
                if order and order.get("id"):
                    track["trailing_active"] = True
                    track["stop_order_id"] = order["id"]
                    track["stop_loss"] = trail_stop
                    action_name = "atr_trail_updated" if was_active else "atr_trail_activated"
                    logger.info(
                        f"[PM] {'SHORT' if is_short else 'LONG'} {symbol}: {action_name} @ ${trail_stop:.2f} "
                        f"(mult={mult:.1f}x atr={atr_5m:.2f}, be=${be_price:.2f})"
                    )
                    actions.append({
                        "symbol": symbol,
                        "action": action_name,
                        "stop": trail_stop,
                        "atr_mult": mult,
                    })
        else:
            if stop_cancelled_for_partial or track.get("stop_loss") != be_price:
                if track.get("stop_order_id"):
                    await self.broker.cancel_order(track["stop_order_id"])
                    track["stop_order_id"] = None
                elif not stop_cancelled_for_partial:
                    await self._cancel_existing_stops(symbol)

                order = await self.broker.submit_stop_order(symbol, remaining_qty, be_price, side=stop_side)
                if order and order.get("id"):
                    track["stop_order_id"] = order["id"]
                    track["stop_loss"] = be_price
                    logger.info(
                        f"[PM] {'SHORT' if is_short else 'LONG'} {symbol}: R-breakeven stop @ ${be_price:.2f}"
                    )
                    actions.append({
                        "symbol": symbol,
                        "action": "breakeven_stop_r",
                        "stop": be_price,
                    })

        return actions

    def _check_regime_exit(self, symbol: str, current_regime: str, track: dict, pnl_pct: float) -> Optional[str]:
        """Close if regime jumped severely since entry or entered extreme_fear."""
        if current_regime == "extreme_fear":
            return f"{track['entry_regime']}->extreme_fear (emergency)"
        entry_sev = REGIME_SEVERITY.get(track["entry_regime"], 1)
        current_sev = REGIME_SEVERITY.get(current_regime, 1)
        jump = current_sev - entry_sev
        if jump >= REGIME_EXIT_JUMP:
            return f"{track['entry_regime']}->{current_regime} (jump={jump})"
        return None

    async def _manage_trailing_stop(self, symbol: str, current_price: float, entry_price: float, qty: int, track: dict, pnl_pct: float, is_short: bool = False) -> Optional[dict]:
        """Activate or update trailing stop. For shorts: trail above low watermark (buy-to-cover stop)."""
        if pnl_pct < TRAIL_ACTIVATE_PCT:
            return None

        if is_short:
            lwm = track["low_watermark"]
            # Buy-cover stop ABOVE low watermark
            trail_stop = round(lwm * (1 + TRAIL_DISTANCE_PCT), 2)
            # Don't trail above entry (breakeven handles that)
            trail_stop = min(trail_stop, round(entry_price * (1 - BREAKEVEN_BUFFER_PCT), 2))
            stop_side = "buy"
            wm_label = f"lwm=${lwm:.2f}"
        else:
            hwm = track["high_watermark"]
            trail_stop = round(hwm * (1 - TRAIL_DISTANCE_PCT), 2)
            # Don't trail below entry (breakeven handles that)
            trail_stop = max(trail_stop, round(entry_price * (1 + BREAKEVEN_BUFFER_PCT), 2))
            stop_side = "sell"
            wm_label = f"hwm=${hwm:.2f}"

        if not track["trailing_active"]:
            track["trailing_active"] = True
            await self._cancel_existing_stops(symbol)
            order = await self.broker.submit_stop_order(symbol, qty, trail_stop, side=stop_side)
            if order.get("id"):
                track["stop_order_id"] = order["id"]
                logger.info(f"[PM] {'SHORT' if is_short else 'LONG'} {symbol}: trailing stop activated @ ${trail_stop:.2f} ({wm_label}, entry=${entry_price:.2f})")
                return {"symbol": symbol, "action": "trail_activated", "stop": trail_stop}
        else:
            existing_stop_id = track.get("stop_order_id")
            if existing_stop_id:
                await self.broker.cancel_order(existing_stop_id)
                order = await self.broker.submit_stop_order(symbol, qty, trail_stop, side=stop_side)
                if order.get("id"):
                    track["stop_order_id"] = order["id"]
                    logger.info(f"[PM] {'SHORT' if is_short else 'LONG'} {symbol}: trailing stop updated @ ${trail_stop:.2f} ({wm_label})")
                    return {"symbol": symbol, "action": "trail_updated", "stop": trail_stop}
        return None

    async def _set_breakeven_stop(self, symbol: str, entry_price: float, qty: int, track: dict, is_short: bool = False) -> Optional[dict]:
        """Move stop to breakeven + buffer once position is up enough."""
        if track["trailing_active"]:
            track["breakeven_set"] = True
            return None

        if is_short:
            # Short breakeven: buy-cover stop just BELOW entry (lock in tiny profit)
            be_price = round(entry_price * (1 - BREAKEVEN_BUFFER_PCT), 2)
            stop_side = "buy"
        else:
            # Long breakeven: sell stop just ABOVE entry (lock in tiny profit)
            be_price = round(entry_price * (1 + BREAKEVEN_BUFFER_PCT), 2)
            stop_side = "sell"

        await self._cancel_existing_stops(symbol)
        order = await self.broker.submit_stop_order(symbol, qty, be_price, side=stop_side)
        if order.get("id"):
            track["breakeven_set"] = True
            track["stop_order_id"] = order["id"]
            logger.info(f"[PM] {'SHORT' if is_short else 'LONG'} {symbol}: breakeven stop set @ ${be_price:.2f} (entry=${entry_price:.2f})")
            return {"symbol": symbol, "action": "breakeven_stop", "stop": be_price}
        return None

    async def _check_partial_profit(self, symbol: str, current_price: float, entry_price: float, qty: int, track: dict, pnl_pct: float, is_short: bool = False) -> Optional[dict]:
        """Take partial profit at thresholds. For shorts: buy-to-cover partial."""
        taken = track["partials_taken"]

        for threshold in PARTIAL_THRESHOLDS:
            level = threshold["pct"]
            frac = threshold["sell_frac"]

            if level in taken:
                continue
            if pnl_pct < level:
                break  # thresholds are ordered — no point checking higher ones

            cover_qty = max(1, int(qty * frac))
            if cover_qty >= qty:
                cover_qty = qty - 1
            if cover_qty <= 0:
                taken.append(level)
                continue

            # Cancel any active stop before partial close to avoid Alpaca conflicts
            existing_stop_id = track.get("stop_order_id")
            if existing_stop_id:
                await self.broker.cancel_order(existing_stop_id)
                track["stop_order_id"] = None

            # For shorts: buy-to-cover. For longs: sell.
            close_side = "buy" if is_short else "sell"
            order = await self.broker.partial_close(symbol, cover_qty, side=close_side)
            taken.append(level)  # mark taken regardless — avoid retry spam on 403
            if order.get("id"):
                if is_short:
                    profit = round((entry_price - current_price) * cover_qty, 2)
                else:
                    profit = round((current_price - entry_price) * cover_qty, 2)
                action_label = "partial_cover" if is_short else "partial_profit"
                logger.info(f"[PM] {'SHORT' if is_short else 'LONG'} {symbol}: {action_label} @ +{level*100:.0f}% — {'covered' if is_short else 'sold'} {cover_qty} shares (${profit:+.2f})")
                # Re-submit stop for remaining shares
                remaining = qty - cover_qty
                if remaining > 0 and track.get("trailing_active"):
                    if is_short:
                        lwm = track["low_watermark"]
                        new_stop = round(lwm * (1 + TRAIL_DISTANCE_PCT), 2)
                        new_stop = min(new_stop, round(entry_price * (1 - BREAKEVEN_BUFFER_PCT), 2))
                        new_order = await self.broker.submit_stop_order(symbol, remaining, new_stop, side="buy")
                    else:
                        hwm = track["high_watermark"]
                        new_stop = round(hwm * (1 - TRAIL_DISTANCE_PCT), 2)
                        new_stop = max(new_stop, round(entry_price * (1 + BREAKEVEN_BUFFER_PCT), 2))
                        new_order = await self.broker.submit_stop_order(symbol, remaining, new_stop)
                    if new_order.get("id"):
                        track["stop_order_id"] = new_order["id"]
                return {
                    "symbol": symbol,
                    "action": action_label,
                    "threshold": f"+{level*100:.0f}%",
                    "covered_qty": cover_qty,
                    "profit": profit,
                }
            return None
        return None

    def _check_stale(self, symbol: str, pnl_pct: float, track: dict, stale_hours: float = None) -> bool:
        """Close if position has barely moved after stale_hours (regime-adaptive)."""
        hrs = stale_hours or STALE_HOURS
        elapsed = (datetime.now(timezone.utc) - track["entry_time"]).total_seconds() / 3600
        if elapsed >= hrs and abs(pnl_pct) < STALE_MOVE_PCT:
            return True
        return False

    async def _close_full_position(self, symbol: str, qty: int, reason: str, unrealized_pnl: float = 0.0):
        """Close entire position and cleanup."""
        await self._cancel_existing_stops(symbol)
        await self.broker.close_position(symbol)
        logger.info(f"[PM] {symbol}: full close — reason={reason}")

        # Record cooldown for loss exits — prevent immediate re-entry
        if any(lr in reason for lr in LOSS_EXIT_REASONS):
            now = datetime.now(timezone.utc)
            if "quick_reversal" in reason and QUICK_REVERSAL_COOLDOWN_EOD:
                expires = self._market_close_utc()
                if expires <= now:
                    expires = now + timedelta(minutes=REENTRY_COOLDOWN_MIN)
                cooldown_label = "until market close"
            else:
                expires = now + timedelta(minutes=REENTRY_COOLDOWN_MIN)
                cooldown_label = f"{REENTRY_COOLDOWN_MIN}min"
            self._cooldown_expires[symbol] = expires
            await self.db.cooldowns.update_one(
                {"symbol": symbol},
                {"$set": {
                    "symbol": symbol,
                    "closed_at": now.isoformat(),
                    "expires_at": expires.isoformat(),
                    "reason": reason,
                }},
                upsert=True,
            )
            logger.info(f"[PM] {symbol}: cooldown set {cooldown_label} (reason={reason}, persisted to DB)")

        update_fields = {
            "status": "closed",
            "close_reason": reason,
            "closed_at": datetime.now(timezone.utc).isoformat(),
            "realized_pnl": round(unrealized_pnl, 2),
            "realized_pnl_source": "pm_estimate",
        }
        track = self._tracking.get(symbol)
        if track and float(track.get("last_price") or 0) > 0:
            update_fields["intended_exit_price"] = float(track["last_price"])

        await self.db.positions.update_one(
            {"ticker": symbol, "status": "open"},
            {"$set": update_fields},
        )

    async def _cancel_existing_stops(self, symbol: str):
        """Cancel all open stop/stop_limit orders for a symbol."""
        orders = await self.broker.get_orders_for_symbol(symbol)
        for order in orders:
            otype = order.get("type", "")
            if otype in ("stop", "stop_limit"):
                await self.broker.cancel_order(order["id"])
