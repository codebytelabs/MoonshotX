"""Morning Intelligence Brief — runs T-20 minutes before market open.

Gathers overnight global market data, news, and macro signals, then sends
everything to a single LLM call to produce a structured pre-session briefing.

The brief answers:
  - What happened overnight? (futures, international markets, news)
  - What is the macro backdrop? (geopolitics, supply chain, earnings, rates)
  - What sectors / themes are hot or risky today?
  - Which tickers from our watchlist are most likely to move?
  - What trading stance should we take this session?

Output feeds directly into the batch pipeline to bias candidate ranking.
"""
import asyncio
import logging
from datetime import datetime, timezone

import yfinance as yf

logger = logging.getLogger("moonshotx.morning_brief")


def normalize_pick_tickers(picks: list | None) -> list[str]:
    """Normalize brief pick entries to uppercase ticker strings.

    Accepts plain strings or dicts with ``ticker`` or ``symbol`` keys.
    """
    if not picks:
        return []
    tickers: list[str] = []
    for item in picks:
        if isinstance(item, str):
            ticker = item.strip()
        elif isinstance(item, dict):
            ticker = (item.get("ticker") or item.get("symbol") or "").strip()
        else:
            continue
        if ticker:
            tickers.append(ticker.upper())
    return tickers


def picks_to_set(picks: list | None) -> set[str]:
    """Normalize a brief pick list to a set of uppercase ticker strings."""
    return set(normalize_pick_tickers(picks))


def _collapse_stance_prose(norm: str) -> str:
    """Collapse long or punctuated trading_stance prose into a canonical short token."""
    if any(k in norm for k in ("sit_out", "stand_down", "stay_out")):
        return "sit_out"
    if any(k in norm for k in ("cautiously_bullish", "modestly_bullish")):
        return "cautiously_bullish"
    if "cautiously_bearish" in norm:
        return "cautiously_bearish"
    if "cautiously_neutral" in norm:
        return "cautiously_neutral"
    if any(k in norm for k in ("defensive", "selective", "cautious")):
        return "defensive"
    if any(k in norm for k in ("bullish", "risk_on", "aggressive")):
        return "bullish"
    if any(k in norm for k in ("bearish", "risk_off")):
        return "bearish"
    return "neutral"


def _is_prose_stance(norm: str) -> bool:
    return len(norm) > 28 or any(ch in norm for ch in (",", ".", ";"))


def normalize_trading_stance(raw) -> tuple[str, dict | None]:
    """Normalize trading_stance from dict/str/other into (stance_str, detail_dict_or_none)."""
    if isinstance(raw, dict):
        candidate = None
        for key in ("stance", "bias", "mode", "value"):
            val = raw.get(key)
            if isinstance(val, str) and val.strip():
                candidate = val
                break
        if candidate is None:
            return "neutral", raw
        norm = candidate.strip().lower().replace(" ", "_").replace("-", "_") or "neutral"
        if _is_prose_stance(norm):
            return _collapse_stance_prose(norm), raw
        return norm, raw
    if isinstance(raw, str):
        raw_clean = raw.strip()
        norm = raw_clean.lower().replace(" ", "_").replace("-", "_") or "neutral"
        if _is_prose_stance(norm):
            return _collapse_stance_prose(norm), {"raw_stance": raw_clean}
        return norm, None
    return "neutral", None


def normalize_brief_doc(doc: dict | None) -> dict | None:
    """Normalize a morning brief document in a shallow copy, healing dict/prose trading_stance."""
    if doc is None or not isinstance(doc, dict):
        return doc
    out = dict(doc)
    stance, detail = normalize_trading_stance(out.get("trading_stance"))
    out["trading_stance"] = stance
    if detail is not None and not isinstance(out.get("stance_detail"), dict):
        out["stance_detail"] = detail
    return out


