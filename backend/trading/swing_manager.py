"""Swing/Multi-Day Strategy Manager — optional overnight holds for MoonshotX.

MoonshotX's core engine closes flat every day. This module adds an optional
"swing book" that can hold positions overnight for macro rotation and
high-conviction multi-day plays.

Key design principles:
- DISABLED by default (opt-in via ENABLE_SWING_BOOK=true in .env)
- Separate risk budget from intraday book (max 20% of portfolio)
- Only active in bull/neutral regimes (no overnight risk in fear/bear)
- Uses regime-based ETF allocation for defensive positioning
- Managed independently from the intraday position manager

Strategies:
1. Macro ETF Rotation — monthly rebalance of SPY/QQQ/GLD/TLT/UUP based on regime
2. High-Conviction Holds — overnight holds when morning brief + LLM strongly agree
"""
import asyncio
import logging
import os
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional

from motor.motor_asyncio import AsyncIOMotorDatabase

logger = logging.getLogger("moonshotx.swing")

# HedgeFund pivot: swing/core book ON by default (override with ENABLE_SWING_BOOK=false)
ENABLE_SWING = os.environ.get("ENABLE_SWING_BOOK", "true").lower() == "true"
MAX_SWING_PCT = float(os.environ.get("SWING_MAX_PORTFOLIO_PCT", "0.95"))  # core book budget
SWING_REBALANCE_DAYS = int(os.environ.get("SWING_REBALANCE_DAYS", "7"))  # weekly fund cadence

# ── Regime-based ETF allocation weights ──────────────────────────────────────
# Each regime maps to target weights for a basket of macro ETFs.
# Cash weight = 1.0 - sum(weights). Rebalanced monthly or on regime change.
MACRO_ALLOCATIONS = {
    "bull": {
        "SPY": 0.40,   # US equities — primary in bull
        "QQQ": 0.30,   # Growth/tech tilt
        "GLD": 0.10,   # Small gold hedge
        "TLT": 0.05,   # Minimal bonds
        # cash: 0.15
    },
    "neutral": {
        "SPY": 0.25,
        "QQQ": 0.15,
        "GLD": 0.20,   # More gold in neutral
        "TLT": 0.15,   # More bonds
        # cash: 0.25
    },
    "fear": {
        "SPY": 0.10,
        "QQQ": 0.05,
        "GLD": 0.25,   # Gold as safe haven
        "TLT": 0.25,   # Bonds rally in fear
        "UUP": 0.10,   # Dollar strength
        # cash: 0.25
    },
    "choppy": {
        "SPY": 0.10,
        "GLD": 0.20,
        "TLT": 0.20,
        # cash: 0.50
    },
    "bear_mode": {
        "GLD": 0.15,
        "TLT": 0.20,
        "UUP": 0.10,
        # cash: 0.55 — mostly defensive
    },
    "extreme_fear": {
        # All cash — no overnight risk
        # cash: 1.00
    },
}


