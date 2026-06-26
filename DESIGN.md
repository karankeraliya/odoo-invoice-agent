# Design — Automated Odoo Invoicing Agent (the "Heart")

> A walkthrough of the architecture, the decisions, the trade-offs, and how this
> breaks in the real world. Built for the Human Agent take-home exercise.

## 1. Scope: build the heart, stub the head and tail

The brief frames a four-stage agent: **email monitoring → PDF identification →
intelligent parsing → Odoo integration**. The risk and the judgement all live in
the middle — *parse a messy PDF, validate it against finance controls, and decide
whether a human must look at it*. So that is what I built for real. The two ends
are deliberately stubbed behind clean seams:

| Stage | Status | Seam |
|-------|--------|------|
| **Head** — email/IMAP monitoring | **Stubbed** | `data/inbox/` folder. `ingest.py` yields `PdfItem(path, bytes, sha256)`; a real poller produces the identical record. |
| **HEART** — extract → validate → decide → emit | **Real** | The whole pipeline, real Gemini calls. |
| **Tail** — write to Odoo `account.move` | **Built** (needs a running Odoo) | The heart emits a self-contained `account.move` payload to `outbox/`; `post_to_odoo.py` + `odoo_writer.py` create the Vendor Bill via XML-RPC, post the audit line to chatter, and skip duplicates. See `ODOO_SETUP.md`. |

This is the "small, working, well-reasoned slice" the brief asks for.

## 2. The one architectural decision that matters

**The LLM extracts; it never decides.**

Gemini produces structured data + self-reported confidence. Every
post/flag/escalate decision is made by **deterministic Python** (`validate.py` +
`decide.py`). Why:

- **Auditable & reproducible** — finance controls can't hinge on a probabilistic
  model that may answer differently next time. `decide.py` gives the same verdict
  for the same input, every time, and is unit-tested.
- **Testable without spend** — the entire decision core is covered by an offline
  test suite (`pytest`, 13 tests) using transcribed fixtures, so logic is proven
  before a single API call.
- **Clear failure ownership** — extraction failures are technical (retry/escalate);
  decision outcomes are business (route to the right human).

## 3. Data flow

```
data/inbox/*.pdf
   │  ingest.py        sha256, PDF-magic sanity check
   ▼
llm_service.extract_invoice(pdf_bytes)
   │  gemini_service   PDF bytes sent directly to Gemini (no OCR step — see §4)
   │                   transport retries: 429/5xx → backoff+jitter, Retry-After
   │  repair/escalate  bad output → repair re-prompt → fallback model → ERROR
   ▼  (validate.guard injected here to judge "good enough")
ExtractedInvoice  (normalized: ISO dates, lowercase names, ISO-4217, numbers)
   │  validate.py      format guard + completeness + arithmetic
   │  suppliers.py     fuzzy match vs Approved Supplier List
   │  ledger.py        duplicate check (vendor+invoice#, and exact file hash)
   ▼
decide.py   ordered first-match-wins →  AUTO_POST | REVIEW_* | ERROR
   ▼
report.py   outputs/<inv>.json  (extraction+validation+decision+odoo_payload+audit)
            outbox/<inv>.odoo.json  (AUTO_POST only)
            outputs/run_report.json + console table
```

## 4. Key decisions & trade-offs

**No OCR / no local text extraction — PDF goes straight to Gemini.**
The samples are small, native-text PDFs and Gemini is multimodal, so a separate
OCR/text-extraction stage adds latency, dependencies, and a second failure mode
for no benefit. Gemini reads the PDF (including scanned ones) directly.
*Trade-off:* we lean on the model for OCR; for a high-scan-volume production
inbox I'd add a cheap text-layer pre-check and only fall back to the model for
image-only PDFs (noted in §8).

**Gemini also normalizes.** Dates→ISO-8601, names→lowercase, currency→ISO-4217,
amounts→plain numbers, all in the prompt. `validate.py` then *independently
verifies* the model actually complied. *Trade-off:* normalization quality depends
on the prompt; the guard is the safety net, and format failures trigger a repair.