# ── Symbols to track overnight ────────────────────────────────────────────────
US_FUTURES = {
    "ES=F":  "S&P 500 futures",
    "NQ=F":  "NASDAQ futures",
    "YM=F":  "Dow futures",
    "RTY=F": "Russell 2000 futures",
}
INTL_INDICES = {
    "^N225":  "Nikkei 225 (Japan)",
    "^HSI":   "Hang Seng (Hong Kong)",
    "^GDAXI": "DAX (Germany)",
    "^FTSE":  "FTSE 100 (UK)",
    "^AXJO":  "ASX 200 (Australia)",
}
MACRO_INDICATORS = {
    "^VIX":     "VIX (fear index)",
    "GC=F":     "Gold futures",
    "CL=F":     "Crude oil futures",
    "DX-Y.NYB": "US Dollar index (DXY)",
    "^TNX":     "10-yr Treasury yield",
}
NEWS_TICKERS = ["SPY", "QQQ", "^VIX"]     # pull headlines from these
MAX_HEADLINES = 10                          # headlines per ticker (deduplicated)
_NEWS_RSS_URLS = [
    "https://feeds.finance.yahoo.com/rss/2.0/headline?s=SPY,QQQ,^VIX&region=US&lang=en-US",
    "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114",
]


# ── Data gathering ────────────────────────────────────────────────────────────

def _fetch_price(symbol: str) -> dict | None:
    """Synchronous yfinance price fetch (run in thread)."""
    try:
        info = yf.Ticker(symbol).fast_info
        price = float(info.last_price)
        prev  = float(info.previous_close)
        chg   = round((price - prev) / prev * 100, 2) if prev else 0.0
        return {"symbol": symbol, "price": round(price, 2), "chg_pct": chg}
    except Exception:
        return None


def _fetch_rss_headlines(limit: int = 16) -> list[str]:
    """Fallback RSS headline fetch (Yahoo Finance + CNBC market news) using stdlib only."""
    import urllib.request
    import xml.etree.ElementTree as ET

    seen: set[str] = set()
    titles: list[str] = []
    for url in _NEWS_RSS_URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                root = ET.fromstring(resp.read())
            for el in root.findall(".//item/title"):
                title = (el.text or "").strip()
                if title and title not in seen:
                    seen.add(title)
                    titles.append(title)
                    if len(titles) >= limit:
                        return titles
        except Exception:
            continue
    return titles


def _fetch_news(symbols: list[str]) -> list[str]:
    """Pull recent deduplicated headlines from yfinance with RSS fallback."""
    seen   = set()
    result = []
    for sym in symbols:
        try:
            items = yf.Ticker(sym).news or []
            for item in items[:MAX_HEADLINES]:
                title = (
                    item.get("content", {}).get("title")
                    or item.get("title", "")
                )
                if title and title not in seen:
                    seen.add(title)
                    result.append(title)
        except Exception:
            pass
    if len(result) < 5:
        for title in _fetch_rss_headlines(limit=16):
            if title not in seen:
                seen.add(title)
                result.append(title)
    return result[:20]   # cap total headlines


async def gather_overnight_intel(data_broker) -> dict:
    """Fetch all overnight data concurrently. Returns structured intel dict."""
    all_symbols = {**US_FUTURES, **INTL_INDICES, **MACRO_INDICATORS}

    # Fetch prices concurrently
    price_tasks = [
        asyncio.to_thread(_fetch_price, sym) for sym in all_symbols
    ]
    news_task   = asyncio.to_thread(_fetch_news, NEWS_TICKERS)
    movers_task = data_broker.get_top_movers(top=20)

    results, headlines, top_movers = await asyncio.gather(
        asyncio.gather(*price_tasks),
        news_task,
        movers_task,
        return_exceptions=True,
    )

    # Organise into buckets
    futures_data = {}
    intl_data    = {}
    macro_data   = {}

    if isinstance(results, (list, tuple)):
        for item in results:
            if not item:
                continue
            sym = item["symbol"]
            entry = {"price": item["price"], "chg_pct": item["chg_pct"]}
            if sym in US_FUTURES:
                futures_data[f"{sym} ({US_FUTURES[sym]})"] = entry
            elif sym in INTL_INDICES:
                intl_data[f"{sym} ({INTL_INDICES[sym]})"] = entry
            elif sym in MACRO_INDICATORS:
                macro_data[f"{sym} ({MACRO_INDICATORS[sym]})"] = entry

    sec_catalysts: list[dict] = []
    try:
        from trading.catalysts import get_all_cached_catalysts
        raw_cats = get_all_cached_catalysts()
        if isinstance(raw_cats, dict):
            sec_catalysts = [
                {"ticker": k, **v} if isinstance(v, dict) else {"ticker": str(k)}
                for k, v in raw_cats.items()
            ]
        elif isinstance(raw_cats, list):
            sec_catalysts = [c for c in raw_cats if isinstance(c, dict)]
    except Exception:
        sec_catalysts = []

    social_buzz: list[dict] = []
    try:
        from trading.buzz import get_top_buzz_tickers
        top_buzz = get_top_buzz_tickers(8)
        if isinstance(top_buzz, list):
            social_buzz = [b for b in top_buzz if isinstance(b, dict)]
    except Exception:
        social_buzz = []

    return {
        "us_futures":      futures_data,
        "intl_indices":    intl_data,
        "macro_indicators": macro_data,
        "headlines":       headlines if isinstance(headlines, list) else [],
        "pre_market_movers": top_movers if isinstance(top_movers, list) else [],
        "sec_catalysts":   sec_catalysts,
        "social_buzz":     social_buzz,
        "fetched_at":      datetime.now(timezone.utc).isoformat(),
    }


