"""Zero-cost social attention & news velocity engine (ApeWisdom + Yahoo Finance)."""
from __future__ import annotations

import asyncio
import logging
import math
import statistics
from datetime import datetime, timedelta, timezone
from typing import Any

import requests
import yfinance as yf

logger = logging.getLogger("moonshotx.buzz")

APEWISDOM_URL = "https://apewisdom.io/api/v1.0/filter/all-stocks/page/1"
_BUZZ_TTL_SECONDS = 900  # 15m cache TTL
_HTTP_TIMEOUT_SECONDS = 5.0
_MAX_REFRESH_TIMEOUT_SECONDS = 6.0

_BUZZ_CACHE: dict[str, Any] = {}
_NEWS_VELOCITY_CACHE: dict[str, tuple[datetime, float]] = {}
_NEWS_VELOCITY_TTL_SECONDS = 900


def _classify_buzz_tag(buzz_z: float, mentions: int) -> str:
    if buzz_z >= 2.5:
        return "viral"
    if buzz_z >= 1.5:
        return "elevated"
    if buzz_z >= 0.5 or mentions > 0:
        return "active"
    return "quiet"


def _empty_buzz(ticker: str) -> dict[str, Any]:
    return {
        "ticker": ticker.upper(),
        "buzz_z": 0.0,
        "mentions": 0,
        "rank": None,
        "upvotes": 0,
        "mentions_24h_ago": 0,
        "mention_velocity": 0.0,
        "news_velocity": 0.0,
        "buzz_tag": "quiet",
    }


def _fetch_apewisdom_sync(timeout: float = _HTTP_TIMEOUT_SECONDS) -> list[dict[str, Any]]:
    """Fetch page 1 of ApeWisdom all-stocks Reddit/WSB trending mentions."""
    resp = requests.get(
        APEWISDOM_URL,
        timeout=min(timeout, _MAX_REFRESH_TIMEOUT_SECONDS),
        headers={"User-Agent": "MoonshotX/2.2"},
    )
    resp.raise_for_status()
    payload = resp.json()
    results = payload.get("results") if isinstance(payload, dict) else None
    return results if isinstance(results, list) else []


def get_news_velocity(ticker: str, timeout: float = 4.0) -> float:
    """Compute Yahoo Finance recent headline velocity (7d daily rate vs 30d baseline).

    Never raises; returns 0.0 on any error or missing data.
    """
    sym = (ticker or "").strip().upper()
    if not sym:
        return 0.0

    now = datetime.now(timezone.utc)
    cached = _NEWS_VELOCITY_CACHE.get(sym)
    if cached and (now - cached[0]).total_seconds() < _NEWS_VELOCITY_TTL_SECONDS:
        return cached[1]

    velocity = 0.0
    try:
        items = yf.Ticker(sym).news or []
        cutoff_7d = now - timedelta(days=7)
        cutoff_30d = now - timedelta(days=30)
        count_7d = 0
        count_30d = 0

        for item in items:
            if not isinstance(item, dict):
                continue
            ts: datetime | None = None
            pub_epoch = item.get("providerPublishTime")
            if isinstance(pub_epoch, (int, float)) and pub_epoch > 0:
                ts = datetime.fromtimestamp(float(pub_epoch), tz=timezone.utc)
            else:
                pub_iso = (
                    item.get("content", {}).get("pubDate")
                    if isinstance(item.get("content"), dict)
                    else None
                )
                if isinstance(pub_iso, str) and pub_iso.strip():
                    try:
                        ts = datetime.fromisoformat(pub_iso.strip().replace("Z", "+00:00"))
                        if ts.tzinfo is None:
                            ts = ts.replace(tzinfo=timezone.utc)
                    except ValueError:
                        ts = None

            if ts is None or ts >= cutoff_30d:
                count_30d += 1
            if ts is not None and ts >= cutoff_7d:
                count_7d += 1

        if count_30d > 0:
            rate_7d = count_7d / 7.0
            rate_30d = max(1.0 / 30.0, count_30d / 30.0)
            velocity = round(min(5.0, rate_7d / rate_30d), 2)
    except Exception as e:
        logger.debug(f"News velocity fetch failed for {sym}: {e}")
        velocity = 0.0

    _NEWS_VELOCITY_CACHE[sym] = (now, velocity)
    return velocity


