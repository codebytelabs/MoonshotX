---
name: anti-hallucination
category: equity
triggers: ["current price", "consensus", "missing data", "estimate", "sentiment", "confidence"]
inputs: ["claim", "source_count"]
outputs: ["passed", "violations", "rewritten_text"]
required_tools: [moonshot_data]
---

# Anti-Hallucination Discipline

## When to use
- BEFORE issuing any LLM verdict that includes a numeric figure or a current price.
- BEFORE writing any agent rationale that uses subjective adjectives.

## Method
1. **3-source price rule.** Every current-price reference must come from at least 2 of: `alpaca_snapshot`, `yfinance_price`, `polygon_price`. Disagreement >2% → flag `⚠️ uncertain`.
2. **Citation requirement.** Any non-numeric claim attributed to a primary source must include `{source, url, accessed_at}`. Otherwise drop the claim.
3. **Adjusted-vs-as-reported.** When citing a non-GAAP metric, list every add-back. Flag any that recur every quarter (especially SBC).
4. **Banned phrases.** Reject your own draft if it contains:
   - "sentiment 73%" / "confidence 82%" (no defined definition)
   - "extremely bullish" / "very strong" (no measurable definition)
   - "retail bias" / "institutional bias" (unmeasurable)
   - "NM" / "Not Meaningful" as a default — write the actual reason.
5. **Terminology.** Use exactly these labels:
   - `Missing Data` — number not found after good-faith search.
   - `Not Disclosed` — company chose not to disclose.
   - `⚠️ Est.` — derived figure or aggregator-sourced.

## Output schema
```json
{
  "passed": false,
  "violations": ["fabricated_metric:sentiment_73", "single_source_price"],
  "rewritten_text": "..."
}
```

## Failure modes
- An agent may comply once but drift in long sessions. Re-inject this skill on every cycle.
- 3-source rule fails after-hours when secondary sources lag. Use 2-of-3 with explicit `⚠️ Est.` flag.

## Examples
- "AAPL current price $232.41 (Alpaca, Yahoo, Polygon agree within 0.05%)" → PASS.
- "Strong bullish move, sentiment 78%" → VIOLATIONS: fabricated_metric:sentiment, vague_adjective:strong_bullish.