def _format_sec_catalysts(raw_catalysts) -> str:
    """Format cached SEC 8-K / 13D / PEAD catalyst records concisely for prompts."""
    items: list[dict] = []
    if isinstance(raw_catalysts, dict):
        items = [
            {"ticker": k, **v} if isinstance(v, dict) else {"ticker": str(k)}
            for k, v in raw_catalysts.items()
        ]
    elif isinstance(raw_catalysts, list):
        items = [c for c in raw_catalysts if isinstance(c, dict)]

    lines: list[str] = []
    for item in items[:10]:
        sym = str(item.get("ticker") or item.get("symbol") or "").strip().upper()
        if not sym:
            continue
        tags: list[str] = []
        if item.get("has_8k"):
            tags.append("neg-8K" if item.get("negative_8k") else "8-K")
        if item.get("has_13d"):
            tags.append("13D")
        if item.get("pead_catalyst") or item.get("has_pead"):
            tags.append("PEAD")
        for extra in (item.get("catalyst_tags") or []):
            if str(extra) not in tags:
                tags.append(str(extra))
        tag_str = ",".join(tags) if tags else "FILING"
        summary = (
            item.get("headline")
            or item.get("summary")
            or item.get("title")
            or item.get("description")
            or ""
        )
        summary = str(summary).strip()
        lines.append(f"  • {sym} [{tag_str}]" + (f": {summary[:120]}" if summary else ""))
    return "\n".join(lines) if lines else "  No cached SEC catalysts"


def _format_social_buzz(raw_buzz) -> str:
    """Format top social buzz movers concisely for prompts."""
    if not isinstance(raw_buzz, list) or not raw_buzz:
        return "  No cached social buzz data"
    lines: list[str] = []
    for item in raw_buzz[:8]:
        if not isinstance(item, dict):
            continue
        sym = str(item.get("ticker") or item.get("symbol") or "").strip().upper()
        if not sym:
            continue
        z = float(item.get("buzz_z", 0.0) or 0.0)
        mentions = int(item.get("mentions", 0) or 0)
        rank = item.get("rank")
        tag = str(item.get("buzz_tag") or "quiet")
        rank_str = f"#{rank}" if rank is not None else "-"
        lines.append(f"  • {sym}: z={z:+.2f} | mentions={mentions} | rank={rank_str} | {tag}")
    return "\n".join(lines) if lines else "  No cached social buzz data"


# ── LLM analysis ──────────────────────────────────────────────────────────────

