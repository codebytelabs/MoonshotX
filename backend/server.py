"""MoonshotX — FastAPI Backend Server."""
import asyncio
import json
import logging
import os
import sys
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, Field

ROOT_DIR = Path(__file__).parent
ENV_FILE = ROOT_DIR.parent / ".env"   # root-level .env — single source of truth
load_dotenv(ENV_FILE, override=True)
sys.path.insert(0, str(ROOT_DIR))

# ── MongoDB ───────────────────────────────────────────────────────────────────
mongo_url = os.environ["MONGO_URL"]
_client = AsyncIOMotorClient(mongo_url)
db = _client[os.environ["DB_NAME"]]

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger("moonshotx.server")


class _IgnoreBenignWsPingTimeoutFilter(logging.Filter):
    """Suppress noisy asyncio logs for benign websockets keepalive/close timeouts."""

    _BENIGN_MARKERS = ("keepalive ping timeout", "no close frame received")

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(getattr(record, "msg", ""))
        exc_type_name = ""
        exc_text = ""
        exc_info = getattr(record, "exc_info", None)
        if exc_info and isinstance(exc_info, tuple) and len(exc_info) >= 2 and exc_info[1] is not None:
            exc_type_name = type(exc_info[1]).__name__
            exc_text = str(exc_info[1])
        is_conn_closed = (
            exc_type_name == "ConnectionClosedError"
            or "ConnectionClosedError" in msg
        )
        if not is_conn_closed:
            return True
        haystack = f"{msg}\n{exc_text}".lower()
        return not any(marker in haystack for marker in self._BENIGN_MARKERS)


_asyncio_logger = logging.getLogger("asyncio")
if not any(isinstance(f, _IgnoreBenignWsPingTimeoutFilter) for f in _asyncio_logger.filters):
    _asyncio_logger.addFilter(_IgnoreBenignWsPingTimeoutFilter())

ACCOUNT_LABEL = os.environ.get("ACCOUNT_LABEL", "default")
BRAIN_MODE = os.environ.get("BRAIN_MODE", "standalone").lower()

# ── WebSocket Manager ─────────────────────────────────────────────────────────
def _is_expected_ws_disconnect(exc: BaseException) -> bool:
    """Return True for normal client disconnects / closed-socket exceptions."""
    if isinstance(exc, (WebSocketDisconnect, ConnectionError, EOFError, BrokenPipeError, asyncio.CancelledError)):
        return True
    name = type(exc).__name__
    if "ConnectionClosed" in name or "ClientDisconnected" in name:
        return True
    if isinstance(exc, RuntimeError):
        msg = str(exc).lower()
        if any(tok in msg for tok in ("close", "closed", "disconnect", "websocket", "send")):
            return True
    return False


class ConnectionManager:
    def __init__(self):
        self.connections: List[WebSocket] = []

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self.connections.append(ws)

    def disconnect(self, ws: WebSocket):
        if ws in self.connections:
            self.connections.remove(ws)

    async def send_personal(self, ws: WebSocket, data: dict):
        try:
            await ws.send_json(data)
        except Exception as exc:
            self.disconnect(ws)
            if not _is_expected_ws_disconnect(exc):
                logger.debug(f"WebSocket send_personal failed; client removed: {exc}")

    async def broadcast(self, data: dict):
        dead = []
        for ws in list(self.connections):
            try:
                await ws.send_json(data)
            except Exception as exc:
                dead.append(ws)
                if not _is_expected_ws_disconnect(exc):
                    logger.debug(f"WebSocket broadcast failed; dropping client: {exc}")
        for ws in dead:
            self.disconnect(ws)


manager = ConnectionManager()


def _on_broadcast_task_done(task: asyncio.Task) -> None:
    """Consume task exceptions so dead WebSocket broadcasts never spam asyncio logs."""
    if task.cancelled():
        return
    try:
        exc = task.exception()
    except Exception:
        return
    if exc is not None and not _is_expected_ws_disconnect(exc):
        logger.debug(f"Background broadcast error suppressed: {exc}")


def _schedule_broadcast(data: dict):
    """Fire-and-forget broadcast helper with clean exception handling."""
    try:
        task = asyncio.create_task(manager.broadcast(data))
        task.add_done_callback(_on_broadcast_task_done)
        return task
    except RuntimeError:
        return None


# ── Global Trading State ──────────────────────────────────────────────────────
class TradingState:
    is_running: bool = False
    is_halted: bool = False
    regime: str = "neutral"
    raw_regime: str = "neutral"
    confirmation_steps: int = 3
    loop_count: int = 0
    started_at: Optional[str] = None


state = TradingState()
trading_task: Optional[asyncio.Task] = None

# ── Trading Components (lazy init) ────────────────────────────────────────────
_execution_broker = None
_data_broker = None
_pipeline = None
_regime_mgr = None
_scanner = None
_risk_mgr = None
_swarm_engine = None
_bayesian_mgr = None
_trading_loop = None
_signal_bus = None


def get_components():
    global _execution_broker, _data_broker, _pipeline, _regime_mgr, _scanner, _risk_mgr, _swarm_engine, _bayesian_mgr, _trading_loop, _signal_bus
    if _data_broker is None:
        from trading.alpaca_client import AlpacaClient
        from agents.pipeline import AgentPipeline
        from trading.scanner import UniverseScanner
        from trading.risk import RiskManager
        from trading.loop import TradingLoop
        from trading.bayesian_engine import BayesianDecisionEngineUS
        from agent.skills import SkillLoader
        from agent.persistent_memory import PersistentMemory
        from agent.providers import ChatLLM, OpenRouterChatLLM
        from agent.registry_default import create_default_registry
        from swarm.engine import SwarmEngine

        _data_broker = AlpacaClient(
            api_key=os.environ.get("ALPACA_API_KEY", ""),
            secret_key=os.environ.get("ALPACA_SECRET_KEY", ""),
            base_url=os.environ.get("ALPACA_BASE_URL", "https://paper-api.alpaca.markets"),
        )
        
        broker_env = os.environ.get("BROKER", "alpaca").lower()
        if broker_env == "ibkr":
            from trading.ibkr_client import IBKRClient
            _execution_broker = IBKRClient(
                host=os.environ.get("IBKR_HOST", "127.0.0.1"),
                port=int(os.environ.get("IBKR_PORT", 4002)),
                client_id=int(os.environ.get("IBKR_CLIENT_ID", 1))
            )
        elif broker_env == "moomoo":
            from trading.moomoo_client import MoomooClient
            _execution_broker = MoomooClient(
                host=os.environ.get("MOOMOO_HOST", "127.0.0.1"),
                port=int(os.environ.get("MOOMOO_PORT", 11111)),
                is_paper=True
            )
        else:
            _execution_broker = _data_broker

        from agents.pipeline import _LLM_API_KEY as _active_llm_key
        _pipeline = AgentPipeline(
            llm_api_key=_active_llm_key,
            broadcast_fn=_schedule_broadcast,
        )
        try:
            from trading.hybrid_regime import HybridRegimeManager
            _regime_mgr = HybridRegimeManager()
        except Exception:
            from trading.regime import RegimeManager
            _regime_mgr = RegimeManager()
        _scanner = UniverseScanner(data_broker=_data_broker)
        _risk_mgr = RiskManager(db)
        
        _bayesian_mgr = BayesianDecisionEngineUS(mode="normal")
        _memory = PersistentMemory()
        _skill_loader = SkillLoader()
        _swarm_model = (
            os.environ.get("SWARM_MODEL")
            or os.environ.get("Openrouter_Research_Primary_Model")
            or "minimax/minimax-m4"
        )
        _swarm_fallback = (
            os.environ.get("SWARM_FALLBACK_MODEL")
            or os.environ.get("Openrouter_Research_Backup_Model")
            or "moonshotai/kimi-k3.1-pro"
        )
        _chat = OpenRouterChatLLM(
            api_key=_active_llm_key,
            model=_swarm_model,
            fallback_model=_swarm_fallback,
        )
        _registry = create_default_registry(_skill_loader, _memory)
        _swarm_engine = SwarmEngine(chat=_chat, registry=_registry, skill_loader=_skill_loader)

        _signal_bus = None
        if BRAIN_MODE in ("leader", "consumer"):
            from trading.signal_bus import SignalBus
            _signal_bus = SignalBus(mongo_url=mongo_url)

        _trading_loop = TradingLoop(
            db=db,
            broker=_execution_broker,
            data_broker=_data_broker,
            pipeline=_pipeline,
            regime_manager=_regime_mgr,
            scanner=_scanner,
            risk_manager=_risk_mgr,
            swarm_engine=_swarm_engine,
            bayesian_engine=_bayesian_mgr,
            broadcast_fn=_schedule_broadcast,
            signal_bus=_signal_bus,
        )
    return _execution_broker, _pipeline, _regime_mgr, _scanner, _risk_mgr, _trading_loop