def parse_apewisdom_results(
    results: list[dict[str, Any]],
    tracked_tickers: list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Parse ApeWisdom rows and compute mention velocity & normalized buzz_z."""
    parsed_rows: list[dict[str, Any]] = []
    seen: set[str] = set()

    for row in results:
        if not isinstance(row, dict):
            continue
        sym = str(row.get("ticker") or "").strip().upper()
        if not sym or sym in seen:
            continue
        seen.add(sym)

        try:
            mentions = max(0, int(row.get("mentions") or 0))
        except (TypeError, ValueError):
            mentions = 0
        try:
            mentions_24h = max(0, int(row.get("mentions_24h_ago") or 0))
        except (TypeError, ValueError):
            mentions_24h = 0
        try:
            upvotes = max(0, int(row.get("upvotes") or 0))
        except (TypeError, ValueError):
            upvotes = 0
        try:
            rank = int(row["rank"]) if row.get("rank") is not None else None
        except (TypeError, ValueError):
            rank = None

        velocity = round(mentions / max(1, mentions_24h), 2) if mentions > 0 else 0.0
        raw_attention = math.log1p(mentions) + 0.35 * math.log1p(min(velocity, 20.0))

        parsed_rows.append(
            {
                "ticker": sym,
                "mentions": mentions,
                "rank": rank,
                "upvotes": upvotes,
                "mentions_24h_ago": mentions_24h,
                "mention_velocity": velocity,
                "_raw_attention": raw_attention,
            }
        )

    if tracked_tickers:
        for t in tracked_tickers:
            sym = (t or "").strip().upper()
            if sym and sym not in seen:
                seen.add(sym)
                parsed_rows.append(
                    {
                        "ticker": sym,
                        "mentions": 0,
                        "rank": None,
                        "upvotes": 0,
                        "mentions_24h_ago": 0,
                        "mention_velocity": 0.0,
                        "_raw_attention": 0.0,
                    }
                )

    if not parsed_rows:
        return {}

    scores = [r["_raw_attention"] for r in parsed_rows]
    # Anchor small-sample payloads against a quiet-market baseline so a single viral
    # ticker isn't mathematically capped below 2.5 sigma by sqrt(N - 1).
    sample_scores = list(scores)
    if len(sample_scores) < 20:
        quiet_baseline = math.log1p(2) + 0.35 * math.log1p(1.0)
        sample_scores.extend([quiet_baseline] * (20 - len(sample_scores)))

    mean_score = statistics.fmean(sample_scores)
    stdev_score = statistics.pstdev(sample_scores) if len(sample_scores) > 1 else 0.0

    out: dict[str, dict[str, Any]] = {}
    for r in parsed_rows:
        if stdev_score > 1e-9 and r["mentions"] > 0:
            z = (r["_raw_attention"] - mean_score) / stdev_score
            buzz_z = round(max(-3.0, min(8.0, z)), 2)
        else:
            buzz_z = 0.0

        news_vel = 0.0
        cached_nv = _NEWS_VELOCITY_CACHE.get(r["ticker"])
        if cached_nv:
            news_vel = cached_nv[1]

        out[r["ticker"]] = {
            "ticker": r["ticker"],
            "buzz_z": buzz_z,
            "mentions": r["mentions"],
            "rank": r["rank"],
            "upvotes": r["upvotes"],
            "mentions_24h_ago": r["mentions_24h_ago"],
            "mention_velocity": r["mention_velocity"],
            "news_velocity": news_vel,
            "buzz_tag": _classify_buzz_tag(buzz_z, r["mentions"]),
        }

    return out


async def refresh_buzz_cache(
    tickers: list[str] | None = None,
    force: bool = False,
    include_news: bool = False,
) -> dict[str, dict[str, Any]]:
    """Refresh 15m-TTL social buzz cache from ApeWisdom (never raises)."""
    now = datetime.now(timezone.utc)
    cached_data = _BUZZ_CACHE.get("data")
    updated_at = _BUZZ_CACHE.get("updated_at")
    if (
        not force
        and isinstance(cached_data, dict)
        and isinstance(updated_at, datetime)
        and (now - updated_at).total_seconds() < _BUZZ_TTL_SECONDS
    ):
        return {k: dict(v) for k, v in cached_data.items()}

    try:
        rows = await asyncio.wait_for(
            asyncio.to_thread(_fetch_apewisdom_sync, _HTTP_TIMEOUT_SECONDS),
            timeout=_MAX_REFRESH_TIMEOUT_SECONDS,
        )
    except Exception as e:
        logger.warning(f"ApeWisdom buzz refresh failed (non-fatal): {e}")
        rows = []

    parsed = parse_apewisdom_results(rows, tracked_tickers=tickers)

    if include_news and tickers:
        target_syms = [t.strip().upper() for t in tickers[:10] if t and t.strip()]
        try:
            velocities = await asyncio.wait_for(
                asyncio.gather(
                    *[asyncio.to_thread(get_news_velocity, sym) for sym in target_syms],
                    return_exceptions=True,
                ),
                timeout=_MAX_REFRESH_TIMEOUT_SECONDS,
            )
            for sym, vel in zip(target_syms, velocities):
                if isinstance(vel, (int, float)) and sym in parsed:
                    parsed[sym]["news_velocity"] = float(vel)
        except Exception as e:
            logger.debug(f"News velocity batch failed (non-fatal): {e}")

    if parsed:
        _BUZZ_CACHE["data"] = parsed
        _BUZZ_CACHE["updated_at"] = now
        return {k: dict(v) for k, v in parsed.items()}

    return {k: dict(v) for k, v in cached_data.items()} if isinstance(cached_data, dict) else {}


def _iter_cached_entries() -> dict[str, dict[str, Any]]:
    data = _BUZZ_CACHE.get("data")
    if isinstance(data, dict):
        return data
    return {
        k: v
        for k, v in _BUZZ_CACHE.items()
        if isinstance(v, dict) and "ticker" in v
    }


def get_ticker_buzz(ticker: str) -> dict[str, Any]:
    """O(1) non-blocking cache lookup for a ticker's social buzz metrics."""
    sym = (ticker or "").strip().upper()
    if not sym:
        return _empty_buzz("")

    entries = _iter_cached_entries()
    entry = entries.get(sym)
    if isinstance(entry, dict):
        return {
            "ticker": sym,
            "buzz_z": float(entry.get("buzz_z", 0.0)),
            "mentions": int(entry.get("mentions", 0)),
            "rank": entry.get("rank"),
            "news_velocity": float(entry.get("news_velocity", 0.0)),
            "buzz_tag": str(entry.get("buzz_tag") or _classify_buzz_tag(float(entry.get("buzz_z", 0.0)), int(entry.get("mentions", 0)))),
        }
    return {
        "ticker": sym,
        "buzz_z": 0.0,
        "mentions": 0,
        "rank": None,
        "news_velocity": 0.0,
        "buzz_tag": "quiet",
    }


def get_top_buzz_tickers(limit: int = 15) -> list[dict[str, Any]]:
    """Return top cached buzz tickers sorted by buzz_z and mentions descending."""
    if limit <= 0:
        return []
    entries = list(_iter_cached_entries().values())
    entries.sort(
        key=lambda x: (float(x.get("buzz_z", 0.0)), int(x.get("mentions", 0))),
        reverse=True,
    )
    return [dict(item) for item in entries[:limit]]


def apply_smart_buzz_gate(
    buzz_z: float,
    has_catalyst: bool = False,
    negative_8k: bool = False,
    rsi: float = 50.0,
    direction: str = "LONG",
) -> dict[str, Any]:
    """Evaluate Smart-Buzz Trap Guard entry gate for LONG or SHORT setups."""
    dir_norm = (direction or "LONG").strip().upper()
    z = float(buzz_z or 0.0)
    rsi_val = float(rsi if rsi is not None else 50.0)

    if dir_norm == "SHORT":
        if z >= 2.5 and not negative_8k:
            return {
                "gate": "short_squeeze_veto",
                "allow_entry": False,
                "score_delta": -0.20,
                "reason": f"Viral buzz_z={z:.2f} without negative 8-K risks short squeeze",
            }
        if z >= 1.5 and negative_8k:
            return {
                "gate": "negative_catalyst_confirm",
                "allow_entry": True,
                "score_delta": 0.05,
                "reason": f"Elevated buzz_z={z:.2f} backed by negative 8-K confirms short",
            }
        return {
            "gate": "neutral",
            "allow_entry": True,
            "score_delta": 0.0,
            "reason": "Buzz neutral for short entry",
        }

    # LONG direction
    if z >= 2.5 and negative_8k:
        return {
            "gate": "euphoria_negative_8k",
            "allow_entry": False,
            "score_delta": -0.15,
            "reason": f"Viral buzz_z={z:.2f} paired with negative 8-K filing",
        }
    if z >= 2.5 and not has_catalyst and rsi_val >= 75.0:
        return {
            "gate": "euphoria_trap",
            "allow_entry": False,
            "score_delta": -0.12,
            "reason": f"Uncatalyzed viral buzz_z={z:.2f} with overbought RSI={rsi_val:.1f}",
        }
    if z >= 1.5 and has_catalyst and not negative_8k:
        return {
            "gate": "confirmed_catalyst",
            "allow_entry": True,
            "score_delta": 0.06,
            "reason": f"Elevated buzz_z={z:.2f} confirmed by non-negative catalyst",
        }
    return {
        "gate": "neutral",
        "allow_entry": True,
        "score_delta": 0.0,
        "reason": "Buzz neutral for long entry",
    }
