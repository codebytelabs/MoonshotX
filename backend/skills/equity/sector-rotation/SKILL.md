---
name: sector-rotation
category: equity
triggers: ["sector rotation", "etf", "200 sma"]
inputs: ["sector_etfs"]
outputs: ["leading_sectors", "lagging_sectors"]
required_tools: [moonshot_data, load_skill]
---

# Sector Rotation Analysis

## When to use
- To identify which sectors are currently leading or lagging the broader market.
- When determining the prevailing market regime based on sector performance.

## Method
1. Analyze major sector ETFs (XLK, XLF, XLE, etc.).
2. Evaluate price relative to the 200-SMA for each ETF.
3. Calculate Relative Strength (RS) scoring against the S&P 500 (SPY).
4. Categorize sectors into leading, weakening, lagging, and improving quadrants.

## Output schema
```json
{
  "leading_sectors": ["XLK", "XLC"],
  "lagging_sectors": ["XLU", "XLP"]
}
```

## Failure modes
- Using short-term noise instead of sustained trends for rotation analysis.
- Ignoring dividend yields when evaluating defensive sectors (XLU, XLP).

## Examples
- "XLK and XLC are showing strong relative strength and hold above their 200-SMA, indicating a risk-on rotation."