def _build_brief_prompt(intel: dict, regime_data: dict, watchlist: list[str]) -> str:
    """Build the user prompt for the morning brief LLM call."""

    def fmt_table(data: dict) -> str:
        lines = []
        for name, vals in data.items():
            chg = vals.get("chg_pct", 0)
            arrow = "▲" if chg > 0 else ("▼" if chg < 0 else "─")
            lines.append(f"  {arrow} {name}: {vals.get('price')!s:>10}  ({chg:+.2f}%)")
        return "\n".join(lines) if lines else "  N/A"

    futures_str  = fmt_table(intel.get("us_futures", {}))
    intl_str     = fmt_table(intel.get("intl_indices", {}))
    macro_str    = fmt_table(intel.get("macro_indicators", {}))
    headlines    = intel.get("headlines", [])
    movers       = intel.get("pre_market_movers", [])[:10]
    current_reg  = regime_data.get("regime", "neutral")
    vix          = regime_data.get("vix", "N/A")
    fg           = regime_data.get("fear_greed_index", "N/A")

    news_block = "\n".join(f"  • {h}" for h in headlines[:12]) if headlines else "  No headlines available"
    movers_block = ", ".join(movers[:10]) if movers else "N/A"
    watchlist_str = ", ".join(watchlist[:30]) if watchlist else "N/A"
    sec_block = _format_sec_catalysts(intel.get("sec_catalysts", []))
    buzz_block = _format_social_buzz(intel.get("social_buzz", []))

    return f"""You are the pre-market intelligence analyst for MoonshotX, an intraday momentum trading bot.
Market opens in ~15 minutes. Produce a crisp morning brief from the data below.

=== CURRENT REGIME ===
Regime: {current_reg}  |  VIX: {vix}  |  Fear & Greed: {fg}

=== US FUTURES (overnight) ===
{futures_str}

=== INTERNATIONAL MARKETS (overnight) ===
{intl_str}

=== MACRO INDICATORS ===
{macro_str}

=== PRE-MARKET TOP MOVERS ===
{movers_block}

=== OVERNIGHT NEWS HEADLINES ===
{news_block}

=== SEC CATALYSTS (8-K / 13D / PEAD) ===
{sec_block}

=== SOCIAL BUZZ VELOCITY ===
{buzz_block}

=== OUR WATCHLIST (evaluate these for today) ===
{watchlist_str}

Analyze everything above and respond ONLY with this JSON (no other text):
{{
  "expected_regime": "bull" | "neutral" | "fear" | "choppy" | "bear_mode",
  "trading_stance": "aggressive" | "normal" | "cautious" | "sit_out",
  "session_sentiment": "brief 1-sentence overall market mood",
  "hot_sectors": ["sector1", "sector2"],
  "avoid_sectors": ["sector3"],
  "key_themes": ["theme1 (e.g. tariff escalation)", "theme2"],
  "macro_risks": ["risk1", "risk2"],
  "top_picks": [
    {{"symbol": "TICK", "thesis": "1-sentence why it moves today", "confidence": 0.0-1.0}},
    {{"symbol": "TICK2", "thesis": "...", "confidence": 0.0-1.0}}
  ],
  "avoid_picks": ["SYM1", "SYM2"],
  "brief_summary": "2-3 sentence executive summary of what to expect today"
}}"""


