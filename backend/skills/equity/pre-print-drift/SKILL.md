---
name: pre-print-drift
category: equity
triggers: ["earnings", "pre-print", "drift", "implied move"]
inputs: ["ticker", "days_to_earnings"]
outputs: ["drift_bias", "historical_win_rate"]
required_tools: [moonshot_data, load_skill]
---

# Pre-Print Drift Analysis

## When to use
- When analyzing a ticker within 30 days of its upcoming earnings report.
- When evaluating pre-print momentum or implied move.

## Method
1. Calculate the 21d and 30d drift leading up to earnings.
2. Compare the current pre-print drift to the stock's historical pre-print behavior over the last 4 quarters.
3. Determine if the drift is an over-extension (fade candidate) or genuine accumulation (continuation candidate).

## Output schema
```json
{
  "drift_bias": "bullish",
  "historical_win_rate": 0.75
}
```

## Failure modes
- Using this skill after the earnings print instead of before.
- Ignoring broader market regime when evaluating drift.

## Examples
- "Stock is up 15% in the 21 days before earnings, historically fades this move." → drift_bias: bearish
