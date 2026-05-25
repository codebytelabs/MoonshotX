---
name: regime-stress-us
category: risk
triggers: ["regime", "fear", "choppy", "exposure"]
inputs: ["vix", "spy_price", "spy_sma_200"]
outputs: ["market_regime", "recommended_exposure_pct"]
required_tools: [moonshot_data, load_skill]
---

# Regime Stress (US)

## When to use
- To identify the current overarching market regime (e.g., Bull Volatile, Bear Choppy).
- When determining appropriate total portfolio exposure.

## Method
1. Evaluate SPY price relative to its 200-SMA.
2. Check the VIX level (e.g., < 15 is quiet, 15-20 is normal, > 20 is stressed).
3. Combine price trend and volatility to classify the regime.
4. Output a recommended exposure level (e.g., 100% for Bull Quiet, 50% for Bear Volatile).

## Output schema
```json
{
  "market_regime": "bull_volatile",
  "recommended_exposure_pct": 75
}
```

## Failure modes
- Reacting too quickly to one-day VIX spikes without trend confirmation.
- Assuming high VIX always means a bear market (can occur in fast bull markets).

## Examples
- "SPY is above 200-SMA but VIX is at 22, indicating a Bull Volatile regime; capping exposure at 75%."
