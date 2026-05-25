# Chat Prompt Template — Quarterly Analysis

> **How to use this file:** When you start a new chat for a ticker (or open this quarter's session in an existing per-ticker chat), copy the template below into the chat as your first message. Replace the placeholders in `{curly braces}` with the actual ticker, quarter, and filings you're attaching. Do not modify the framework instructions — they live in the project instructions and will apply automatically.

---

## When to use this template

Use it for **every quarterly print** of a ticker you track. The framework is built around one chat per ticker, with a rolling 4-quarter context. Do not start a new chat each quarter for the same ticker — return to the existing one and add a fresh "first message" for the new print.

If this is the **first time** you're analyzing this ticker, paste the full template. If this is a **subsequent quarter** in an existing chat, paste only the "Quarter to analyze" block — the prior context carries forward.

---

## Template (copy below this line)

```
Run a quarterly analysis on {TICKER} per the v7 framework in the project instructions.

Quarter to analyze: {Q[X] FY[YY]} — calendar {QX 20YY}
Earnings date: {YYYY-MM-DD} ({BMO / AMC / intraday ET})
Today's date: {YYYY-MM-DD}

Filings I'm attaching (or referencing by URL):
- Press release: {URL or attached}
- Investor deck: {URL or attached}
- 10-Q: {URL or "not yet filed — note in self-check and proceed with press release + deck"}
- Earnings call transcript: {URL or "not yet available — note in self-check"}
- Any IR letters or 8-K exhibits: {URL or "none"}

Stock price source for Section C: please web-search the latest close and confirm gap to today is ≤5 trading days. Cross-check against a second source.

Consensus source preference: {FactSet / Bloomberg / Visible Alpha / aggregator name} — please cite source, pull date, and analyst count for any consensus figure.

Short interest: {paste FINRA settlement-date snapshot OR Fintel paste OR "use FINRA primary, flag staleness if >2 weeks"}

Special notes for this quarter:
- {Anything material that's specific to this print — guidance reset, restatement risk, M&A in flight, executive change, regulatory action, etc.}
- {If there's a sector-specific Step 3 row to include, name it: e.g., "Add Rule of 40 row for Section C — high-growth software story"}
- {If you want a specific peer comp run, name the peers: e.g., "Peer comp against ORCL, IBM, NOW for valuation only"}

Run all 4 sections (A, B, C, D), the Pre-Publication Self-Check before A, and the Final Verification block at the end. If the Stop & Ask trigger fires, halt and ask before publishing.
```

---

## Notes on the placeholders

**`{TICKER}`** — Just the ticker symbol (e.g., `AAPL`, `MRVL`, `APLD`). No company name needed; Claude will pull it.

**`{Q[X] FY[YY]}`** — Use the company's fiscal labeling (e.g., `Q1 FY26` for Apple's first fiscal quarter of 2026). For foreign issuers or fiscal-year-shifted companies, **always** add the calendar quarter alongside (e.g., `FQ2 FY26 = calendar Q4 2025`). The framework requires this.

**Earnings date and timing** — `BMO` (before market open), `AMC` (after market close), or specific time (`08:30 ET`). Verify from press release or 8-K, not just aggregators. TipRanks "Confirmed" beats Investing.com "Estimated."

**Filings** — Attach what you have. If the 10-Q hasn't been filed yet (common — usually 4-6 weeks lag), note that in the prompt. The framework will mark FCF and certain balance sheet items Missing Data or fetched-from-press-release accordingly. The Stop & Ask trigger may fire if FCF is a headline metric and not yet available — at which point you choose whether to (a) publish without FCF, (b) wait for the 10-Q, or (c) accept an estimate with explicit derivation.

**Consensus source preference** — If you have a Bloomberg or FactSet seat, name it. If you're using a free aggregator, say so. The framework will flag aggregator-sourced consensus as `⚠️ Est.` per the citation rules.

**Short interest** — If you have a Fintel.io snapshot, paste it directly into the chat (the framework treats Fintel paste as primary-grade). Otherwise the framework defaults to FINRA bi-monthly with staleness flagging.

**Special notes** — This is where you flag anything the framework can't infer from the filing alone. Examples:

- *"Guidance was cut last quarter — pay attention to whether new guidance is reset or maintained."*
- *"Customer concentration is a known issue — make sure top-3 customers appears in Section D cons if disclosed."*
- *"Stock has run +60% YTD — please surface short interest and 52-week range prominently in Section C."*
- *"Watch for prior-quarter restatement — analysts have been calling out discrepancies."*

---

## Example — filled-in template

Here's what the template looks like with real values for a hypothetical Marvell Q1 FY27 analysis:

```
Run a quarterly analysis on MRVL per the v7 framework in the project instructions.

Quarter to analyze: Q1 FY27 — calendar Q1 2026
Earnings date: 2026-05-28 (AMC)
Today's date: 2026-05-29

Filings I'm attaching (or referencing by URL):
- Press release: https://investor.marvell.com/news/press-releases/...
- Investor deck: attached
- 10-Q: not yet filed — note in self-check and proceed with press release + deck
- Earnings call transcript: not yet available — note in self-check
- Any IR letters or 8-K exhibits: 8-K with press release exhibit attached

Stock price source for Section C: please web-search the latest close and confirm gap to today is ≤5 trading days. Cross-check against a second source.

Consensus source preference: FactSet — please cite source, pull date, and analyst count.

Short interest: use FINRA primary, flag staleness if >2 weeks.

Special notes for this quarter:
- AI accelerator revenue guide is the headline number — surface QoQ trajectory clearly.
- Custom silicon contract with hyperscaler announced last week (link to news in Section D).
- Storage segment expected to be down YoY — please flag in Section A commentary.

Run all 4 sections (A, B, C, D), the Pre-Publication Self-Check before A, and the Final Verification block at the end. If the Stop & Ask trigger fires, halt and ask before publishing.
```

---

## What happens after you paste

1. Claude reads the framework from project instructions.
2. Claude reads your filing(s) and your prompt.
3. Claude web-searches for the latest stock price, news since the print, and any consensus you specified.
4. Claude builds the Pre-Publication Self-Check first.
5. **If the Stop & Ask trigger fires** — Claude halts and shows you the gap. You choose how to proceed.
6. Otherwise Claude builds Sections A → B → C → D, then the Final Verification block.
7. You review. If anything's off, ask follow-ups in the same chat — they extend the per-ticker context, they don't reset it.

---

## What NOT to put in the template

- Do not paste the v7 framework into the chat — it's already in project instructions, and pasting it again wastes context.
- Do not ask Claude to "use last quarter's analysis" — the framework does that automatically via the per-ticker chat's rolling context.
- Do not paste raw consensus numbers without source/date/analyst count — Claude will mark them Missing Data per Control C.
- Do not ask for forecasting or scenario modeling in the same prompt — the framework keeps Section A historicals-only. Ask follow-ups separately after the standard 4 sections are delivered.
