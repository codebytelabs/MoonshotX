"""Intraday Catalyst & PEAD Engine — zero-cost ($0) SEC EDGAR 8-K / SC 13D + PEAD detector."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional

import httpx

from trading.earnings import get_cached_earnings_intel, get_post_earnings_status

logger = logging.getLogger("moonshotx.catalysts")

# ── Config ────────────────────────────────────────────────────────────────────
SEC_EFTS_URL = "https://efts.sec.gov/LATEST/search-index"
KEY_8K_ITEMS = frozenset({"2.02", "1.01", "7.01", "5.02"})
CACHE_TTL_SECONDS = 6 * 3600       # 6h TTL in-memory cache
HTTP_TIMEOUT_SECONDS = 8.0         # <= 8s timeout
SEC_MIN_INTERVAL_SECONDS = 0.125   # <= 8 req/sec rate limit
EFTS_LOOKBACK_DAYS = 3

# ── Negative / Positive 8-K Keyword Rules ─────────────────────────────────────
_NEGATIVE_PHRASES = (
    "item 5.02",
    "underwritten public offering",
    "public offering",
    "registered direct offering",
    "at-the-market offering",
    "shelf registration",
    "lowers guidance",
    "guidance cut",
    "cuts guidance",
    "lowered guidance",
    "material weakness",
    "bankruptcy",
    "chapter 11",
    "delist",
    "delisting",
    "restatement",
    "sec investigation",
    "going concern",
)
_NEGATIVE_WORD_PATTERNS = (
    re.compile(r"\bmiss(?:es|ed)?\b", re.IGNORECASE),
    re.compile(r"\bresign(?:s|ed|ation)?\b", re.IGNORECASE),
    re.compile(r"\bdeparture\b", re.IGNORECASE),
)
_ITEM_RE = re.compile(r"(?<!\$)\b([1-9]\.\d{2})\b")
_PAREN_TICKER_RE = re.compile(r"\(([A-Z]{1,5}(?:\.[A-Z])?)\)")
_NON_TICKER_TOKENS = frozenset({
    "CIK", "FILER", "INC", "CORP", "CO", "LLC", "LP", "LTD", "PLC",
    "USA", "US", "DE", "NV", "NY", "CA", "TX", "SEC", "EDGAR", "SUBJ",
})

# ── In-Memory Cache & Rate Limit State ────────────────────────────────────────
_CATALYST_CACHE: Dict[str, dict] = {}
_efts_last_refresh: Optional[datetime] = None
_sec_lock: Optional[asyncio.Lock] = None
_last_sec_request_ts: float = 0.0


def _sec_user_agent() -> str:
    return os.environ.get("SEC_USER_AGENT", "MoonshotX-Pulse/2.2 contact@moonshotx.local")


def _get_sec_lock() -> asyncio.Lock:
    global _sec_lock
    if _sec_lock is None:
        _sec_lock = asyncio.Lock()
    return _sec_lock


async def _sec_rate_limit() -> None:
    """Enforce <= 8 req/sec against SEC EDGAR."""
    global _last_sec_request_ts
    lock = _get_sec_lock()
    async with lock:
        now = time.monotonic()
        wait = SEC_MIN_INTERVAL_SECONDS - (now - _last_sec_request_ts)
        if wait > 0:
            await asyncio.sleep(wait)
        _last_sec_request_ts = time.monotonic()


def parse_8k_items(text: str) -> list[str]:
    """Extract unique SEC Form 8-K item numbers (e.g. '2.02', '1.01', '5.02') in order."""
    if not text:
        return []
    seen: set[str] = set()
    items: list[str] = []
    for match in _ITEM_RE.finditer(text):
        item = match.group(1)
        if item not in seen:
            seen.add(item)
            items.append(item)
    return items


def is_negative_8k_text(text: str, items: list[str] | None = None) -> bool:
    """
    Detect negative / dilutive / risk 8-K disclosures:
    dilution, offerings, guidance cuts, misses, departures (item 5.02),
    material weakness, bankruptcy, or delisting.
    """
    parsed_items = list(items) if items is not None else parse_8k_items(text or "")
    if "5.02" in parsed_items:
        return True
    lower = (text or "").lower()
    if any(phrase in lower for phrase in _NEGATIVE_PHRASES):
        return True
    return any(pat.search(lower) for pat in _NEGATIVE_WORD_PATTERNS)


def _neutral_catalyst(ticker: str) -> dict:
    sym = ticker.upper().strip()
    return {
        "ticker": sym,
        "has_8k": False,
        "items_8k": [],
        "headline_8k": "",
        "has_13d": False,
        "filer_13d": "",
        "pead_catalyst": False,
        "earnings_beat": False,
        "eps_surprise_pct": None,
        "days_to_earnings": 99,
        "negative_8k": False,
        "catalyst_tags": [],
        "catalyst_summary": "No active catalysts",
    }


def _finalize_catalyst_record(raw: dict) -> dict:
    """Recompute catalyst_tags and catalyst_summary cleanly from fields."""
    rec = dict(raw)
    rec["items_8k"] = list(rec.get("items_8k") or [])
    tags: list[str] = []
    summary_parts: list[str] = []

    if rec.get("pead_catalyst") or rec.get("earnings_beat"):
        tags.append("PEAD")
        surp = rec.get("eps_surprise_pct")
        if surp is not None:
            summary_parts.append(f"PEAD (+{surp:.1f}% EPS beat)")
        else:
            summary_parts.append("PEAD (earnings beat)")

    if rec.get("has_8k"):
        items = rec["items_8k"]
        if items:
            for item in items:
                if item in KEY_8K_ITEMS or len(tags) < 6:
                    tags.append(f"8-K:{item}")
        else:
            tags.append("8-K")
        if rec.get("negative_8k") and "8-K:NEG" not in tags:
            tags.append("8-K:NEG")
        item_label = f" [{','.join(items)}]" if items else ""
        neg_label = " [NEGATIVE]" if rec.get("negative_8k") else ""
        headline = (rec.get("headline_8k") or "").strip()
        summary_parts.append(f"8-K{item_label}{neg_label}" + (f": {headline}" if headline else ""))

    if rec.get("has_13d"):
        tags.append("13D")
        filer = (rec.get("filer_13d") or "").strip()
        summary_parts.append(f"SC 13D{f': {filer}' if filer else ''}")

    rec["catalyst_tags"] = tags
    rec["catalyst_summary"] = "; ".join(summary_parts) if summary_parts else "No active catalysts"
    return rec


def _extract_tickers_from_source(src: dict, target_set: Optional[set[str]] = None) -> list[str]:
    """Extract stock tickers from a SEC EFTS `_source` object."""
    found: list[str] = []
    seen: set[str] = set()

    def _add(sym: str) -> None:
        s = sym.upper().strip()
        if not s or s in _NON_TICKER_TOKENS or s in seen:
            return
        if target_set is not None and s not in target_set:
            return
        seen.add(s)
        found.append(s)

    raw_tickers = src.get("tickers")
    if isinstance(raw_tickers, list):
        for t in raw_tickers:
            if isinstance(t, str):
                _add(t)
    elif isinstance(raw_tickers, str):
        for t in re.split(r"[,\s]+", raw_tickers):
            _add(t)

    if isinstance(src.get("ticker"), str):
        _add(src["ticker"])

    display_names = src.get("display_names") or []
    if isinstance(display_names, str):
        display_names = [display_names]
    for name in display_names:
        if not isinstance(name, str):
            continue
        for m in _PAREN_TICKER_RE.finditer(name):
            _add(m.group(1))

    return found


def _extract_13d_filer(src: dict, subject_ticker: str) -> str:
    """Best-effort extraction of SC 13D filer name from EFTS `_source`."""
    for key in ("filer_13d", "filer", "reporting_owner"):
        val = src.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()

    display_names = src.get("display_names") or []
    if isinstance(display_names, str):
        display_names = [display_names]
    for name in display_names:
        if not isinstance(name, str):
            continue
        if f"({subject_ticker})" in name.upper():
            continue
        cleaned = re.sub(r"\s*\(CIK\s*\d+\)", "", name, flags=re.IGNORECASE).strip()
        cleaned = re.sub(r"\s*\((?:Filer|Subject)\)", "", cleaned, flags=re.IGNORECASE).strip()
        if cleaned:
            return cleaned
    if display_names and isinstance(display_names[0], str):
        return re.sub(r"\s*\(CIK\s*\d+\)", "", display_names[0], flags=re.IGNORECASE).strip()
    return "Activist Filer"


def _extract_hit_text(hit: dict, src: dict) -> str:
    """Collect descriptive text fields from a SEC EFTS hit."""
    parts: list[str] = []
    for key in ("file_description", "headline", "snippet", "summary", "text", "form_name"):
        val = src.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    items_raw = src.get("items")
    if isinstance(items_raw, list):
        parts.extend(str(x) for x in items_raw if x)
    elif isinstance(items_raw, str) and items_raw.strip():
        parts.append(items_raw.strip())

    highlight = hit.get("highlight") or hit.get("_highlight") or {}
    if isinstance(highlight, dict):
        for vals in highlight.values():
            if isinstance(vals, list):
                parts.extend(str(v) for v in vals if v)
            elif isinstance(vals, str):
                parts.append(vals)

    display_names = src.get("display_names") or []
    if isinstance(display_names, list):
        parts.extend(str(d) for d in display_names if d)
    return " ".join(parts)


async def _fetch_efts_json(params: dict) -> Optional[dict]:
    """Query SEC EDGAR EFTS with rate limit, User-Agent, and graceful offline fallback."""
    await _sec_rate_limit()
    headers = {
        "User-Agent": _sec_user_agent(),
        "Accept": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS, headers=headers) as client:
            resp = await client.get(SEC_EFTS_URL, params=params)
            if resp.status_code != 200:
                logger.debug(f"SEC EFTS HTTP {resp.status_code}")
                return None
            return resp.json()
    except Exception as exc:
        logger.debug(f"SEC EFTS offline/error fallback: {exc}")
        return None


def _apply_efts_hits(
    data: Optional[dict],
    records: Dict[str, dict],
    target_set: Optional[set[str]] = None,
) -> None:
    """Parse SEC EFTS payload and merge 8-K / SC 13D signals into `records`."""
    if not isinstance(data, dict):
        return
    hits = (data.get("hits") or {}).get("hits") or []
    if not isinstance(hits, list):
        return

    for hit in hits:
        if not isinstance(hit, dict):
            continue
        src = hit.get("_source") if isinstance(hit.get("_source"), dict) else hit
        form = str(src.get("form") or src.get("formType") or "").upper().strip()
        if not form:
            continue

        matched_tickers = _extract_tickers_from_source(src, target_set=target_set)
        if not matched_tickers:
            continue

        text = _extract_hit_text(hit, src)
        raw_items = src.get("items")
        explicit_items: list[str] = []
        if isinstance(raw_items, list):
            for x in raw_items:
                explicit_items.extend(parse_8k_items(str(x)))
        elif isinstance(raw_items, str):
            explicit_items.extend(parse_8k_items(raw_items))
        text_items = parse_8k_items(text)
        merged_items: list[str] = []
        for item in explicit_items + text_items:
            if item not in merged_items:
                merged_items.append(item)

        headline = str(
            src.get("file_description")
            or src.get("headline")
            or src.get("snippet")
            or ""
        ).strip()[:160]

        for sym in matched_tickers:
            rec = records.setdefault(sym, _neutral_catalyst(sym))
            if "8-K" in form:
                rec["has_8k"] = True
                for item in merged_items:
                    if item not in rec["items_8k"]:
                        rec["items_8k"].append(item)
                if not rec["headline_8k"] and headline:
                    rec["headline_8k"] = headline
                if is_negative_8k_text(text, merged_items):
                    rec["negative_8k"] = True
            if "13D" in form:
                rec["has_13d"] = True
                if not rec["filer_13d"]:
                    rec["filer_13d"] = _extract_13d_filer(src, sym)


def _merge_earnings_intel(rec: dict, intel: Optional[dict]) -> dict:
    """Merge cached or fetched earnings intel into a catalyst record."""
    if not intel:
        return rec
    if intel.get("pead_catalyst"):
        rec["pead_catalyst"] = True
    if intel.get("earnings_beat"):
        rec["earnings_beat"] = True
    if intel.get("eps_surprise_pct") is not None:
        rec["eps_surprise_pct"] = intel["eps_surprise_pct"]
    if intel.get("days_until") is not None:
        rec["days_to_earnings"] = int(intel["days_until"])
    return rec


async def refresh_intraday_catalysts(
    tickers: Optional[List[str]] = None,
    force: bool = False,
) -> dict[str, dict]:
    """
    Refresh 8-K, SC 13D/A, and post-earnings PEAD catalysts with 6h caching.
    Never raises on network/API failures.
    """
    global _efts_last_refresh
    now = datetime.now(timezone.utc)
    norm_tickers = [t.upper().strip() for t in (tickers or []) if t and t.strip()]
    target_set = set(norm_tickers) if norm_tickers else None

    if not force and _efts_last_refresh is not None:
        efts_fresh = (now - _efts_last_refresh).total_seconds() < CACHE_TTL_SECONDS
        tickers_fresh = all(
            (t in _CATALYST_CACHE)
            and (now - _CATALYST_CACHE[t]["fetched_at"]).total_seconds() < CACHE_TTL_SECONDS
            for t in norm_tickers
        )
        if efts_fresh and (not norm_tickers or tickers_fresh):
            if norm_tickers:
                return {t: get_ticker_catalyst(t) for t in norm_tickers}
            return get_all_cached_catalysts()

    records: Dict[str, dict] = {t: _neutral_catalyst(t) for t in norm_tickers}

    start_dt = (now - timedelta(days=EFTS_LOOKBACK_DAYS)).strftime("%Y-%m-%d")
    end_dt = now.strftime("%Y-%m-%d")
    base_params = {
        "forms": "8-K,SC 13D,SC 13D/A",
        "dateRange": "custom",
        "startdt": start_dt,
        "enddt": end_dt,
    }

    if norm_tickers and len(norm_tickers) <= 15:
        params = {**base_params, "q": " OR ".join(f'"{t}"' for t in norm_tickers)}
        data = await _fetch_efts_json(params)
        _apply_efts_hits(data, records, target_set=target_set)
    elif norm_tickers:
        for i in range(0, len(norm_tickers), 15):
            chunk = norm_tickers[i : i + 15]
            params = {**base_params, "q": " OR ".join(f'"{t}"' for t in chunk)}
            data = await _fetch_efts_json(params)
            _apply_efts_hits(data, records, target_set=target_set)
    else:
        data = await _fetch_efts_json(base_params)
        _apply_efts_hits(data, records, target_set=None)

    _efts_last_refresh = now

    # Enrich requested tickers (or discovered tickers) with yfinance PEAD / EPS surprise
    enrich_list: Iterable[str] = norm_tickers if norm_tickers else list(records.keys())
    sem = asyncio.Semaphore(5)

    async def _enrich_one(sym: str) -> None:
        async with sem:
            try:
                intel = await get_post_earnings_status(sym)
                _merge_earnings_intel(records[sym], intel)
            except Exception as exc:
                logger.debug(f"PEAD enrich error {sym}: {exc}")

    if enrich_list:
        await asyncio.gather(*(_enrich_one(sym) for sym in enrich_list))

    for sym, rec in records.items():
        finalized = _finalize_catalyst_record(rec)
        _CATALYST_CACHE[sym] = {"data": finalized, "fetched_at": now}

    if norm_tickers:
        return {t: get_ticker_catalyst(t) for t in norm_tickers}
    return get_all_cached_catalysts()


def get_ticker_catalyst(ticker: str) -> dict:
    """
    O(1) non-blocking cache lookup for intraday catalysts + cached PEAD status.
    Returns default neutral dict if unseen; NEVER hits the network.
    """
    sym = ticker.upper().strip()
    now = datetime.now(timezone.utc)
    cached = _CATALYST_CACHE.get(sym)
    if cached and (now - cached["fetched_at"]).total_seconds() < CACHE_TTL_SECONDS:
        base = dict(cached["data"])
    else:
        base = _neutral_catalyst(sym)

    earnings_intel = get_cached_earnings_intel(sym)
    if earnings_intel:
        _merge_earnings_intel(base, earnings_intel)

    return _finalize_catalyst_record(base)


def get_all_cached_catalysts() -> dict[str, dict]:
    """Return non-expired cached catalyst records keyed by ticker."""
    now = datetime.now(timezone.utc)
    out: dict[str, dict] = {}
    for sym, entry in _CATALYST_CACHE.items():
        if (now - entry["fetched_at"]).total_seconds() < CACHE_TTL_SECONDS:
            out[sym] = get_ticker_catalyst(sym)
    return out
