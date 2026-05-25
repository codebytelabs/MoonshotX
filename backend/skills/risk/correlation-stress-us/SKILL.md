---
name: correlation-stress-us
category: risk
triggers: ["concentration", "correlation", "sector"]
inputs: ["portfolio_holdings"]
outputs: ["correlation_risk", "concentration_warnings"]
required_tools: [moonshot_data, load_skill]
---

# Correlation Stress (US)

## When to use
- When evaluating a portfolio or a set of trade ideas for hidden concentration risk.
- To prevent taking on too much beta exposure to a single sector or factor.

## Method
1. Analyze the sector breakdown of the current holdings/ideas.
2. Calculate the pairwise correlation of the top holdings over a 60-day window.
3. Identify if the portfolio is overly concentrated in highly correlated assets.
4. Issue warnings if concentration exceeds safe thresholds (e.g., > 30% in one sector).

## Output schema
```json
{
  "correlation_risk": "high",
  "concentration_warnings": ["Tech sector exposure exceeds 40%"]
}
```

## Failure modes
- Ignoring cross-sector correlations (e.g., Semiconductors and Software behaving similarly).
- Failing to adjust for beta (e.g., 20% in high-beta tech is riskier than 20% in utilities).

## Examples
- "High correlation risk detected: AAPL, MSFT, and NVDA make up 45% of the book, increasing vulnerability to a Nasdaq drawdown."