async def run_morning_brief(
    data_broker,
    swarm_engine,
    preset_loader,
    regime_data: dict,
    watchlist: list[str],
) -> dict:
    """
    Run full morning brief: gather overnight data → parallel Swarm tasks → structured intel.
    Returns the brief dict (also logged). Falls back to empty dict on any failure.
    """
    logger.info("[MORNING BRIEF] Gathering overnight intel...")
    try:
        intel = await gather_overnight_intel(data_broker)
    except Exception as e:
        logger.error(f"[MORNING BRIEF] Data gather failed: {e}")
        return {}

    # Log market snapshot
    for label, bucket in [
        ("Futures",  intel.get("us_futures", {})),
        ("Intl",     intel.get("intl_indices", {})),
        ("Macro",    intel.get("macro_indicators", {})),
    ]:
        for name, vals in bucket.items():
            chg = vals.get("chg_pct", 0)
            logger.info(f"[MORNING BRIEF] {label}: {name} {chg:+.2f}%")

    logger.info(
        f"[MORNING BRIEF] Headlines: {len(intel.get('headlines', []))} | "
        f"Pre-market movers: {len(intel.get('pre_market_movers', []))} | "
        f"SEC catalysts: {len(intel.get('sec_catalysts', []))} | "
        f"Social buzz: {len(intel.get('social_buzz', []))}"
    )

    # Prepare inputs for SwarmEngine
    def fmt_table(data: dict) -> str:
        lines = []
        for name, vals in data.items():
            chg = vals.get("chg_pct", 0)
            arrow = "▲" if chg > 0 else ("▼" if chg < 0 else "─")
            lines.append(f"  {arrow} {name}: {vals.get('price')!s:>10}  ({chg:+.2f}%)")
        return "\n".join(lines) if lines else "  N/A"

    macro_data = fmt_table({**intel.get("macro_indicators", {}), **intel.get("intl_indices", {})})
    futures_data = fmt_table(intel.get("us_futures", {}))
    movers = intel.get("pre_market_movers", [])[:10]
    movers_data = ", ".join(movers) if movers else "N/A"
    headlines = intel.get("headlines", [])
    headlines_data = "\n".join(f"  • {h}" for h in headlines[:12]) if headlines else "None"
    watchlist_data = ", ".join(watchlist[:30]) if watchlist else "None"
    current_reg = regime_data.get("regime", "neutral")
    vix = regime_data.get("vix", "N/A")
    fg = regime_data.get("fear_greed_index", "N/A")

    inputs = {
        "macro_data": macro_data,
        "futures_data": futures_data,
        "movers_data": movers_data,
        "headlines_data": headlines_data,
        "sec_catalysts_data": _format_sec_catalysts(intel.get("sec_catalysts", [])),
        "social_buzz_data": _format_social_buzz(intel.get("social_buzz", [])),
        "watchlist_data": watchlist_data,
        "regime": f"Regime: {current_reg} | VIX: {vix} | Fear&Greed: {fg}",
    }

    preset = preset_loader._presets.get("morning_brief_synth")
    if not preset:
        logger.error("[MORNING BRIEF] 'morning_brief_synth' preset not found!")
        return {"raw_intel": intel}

    try:
        import os
        from agent.providers import OpenRouterChatLLM
        from swarm.engine import SwarmEngine
        
        mb_model = os.environ.get("MORNING_BRIEF_MODEL", "moonshotai/kimi-k3.1-pro")
        mb_fallback = os.environ.get("Openrouter_Research_Primary_Model", "minimax/minimax-m4")
        logger.info(f"[MORNING BRIEF] Using model: {mb_model} (fallback={mb_fallback})")
        mb_chat = OpenRouterChatLLM(
            api_key=os.environ.get("OPENROUTER_API_KEY", ""),
            model=mb_model,
            fallback_model=mb_fallback,
        )
        mb_engine = SwarmEngine(
            chat=mb_chat,
            registry=swarm_engine._registry,
            skill_loader=swarm_engine._skills,
            base_trace_dir=swarm_engine._base_trace_dir
        )
        raw_brief_text = await mb_engine.run(preset=preset, inputs=inputs)
        import json
        import re
        m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw_brief_text, re.DOTALL)
        if m:
            brief = json.loads(m.group(1))
        else:
            brief = json.loads(raw_brief_text)
    except Exception as e:
        logger.error(f"[MORNING BRIEF] Swarm engine or JSON parse failed: {e}")
        return {"raw_intel": intel}

    if not brief:
        logger.warning("[MORNING BRIEF] Swarm returned empty response")
        return {"raw_intel": intel}

    brief["raw_intel"]  = intel
    brief["created_at"] = datetime.now(timezone.utc).isoformat()
    brief = normalize_brief_doc(brief) or brief

    # Log the summary
    stance  = brief.get("trading_stance", "?")
    regime  = brief.get("expected_regime", "?")
    summary = brief.get("brief_summary", "")
    themes  = brief.get("key_themes", [])
    hot     = brief.get("hot_sectors", [])
    picks   = normalize_pick_tickers(brief.get("top_picks", []))

    logger.info(f"[MORNING BRIEF] ═══════════════════════════════════════")
    logger.info(f"[MORNING BRIEF] Stance={stance}  Regime={regime}")
    logger.info(f"[MORNING BRIEF] Themes: {themes}")
    logger.info(f"[MORNING BRIEF] Hot sectors: {hot}")
    logger.info(f"[MORNING BRIEF] Top picks: {picks}")
    logger.info(f"[MORNING BRIEF] Summary: {summary}")
    logger.info(f"[MORNING BRIEF] ═══════════════════════════════════════")

    return brief
