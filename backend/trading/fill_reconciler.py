"""Reconcile closed DB position PnL and exit metrics from actual broker fills."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from trading.timezone_calendar import parse_ts

logger = logging.getLogger("moonshotx.fill_reconciler")

_GENERIC_CLOSE_REASONS = {"", "broker_sync", "closed"}
_STOP_ORDER_TYPES = {"stop", "stop_limit", "trailing_stop"}
_CLOCK_SKEW_TOLERANCE = timedelta(seconds=60)
_CLOSE_WINDOW_BUFFER = timedelta(minutes=15)


def _order_fill_dt(order: dict) -> datetime | None:
    for key in ("filled_at", "updated_at", "submitted_at", "created_at"):
        dt = parse_ts(order.get(key))
        if dt is not None:
            return dt
    return None


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val) if val is not None else default
    except (TypeError, ValueError):
        return default


def _detect_close_reason(
    existing_reason: str,
    primary_order: dict,
    exit_price: float,
    take_profit: float,
    is_short: bool,
) -> str:
    norm_existing = existing_reason.strip()
    if norm_existing.lower() not in _GENERIC_CLOSE_REASONS:
        return norm_existing

    order_type = str(primary_order.get("type") or primary_order.get("order_type") or "").strip().lower()
    if order_type in _STOP_ORDER_TYPES:
        return "bracket_stop"

    if order_type == "limit" and take_profit > 0:
        near_tp = abs(exit_price - take_profit) / take_profit <= 0.01
        favorable_past_tp = (exit_price <= take_profit) if is_short else (exit_price >= take_profit)
        if near_tp or favorable_past_tp:
            return "bracket_tp"

    return norm_existing or "broker_fill"


def _compute_exit_slippage_bps(
    doc: dict,
    primary_order: dict,
    close_reason: str,
    exit_price: float,
    is_short: bool,
) -> float:
    ref_price = _safe_float(doc.get("intended_exit_price"))
    if ref_price <= 0:
        if close_reason == "bracket_stop":
            ref_price = _safe_float(doc.get("stop_loss"))
        elif close_reason == "bracket_tp":
            ref_price = _safe_float(doc.get("take_profit"))
    if ref_price <= 0:
        ref_price = _safe_float(primary_order.get("limit_price")) or _safe_float(primary_order.get("stop_price"))
    if ref_price <= 0:
        return 0.0

    # Positive bps = favorable fill vs reference price; negative bps = adverse slippage.
    raw_bps = ((ref_price - exit_price) / ref_price) * 10_000.0 if is_short else ((exit_price - ref_price) / ref_price) * 10_000.0
    return round(raw_bps, 1)


def _match_closing_orders(
    candidates: list[dict],
    created_dt: datetime | None,
    closed_dt: datetime | None,
    target_shares: float,
) -> list[dict]:
    cutoff = (created_dt - _CLOCK_SKEW_TOLERANCE) if created_dt is not None else None

    eligible: list[tuple[datetime, dict]] = []
    for order in candidates:
        fdt = _order_fill_dt(order)
        if cutoff is not None:
            if fdt is None or fdt < cutoff:
                continue
        sort_dt = fdt or datetime.min.replace(tzinfo=timezone.utc)
        eligible.append((sort_dt, order))

    if not eligible:
        return []

    if closed_dt is not None:
        upper = closed_dt + _CLOSE_WINDOW_BUFFER
        in_window = [item for item in eligible if item[0] <= upper]
        if in_window:
            eligible = in_window

    eligible.sort(key=lambda item: item[0], reverse=True)
    if target_shares <= 0:
        return [eligible[0][1]]

    matched: list[dict] = []
    accum_qty = 0.0
    for _, order in eligible:
        matched.append(order)
        accum_qty += _safe_float(order.get("filled_qty"))
        if accum_qty >= target_shares:
            break
    return matched


def _resolve_entry_price(
    doc: dict,
    entry_candidates: list[dict],
    created_dt: datetime | None,
    exit_dt: datetime | None,
) -> float:
    existing = _safe_float(doc.get("entry_price"))
    if existing > 0:
        return existing

    entry_order_id = doc.get("order_id")
    if entry_order_id:
        for order in entry_candidates:
            if order.get("id") == entry_order_id:
                px = _safe_float(order.get("filled_avg_price"))
                if px > 0:
                    return px

    cutoff = (created_dt - _CLOCK_SKEW_TOLERANCE) if created_dt is not None else None
    matched: list[tuple[datetime, float]] = []
    for order in entry_candidates:
        px = _safe_float(order.get("filled_avg_price"))
        if px <= 0:
            continue
        fdt = _order_fill_dt(order)
        if cutoff is not None and (fdt is None or fdt < cutoff):
            continue
        if exit_dt is not None and fdt is not None and fdt > exit_dt + _CLOCK_SKEW_TOLERANCE:
            continue
        matched.append((fdt or datetime.min.replace(tzinfo=timezone.utc), px))

    if not matched:
        return 0.0
    matched.sort(key=lambda item: item[0], reverse=True)
    return matched[0][1]


async def reconcile_closed_fills_from_broker(broker: Any, db: Any, limit: int = 100) -> dict:
    """Backfill exact broker fill prices, realized PnL/R, and exit slippage on closed DB positions."""
    if db is None or broker is None or not hasattr(broker, "get_orders"):
        return {"reconciled": 0, "skipped": 0, "errors": 0, "tickers": []}

    cursor = db.positions.find({"status": "closed", "realized_pnl_source": {"$ne": "broker_fill"}})
    if hasattr(cursor, "sort"):
        cursor = cursor.sort("closed_at", -1)
    raw_docs = await cursor.to_list(limit)
    docs = [d for d in (raw_docs or []) if d.get("realized_pnl_source") != "broker_fill"]
    if not docs:
        return {"reconciled": 0, "skipped": 0, "errors": 0, "tickers": []}

    try:
        closed_orders = await broker.get_orders(status="closed")
    except Exception as exc:
        logger.warning("[RECONCILER] broker.get_orders failed: %s", exc)
        return {"reconciled": 0, "skipped": len(docs), "errors": 1, "tickers": []}

    if not isinstance(closed_orders, list):
        return {"reconciled": 0, "skipped": len(docs), "errors": 0, "tickers": []}

    orders_by_symbol: dict[str, list[dict]] = {}
    for order in closed_orders:
        if not isinstance(order, dict):
            continue
        if str(order.get("status") or "").strip().lower() != "filled":
            continue
        if _safe_float(order.get("filled_qty")) <= 0 or _safe_float(order.get("filled_avg_price")) <= 0:
            continue
        sym = str(order.get("symbol") or "").strip().upper()
        if sym:
            orders_by_symbol.setdefault(sym, []).append(order)

    reconciled = 0
    skipped = 0
    errors = 0
    tickers: list[str] = []

    for doc in docs:
        try:
            ticker = str(doc.get("ticker") or doc.get("symbol") or "").strip().upper()
            if not ticker:
                skipped += 1
                continue

            raw_shares = _safe_float(doc.get("shares") if doc.get("shares") is not None else doc.get("qty"))
            side = str(doc.get("direction") or doc.get("side") or "LONG").strip().upper()
            is_short = side == "SHORT" or raw_shares < 0
            closing_side = "buy" if is_short else "sell"
            entry_side = "sell" if is_short else "buy"

            sym_orders = orders_by_symbol.get(ticker, [])
            closing_candidates = [o for o in sym_orders if str(o.get("side") or "").strip().lower() == closing_side]
            entry_candidates = [o for o in sym_orders if str(o.get("side") or "").strip().lower() == entry_side]

            created_dt = parse_ts(doc.get("created_at"))
            closed_dt = parse_ts(doc.get("closed_at"))
            target_shares = abs(raw_shares)

            matched_exits = _match_closing_orders(closing_candidates, created_dt, closed_dt, target_shares)
            if not matched_exits:
                skipped += 1
                continue

            matched_exit_qty = sum(_safe_float(o.get("filled_qty")) for o in matched_exits)
            if matched_exit_qty <= 0:
                skipped += 1
                continue

            raw_exit_price = (
                sum(_safe_float(o.get("filled_qty")) * _safe_float(o.get("filled_avg_price")) for o in matched_exits)
                / matched_exit_qty
            )
            primary_exit = matched_exits[0]
            exit_dt = _order_fill_dt(primary_exit)

            entry_price = _resolve_entry_price(doc, entry_candidates, created_dt, exit_dt)
            if entry_price <= 0:
                skipped += 1
                continue

            shares = target_shares if target_shares > 0 else matched_exit_qty
            realized_pnl = round(((entry_price - raw_exit_price) if is_short else (raw_exit_price - entry_price)) * shares, 2)

            initial_risk = _safe_float(doc.get("initial_risk"))
            if initial_risk > 0 and shares > 0:
                realized_r = round(realized_pnl / (initial_risk * shares), 3)
            else:
                realized_r = _safe_float(doc.get("realized_r"))

            take_profit = _safe_float(doc.get("take_profit"))
            close_reason = _detect_close_reason(
                str(doc.get("close_reason") or ""),
                primary_exit,
                raw_exit_price,
                take_profit,
                is_short,
            )
            exit_slippage_bps = _compute_exit_slippage_bps(
                doc,
                primary_exit,
                close_reason,
                raw_exit_price,
                is_short,
            )

            update_fields: dict[str, Any] = {
                "exit_price": round(raw_exit_price, 4),
                "realized_pnl": realized_pnl,
                "realized_r": realized_r,
                "close_reason": close_reason,
                "exit_slippage_bps": exit_slippage_bps,
                "exit_order_id": primary_exit.get("id"),
                "realized_pnl_source": "broker_fill",
                "reconciled_at": datetime.now(timezone.utc).isoformat(),
            }
            if _safe_float(doc.get("entry_price")) <= 0:
                update_fields["entry_price"] = round(entry_price, 4)
            if target_shares <= 0:
                update_fields["shares"] = int(shares) if shares.is_integer() else shares

            flt = {"_id": doc["_id"]} if "_id" in doc else {
                "ticker": ticker,
                "status": "closed",
                **({"created_at": doc["created_at"]} if "created_at" in doc else {}),
            }
            await db.positions.update_one(flt, {"$set": update_fields})
            reconciled += 1
            tickers.append(ticker)
        except Exception as exc:
            logger.warning("[RECONCILER] Failed reconciling position %s: %s", doc.get("ticker"), exc)
            errors += 1

    return {"reconciled": reconciled, "skipped": skipped, "errors": errors, "tickers": tickers}
