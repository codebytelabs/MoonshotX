---
name: options-implied-move
category: equity
triggers: ["implied move", "iv", "options"]
inputs: ["ticker", "straddle_price", "underlying_price"]
outputs: ["implied_move_pct", "historical_realized_move_pct"]
required_tools: [moonshot_data, load_skill]
---

# Options Implied Move

## When to use
- To determine the market's expected price movement for an upcoming catalyst (e.g., earnings).
- When assessing whether options are relatively cheap or expensive.

## Method
1. Obtain the price of the nearest expiration at-the-money straddle.
2. Calculate the implied move percentage: `(Straddle Price / Underlying Price) * 100`.
3. Compare the implied move to the historical realized moves for the past 4-8 quarters.

## Output schema
```json
{
  "implied_move_pct": 8.5,
  "historical_realized_move_pct": 6.2
}
```

## Failure modes
- Calculating implied move using illiquid options or wide bid-ask spreads.
- Failing to adjust for dividends or hard-to-borrow fees.

## Examples
- "The ATM straddle implies an 8.5% move for earnings, which is elevated compared to the 6.2% historical average realized move."
