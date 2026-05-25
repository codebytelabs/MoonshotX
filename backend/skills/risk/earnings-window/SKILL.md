---
name: earnings-window
category: risk
triggers: ["earnings window", "blackout"]
inputs: ["ticker", "earnings_date"]
outputs: ["in_blackout", "recommended_action"]
required_tools: [moonshot_data, load_skill]
---

# Earnings Window Risk

## When to use
- When considering a new position in a stock with upcoming earnings.
- When managing an open position heading into earnings.

## Method
1. Determine the days until the next earnings report.
2. Define the blackout window (typically 3-5 days prior to earnings).
3. If inside the blackout window, recommend reducing exposure or avoiding new entries to mitigate gap risk.
4. If holding through earnings, ensure position size is adjusted for the implied move.

## Output schema
```json
{
  "in_blackout": true,
  "recommended_action": "Reduce position size by 50% before market close."
}
```

## Failure modes
- Using unconfirmed or estimated earnings dates.
- Applying a uniform blackout window without considering the stock's historical volatility.

## Examples
- "Earnings are in 2 days. Entering blackout window; recommend cutting position to core size."
