---
name: market-internals
category: equity
triggers: ["tick", "trin", "internals"]
inputs: ["nyse_tick", "nyse_trin", "nyse_nyad"]
outputs: ["internal_bias", "trend_strength"]
required_tools: [moonshot_data, load_skill]
---

# Market Internals

## When to use
- To gauge intraday or short-term buying/selling pressure.
- When evaluating the strength of an intraday trend or identifying potential reversals.

## Method
1. Read NYSE TICK extremes (e.g., readings > +1000 or < -1000).
2. Evaluate TRIN (Arms Index) for overbought (< 0.5) or oversold (> 2.0) conditions.
3. Observe the NYAD (Advance-Decline) cumulative line slope.
4. Synthesize these inputs to determine the short-term internal bias.

## Output schema
```json
{
  "internal_bias": "bearish",
  "trend_strength": "strong"
}
```

## Failure modes
- Overreacting to single TICK readings without considering the broader trend.
- Failing to smooth TRIN over multiple periods to filter out noise.

## Examples
- "Consistent TICK readings below -1000 and TRIN > 2.0 confirm strong, broad-based selling pressure."