**Prompt lives in `prompts/extraction/vX.Y.Z.md`, versioned via `registry.yaml`.**
Never inline. The active version is stamped into every output
(`source.prompt_version`) for full audit/repro. Iterating the prompt is a file +
registry bump, not a code change.

**Two-file LLM abstraction.** `llm_service.py` is the provider-agnostic interface
the pipeline calls; `gemini_service.py` is the only file that knows the Gemini
SDK. Swapping providers (or A/B-ing two) touches one file.

**Retryable vs. non-retryable failures.** The guard distinguishes *format
violations* (date not ISO → the model misbehaved → repair/escalate) from
*business gaps* (no invoice number printed on the page → no amount of retrying
helps → flag for a human). This avoids burning calls re-asking for data that
isn't there — exactly the GitHub sample.

**The Approved Supplier List is the source of truth for business validation.**
Format checks (is the currency a well-formed code? is the date ISO?) verify the
*LLM behaved* and are vendor-independent. But *which* currency, VAT-id and terms
are correct for a vendor comes from the excel row, not from any list we maintain.
On an approved match we cross-check the extracted invoice against that profile:
a currency that disagrees with the registered one is `REVIEW_SUSPICIOUS` (a real
anti-fraud signal); VAT-id / terms differences are surfaced as warnings because
their free-text varies between invoice and list. Adding/approving a vendor is a
data edit, never a code change.

**Storage — CSV for the supplier list, JSON for the ledger.** The Approved
Supplier List is a **CSV** because it is *human-maintained*: a Finance/Procurement
SME opens it in Excel/Sheets, adds a row, saves — no JSON, no code change, no
deploy. `suppliers.load_suppliers()` reads it fresh on every run (no caching), so
an edit is live on the next invoice. The duplicate ledger stays **JSON** because
it is *machine-written* (atomic temp+rename, Windows-AccessDenied retry), not
something a human edits. *Trade-off:* both are files — fine for this volume;
a DB (suppliers table / SQLite-or-Postgres ledger) is the production upgrade for
concurrency, scale, and an approval UI.

**Paid documents post with amount due = 0.** Receipts (Sentry) and PAID invoices
(AWS) still create the Odoo bill for the audit trail, but `amount_due = 0` so we
never create a phantom payable — the chosen behavior.

## 5. The decision engine

`decide.py` is an ordered list of tiny rule functions; the first to fire wins:

```
ERROR → REVIEW_DUPLICATE → REVIEW_INCOMPLETE → REVIEW_NEW_VENDOR_SE
      → REVIEW_SUSPICIOUS → REVIEW_LOW_CONFIDENCE → AUTO_POST
```

Rationale for the order: can't trust anything if extraction errored (ERROR
first); an already-booked bill is moot regardless of other issues (DUPLICATE);
can't post a partial bill (INCOMPLETE); a complete bill from an unknown vendor is
the SE case (NEW_VENDOR_SE); an approved vendor whose invoice contradicts their
registered profile in the excel — e.g. wrong currency — is SUSPICIOUS; then
structurally fine but shaky model/arithmetic is the
last gate (LOW_CONFIDENCE); everything else auto-posts.

`AUTO_POST` requires **all** of: complete · vendor approved · not duplicate ·
confidence ≥ threshold · arithmetic consistent.

## 6. How the 8 samples exercise every rule

| Sample | Decision | Rule fired |
|--------|----------|-----------|
| 01 AWS | `AUTO_POST` (paid → $0 due) | all clear; due_date waived (paid) |
| 02 Google Cloud | `AUTO_POST` | all clear |
| 03 Atlassian | `AUTO_POST` | all clear; recorded in ledger |
| 04 Sentry (receipt) | `AUTO_POST` (paid → $0 due) | receipt #→invoice#, due_date waived |
| 05 Communere | `AUTO_POST` | all clear (real 20% VAT, arithmetic checks) |
| 06 Northwind | `REVIEW_NEW_VENDOR_SE` | not on Approved Supplier List |
| 07 Atlassian resend | `REVIEW_DUPLICATE` | AT-558210 already in ledger |
| 08 GitHub | `REVIEW_INCOMPLETE` | invoice_number absent on the page |

