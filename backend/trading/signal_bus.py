"""Shared trade-signal bus — leader publishes, consumer executes."""
import logging
import os
from datetime import datetime, timedelta, timezone

from motor.motor_asyncio import AsyncIOMotorClient

logger = logging.getLogger("moonshotx.signal_bus")

SIGNAL_TTL_MINUTES = 10
SHARED_DB_NAME = os.environ.get("SHARED_DB_NAME", "moonshotx_shared")


def make_signal_id(ticker: str, direction: str, signal_type: str) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return f"{ts}|{ticker}|{direction}|{signal_type}"


class SignalBus:
    def __init__(self, mongo_url: str, db_name: str = SHARED_DB_NAME):
        self._client = AsyncIOMotorClient(mongo_url)
        self._db = self._client[db_name]
        self._indexes_ready = False

    async def ensure_indexes(self):
        if self._indexes_ready:
            return
        await self._db.trade_signals.create_index("valid_until")
        await self._db.trade_signals.create_index([("created_at", -1)])
        await self._db.signal_executions.create_index(
            [("account_id", 1), ("signal_id", 1)],
            unique=True,
        )
        await self._db.morning_briefs_shared.create_index([("created_at", -1)])
        await self._db.regime_snapshots.create_index([("created_at", -1)])
        self._indexes_ready = True
        logger.info(f"SignalBus indexes ensured on db={self._db.name}")

    async def publish_signal(self, signal: dict) -> str:
        await self.ensure_indexes()
        now = datetime.now(timezone.utc)
        ticker = signal.get("ticker", "")
        direction = signal.get("direction", "LONG")
        signal_type = signal.get("signal_type", "entry")
        signal_id = signal.get("signal_id") or make_signal_id(ticker, direction, signal_type)
        valid_until = signal.get("valid_until")
        if valid_until is None:
            valid_until = now + timedelta(minutes=SIGNAL_TTL_MINUTES)
        elif isinstance(valid_until, str):
            valid_until = datetime.fromisoformat(valid_until.replace("Z", "+00:00"))

        doc = {
            **signal,
            "signal_id": signal_id,
            "valid_until": valid_until.isoformat(),
            "created_at": now.isoformat(),
        }
        await self._db.trade_signals.insert_one(doc)
        logger.info(f"[SignalBus] Published {signal_id} ({ticker} {direction} {signal_type})")
        return signal_id

    async def get_active_signals(self, since: datetime | None = None) -> list:
        await self.ensure_indexes()
        now = datetime.now(timezone.utc)
        query: dict = {"valid_until": {"$gt": now.isoformat()}}
        if since is not None:
            since_iso = since.isoformat() if isinstance(since, datetime) else since
            query["created_at"] = {"$gte": since_iso}
        cursor = self._db.trade_signals.find(query, {"_id": 0}).sort("created_at", -1)
        return await cursor.to_list(length=200)

    async def mark_execution(
        self,
        account_id: str,
        signal_id: str,
        action: str,
        reason: str,
        qty: int | None = None,
        order_id: str | None = None,
    ):
        await self.ensure_indexes()
        now = datetime.now(timezone.utc).isoformat()
        await self._db.signal_executions.update_one(
            {"account_id": account_id, "signal_id": signal_id},
            {
                "$set": {
                    "account_id": account_id,
                    "signal_id": signal_id,
                    "action": action,
                    "reason": reason,
                    "qty": qty,
                    "order_id": order_id,
                    "updated_at": now,
                },
                "$setOnInsert": {"created_at": now},
            },
            upsert=True,
        )

    async def was_executed(self, account_id: str, signal_id: str) -> bool:
        await self.ensure_indexes()
        doc = await self._db.signal_executions.find_one(
            {"account_id": account_id, "signal_id": signal_id, "action": "executed"},
        )
        return doc is not None

    async def publish_morning_brief(self, doc: dict):
        await self.ensure_indexes()
        now = datetime.now(timezone.utc)
        brief_date = doc.get("brief_date") or now.date().isoformat()
        payload = {
            **{k: v for k, v in doc.items() if k != "raw_intel"},
            "brief_date": brief_date,
            "created_at": now.isoformat(),
        }
        if doc.get("raw_intel"):
            payload["raw_intel_summary"] = {
                "futures_count": len(doc.get("raw_intel", {}).get("us_futures", {})),
                "headlines_count": len(doc.get("raw_intel", {}).get("headlines", [])),
                "movers_count": len(doc.get("raw_intel", {}).get("pre_market_movers", [])),
            }
        await self._db.morning_briefs_shared.insert_one(payload)
        logger.info(f"[SignalBus] Published morning brief for {brief_date}")

    async def get_latest_morning_brief(self) -> dict | None:
        await self.ensure_indexes()
        return await self._db.morning_briefs_shared.find_one(
            {},
            {"_id": 0},
            sort=[("created_at", -1)],
        )

    async def publish_regime_snapshot(self, snapshot: dict):
        await self.ensure_indexes()
        now = datetime.now(timezone.utc).isoformat()
        await self._db.regime_snapshots.insert_one({
            **snapshot,
            "created_at": now,
        })

    async def get_latest_regime(self) -> dict | None:
        await self.ensure_indexes()
        return await self._db.regime_snapshots.find_one(
            {},
            {"_id": 0},
            sort=[("created_at", -1)],
        )
