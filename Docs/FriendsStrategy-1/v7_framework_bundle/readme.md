# README — v7 Framework Bundle

> **What you have here:** A complete bundle for setting up disciplined AI-assisted equity research using the v7 framework. 5 files plus this README. Roughly 5 minutes to set up the core workflow.

---

## Bundle contents — at a glance

| Group | File | Purpose |
|---|---|---|
| **README** | `readme.md` | This file. Index of the bundle. Open first. |
| **SETUP** | `project_setup_instructions.md` | Step-by-step guide to creating the Claude project. Read this first. |
| **SETUP** | `projects_instructions.md` | The v7 framework block to paste into the project's instructions field. |
| **SETUP** | `prompts_quarterly_analysis.md` | First-message template to paste into each per-ticker chat. |
| **REFERENCES** | `framework_ai_hallucination_controls_reference_only.html` | The 9 controls explained, color-coded, with the failure mode each prevents. |
| **REFERENCES** | `framework_audit_ai_hallucination_controls_reference_only.html` | Audit view: PASS / PARTIAL / GAP per control, with recommendations. |

---

## Where to start

If you've never set this up before, follow this order:

1. **Read this README** (you're doing it now). 5 minutes.
2. **Read `project_setup_instructions.md`.** 5 minutes. This walks you step-by-step through creating the Claude project and pasting the framework. You don't need to memorize anything — just follow the steps.
3. **Set up the Claude project** following those instructions. ~5 minutes hands-on.
4. **Paste `projects_instructions.md` into the project instructions field.** Single copy-paste action. The setup guide tells you exactly which lines to paste.
5. **Start your first per-ticker chat** using `prompts_quarterly_analysis.md` as the template. ~2 minutes per ticker.

Total time from zero to first analysis: roughly 10-15 minutes including reading.

After your first ticker works, you can:
- Add more tickers (one chat each)
- Open the reference HTMLs in a browser to understand any specific control

---

## What each file does — in detail

### `project_setup_instructions.md` *(start here)*
A walkthrough for setting up the Claude project from scratch. Covers creating the project, pasting the framework, starting first per-ticker chat, and what to do when a ticker reports next quarter. Also includes troubleshooting for common issues (framework block won't paste, Claude not following the rules, etc.). Read this before anything else.

### `projects_instructions.md` *(paste this into Claude)*
The v7 framework itself. This is a single block of instructions that defines how Claude analyzes every quarterly print. It includes:
- Ground rules (11 numbered rules at the top)
- Data sourcing & validation hierarchy (5-level source priority, citation requirements)
- Pre-Publication Self-Check (mandatory transparency block)
- Stop-and-ask trigger (4 conditions that halt before publishing)
- Output structure: 4 sections (A, B, C, D) in fixed order
- Final Verification block (post-output cell-tracing pass)
- "What I do not want" (negative constraints)

You don't read this file conversationally. You copy-paste it into the project instructions field once, and it applies forever.

### `prompts_quarterly_analysis.md` *(paste into each ticker chat)*
A template for the first message in each per-ticker chat. Tells Claude what ticker to analyze, what quarter, what filings you're providing, what consensus source to use, etc. Standard fields with `{placeholders}` you replace with actual values. Reusable across every ticker; takes about 2 minutes to customize per analysis.

### `framework_ai_hallucination_controls_reference_only.html` *(reference)*
A self-contained HTML reference page explaining all 9 anti-hallucination controls in detail. Color-coded by group (INPUTS / NUMBERS / PROCESS). For each control: the rule, why it matters, the failure mode it prevents, and where in the framework the rule lives.

Open in any browser. Print-friendly. Use this when you want to understand what a specific control does, or when explaining the framework to someone else.

### `framework_audit_ai_hallucination_controls_reference_only.html` *(reference)*
An audit view of the same 9 controls, scoring each as **PASS / PARTIAL / GAP** with recommendations for tightening. This is editorial — assessments are made against the framework text alone, not against any specific live deployment.

Use this when:
- You're considering whether to upgrade a v7 rule
- A specific output had a gap and you want to debug which control should have caught it
- You're explaining to someone how robust the framework actually is (vs. how it markets itself)

Current verdict: 8 PASS, 1 PARTIAL (Control F — Flex Template), 0 GAPs.

---

## What this framework does NOT do

Worth being explicit:

- **It does not eliminate hallucinations.** It shrinks the space where errors can hide. Mistakes still slip through; the framework makes them more visible and easier to catch.
- **It does not replace your own judgment.** The framework structures the analysis — it does not tell you whether to buy or sell. Trade decisions remain yours.
- **It does not work without Claude.** The framework is a set of rules for an LLM to follow. It's specifically designed for Claude (Constitutional AI helps with self-critique), but the principles port to other strong LLMs with appropriate setup.
- **It does not work for non-equity research.** The framework is built for US-listed equity quarterly earnings analysis. Sector-specific rules can be added (Step 3 rows), but the framework as a whole doesn't apply directly to other asset classes (commodities, fixed income, FX).
- **It does not require paid data sources.** Free sources (SEC EDGAR, free transcripts, FINRA, free aggregators) are sufficient. Paid sources improve quality but aren't gating.

---

## Frequently used reading order

Different uses of the bundle call for different reading orders:

**First-time setup:** `readme.md` → `project_setup_instructions.md` → `projects_instructions.md` (paste only) → `prompts_quarterly_analysis.md` (paste only)

**Understanding the controls:** `readme.md` → `framework_ai_hallucination_controls_reference_only.html` → `framework_audit_ai_hallucination_controls_reference_only.html`

**Debugging a specific output gap:** `framework_audit_ai_hallucination_controls_reference_only.html` → find the control that should have caught it → check the rule wording in `projects_instructions.md`

---

## Versioning note

This bundle is built around the **v7** framework. Earlier versions (v1 through v6) are referenced in the framework's version history but are not included as separate files — the framework itself documents what changed at each version. If you upgrade to v8 or later, only `projects_instructions.md` should change; the other bundle files reference patterns that are version-stable.

---

## Support

This bundle is shared by the original setup builder, not commercially supported. If something doesn't work:

1. Re-read `project_setup_instructions.md` — most issues are setup oversights (framework not pasted in full, instructions not saved properly, etc.)
2. Check the audit document — if a specific control isn't behaving as expected, the audit may show a known PARTIAL or GAP for that control
3. Ask Claude directly inside the project: *"Show me the framework you're running. Quote the version history block."* — verifies what's actually loaded

---

## Acknowledgments

This framework is the result of iterative real-world use across many quarterly prints. The version history in `projects_instructions.md` documents the specific failures that motivated each version's rules.
