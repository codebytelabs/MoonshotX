# Project Setup Instructions

> **What you're setting up:** A Claude project that runs the v7 equity research framework on every quarterly print of every ticker you track. One project, one chat per ticker, rolling 4-quarter context.

> **Total time:** ~5 minutes for a one-time setup.

---

## Before you start

You will need:

1. A Claude account on **claude.ai** (free or paid). For active use across many tickers, a paid plan is recommended — you'll hit message limits quickly on free.
2. The bundle files. Specifically:
   - `projects_instructions.md` (the v7 framework)
   - `prompts_quarterly_analysis.md` (the chat template)
3. About 5 minutes of uninterrupted time.

You do **not** need:
- API access
- Any Python or coding experience
- Knowledge files — the framework is self-contained in the project instructions
- A Bloomberg or FactSet terminal — the framework works with free public sources, though paid sources improve quality

---

## Step 1 — Create the Claude project

1. Open **claude.ai** in your browser and sign in.
2. In the left sidebar, click **Projects** (or the `+` icon if you haven't created any yet).
3. Click **New Project**.
4. Name the project something like **"Quarterly Earnings Analysis — v7 Framework"**. The name shows in your project list, so make it scannable.
5. (Optional) Add a one-line description: e.g., "v7 equity research framework. One chat per ticker. Rolling 4-quarter context."
6. Click **Create Project**.

You should now see your empty project workspace.

---

## Step 2 — Paste the framework into project instructions

This is the critical step. The framework lives in a single text block that Claude reads at the start of every chat in the project.

1. Inside the project, look for the **Project Instructions** field (sometimes labeled "Custom instructions" or accessed via a settings/gear icon depending on the UI version).
2. Open `projects_instructions.md` from your bundle in any text editor.
3. **Skip the header lines.** The file starts with:

   ```
   # Project Instructions — v7 Equity Research Framework
   > How to use this file: ...
   ---
   ```

   Everything **above** the first `---` is meta-instruction for you (the human setting this up). Don't paste it.

4. Copy everything **below** the first `---` line — starting with `# Equity Research Analyst — Quarterly Earnings Framework (v7)` and continuing all the way to the end of the file.
5. Paste it into the **Project Instructions** field.
6. Save / Apply.

That's the framework loaded. Every chat you create in this project from now on will operate under these rules.

---

## Step 3 — Start your first per-ticker chat

The framework operates on a **one chat per ticker** model. You'll create a new chat in this project for every ticker you want to track, and return to that same chat each quarter when the ticker reports.

For your first ticker:

1. Inside the project, click **New chat** (or the `+` icon).
2. **Name the chat after the ticker** (e.g., `AAPL`, `MRVL`, `APLD`). Most Claude UIs let you rename the chat by clicking its title at the top. Naming matters because:
   - You'll come back to this chat next quarter
   - You'll need to find it among potentially 50+ ticker chats
3. Open `prompts_quarterly_analysis.md` from your bundle.
4. Copy the template block (the one inside the triple-backtick code fence).
5. Paste it into the chat as your first message.
6. Replace the `{curly brace}` placeholders with this ticker's actual values:
   - `{TICKER}` → e.g., `AAPL`
   - `{Q[X] FY[YY]}` → e.g., `Q1 FY26`
   - `{QX 20YY}` → e.g., `Q1 2026`
   - Earnings date, today's date
   - URLs to the press release, deck, 10-Q (if filed), transcript (if available)
   - Any special notes for this quarter
7. Attach the actual filings (press release PDF, deck, etc.) if you have them as files. Otherwise the URLs in the prompt are sufficient — Claude will fetch them.
8. Send the message.

Claude will:
- Read the framework
- Read your prompt
- Web-search for the latest price, news, consensus
- Build the Pre-Publication Self-Check
- Either halt (if Stop & Ask fires) or proceed to Sections A → B → C → D
- Deliver the Final Verification block at the end

A typical quarterly analysis takes 1-3 minutes to generate.

---

## Step 4 — When this ticker reports next quarter

1. **Do not start a new chat.** Open the existing chat for this ticker.
2. Paste a fresh "Quarter to analyze" block (just the header section of the template — you don't need to repaste the framework reference).

   Example:
   ```
   Run a quarterly analysis on AAPL for the new print.

   Quarter to analyze: Q2 FY26 — calendar Q2 2026
   Earnings date: 2026-08-01 (AMC)
   Today's date: 2026-08-02

   Filings:
   - Press release: {URL}
   - 10-Q: not yet filed
   - Transcript: not yet available

   Special notes for this quarter:
   - {anything specific}
   ```
3. Claude has the prior 4 quarters of context from this same chat. The new analysis carries forward lessons from prior quarters automatically (per the framework's per-ticker chat design).

This is what the framework calls **rolling 4-quarter context**. The chat IS the context.

---

## Step 5 — Add more tickers

Repeat Step 3 for each ticker you want to track. Each gets its own chat inside the same project.

There is no hard limit on how many ticker chats you create. Practical limits come from:
- Claude.ai's UI scrolling through your project chat list (50+ gets unwieldy)
- Your own bandwidth to actually run analyses

Many users find that 30-50 tickers is the sustainable cap for a single trader. If you're tracking more than that, consider grouping by sector (one project for AI/semis, one for biotech, etc.) — the framework works identically across multiple projects.

---

## Common questions

**Q: What if I miss a quarter?**
A: That's fine. The chat persists. Next quarter you analyze, the framework will see the gap and note it in the Pre-Publication Self-Check. You can also ask Claude in-chat to fill in the missed quarter from the historical filing if it matters.

**Q: What if I want to change the framework rules?**
A: Edit the project instructions. Anything you change applies to all future chats in the project. Existing chats already have the prior framework version embedded in their context — they may behave slightly differently than newly-created chats until the new rules propagate.

**Q: What if Claude doesn't follow the framework?**
A: First, re-read the project instructions to make sure the full v7 framework is there (sometimes a paste cuts off). If the framework is loaded and Claude is still drifting, it usually means a specific cell or line is being mis-handled. Reply in the chat with "Re-run Section [X] strictly per the framework — pay attention to [specific rule]." This corrects mid-stream without restarting.

**Q: Should I share my project chats with anyone?**
A: They're personal research notes. You can share specific analyses by exporting the chat (Claude.ai has an export option), but the per-ticker chats themselves are designed to be your private workspace.

**Q: What's the difference between this and just asking Claude "analyze this earnings report"?**
A: Without the framework, Claude will produce something readable but inconsistent — different sections, different metrics, different terminology each time. With the framework, every quarter for every ticker produces the **same 4 sections in the same order with the same row schemas**. You can compare quarter-to-quarter and ticker-to-ticker without normalizing the output yourself. That consistency is what makes the workflow scale to 30+ tickers.

---

## Troubleshooting

**The framework block is too long to paste.**
Some Claude UI versions have character limits on project instructions. The v7 framework is roughly 18,000 characters — well under typical limits. If you hit one, paste in two halves and ask Claude in the first chat: "Confirm you have the full v7 framework loaded — show me the section headers." If anything's missing, re-paste.

**Claude says "I don't see the framework."**
Open the project instructions field again and confirm the text is actually saved. Some UIs require an explicit "Save" or "Update" button after pasting. Verify by starting a new chat and asking: "What framework version are you running? Quote the version history block." If Claude can't quote it, the instructions didn't save.

**A specific filing won't load.**
PDF parsing can fail on scanned documents or unusual formats. If Claude can't read a filing, copy-paste the relevant section as text into the chat. The framework's "no estimating from charts" rule still applies — paste tables and disclosures, not chart screenshots.

**Web search isn't finding the latest price.**
Some tickers (especially foreign issuers, recent IPOs, or post-spinoff entities) have limited search index coverage. Provide the price yourself in the prompt: "Stock price: $X.XX as of YYYY-MM-DD per Yahoo Finance / Bloomberg / your source." The framework will use it and cite your source.

---

## Done

If you've completed Steps 1, 2, and 3, you have a working v7 framework setup. Welcome to disciplined equity research. Step 5 (more tickers) can happen on your own schedule.

For deeper questions about how individual controls work, see the **References** files in the bundle:
- `framework_ai_hallucination_controls_reference_only.html`
- `framework_audit_ai_hallucination_controls_reference_only.html`