Currencies (USD/EUR/GBP), five date formats, and varied field labels
("Invoice no." / "Receipt #" / "Billing date") are all normalized by the prompt
and verified by the guard.

## 7. Edge cases & failure handling (16, three tiers)

**Tier 1 — technical → `ERROR`, route to ops, never post**
1. Corrupt / 0-byte / non-PDF file → caught pre-LLM by `is_readable_pdf`.
2. Gemini network/5xx → backoff retry → fallback model → ERROR.
3. **429 rate limit** → honor Retry-After else exponential backoff **with jitter** → fallback.
4. Non-JSON output → repair re-prompt → fallback → ERROR.
5. JSON missing schema keys → schema parse fails → repair path.
6. Blank/non-invoice PDF → low confidence / missing fields → flagged.

**Tier 2 — normalization (model didn't format) → repair → escalate → flag**
7. Date not ISO-8601. 8. Currency not a well-formed 3-letter code. 9. Non-numeric amount.
10. Name not lowercase. *(All marked `retryable` by the guard.)*

**Tier 3 — business/compliance → specific `REVIEW_*`**
11. Missing mandatory field → `REVIEW_INCOMPLETE`.
12. Vendor not on list → `REVIEW_NEW_VENDOR_SE`.
13. Vendor present but Status ≠ Approved (suspended) → flagged, not posted.
14. Duplicate (vendor+invoice#, or exact file hash) → `REVIEW_DUPLICATE`.
15. Ambiguous fuzzy match (grey band 70–88) → `REVIEW_LOW_CONFIDENCE`, never auto-match a wrong supplier.
16. Arithmetic mismatch (Σ lines ± tax ≠ total) or low confidence → `REVIEW_LOW_CONFIDENCE`.
17. **Invoice contradicts the supplier's registered profile in the excel** —
    currency ≠ registered currency → `REVIEW_SUSPICIOUS`; VAT-id / payment-terms
    differences → surfaced as warnings (text varies, so not auto-blocked).

**Deliberately flagged-not-handled in v1** (documented, low effort to add):
credit notes / negative totals, and multi-page / multi-invoice PDFs — both route
to human review rather than risk a wrong booking.

## 8. What I'd do next with more time

- **Head:** real IMAP/Graph poller, attachment filtering on `application/pdf`,
  per-sender allowlist, idempotent message IDs.
- **Tail (DONE):** `odoo_writer.py` over XML-RPC resolves/creates `res.partner`,
  creates `account.move` (`move_type=in_invoice`), posts the `audit_log` to the
  bill's chatter, and is idempotent (skips same vendor+ref). Remaining polish:
  attach the source PDF to the bill, map line taxes, and register payment for
  already-paid receipts instead of just noting it.
- **Extraction hardening:** Gemini structured-output `response_schema` for
  schema-guaranteed JSON; a cheap text-layer pre-check to only invoke the model's
  vision path for image-only PDFs; bounding-box/source provenance per field.
- **Accuracy:** golden-set regression on every prompt change; track field-level
  accuracy and auto-post precision/recall; confidence calibration.
- **Ops:** SQLite/Postgres ledger, metrics, a small review UI for the SE queue,
  human-correction feedback loop to improve the prompt.
- **Controls:** currency-vs-supplier-expectation check, PO matching, amount
  thresholds that force human approval regardless of confidence.

## 9. Where AI was used

- **Claude (Claude Code)** scaffolded this repo, wrote the modules and tests, and
  co-authored these docs — paired throughout the build.
- **Gemini** is the runtime extraction engine (provider-swappable via
  `llm_service`).
