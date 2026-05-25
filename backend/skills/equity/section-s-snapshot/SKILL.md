---
name: section-s-snapshot
category: equity
triggers: ["snapshot", "scenario", "trade bias"]
inputs: ["ticker", "technical_setup", "fundamental_setup"]
outputs: ["trade_bias", "facts", "scenario_ladder"]
required_tools: [moonshot_data, load_skill]
---

# Section S Snapshot

## When to use
- To generate a high-level summary of a stock's current setup.
- When synthesizing technicals and fundamentals into a single trade bias.

## Method
1. Gather 3 objective facts about the stock's current state (e.g., price relative to 200-SMA, upcoming catalyst, relative strength).
2. Formulate a Scenario Ladder with Bull, Base, and Bear probabilities.
3. Distill the analysis into a single-sentence Trade Bias.

## Output schema
```json
{
  "trade_bias": "Lean bullish above 200-SMA targeting prior highs.",
  "facts": ["Price is > 200-SMA", "Earnings in 5 days"],
  "scenario_ladder": {"bull": 0.3, "base": 0.5, "bear": 0.2}
}
```

## Failure modes
- Providing ambiguous trade biases ("could go up or down").
- Probabilities in the scenario ladder not summing to 1.0.

## Examples
- "Trade Bias: Cautious long targeting gap fill, with a tight stop below recent swing low."
