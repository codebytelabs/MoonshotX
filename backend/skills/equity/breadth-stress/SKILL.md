---
name: breadth-stress
category: equity
triggers: ["breadth", "advance decline", "market internals"]
inputs: ["sp500_constituents"]
outputs: ["percent_above_200sma", "advance_decline_line"]
required_tools: [moonshot_data, load_skill]
---

# Breadth Stress Analysis

## When to use
- To evaluate the underlying strength or weakness of the broader market.
- When attempting to identify divergences between price indices and market breadth.

## Method
1. Calculate the percentage of S&P 500 stocks trading above their 200-day simple moving average (SMA).
2. Analyze the Advance/Decline (A/D) line trend over the past 30 days.
3. Identify divergences (e.g., SPY making new highs while breadth deteriorates).

## Output schema
```json
{
  "percent_above_200sma": 65.4,
  "advance_decline_line": "trending_higher"
}
```

## Failure modes
- Using breadth indicators in isolation without considering price action.
- Ignoring capitalization weighting when comparing equal-weight breadth to cap-weighted indices.

## Examples
- "Only 45% of S&P 500 stocks are above their 200-SMA despite SPY making new highs, signaling a negative breadth divergence."