def get_data_broker():
    if _data_broker is None:
        get_components()
    return _data_broker


# ── App ───────────────────────────────────────────────────────────────────────
app = FastAPI(title="MoonshotX-Pulse API", version="2.0")
api_router = APIRouter(prefix="/api")

app.add_middleware(
    CORSMiddleware,
    allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Pydantic Models ───────────────────────────────────────────────────────────
class SystemStatus(BaseModel):
    is_running: bool
    is_halted: bool
    regime: str
    loop_count: int
    started_at: Optional[str]
    daily_trades: int
    daily_pnl: float
    llm_cost_today: float
    account: str = "default"
    brain_mode: str = "standalone"
    macro_freeze: bool = False
    macro_freeze_reason: str = ""
    raw_regime: str = "neutral"
    confirmation_steps: int = 3
    pdt_guard: bool = False
    pulse_profile: str = "apex_opendrive"
    pulse_profile_config: Dict[str, Any] = Field(default_factory=dict)
    exit_mode: str = "fixed_2r"
    dd_governor_state: str = "NORMAL"
    dd_size_mult: float = 1.0
    intraday_dd_pct: float = 0.0
    open_drive_only: bool = False
    rvol_rs_gate: bool = False

class AnalyzeRequest(BaseModel):
    regime: Optional[str] = "neutral"

# ── Endpoints ─────────────────────────────────────────────────────────────────

@api_router.get("/")
async def root():
    return {
        "service": "MoonshotX-Pulse",
        "version": "2.0",
        "status": "online",
        "account": ACCOUNT_LABEL,
        "brain_mode": BRAIN_MODE,
        "product": "intraday-automation",
    }


@api_router.get("/system/status", response_model=SystemStatus)
async def get_system_status():
    from trading import position_manager as pm_mod
    from trading import risk as risk_mod
    from trading import timezone_calendar

    _, pipeline, regime_mgr, _, risk_mgr, trading_loop = get_components()
    macro_freeze, macro_freeze_reason = timezone_calendar.is_macro_freeze()
    raw_regime = getattr(state, "raw_regime", None) or state.regime
    confirmation_steps = getattr(
        state,
        "confirmation_steps",
        getattr(regime_mgr, "_confirmation_steps", 3),
    )
    profile_cfg = risk_mod.get_pulse_profile()
    pulse_profile = str(profile_cfg.get("name", "apex_opendrive"))
    exit_mode = pm_mod.get_exit_mode()
    dd_governor_state = str(getattr(trading_loop, "dd_governor_state", "NORMAL") or "NORMAL")
    dd_size_mult = float(getattr(trading_loop, "dd_size_mult", 1.0))
    intraday_dd_pct = float(getattr(trading_loop, "intraday_dd_pct", 0.0))
    open_drive_only = os.getenv("PULSE_OPEN_DRIVE_ONLY", "false").lower() == "true"
    rvol_rs_gate = os.getenv("PULSE_RVOL_RS_GATE", "false").lower() == "true"
    return SystemStatus(
        is_running=state.is_running,
        is_halted=state.is_halted,
        regime=state.regime,
        loop_count=state.loop_count,
        started_at=state.started_at,
        daily_trades=risk_mgr.daily_trades,
        daily_pnl=round(risk_mgr.daily_pnl, 2),
        llm_cost_today=round(pipeline.llm_cost_today, 4),
        account=ACCOUNT_LABEL,
        brain_mode=BRAIN_MODE,
        macro_freeze=bool(macro_freeze),
        macro_freeze_reason=macro_freeze_reason or "",
        raw_regime=raw_regime,
        confirmation_steps=int(confirmation_steps),
        pdt_guard=bool(risk_mod.PDT_GUARD),
        pulse_profile=pulse_profile,
        pulse_profile_config=profile_cfg,
        exit_mode=exit_mode,
        dd_governor_state=dd_governor_state,
        dd_size_mult=dd_size_mult,
        intraday_dd_pct=intraday_dd_pct,
        open_drive_only=open_drive_only,
        rvol_rs_gate=rvol_rs_gate,
    )


@api_router.post("/system/start")
async def start_trading():
    global trading_task
    if state.is_halted:
        raise HTTPException(400, "System is halted. Reset before starting.")
    if state.is_running:
        return {"status": "already_running"}

    _, _, _, _, _, trading_loop = get_components()
    state.is_running = True
    state.started_at = datetime.now(timezone.utc).isoformat()
    trading_task = asyncio.create_task(trading_loop.run(state))
    await manager.broadcast({"type": "system_status", "is_running": True, "is_halted": False})
    await db.system_events.insert_one({"event": "START", "ts": datetime.now(timezone.utc).isoformat()})
    return {"status": "started"}


@api_router.post("/system/stop")
async def stop_trading():
    global trading_task
    state.is_running = False
    if trading_task and not trading_task.done():
        trading_task.cancel()
    await manager.broadcast({"type": "system_status", "is_running": False, "is_halted": False})
    await db.system_events.insert_one({"event": "STOP", "ts": datetime.now(timezone.utc).isoformat()})
    return {"status": "stopped"}


@api_router.post("/system/emergency-halt")
async def emergency_halt():
    global trading_task
    state.is_running = False
    state.is_halted = True
    if trading_task and not trading_task.done():
        trading_task.cancel()

    alpaca, _, _, _, _, _ = get_components()
    try:
        await alpaca.cancel_all_orders()
    except Exception:
        pass
    try:
        await alpaca.close_all_positions()
    except Exception:
        pass

    # Mark all open positions as halted
    await db.positions.update_many(
        {"status": "open"},
        {"$set": {"status": "halted", "closed_at": datetime.now(timezone.utc).isoformat()}},
    )

    await manager.broadcast({"type": "system_status", "is_running": False, "is_halted": True})
    await db.system_events.insert_one({
        "event": "EMERGENCY_HALT",
        "ts": datetime.now(timezone.utc).isoformat(),
        "reason": "manual_emergency_halt",
    })
    return {"status": "halted", "message": "All positions closed, orders cancelled, system halted"}


@api_router.post("/system/reset")
async def reset_system():
    state.is_halted = False
    state.is_running = False
    await manager.broadcast({"type": "system_status", "is_running": False, "is_halted": False})
    return {"status": "reset"}


@api_router.get("/account")
async def get_account():
    alpaca, _, _, _, _, _ = get_components()
    try:
        account = await alpaca.get_account()
        clock = await alpaca.get_clock()
        return {
            "portfolio_value": float(account.get("portfolio_value", 0)),
            "equity": float(account.get("equity", 0)),
            "cash": float(account.get("cash", 0)),
            "buying_power": float(account.get("buying_power", 0)),
            "last_equity": float(account.get("last_equity", 0)),
            "daily_pnl": float(account.get("equity", 0)) - float(account.get("last_equity", 0)),
            "status": account.get("status", "unknown"),
            "is_market_open": clock.get("is_open", False),
            "next_open": clock.get("next_open", ""),
            "next_close": clock.get("next_close", ""),
        }
    except Exception as e:
        raise HTTPException(500, f"Alpaca error: {str(e)}")


@api_router.get("/positions")
async def get_positions():
    alpaca, _, _, _, _, loop = get_components()
    try:
        positions = await alpaca.get_positions()

        # Join with MongoDB to get SL, TP, setup_type, initial_risk stored at trade entry
        tickers = [p.get("symbol") for p in positions]
        db_docs = await db.positions.find(
            {"ticker": {"$in": tickers}, "status": "open"},
            {
                "_id": 0,
                "ticker": 1,
                "stop_loss": 1,
                "take_profit": 1,
                "entry_price": 1,
                "decision_id": 1,
                "setup_type": 1,
                "initial_risk": 1,
            },
        ).to_list(50)
        db_map = {d["ticker"]: d for d in db_docs}

        # Pull live trailing stop + R-multiple state from position manager
        trail_map = loop.position_mgr._tracking if loop and loop.position_mgr else {}
        snap_map = (
            loop.position_mgr.get_tracking_snapshot()
            if loop and loop.position_mgr and hasattr(loop.position_mgr, "get_tracking_snapshot")
            else {}
        )

        from trading.catalysts import get_ticker_catalyst
        from trading.buzz import get_ticker_buzz

        TRAIL_DISTANCE_PCT = 0.025

        result = []
        for p in positions:
            symbol = p.get("symbol")
            entry = float(p.get("avg_entry_price", 0))
            current_px = float(p.get("current_price", 0))
            side = p.get("side", "long")
            is_short = side == "short"
            db_pos = db_map.get(symbol, {})
            snap = snap_map.get(symbol, {})
            track = trail_map.get(symbol, {})

            stop_loss = float(snap.get("stop_loss") or db_pos.get("stop_loss") or 0.0)
            take_profit = float(db_pos.get("take_profit") or 0.0)
            # Partial profit targets from position manager: +5% / +10%
            t1 = round(entry * 1.05, 2) if entry > 0 else 0.0
            t2 = round(entry * 1.10, 2) if entry > 0 else 0.0
            # Trailing stop & R-multiple tracking
            trailing_active = bool(snap.get("trailing_active", track.get("trailing_active", False)))
            breakeven_set = bool(snap.get("breakeven_set", track.get("breakeven_set", False)))
            hwm = track.get("high_watermark", 0.0)
            trailing_stop = round(hwm * (1 - TRAIL_DISTANCE_PCT), 2) if trailing_active and hwm > 0 else 0.0

            valid_db_stop = (
                entry > 0
                and stop_loss > 0
                and ((is_short and stop_loss > entry) or (not is_short and stop_loss < entry))
            )
            initial_risk = float(
                snap.get("initial_risk")
                or db_pos.get("initial_risk")
                or (abs(entry - stop_loss) if valid_db_stop else 0.0)
            )
            sign = -1.0 if is_short else 1.0
            target_1r = (
                float(snap["target_1r"])
                if "target_1r" in snap
                else (round(entry + sign * initial_risk, 2) if initial_risk > 0 else 0.0)
            )
            target_2r = (
                float(snap["target_2r"])
                if "target_2r" in snap
                else (round(entry + sign * 2.0 * initial_risk, 2) if initial_risk > 0 else 0.0)
            )
            if "current_r" in snap:
                current_r = float(snap["current_r"])
            elif initial_risk > 0:
                current_r = round(((entry - current_px) if is_short else (current_px - entry)) / initial_risk, 2)
            else:
                current_r = 0.0
            setup_type = str(snap.get("setup_type") or db_pos.get("setup_type") or "neutral")

            try:
                cat = get_ticker_catalyst(symbol) if symbol else {}
            except Exception:
                cat = {}
            try:
                bz = get_ticker_buzz(symbol) if symbol else {}
            except Exception:
                bz = {}

            result.append({
                "ticker": symbol,
                "qty": int(float(p.get("qty", 0))),
                "entry_price": entry,
                "current_price": current_px,
                "market_value": float(p.get("market_value", 0)),
                "cost_basis": float(p.get("cost_basis", 0)),
                "unrealized_pnl": float(p.get("unrealized_pl", 0)),
                "unrealized_pnl_pct": float(p.get("unrealized_plpc", 0)) * 100,
                "side": side,
                "stop_loss": round(stop_loss, 2),
                "take_profit": round(take_profit, 2),
                "target_1": t1,
                "target_2": t2,
                "target_1r": target_1r,
                "target_2r": target_2r,
                "current_r": current_r,
                "setup_type": setup_type,
                "trailing_active": trailing_active,
                "breakeven_set": breakeven_set,
                "trailing_stop": trailing_stop,
                "high_watermark": round(hwm, 2) if hwm > 0 else 0.0,
                "decision_id": db_pos.get("decision_id"),
                "catalyst_tags": list(cat.get("catalyst_tags") or []),
                "pead_catalyst": bool(cat.get("pead_catalyst") or cat.get("earnings_beat", False)),
                "has_8k": bool(cat.get("has_8k", False)),
                "has_13d": bool(cat.get("has_13d", False)),
                "buzz_z": round(float(bz.get("buzz_z", 0.0) or 0.0), 2),
                "buzz_tag": str(bz.get("buzz_tag") or "quiet"),
            })
        return result
    except Exception as e:
        raise HTTPException(500, str(e))


@api_router.get("/trades")
async def get_trades(limit: int = 50):
    trades = await db.positions.find(
        {"status": {"$in": ["closed", "halted"]}}, {"_id": 0}
    ).sort("closed_at", -1).limit(limit).to_list(limit)
    return trades


@api_router.get("/regime")
async def get_regime():
    _, _, regime_mgr, _, _, _ = get_components()
    data = await regime_mgr.get_current()
    return {k: v for k, v in data.items() if k != "updated_at"}


@api_router.get("/universe")
async def get_universe():
    _, _, _, scanner, _, _ = get_components()
    return await scanner.get_ranked(50)


@api_router.get("/catalysts")
async def get_catalysts(refresh: bool = False):
    from trading import catalysts, buzz

    if refresh:
        tracked = list(getattr(_scanner, "_dynamic_universe", []) or [])[:30] if _scanner is not None else []
        try:
            await asyncio.wait_for(
                asyncio.gather(
                    catalysts.refresh_intraday_catalysts(tickers=tracked or None, force=True),
                    buzz.refresh_buzz_cache(tickers=tracked or None, force=True, include_news=False),
                    return_exceptions=True,
                ),
                timeout=8.0,
            )
        except Exception as exc:
            logger.warning(f"Catalyst/buzz refresh failed (non-fatal): {exc}")

    cached_catalysts = catalysts.get_all_cached_catalysts()
    top_buzz = buzz.get_top_buzz_tickers(15)
    return {
        "catalysts": cached_catalysts,
        "catalyst_count": len(cached_catalysts),
        "top_buzz": top_buzz,
        "buzz_count": len(top_buzz),
        "refreshed": bool(refresh),
    }


@api_router.get("/universe/discovery")
async def get_universe_discovery():
    _, _, _, scanner, _, _ = get_components()
    stats = scanner.get_discovery_stats()
    return {
        "universe_size": len(scanner._dynamic_universe),
        "tickers": scanner._dynamic_universe,
        **stats,
    }


@api_router.get("/positions/concentration")
async def get_sector_concentration():
    from trading.correlation import get_concentration_summary
    alpaca, _, _, _, _, _ = get_components()
    positions = await alpaca.get_positions()
    _, _, regime_mgr, _, _, _ = get_components()
    regime_data = await regime_mgr.get_current()
    regime = regime_data.get("regime", "neutral")
    return {
        "regime": regime,
        "sectors": get_concentration_summary(positions, regime),
        "open_positions": len(positions),
    }


@api_router.get("/positions/earnings")
async def get_earnings_check():
    from trading.earnings import is_in_blackout, get_earnings_date
    alpaca, _, _, _, _, _ = get_components()
    positions = await alpaca.get_positions()
    results = []
    for pos in positions:
        sym = pos.get("symbol", "")
        ed = await get_earnings_date(sym)
        in_bo, reason = await is_in_blackout(sym)
        results.append({
            "symbol": sym,
            "earnings_date": ed.isoformat() if ed else None,
            "in_blackout": in_bo,
            "detail": reason,
        })
    return results


@api_router.get("/positions/management")
async def get_position_management():
    _, _, _, _, _, loop = get_components()
    tracking = loop.position_mgr._tracking
    return {
        "tracked_positions": len(tracking),
        "positions": {
            sym: {
                "entry_price": t["entry_price"],
                "high_watermark": t["high_watermark"],
                "trailing_active": t["trailing_active"],
                "breakeven_set": t["breakeven_set"],
                "partials_taken": [f"+{p*100:.0f}%" for p in t["partials_taken"]],
                "entry_regime": t["entry_regime"],
                "entry_time": t["entry_time"].isoformat(),
            }
            for sym, t in tracking.items()
        },
    }


@api_router.get("/nav")
async def get_nav_chart(timeframe: str = "1D"):
    """Return portfolio NAV history.
    Primary source: Alpaca /v2/account/portfolio/history (live exchange data).
    Fallback: MongoDB nav_snapshots (only if Alpaca call fails).

    Timeframe → Alpaca (period, bar_timeframe):
      5m  → 1D  / 5Min   (last day,   5-min bars)
      1H  → 1W  / 1H     (last week,  hourly bars)
      6H  → 1M  / 1D     (last month, daily bars)
      1D  → 6M  / 1D     (last 6mo,   daily bars)
      1W  → 1A  / 1D     (last year,  daily bars)
    """
    alpaca, *_ = get_components()
    data_broker = get_data_broker()

    # Map UI label → (Alpaca period, Alpaca timeframe)
    tf_map = {
        "5m": ("1D",  "5Min"),
        "1H": ("1W",  "1H"),
        "6H": ("1M",  "1D"),
        "1D": ("6M",  "1D"),
        "1W": ("1A",  "1D"),
    }
    alpaca_period, alpaca_tf = tf_map.get(timeframe, ("6M", "1D"))

    # ── Primary: fetch from Alpaca exchange ───────────────────────────────
    data = await data_broker.get_portfolio_history(period=alpaca_period, timeframe=alpaca_tf)

    if data and len(data) > 0:
        try:
            start_iso = data[0]["ts"].replace("+00:00", "Z")
            end_iso   = data[-1]["ts"].replace("+00:00", "Z")

            # Map each UI timeframe to the correct Alpaca bar timeframe string
            market_tf_map = {
                "5m":  "5Min",
                "1H":  "1Hour",
                "6H":  "1Day",
                "1D":  "1Day",
                "1W":  "1Day",
            }
            mkt_tf = market_tf_map.get(timeframe, "1Day")
            bars = await data_broker.get_market_bars_range(["SPY", "QQQ"], mkt_tf, start_iso, end_iso)

            # ── Nearest-prior binary search matching ──────────────────────────
            # Naive dict-lookup by timestamp string fails for intraday charts:
            # portfolio bars may be at :00/:15/:30 offsets while index bars are at
            # :00/:05 etc. The date-only fallback made every intraday point share
            # the exact same spy/qqq value → flat line. Binary search gives each
            # portfolio point the most-recent index price at-or-before its time.
            import bisect as _bisect
            from datetime import datetime as _dt, timezone as _tz

            def _to_epoch(s: str) -> float:
                try:
                    s = s.replace("Z", "+00:00")
                    return _dt.fromisoformat(s).timestamp()
                except Exception:
                    return 0.0

            def _sorted_pairs(bar_list):
                out = []
                for b in bar_list:
                    ep = _to_epoch(b["t"])
                    if ep > 0:
                        out.append((ep, float(b["c"])))
                out.sort()
                return out

            spy_pairs = _sorted_pairs(bars.get("SPY", []))
            qqq_pairs = _sorted_pairs(bars.get("QQQ", []))
            spy_eps   = [p[0] for p in spy_pairs]
            qqq_eps   = [p[0] for p in qqq_pairs]

            def _nearest(pairs, eps, target):
                """Most-recent bar at or before target epoch. Falls back to first bar."""
                if not pairs:
                    return None
                idx = _bisect.bisect_right(eps, target) - 1
                return pairs[max(0, idx)][1]

            for d in data:
                ep = _to_epoch(d["ts"])
                d["spy"] = _nearest(spy_pairs, spy_eps, ep)
                d["qqq"] = _nearest(qqq_pairs, qqq_eps, ep)

        except Exception as e:
            logger.warning(f"Failed to fetch benchmark data for NAV chart: {e}")


        # Append live equity to ensure chart ends at reality
        try:
            live_account = await alpaca.get_account()
            live_equity = float(live_account.get("equity", 0))
            if live_equity > 0:
                now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                data.append({
                    "ts": now_iso,
                    "value": live_equity,
                    "spy": data[-1].get("spy") if data else None,
                    "qqq": data[-1].get("qqq") if data else None
                })
        except Exception as e:
            logger.warning(f"Failed to append live equity to NAV chart: {e}")

        return {"timeframe": timeframe, "source": "alpaca", "data": data}

    # ── Fallback: use MongoDB snapshots ───────────────────────────────────
    logger.warning(f"Alpaca portfolio history unavailable for {timeframe}, falling back to DB")
    from datetime import timedelta
    now = datetime.now(timezone.utc)
    window = {"5m": timedelta(hours=24), "1H": timedelta(days=7),
              "6H": timedelta(days=30), "1D": timedelta(days=180), "1W": timedelta(days=365)}
    since_iso = (now - window.get(timeframe, timedelta(days=30))).isoformat()

    docs = await db.nav_snapshots.find(
        {"ts": {"$gte": since_iso}}, {"_id": 0, "ts": 1, "value": 1}
    ).sort("ts", 1).to_list(5000)

    return {"timeframe": timeframe, "source": "db", "data": [{"ts": d["ts"], "value": d["value"]} for d in docs]}


async def _get_account_cached():
    try:
        alpaca, *_ = get_components()
        return await alpaca.get_account()
    except Exception:
        return {}


@api_router.get("/config")
async def get_config():
    """Return current active configuration (model names, etc.)."""
    from agents.pipeline import QUICK_MODEL, QUICK_FALLBACK, DEEP_MODEL, DEEP_FALLBACK, LLM_PROVIDER
    return {
        "llm_provider": LLM_PROVIDER,
        "quick_model": QUICK_MODEL,
        "quick_fallback": QUICK_FALLBACK,
        "deep_model": DEEP_MODEL,
        "deep_fallback": DEEP_FALLBACK,
    }


@api_router.get("/research/audit")
async def get_research_audit():
    """Return the persisted Pulse v2.3 2-year OOS & Monte Carlo quant audit report."""
    report_path = Path(__file__).resolve().parent / "data" / "pulse_v23_audit_report.json"
    if not report_path.exists():
        return {"available": False, "error": f"Audit report not found at {report_path.name}"}
    try:
        return json.loads(report_path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning(f"Failed to read Pulse v2.3 audit report: {exc}")
        return {"available": False, "error": str(exc)}


@api_router.get("/morning-brief")
async def get_morning_brief():
    """Return the latest morning intelligence brief."""
    from trading.morning_brief import normalize_brief_doc

    doc = None
    if BRAIN_MODE == "consumer":
        get_components()
        if _signal_bus:
            doc = await _signal_bus.get_latest_morning_brief()
    if not doc:
        doc = await db.morning_briefs.find_one({}, {"_id": 0}, sort=[("created_at", -1)])
    if not doc:
        return {"available": False}
    doc = normalize_brief_doc(doc) or doc
    resp = {
        "available": True,
        "created_at": doc.get("created_at"),
        "trading_stance": doc.get("trading_stance", "normal"),
        "expected_regime": doc.get("expected_regime"),
        "session_sentiment": doc.get("session_sentiment"),
        "brief_summary": doc.get("brief_summary"),
        "hot_sectors": doc.get("hot_sectors", []),
        "avoid_sectors": doc.get("avoid_sectors", []),
        "key_themes": doc.get("key_themes", []),
        "macro_risks": doc.get("macro_risks", []),
        "top_picks": doc.get("top_picks", []),
        "avoid_picks": doc.get("avoid_picks", []),
        "raw_intel_summary": doc.get("raw_intel_summary", {}),
    }
    if "stance_detail" in doc:
        resp["stance_detail"] = doc["stance_detail"]
    return resp


@api_router.get("/agent-logs")
async def get_agent_logs(limit: int = 20):
    logs = await db.agent_logs.find({}, {"_id": 0}).sort("created_at", -1).limit(limit).to_list(limit)
    # Return summary only
    return [{
        "decision_id": log.get("decision_id"),
        "ticker": log.get("ticker"),
        "decision": log.get("decision"),
        "regime": log.get("regime"),
        "bayesian_score": log.get("bayesian_score"),
        "duration_s": log.get("duration_s"),
        "reasoning": log.get("reasoning", ""),
        "agent_count": len(log.get("agents", [])),
        "created_at": log.get("created_at"),
    } for log in logs]


@api_router.get("/agent-logs/{decision_id}")
async def get_agent_log_detail(decision_id: str):
    log = await db.agent_logs.find_one({"decision_id": decision_id}, {"_id": 0})
    if not log:
        raise HTTPException(404, "Decision log not found")
    return log


@api_router.post("/trading/analyze/{ticker}")
async def manual_analyze(ticker: str, request: AnalyzeRequest):
    """Manually trigger agent pipeline for a ticker."""
    _, pipeline, regime_mgr, scanner, risk_mgr, _ = get_components()

    md = await scanner.get_ticker_data(ticker.upper())
    if md.get("error"):
        raise HTTPException(400, f"Could not fetch data for {ticker}: {md['error']}")

    regime_data = await regime_mgr.get_current()
    regime = request.regime or regime_data.get("regime", "neutral")
    md.update({"regime": regime, "vix": regime_data.get("vix", 20), "fear_greed": regime_data.get("fear_greed", 50)})

    result = await pipeline.run(
        ticker=ticker.upper(),
        market_data=md,
        regime=regime,
        portfolio_context={"open_positions": 0, "daily_pnl": risk_mgr.daily_pnl, "regime": regime, "portfolio_value": 50000},
        bayesian_score=md.get("bayesian_score", 0.5),
    )

    await db.agent_logs.insert_one({
        **result,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "manual": True,
    })
    return result


@api_router.get("/performance")
async def get_performance():
    alpaca, _, _, _, _, _ = get_components()
    data_broker = get_data_broker()
    try:
        import math
        import datetime
        from collections import defaultdict

        # ── Fetch raw fill activities ──────────────────────────────────────────
        # Always use Alpaca for historical activities/nav in hybrid mode
        activities = await asyncio.to_thread(data_broker._get, '/v2/account/activities/FILL')
        trades = defaultdict(list)
        for act in activities:
            trades[act['symbol']].append(act)

        # ── Helper: compute realized trades list with timestamps ───────────────
        def build_closed_trades(trades_dict):
            """Returns list of (close_unix_ts, pnl) for every fully closed round-trip."""
            result = []
            for symbol, acts in trades_dict.items():
                acts = sorted(acts, key=lambda x: x['transaction_time'])
                position = 0.0
                realized_pnl = 0.0
                cost_basis = 0.0
                for act in acts:
                    qty   = float(act['qty'])
                    price = float(act['price'])
                    side  = act['side']
                    if side == 'buy':
                        cost_basis += qty * price
                        position   += qty
                    elif side == 'sell' and position > 0:
                        avg_price   = cost_basis / position
                        pnl         = (price - avg_price) * qty
                        realized_pnl += pnl
                        cost_basis  -= avg_price * qty
                        position    -= qty
                        if position < 0.001:
                            try:
                                dt = datetime.datetime.fromisoformat(
                                    act['transaction_time'].replace('Z', '+00:00'))
                                ts = int(dt.timestamp())
                            except Exception:
                                ts = 0
                            result.append((ts, realized_pnl))
                            realized_pnl = 0.0
                            position     = 0.0
                            cost_basis   = 0.0
            return result

        closed_trades = build_closed_trades(trades)

        # ── Helper: trade stats from a list of (ts, pnl) ──────────────────────
        def trade_stats_from(closed, since_ts=None, until_ts=None):
            filtered = [(ts, pnl) for ts, pnl in closed
                        if (since_ts is None or ts >= since_ts)
                        and (until_ts is None or ts <= until_ts)]
            wins   = sum(1 for _, p in filtered if p > 0)
            losses = sum(1 for _, p in filtered if p <= 0)
            total  = wins + losses
            pnl    = sum(p for _, p in filtered)
            win_pnls  = [p for _, p in filtered if p > 0]
            loss_pnls = [p for _, p in filtered if p <= 0]
            sum_w = sum(win_pnls)
            sum_l = abs(sum(loss_pnls))
            pf    = sum_w / sum_l if sum_l > 0 else float('inf')
            return {
                "total_trades":  total,
                "win_rate":      round(wins / total, 4) if total > 0 else 0,
                "total_pnl":     round(pnl, 2),
                "avg_win":       round(sum_w / len(win_pnls), 2) if win_pnls else 0,
                "avg_loss":      round(sum(loss_pnls) / len(loss_pnls), 2) if loss_pnls else 0,
                "profit_factor": round(pf, 3) if pf != float('inf') else None,
            }

        # ── Helper: equity-based metrics ───────────────────────────────────────
        def equity_metrics(eq_series, ann=252, min_bars_for_sharpe=20):
            """
            Compute max_drawdown, roi, and optionally sharpe from an equity series.

            Sharpe is ONLY computed when we have >= min_bars_for_sharpe data points
            (default 20). With fewer bars the annualised number is statistically
            meaningless and misleadingly large. We return None so the UI shows N/A.

            ann = annualisation factor per bar resolution:
              252   for 1D
              1638  for 1H  (252 * 6.5)
              6552  for 15Min (252 * 26)
            """
            if not eq_series or len(eq_series) < 2:
                return {"max_drawdown": None, "sharpe": None, "roi": None}

            peak   = eq_series[0]
            max_dd = 0.0
            for e in eq_series:
                if e > peak:
                    peak = e
                dd = (e - peak) / peak if peak > 0 else 0
                if dd < max_dd:
                    max_dd = dd

            roi = ((eq_series[-1] - eq_series[0]) / eq_series[0]) * 100 if eq_series[0] > 0 else 0

            # Only compute Sharpe when we have enough bars for statistical validity
            bar_returns = [
                (eq_series[i] - eq_series[i-1]) / eq_series[i-1]
                for i in range(1, len(eq_series)) if eq_series[i-1] > 0
            ]
            non_zero = [r for r in bar_returns if abs(r) > 1e-8]
            if len(non_zero) >= min_bars_for_sharpe:
                mean_r = sum(non_zero) / len(non_zero)
                var    = sum((r - mean_r) ** 2 for r in non_zero) / (len(non_zero) - 1)
                std_r  = math.sqrt(var) if var > 0 else 0
                sharpe = (mean_r / std_r) * math.sqrt(ann) if std_r > 0 else None
            else:
                sharpe = None   # Too few bars → don't show a misleading number

            return {
                "max_drawdown": round(max_dd * 100, 2),
                "sharpe":       round(sharpe, 2) if sharpe is not None else None,
                "roi":          round(roi, 2),
            }

        # ── Helper: trade-level Sharpe (works with any number of trades >= 3) ──
        def trade_sharpe(closed_list, since_ts=None, until_ts=None):
            """
            Compute Sharpe from individual closed trade PnL values.
            This is always valid even with a short history — it measures
            consistency of wins vs losses across trades, annualised naively
            by assuming ~252 trading-day trades per year (very rough).
            Returns None if < 3 closed trades in the window.
            """
            filtered = [pnl for ts, pnl in closed_list
                        if (since_ts is None or ts >= since_ts)
                        and (until_ts is None or ts <= until_ts)]
            if len(filtered) < 3:
                return None
            mean_r = sum(filtered) / len(filtered)
            var    = sum((r - mean_r) ** 2 for r in filtered) / (len(filtered) - 1)
            std_r  = math.sqrt(var) if var > 0 else 0
            return round((mean_r / std_r) * math.sqrt(252), 2) if std_r > 0 else None

        # ── Fetch portfolio history at the right resolution per period ──────────
        # Overall: 1 year, daily bars (252 points for solid Sharpe)
        # Monthly: 1 month, daily bars
        # Weekly:  1 week,  hourly bars (168 points)
        # Daily:   1 day,   15-min bars (96 points for real intraday metrics)
        async def fetch_equity(period: str, timeframe: str):
            h = await asyncio.to_thread(
                data_broker._get,
                f'/v2/account/portfolio/history?period={period}&timeframe={timeframe}')
            eqs = h.get('equity', []) or []
            tss = h.get('timestamp', []) or []
            pairs = [(ts, eq) for ts, eq in zip(tss, eqs) if eq is not None and eq > 0]
            return [p[1] for p in pairs]

        hist_overall, hist_monthly, hist_weekly, hist_daily = await asyncio.gather(
            fetch_equity('1A', '1D'),
            fetch_equity('1M', '1D'),
            fetch_equity('1W', '1H'),
            fetch_equity('1D', '15Min'),
        )
        
        # Append live equity to series
        try:
            live_acct = await alpaca.get_account()
            live_eq = float(live_acct.get("equity", 0))
            if live_eq > 0:
                if hist_overall and hist_overall[-1] != live_eq: hist_overall.append(live_eq)
                if hist_monthly and hist_monthly[-1] != live_eq: hist_monthly.append(live_eq)
                if hist_weekly and hist_weekly[-1] != live_eq: hist_weekly.append(live_eq)
                if hist_daily and hist_daily[-1] != live_eq: hist_daily.append(live_eq)
        except Exception as e:
            logger.warning(f"Failed to fetch live equity for performance: {e}")
            live_eq = hist_overall[-1] if hist_overall else 5000.0

        # For the equity curve chart we use the overall 1Y daily series
        # Use the overall timestamps too (re-fetch to get ts alongside eq)
        h_chart = await asyncio.to_thread(
            data_broker._get, '/v2/account/portfolio/history?period=1A&timeframe=1D')
        chart_eqs = h_chart.get('equity', []) or []
        chart_ts  = h_chart.get('timestamp', []) or []
        chart_pairs = [(ts, eq) for ts, eq in zip(chart_ts, chart_eqs) if eq is not None and eq > 0]
        eq_vals = [p[1] for p in chart_pairs]
        ts_vals = [p[0] for p in chart_pairs]
        
        # append live for chart
        if eq_vals and live_eq > 0 and eq_vals[-1] != live_eq:
            eq_vals.append(live_eq)
            ts_vals.append(int(datetime.datetime.now(datetime.timezone.utc).timestamp()))

        now          = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
        day_start    = now - 86_400
        week_start   = now - 7  * 86_400
        month_start  = now - 30 * 86_400

        # ── Compute equity metrics per period ─────────────────────────────────
        # annualisation factor differs per bar resolution:
        #   1D bars  → 252 trading days/yr
        #   1H bars  → 252 * 6.5 ≈ 1638 trading hours/yr
        #   15Min    → 252 * 26  ≈ 6552 bars/yr
        # Sharpe requires >= 20 non-zero bars; with fewer bars we use trade_sharpe.
        overall_eq  = equity_metrics(hist_overall,  ann=252,  min_bars_for_sharpe=20)
        monthly_eq  = equity_metrics(hist_monthly,  ann=252,  min_bars_for_sharpe=15)
        weekly_eq   = equity_metrics(hist_weekly,   ann=1638, min_bars_for_sharpe=20)
        daily_eq    = equity_metrics(hist_daily,    ann=6552, min_bars_for_sharpe=30)

        # For periods where equity-based Sharpe is unavailable, fall back to trade Sharpe
        closed_pnl_list = [(ts, pnl) for ts, pnl in closed_trades]
        if overall_eq["sharpe"] is None:
            overall_eq["sharpe"] = trade_sharpe(closed_pnl_list)
        if monthly_eq["sharpe"] is None:
            monthly_eq["sharpe"] = trade_sharpe(closed_pnl_list, month_start, now)
        if weekly_eq["sharpe"] is None:
            weekly_eq["sharpe"] = trade_sharpe(closed_pnl_list, week_start, now)
        if daily_eq["sharpe"] is None:
            daily_eq["sharpe"] = trade_sharpe(closed_pnl_list, day_start, now)

        overall_tr  = trade_stats_from(closed_trades)
        daily_tr    = trade_stats_from(closed_trades, day_start,   now)
        weekly_tr   = trade_stats_from(closed_trades, week_start,  now)
        monthly_tr  = trade_stats_from(closed_trades, month_start, now)

        def combine(eq_m, tr_m):
            return {**eq_m, **tr_m}

        # Compute total gain
        initial_deposit = hist_overall[0] if hist_overall else 5000.0
        total_gain = live_eq - initial_deposit
        unrealized_pnl = total_gain - overall_tr["total_pnl"]

        # Aggregate closed DB trades by strategy pod (setup_type) + fill reconciliation
        by_strategy_pod: Dict[str, dict] = {}
        fill_reconciliation: Dict[str, Any] = {
            "total_closed": 0,
            "reconciled_count": 0,
            "avg_exit_slippage_bps": None,
            "pead_trades": 0,
            "bracket_stops": 0,
            "bracket_tps": 0,
            "recent_trades": [],
        }
        try:
            closed_docs = await db.positions.find(
                {"status": "closed"},
                {
                    "_id": 0,
                    "ticker": 1,
                    "setup_type": 1,
                    "realized_pnl": 1,
                    "unrealized_pnl": 1,
                    "realized_r": 1,
                    "initial_risk": 1,
                    "entry_price": 1,
                    "stop_loss": 1,
                    "shares": 1,
                    "qty": 1,
                    "realized_pnl_source": 1,
                    "exit_slippage_bps": 1,
                    "close_reason": 1,
                    "pead_catalyst": 1,
                    "catalyst_tags": 1,
                    "closed_at": 1,
                },
            ).to_list(2000)
            docs_list = list(closed_docs or [])
            docs_list.sort(key=lambda d: str(d.get("closed_at") or ""), reverse=True)

            pod_buckets: Dict[str, list] = defaultdict(list)
            for doc in docs_list:
                pod = str(doc.get("setup_type") or "neutral")
                pod_buckets[pod].append(doc)
            for pod, docs in pod_buckets.items():
                pnls = [
                    float(d.get("realized_pnl") if d.get("realized_pnl") is not None else (d.get("unrealized_pnl") or 0.0))
                    for d in docs
                ]
                wins = sum(1 for p in pnls if p > 0)
                total = len(pnls)
                sum_w = sum(p for p in pnls if p > 0)
                sum_l = abs(sum(p for p in pnls if p <= 0))
                pf = round(sum_w / sum_l, 3) if sum_l > 0 else None
                r_vals = []
                for d, pnl in zip(docs, pnls):
                    if d.get("realized_r") is not None:
                        r_vals.append(float(d["realized_r"]))
                    else:
                        risk = float(d.get("initial_risk") or 0.0)
                        if risk <= 0:
                            ep = float(d.get("entry_price") or 0.0)
                            sl = float(d.get("stop_loss") or 0.0)
                            if ep > 0 and sl > 0:
                                risk = abs(ep - sl)
                        shares = abs(float(d.get("shares") or d.get("qty") or 0.0))
                        if risk > 0 and shares > 0:
                            r_vals.append(pnl / (risk * shares))
                by_strategy_pod[pod] = {
                    "trades": total,
                    "wins": wins,
                    "win_rate": round(wins / total, 4) if total > 0 else 0.0,
                    "avg_r": round(sum(r_vals) / len(r_vals), 2) if r_vals else 0.0,
                    "profit_factor": pf,
                    "total_pnl": round(sum(pnls), 2),
                }

            reconciled_docs = [
                d for d in docs_list if d.get("realized_pnl_source") == "broker_fill"
            ]
            slips = [
                float(d["exit_slippage_bps"])
                for d in reconciled_docs
                if d.get("exit_slippage_bps") is not None
            ]
            pead_trades = 0
            bracket_stops = 0
            bracket_tps = 0
            for d in docs_list:
                setup = str(d.get("setup_type") or "").lower()
                pead_raw = d.get("pead_catalyst")
                tags = d.get("catalyst_tags") or []
                is_pead = (
                    setup == "earnings_drift"
                    or (
                        bool(pead_raw)
                        and str(pead_raw).strip().lower() not in ("false", "none", "0", "")
                    )
                    or ("PEAD" in tags)
                )
                if is_pead:
                    pead_trades += 1
                reason = str(d.get("close_reason") or "").lower()
                if reason == "bracket_stop":
                    bracket_stops += 1
                elif reason == "bracket_tp":
                    bracket_tps += 1

            fill_reconciliation = {
                "total_closed": len(docs_list),
                "reconciled_count": len(reconciled_docs),
                "avg_exit_slippage_bps": round(sum(slips) / len(slips), 2) if slips else None,
                "pead_trades": pead_trades,
                "bracket_stops": bracket_stops,
                "bracket_tps": bracket_tps,
                "recent_trades": [
                    {
                        "ticker": d.get("ticker"),
                        "setup_type": str(d.get("setup_type") or "neutral"),
                        "realized_r": round(float(d["realized_r"]), 3) if d.get("realized_r") is not None else None,
                        "exit_slippage_bps": round(float(d["exit_slippage_bps"]), 2) if d.get("exit_slippage_bps") is not None else None,
                        "realized_pnl_source": d.get("realized_pnl_source"),
                        "close_reason": d.get("close_reason"),
                    }
                    for d in docs_list[:20]
                ],
            }
        except Exception as pod_err:
            logger.warning(f"Failed aggregating by_strategy_pod: {pod_err}")

        return {
            # ── Legacy flat fields (dashboard stat cards) ───────────────────
            "total_trades":  overall_tr["total_trades"],
            "win_rate":      overall_tr["win_rate"],
            "profit_factor": overall_tr["profit_factor"],
            "total_pnl":     overall_tr["total_pnl"],
            "total_gain":    round(total_gain, 2),
            "unrealized_pnl": round(unrealized_pnl, 2),
            "initial_deposit": round(initial_deposit, 2),
            "avg_win":       overall_tr["avg_win"],
            "avg_loss":      overall_tr["avg_loss"],
            "max_drawdown":  overall_eq["max_drawdown"],
            "roi":           overall_eq["roi"],
            "sharpe":        overall_eq["sharpe"],
            "equity_curve":  [round(e, 2) for e in eq_vals[-50:]],
            "equity_timestamps": ts_vals[-50:],
            # ── Period breakdowns ────────────────────────────────────────────
            "overall":  combine(overall_eq, overall_tr),
            "daily":    combine(daily_eq,   daily_tr),
            "weekly":   combine(weekly_eq,  weekly_tr),
            "monthly":  combine(monthly_eq, monthly_tr),
            "by_strategy_pod": by_strategy_pod,
            "fill_reconciliation": fill_reconciliation,
        }

    except Exception as e:
        logger.error(f"Error fetching performance: {e}")
        empty = {"max_drawdown": 0, "sharpe": 0, "roi": 0,
                 "win_rate": 0, "total_trades": 0, "total_pnl": 0,
                 "avg_win": 0, "avg_loss": 0, "profit_factor": 0}
        return {
            "total_trades": 0, "win_rate": 0, "profit_factor": 0,
            "total_pnl": 0, "total_gain": 0, "unrealized_pnl": 0, "initial_deposit": 5000.0,
            "avg_win": 0, "avg_loss": 0,
            "max_drawdown": 0, "roi": 0, "sharpe": 0,
            "equity_curve": [], "equity_timestamps": [],
            "overall": empty, "daily": empty, "weekly": empty, "monthly": empty,
            "by_strategy_pod": {},
            "fill_reconciliation": {
                "total_closed": 0,
                "reconciled_count": 0,
                "avg_exit_slippage_bps": None,
                "pead_trades": 0,
                "bracket_stops": 0,
                "bracket_tps": 0,
                "recent_trades": [],
            },
        }


@api_router.get("/pulse/timemachine/{ticker}")
async def get_pulse_timemachine(
    ticker: str,
    direction: Optional[str] = None,
    entry: Optional[float] = None,
    stop: Optional[float] = None,
    target: Optional[float] = None,
):
    """Run on-demand TimeMachine replay for a ticker using passed params or 15m ORB defaults."""
    from trading.timemachine import evaluate_signal_timemachine

    sym = ticker.upper()
    _, _, _, scanner, _, _ = get_components()
    data_broker = get_data_broker()
    dir_norm = (direction or "long").strip().lower()
    if dir_norm == "buy":
        dir_norm = "long"
    elif dir_norm == "sell":
        dir_norm = "short"

    if entry is None or stop is None or target is None:
        bars = []
        try:
            bars = await data_broker.get_bars(sym, "5Min", limit=78)
        except Exception:
            bars = []
        if bars:
            orb_bars = bars[:3]
            orb_high = max(float(b.get("h") or b.get("high") or 0) for b in orb_bars)
            orb_lows = [float(b.get("l") or b.get("low") or 0) for b in orb_bars if (b.get("l") or b.get("low"))]
            orb_low = min(orb_lows) if orb_lows else 0.0
            last_close = float(bars[-1].get("c") or bars[-1].get("close") or orb_high or 0)
            if entry is None:
                entry = last_close if last_close > 0 else orb_high
            if dir_norm == "short":
                if stop is None:
                    stop = orb_high if orb_high > entry else round(entry * 1.015, 2)
                risk = max(0.01, stop - entry)
                if target is None:
                    target = round(entry - 2.0 * risk, 2)
            else:
                if stop is None:
                    stop = orb_low if (0 < orb_low < entry) else round(entry * 0.985, 2)
                risk = max(0.01, entry - stop)
                if target is None:
                    target = round(entry + 2.0 * risk, 2)
        else:
            try:
                md = await scanner.get_ticker_data(sym)
                px = float(md.get("price", 0) or 0)
            except Exception:
                px = 0.0
            if px > 0:
                if entry is None:
                    entry = px
                if stop is None:
                    stop = round(entry * (1.015 if dir_norm == "short" else 0.985), 2)
                if target is None:
                    target = round(entry * (0.97 if dir_norm == "short" else 1.03), 2)

    signal = {
        "ticker": sym,
        "direction": dir_norm,
        "entry_price": float(entry or 0.0),
        "stop_price": float(stop or 0.0),
        "target_price": float(target or 0.0),
    }
    tm_result = await evaluate_signal_timemachine(data_broker, signal)
    return asdict(tm_result)


@api_router.get("/system-events")
async def get_system_events(limit: int = 20):
    events = await db.system_events.find({}, {"_id": 0}).sort("ts", -1).limit(limit).to_list(limit)
    return events


# ── Enhanced Modules (from trading-system integration) ────────────────────────

@api_router.get("/hybrid-regime")
async def get_hybrid_regime():
    """Hybrid regime: sentiment (VIX/F&G) + technical (200-SMA/ATR) ensemble."""
    try:
        from trading.hybrid_regime import HybridRegimeManager
        hybrid = HybridRegimeManager()
        result = await hybrid.get_current()
        result.pop("updated_at", None)
        return result
    except Exception as e:
        logger.error(f"Hybrid regime error: {e}")
        raise HTTPException(500, f"Hybrid regime failed: {e}")


@api_router.get("/self-improvement/daily")
async def run_daily_self_improvement():
    """Run daily self-improvement review (trade analysis + issue detection)."""
    try:
        from agents.self_improver import SelfImproverAgent
        improver = SelfImproverAgent(db)
        return await improver.run_daily_review()
    except Exception as e:
        logger.error(f"Self-improvement daily error: {e}")
        raise HTTPException(500, f"Self-improvement failed: {e}")


@api_router.get("/self-improvement/weekly")
async def run_weekly_self_improvement(days: int = 7):
    """Run weekly self-improvement review with deeper analysis."""
    try:
        from agents.self_improver import SelfImproverAgent
        improver = SelfImproverAgent(db)
        return await improver.run_weekly_review(days=days)
    except Exception as e:
        logger.error(f"Self-improvement weekly error: {e}")
        raise HTTPException(500, f"Self-improvement failed: {e}")


@api_router.get("/self-improvement/summary")
async def get_self_improvement_summary(days: int = 7):
    """Human-readable self-improvement summary (for Claude Code / dashboard)."""
    try:
        from agents.self_improver import SelfImproverAgent
        improver = SelfImproverAgent(db)
        text = await improver.get_review_summary_text(days=days)
        return {"summary": text, "period_days": days}
    except Exception as e:
        logger.error(f"Self-improvement summary error: {e}")
        raise HTTPException(500, f"Self-improvement failed: {e}")


@api_router.get("/self-improvement/history")
async def get_self_improvement_history(limit: int = 10):
    """Past self-improvement reviews from MongoDB."""
    reviews = await db.self_improvement_reviews.find(
        {}, {"_id": 0}
    ).sort("created_at", -1).limit(limit).to_list(limit)
    return reviews


@api_router.get("/swing-book")
async def get_swing_book():
    """Swing book status and positions."""
    try:
        from trading.swing_manager import SwingManager
        alpaca, _, _, _, _, _ = get_components()
        swing = SwingManager(db, alpaca)
        return await swing.get_swing_summary()
    except Exception as e:
        logger.error(f"Swing book error: {e}")
        raise HTTPException(500, f"Swing book failed: {e}")


@api_router.post("/swing-book/rebalance")
async def trigger_swing_rebalance():
    """Manually trigger swing book rebalance."""
    try:
        from trading.swing_manager import SwingManager
        alpaca, _, regime_mgr, _, _, _ = get_components()
        swing = SwingManager(db, alpaca)
        if not swing.enabled:
            return {"status": "disabled", "message": "Set ENABLE_SWING_BOOK=true in .env"}
        regime_data = await regime_mgr.get_current()
        regime = regime_data.get("regime", "neutral")
        account = await alpaca.get_account()
        pv = float(account.get("portfolio_value", 0))
        return await swing.check_and_rebalance(regime, pv)
    except Exception as e:
        logger.error(f"Swing rebalance error: {e}")
        raise HTTPException(500, f"Swing rebalance failed: {e}")


# ── WebSocket ─────────────────────────────────────────────────────────────────
@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        await websocket.send_json({"type": "connected", "message": "MoonshotX WebSocket connected"})
        while True:
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=30.0)
            except asyncio.TimeoutError:
                await websocket.send_json({"type": "ping"})
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        if not _is_expected_ws_disconnect(exc):
            logger.debug(f"WebSocket closed with error: {exc}")
    finally:
        manager.disconnect(websocket)


app.include_router(api_router)


@app.on_event("startup")
async def startup():
    """Auto-start the trading loop when the backend boots.
    The loop handles market-closed gracefully — it just idles until 09:30.
    No manual button press needed."""
    global trading_task
    if state.is_halted:
        logger.info("Startup: system is halted — not auto-starting loop")
        return
    _, _, _, _, _, trading_loop = get_components()
    state.is_running = True
    trading_task = asyncio.create_task(trading_loop.run(state))
    logger.info(
        f"Startup: trading loop auto-started account={ACCOUNT_LABEL} "
        f"db={os.environ.get('DB_NAME', '?')} (will idle until market opens)"
    )
    await db.system_events.insert_one({
        "event": "AUTO_START",
        "account": ACCOUNT_LABEL,
        "ts": datetime.now(timezone.utc).isoformat(),
    })


@app.on_event("shutdown")
async def shutdown():
    global trading_task
    state.is_running = False
    if trading_task and not trading_task.done():
        trading_task.cancel()
    _client.close()