class SwingManager:
    """Manages the optional swing/multi-day strategy book."""

    def __init__(self, db: AsyncIOMotorDatabase, alpaca):
        self.db = db
        self.alpaca = alpaca
        self._last_rebalance: Optional[datetime] = None
        self._current_regime: str = "neutral"

    @property
    def enabled(self) -> bool:
        return ENABLE_SWING

    async def check_and_rebalance(self, regime: str, portfolio_value: float) -> dict:
        """Check if swing book needs rebalancing. Called from main loop (daily).

        Triggers rebalance when:
        1. No previous rebalance (first run)
        2. Regime changed since last rebalance
        3. Monthly timer expired (SWING_REBALANCE_DAYS)
        """
        if not self.enabled:
            return {"status": "disabled"}

        # Block swing in dangerous regimes
        if regime in ("extreme_fear",):
            if await self._has_swing_positions():
                return await self._close_all_swing("extreme_fear regime — closing all swing positions")
            return {"status": "blocked_by_regime", "regime": regime}

        now = datetime.now(timezone.utc)
        needs_rebalance = False
        reason = ""

        if self._last_rebalance is None:
            needs_rebalance = True
            reason = "first_run"
        elif regime != self._current_regime:
            needs_rebalance = True
            reason = f"regime_change: {self._current_regime} → {regime}"
        elif (now - self._last_rebalance).days >= SWING_REBALANCE_DAYS:
            needs_rebalance = True
            reason = f"monthly_timer ({SWING_REBALANCE_DAYS}d)"

        if not needs_rebalance:
            return {"status": "no_rebalance_needed", "regime": regime}

        result = await self._rebalance(regime, portfolio_value, reason)
        self._last_rebalance = now
        self._current_regime = regime
        return result

    async def _rebalance(self, regime: str, portfolio_value: float, reason: str) -> dict:
        """Execute swing book rebalance to match regime allocation."""
        swing_budget = portfolio_value * MAX_SWING_PCT
        allocation = MACRO_ALLOCATIONS.get(regime, {})

        target_positions = {}
        for symbol, weight in allocation.items():
            target_value = swing_budget * weight
            price = await self._get_price(symbol)
            if price and price > 0:
                target_shares = int(target_value / price)
                if target_shares > 0:
                    target_positions[symbol] = {
                        "shares": target_shares,
                        "target_value": round(target_value, 2),
                        "price": price,
                    }

        # Get current swing positions
        current_swing = await self._get_swing_positions()
        current_by_symbol = {p["symbol"]: p for p in current_swing}

        orders = []
        # Close positions not in target
        for sym, pos in current_by_symbol.items():
            if sym not in target_positions:
                result = await self._close_swing_position(sym, pos, "not_in_target_allocation")
                orders.append({"symbol": sym, "action": "close", **result})

        # Adjust existing + open new
        for sym, target in target_positions.items():
            current_qty = int(current_by_symbol.get(sym, {}).get("qty", 0))
            target_qty = target["shares"]
            diff = target_qty - current_qty

            if abs(diff) < 1:
                continue

            if diff > 0:
                result = await self._open_swing_position(sym, diff, target["price"], regime)
                orders.append({"symbol": sym, "action": "buy", "qty": diff, **result})
            elif diff < 0:
                result = await self._reduce_swing_position(sym, abs(diff))
                orders.append({"symbol": sym, "action": "reduce", "qty": abs(diff), **result})

        result = {
            "status": "rebalanced",
            "reason": reason,
            "regime": regime,
            "swing_budget": round(swing_budget, 2),
            "target_allocation": {s: t["shares"] for s, t in target_positions.items()},
            "orders_executed": len(orders),
            "orders": orders,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

        # Persist rebalance event
        await self.db.swing_rebalances.insert_one(result)
        logger.info(f"[SWING] Rebalanced: regime={regime}, reason={reason}, orders={len(orders)}")
        return result

    async def _open_swing_position(self, symbol: str, qty: int, price: float, regime: str) -> dict:
        """Open a new swing position via Alpaca."""
        try:
            order = await self.alpaca.submit_market_order(symbol, qty, "buy")
            await self.db.swing_positions.insert_one({
                "symbol": symbol,
                "qty": qty,
                "entry_price": price,
                "entry_regime": regime,
                "status": "open",
                "book": "swing",
                "opened_at": datetime.now(timezone.utc).isoformat(),
            })
            return {"status": "submitted", "order_id": order.get("id", "")}
        except Exception as e:
            logger.error(f"[SWING] Failed to open {symbol}: {e}")
            return {"status": "error", "error": str(e)}

    async def _reduce_swing_position(self, symbol: str, qty: int) -> dict:
        """Reduce a swing position."""
        try:
            order = await self.alpaca.submit_market_order(symbol, qty, "sell")
            await self.db.swing_positions.update_one(
                {"symbol": symbol, "status": "open", "book": "swing"},
                {"$inc": {"qty": -qty}},
            )
            return {"status": "submitted", "order_id": order.get("id", "")}
        except Exception as e:
            logger.error(f"[SWING] Failed to reduce {symbol}: {e}")
            return {"status": "error", "error": str(e)}

    async def _close_swing_position(self, symbol: str, pos: dict, reason: str) -> dict:
        """Close a swing position entirely."""
        qty = int(pos.get("qty", 0))
        if qty <= 0:
            return {"status": "no_position"}
        try:
            order = await self.alpaca.submit_market_order(symbol, qty, "sell")
            await self.db.swing_positions.update_one(
                {"symbol": symbol, "status": "open", "book": "swing"},
                {"$set": {
                    "status": "closed",
                    "close_reason": reason,
                    "closed_at": datetime.now(timezone.utc).isoformat(),
                }},
            )
            return {"status": "closed", "qty": qty, "reason": reason}
        except Exception as e:
            logger.error(f"[SWING] Failed to close {symbol}: {e}")
            return {"status": "error", "error": str(e)}

    async def _close_all_swing(self, reason: str) -> dict:
        """Emergency close all swing positions."""
        positions = await self._get_swing_positions()
        results = []
        for pos in positions:
            r = await self._close_swing_position(pos["symbol"], pos, reason)
            results.append({"symbol": pos["symbol"], **r})
        return {"status": "all_closed", "reason": reason, "closed": results}

    async def _get_swing_positions(self) -> list:
        """Get all open swing book positions from MongoDB."""
        positions = []
        cursor = self.db.swing_positions.find({"status": "open", "book": "swing"})
        async for doc in cursor:
            doc.pop("_id", None)
            positions.append(doc)
        return positions

    async def _has_swing_positions(self) -> bool:
        count = await self.db.swing_positions.count_documents({"status": "open", "book": "swing"})
        return count > 0

    async def _get_price(self, symbol: str) -> Optional[float]:
        """Get latest price for a symbol."""
        try:
            import yfinance as yf
            info = await asyncio.to_thread(lambda: yf.Ticker(symbol).fast_info)
            return float(info.last_price)
        except Exception:
            return None

    async def get_swing_summary(self) -> dict:
        """Summary of swing book for API/dashboard."""
        if not self.enabled:
            return {"enabled": False, "message": "Swing book disabled. Set ENABLE_SWING_BOOK=true in .env"}

        positions = await self._get_swing_positions()
        total_value = 0
        pos_details = []
        for p in positions:
            price = await self._get_price(p["symbol"])
            qty = int(p.get("qty", 0))
            entry = float(p.get("entry_price", 0))
            mv = (price or entry) * qty
            pnl = (price - entry) * qty if price else 0
            total_value += mv
            pos_details.append({
                "symbol": p["symbol"],
                "qty": qty,
                "entry_price": entry,
                "current_price": price,
                "market_value": round(mv, 2),
                "unrealized_pnl": round(pnl, 2),
                "entry_regime": p.get("entry_regime"),
            })

        return {
            "enabled": True,
            "regime": self._current_regime,
            "positions_count": len(positions),
            "total_value": round(total_value, 2),
            "max_budget_pct": MAX_SWING_PCT,
            "last_rebalance": self._last_rebalance.isoformat() if self._last_rebalance else None,
            "positions": pos_details,
        }
