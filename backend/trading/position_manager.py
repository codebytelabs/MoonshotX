"""Position manager — trailing stops, partial profits, stop tightening, stale exits."""
import logging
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
    "fear":          0.025,  # 2.5% max loss — CUT FAST in fear
    "choppy":        0.025,  # 2.5% max loss
    "bear_mode":     0.02,   # 2% max loss
    "extreme_fear":  0.015,  # 1.5% max loss
}
MAX_LOSS_PCT = 0.06  # fallback

# ── Quick reversal exit (thesis-is-wrong detector) ────────────────────────────
# If a trade drops this much within the first N minutes, the entry was bad — exit.
QUICK_REVERSAL_PCT = 0.015       # -1.5% drop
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
LOSS_EXIT_REASONS = ("max_loss", "quick_reversal", "momentum_fade")


class PositionManager:
    """Manages open positions: trailing stops, partial exits, stale detection."""

    def __init__(self, broker, db, broadcast_fn):
        self.broker = broker
        self.db = db
        self.broadcast = broadcast_fn
        # In-memory tracking: {symbol: {high_watermark, entry_price, entry_time, partials_taken, entry_regime, trailing_active, stop_order_id}}
        self._tracking: Dict[str, dict] = {}
        # Cooldown expiry per symbol — persisted to DB so restarts don't wipe them
        self._cooldown_expires: Dict[str, datetime] = {}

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

            # Initialize tracking if new position
            if symbol not in self._tracking:
                self._tracking[symbol] = {
                    "high_watermark": current_price,  # for longs: highest price seen
                    "low_watermark": current_price,   # for shorts: lowest price seen
                    "entry_price": entry_price,
                    "entry_time": datetime.now(timezone.utc),
                    "partials_taken": [],
                    "entry_regime": regime,
                    "trailing_active": False,
                    "stop_order_id": None,
                    "breakeven_set": False,
                    "is_short": is_short,
                }

            track = self._tracking[symbol]
            track["is_short"] = is_short  # keep in sync with live Alpaca position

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

            # ── 0b. Quick reversal exit (thesis-is-wrong) ─────────────
            if hold_min <= QUICK_REVERSAL_WINDOW_MIN and pnl_pct <= -QUICK_REVERSAL_PCT:
                logger.warning(f"[PM] {'SHORT' if is_short else 'LONG'} {symbol}: QUICK REVERSAL ({pnl_pct*100:.1f}% in {hold_min:.0f}min) — thesis wrong, closing")
                await self._close_full_position(symbol, qty, f"quick_reversal:{pnl_pct*100:.1f}%@{hold_min:.0f}min", unrealized_pnl)
                actions_taken.append({"symbol": symbol, "action": "quick_reversal", "pnl_pct": round(pnl_pct * 100, 2), "hold_min": round(hold_min)})
                continue

            # ── 0c. Momentum fade exit ─────────────────────────────
            if (hold_min >= MOMENTUM_FADE_MIN_HOLD_MIN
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

            # ── 2. Trailing stop logic ────────────────────────────────
            trail_action = await self._manage_trailing_stop(symbol, current_price, entry_price, qty, track, pnl_pct, is_short)
            if trail_action:
                actions_taken.append(trail_action)

            # ── 3. Breakeven stop ─────────────────────────────────────
            if not track["breakeven_set"] and pnl_pct >= BREAKEVEN_ACTIVATE_PCT:
                be_action = await self._set_breakeven_stop(symbol, entry_price, qty, track, is_short)
                if be_action:
                    actions_taken.append(be_action)

            # ── 4. Partial profit taking ──────────────────────────────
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

    def _check_regime_exit(self, symbol: str, current_regime: str, track: dict, pnl_pct: float) -> Optional[str]:
        """Close if regime jumped severely since entry."""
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
            # Short breakeven: buy-cover stop just ABOVE entry (if price reverses back above entry, cover near flat)
            be_price = round(entry_price * (1 + BREAKEVEN_BUFFER_PCT), 2)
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

        await self.db.positions.update_one(
            {"ticker": symbol, "status": "open"},
            {"$set": {
                "status": "closed",
                "close_reason": reason,
                "closed_at": datetime.now(timezone.utc).isoformat(),
                "realized_pnl": round(unrealized_pnl, 2),
            }},
        )

    async def _cancel_existing_stops(self, symbol: str):
        """Cancel all open stop/stop_limit orders for a symbol."""
        orders = await self.broker.get_orders_for_symbol(symbol)
        for order in orders:
            otype = order.get("type", "")
            if otype in ("stop", "stop_limit"):
                await self.broker.cancel_order(order["id"])
