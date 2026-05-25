---
name: multi-factor-us
category: strategy
triggers: ["multi-factor", "composite", "factor"]
inputs: ["ticker", "technical_score", "regime_score", "sector_score", "earnings_score", "options_score"]
outputs: ["composite_score", "verdict"]
required_tools: [moonshot_data, load_skill]
---

# Multi-Factor Scoring (US)

## When to use
- When generating a final conviction score for a trade idea.
- To combine multiple disparate signals into a single composite metric.

## Method
1. Gather scores from 5 distinct factors:
   - Technical Analysis (40% weight)
   - Market Regime (20% weight)
   - Sector Relative Strength (15% weight)
   - Earnings/Fundamentals (15% weight)
   - Options Implied Move/Sentiment (10% weight)
2. Calculate the weighted composite score (0-100 scale).
3. Determine the final verdict based on the composite score (e.g., > 75 = High Conviction Long).

## Output schema
```json
{
  "composite_score": 82.5,
  "verdict": "High Conviction Long"
}
```

## Failure modes
- Assigning equal weights to all factors, ignoring the predefined weighting scheme.
- Generating a score when key factor data (like earnings) is missing.

## Examples
- "With strong technicals and a favorable regime, but mixed sector RS, the composite score is 71, supporting a standard size long."
