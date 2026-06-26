# Presentation Brief — Invoice Extraction & Validation Agent

> **How to use this file:** Hand it to Claude with a prompt like *"Build a clean,
> modern slide presentation (or visual artifact) from this brief."* It contains the
> narrative, the talking points, real numbers, and a suggested slide order. Tone:
> confident, clear, non-hype, suitable for a finance/ops stakeholder (SME) audience.

---

## One-liner
An AI agent that reads supplier invoices (PDF), validates them against business
rules, decides what's safe to auto-book vs. what a human must review, and posts the
clean ones straight into Odoo as Vendor Bills — with full logging, cost tracking,
and an audit trail.

## The problem
Accounts-payable teams manually open every invoice PDF, key the data into the
accounting system, check it against the approved-supplier list, watch for
duplicates, and chase anything that looks off. It's slow, error-prone, and
expensive — and it scales linearly with invoice volume.

## The solution
A deterministic pipeline with an LLM only at the extraction step. The AI reads the
document; **everything that touches money is decided by auditable, rule-based code.**
The result is automation you can trust *and* explain.

---

## How it works (the pipeline)
Show as a left-to-right flow with 7 stages:

1. **Ingest** — picks up PDFs (inbox today; email/event-trigger later), hashes each.
2. **Extract** — Gemini reads the PDF → structured JSON (vendor, invoice #, dates,
   currency, line items, totals).
3. **Validate** — format/normalization, completeness, and arithmetic checks.
4. **Match supplier** — fuzzy-matches the vendor to the Approved Supplier List.
5. **Check consistency & duplicates** — currency vs. the supplier's registered
   profile; duplicate ledger catches resends.
6. **Decide** — deterministic rules assign one status (see below).
7. **Act** — clean bills → Odoo (draft/posted); everything else → human review queue.

## The decision (the heart of it)
A single, deterministic status per invoice — same input always yields the same
decision (reproducible, auditable):

| Status | Meaning | Goes to |
|---|---|---|
| **AUTO_POST** | Complete, approved, not duplicate, consistent | → Odoo |
| **REVIEW_DUPLICATE** | Already entered (resend/reminder) | → human |
| **REVIEW_INCOMPLETE** | Mandatory field missing | → human |
| **REVIEW_NEW_VENDOR_SE** | Vendor not approved | → human |
| **REVIEW_SUSPICIOUS** | Contradicts supplier profile (e.g. wrong currency) | → human |
| **REVIEW_LOW_CONFIDENCE** | Low confidence / arithmetic mismatch | → human |
| **ERROR** | Technical failure (unreadable PDF, extraction failed) | → engineering |

Every decision carries **why** (reasons) and **what to do next** (next_action).

---

## What makes it trustworthy (key differentiators)
- **AI reads, rules decide.** The LLM never makes the financial call — deterministic
  code does. Auditable and reproducible.
- **Full audit trail.** Per-invoice JSON, an audit line on the Odoo bill's chatter,
  the source PDF attached, and the model/prompt version recorded.
- **Idempotent & safe.** Dual duplicate protection (local ledger + Odoo check);
  never double-enters a bill; create-only (never deletes accounting records).
- **Diagnose-from-logs.** Structured logging (console + rotating file) with masked
  secrets and a startup config dump — any failure is explainable from the log alone.
- **Cost transparency.** Per-PDF token + cost CSV for finance; per-model rates are
  editable.
- **Human worklist.** A dedicated review queue (CSV + console) so exceptions never
  get lost — the mirror image of the auto-post path.
- **Resilient.** Transport retries with backoff, a repair loop, and model
  escalation (primary → repair → fallback) so transient failures self-heal.

## Outputs at a glance
- `outputs/<pdf>.json` — full per-invoice record
- `outputs/run_report.json` + console table — the run summary
- `outputs/review_queue.csv` — the human worklist (status, reason, next action)
- `outputs/token_usage.csv` — per-PDF tokens & cost (SME report)
- `outbox/` → Odoo, archived to `outbox/posted/`
- `logs/agent.log` — full diagnostic trail

---

## Proof point (real sample run — 8 invoices)
Use as a "live result" slide:

- **5 → AUTO_POST** (AWS, Google Cloud, Atlassian, Sentry, Communere) → posted to Odoo
- **1 → REVIEW_NEW_VENDOR_SE** (Northwind — not on approved list)
- **1 → REVIEW_DUPLICATE** (Atlassian resend — caught)
- **1 → REVIEW_INCOMPLETE** (GitHub — missing invoice number)
- **Resilience in action:** one invoice's primary model returned malformed JSON
  twice; the system auto-escalated to the fallback model and succeeded — fully
  visible in the logs.
- **Cost:** a few cents of tokens per invoice, tracked per-PDF.

> Outcome: the team only had to look at **3 exceptions** instead of all 8 — and each
> came with a plain-English reason and recommended action.

---

## Architecture (one slide)
- **Two clean halves:** the *heart* (extraction, validation, decision) and the
  *tail* (Odoo integration) — independently runnable.
- **Provider-agnostic:** the pipeline calls one LLM interface; the model provider is
  swappable.
- **Config-driven:** all thresholds, models, and paths in `.env`.
- **Tested:** 22 offline tests covering the decision core (no API calls needed).

## Where it's headed (roadmap teaser)
- Event/trigger-based ingestion (process each invoice once, on arrival)
- Higher throughput via async processing
- Stronger anti-fraud (bank-detail verification) and two-model consensus on
  high-value bills
- Production datastore for the duplicate ledger (SQLite/Postgres)

---

## Suggested slide order
1. Title + one-liner
2. The problem (manual AP pain)
3. The solution (AI reads, rules decide)
4. How it works — the 7-stage pipeline (diagram)
5. The decision statuses (table)
6. Why it's trustworthy (differentiators)
7. Proof point — the real 8-invoice run
8. Outputs / what the user sees (review queue + cost CSV)
9. Architecture (two halves, tested, config-driven)
10. Roadmap
11. Close / call to action

## Design notes for the generator
- Audience: finance/ops SME — favor clarity over jargon.
- Use the pipeline as the spine; the decision-status table is the centerpiece.
- Lead the proof slide with "3 exceptions instead of 8."
- Palette: clean, professional (blues/greens); use the status colors — green
  (AUTO_POST), amber (REVIEW), red (ERROR).
- Keep it honest: it's an *assistive, human-in-the-loop* system today, not
  unattended autopilot.
