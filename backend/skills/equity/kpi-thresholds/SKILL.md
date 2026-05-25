---
name: kpi-thresholds
category: equity
triggers: ["kpi threshold", "earnings preview", "guidance"]
inputs: ["ticker", "consensus_estimates"]
outputs: ["bull_threshold", "bear_threshold"]
required_tools: [moonshot_data, load_skill]
---

# KPI Thresholds

## When to use
- To establish the exact metrics a company must beat to satisfy the market during an earnings print.
- When generating Section F card structures.

## Method
1. Identify the 2-3 key performance indicators (KPIs) that historically drive the stock's post-earnings reaction.
2. Determine the consensus estimate for each KPI.
3. Set a bull threshold (whisper number/upside target) and a bear threshold (downside risk level).

## Output schema
```json
{
  "bull_threshold": "Revenue > $12B",
  "bear_threshold": "Revenue < $11.5B"
}
```

## Failure modes
- Relying on outdated consensus figures.
- Selecting irrelevant KPIs that the market no longer cares about.

## Examples
- "To rally, AAPL needs Services revenue > $24B and gross margin > 46.5%."
