# Invoice Extraction & Validation Agent — Features

A concise reference of everything the agent does. The pipeline runs end-to-end
from a single command: `python main.py` (whole inbox) or `python main.py FILE.pdf`.

**Pipeline:** ingest → extract (LLM) → validate → supplier match → consistency →
duplicate check → decide → write outputs → auto-post to Odoo.

---

## Architecture

| Feature | What it does |
|---|---|
| **Two-package design** | `src/agent` = the "heart" (extraction, validation, decision); `src/odoo` = the "tail" (Odoo integration). Cleanly separable. |
| **Provider abstraction** | The pipeline only calls `LLMService`; today it uses Gemini (`GeminiService`), swappable without touching the pipeline. |
| **Decoupled posting** | Odoo posting also runs standalone (`post_to_odoo.py`) — extraction and posting can run on different machines/schedules. |
| **Config-driven** | All tunables live in `.env` (see `.env.example`); sane defaults so it runs the moment an API key is added. |

---

## Extraction

| Feature | What it does |
|---|---|
| **Ingestion** | Scans `data/inbox/` for PDFs (deterministic order), reads bytes, computes SHA-256. Models a future email "head". |
| **Readability pre-check** | Tier-1 sanity check (empty file / bad magic header) before spending an LLM call. |
| **LLM extraction** | Sends PDF + versioned prompt to Gemini, returns normalized structured JSON (vendor, invoice #, dates, currency, line items, totals, confidence). |
| **Versioned prompts** | Active prompt selected via `prompts/registry.yaml`; the version is recorded in every output. |
| **Self-reported confidence** | Model returns per-field + overall confidence, used downstream for low-confidence review. |

---

## Resilience

| Feature | What it does |
|---|---|
| **Transport retries** | 429 / 5xx / network errors retried with exponential backoff + jitter, honoring server `Retry-After`. |
| **Repair loop** | On malformed/non-normalized output, re-prompts the model feeding back the exact format errors. |
| **Model escalation** | Ordered plan: primary → primary+repair → fallback → fallback+repair. First good output wins. |
| **Temperature policy** | `0.0` for clean attempts (deterministic, reproducible); `0.3` on repair attempts so a deterministic bad generation isn't simply repeated. |
| **Never crashes the pipeline** | The LLM layer always returns an outcome (ok or error); a bad PDF becomes an `ERROR` decision, not a stack trace. |

---

## Validation

| Feature | What it does |
|---|---|
| **Format guard** | Pure-Python checks: ISO-8601 dates, well-formed currency codes, numeric amounts, lowercase names. These are *retryable* (a repair can fix them). |
| **Completeness check** | Flags genuinely-missing mandatory business fields (e.g. no invoice number) — *not* retryable; routed to human review. |
| **Arithmetic sanity** | Verifies line items (+ tax) reconcile to the stated total, within a configurable tolerance. |
| **Supplier matching** | Fuzzy-matches the vendor against the Approved Supplier List (`data/approved_suppliers.csv`); status = matched / ambiguous / none. |
| **Consistency check** | Compares the invoice to the matched supplier's registered profile — currency mismatch = hard (suspicious); VAT/terms = soft warnings. |
| **Duplicate detection** | JSON ledger keyed on (vendor, invoice #) plus file-hash, so resends and identical re-sends are both caught. |

---

## Decision Engine

| Feature | What it does |
|---|---|
| **Deterministic rules** | Ordered, independently testable rules; same input always yields the same decision (auditable, reproducible). No LLM. |
| **Statuses** | `AUTO_POST`, `REVIEW_DUPLICATE`, `REVIEW_INCOMPLETE`, `REVIEW_NEW_VENDOR_SE`, `REVIEW_SUSPICIOUS`, `REVIEW_LOW_CONFIDENCE`, `ERROR`. |
| **Precedence** | ERROR → DUPLICATE → INCOMPLETE → NEW_VENDOR → SUSPICIOUS → LOW_CONFIDENCE → AUTO_POST. |
| **Actionable output** | Every decision carries `reasons` (why) and `next_action` (what to do). |

---

## Odoo Integration (the tail)

| Feature | What it does |
|---|---|
| **Auto-post in `main.py`** | One command does extract → decide → post. Checks the Odoo connection first; if down/unconfigured, logs it and leaves bills in the outbox (extraction unaffected). |
| **Idempotency** | Before creating, searches for an existing bill (partner + ref); skips duplicates so a bill is never double-entered. |
| **Outbox flush + archive** | Posts the whole outbox (new + any stranded from a prior down-Odoo run); successfully-posted payloads move to `outbox/posted/`, failures stay for retry. |
| **Draft vs posted** | `ODOO_POST_BILLS` controls whether bills are created as draft (human gates the post) or auto-confirmed. |
| **Partner / tax / attachment** | Auto-resolves or creates the vendor partner, applies the invoice's VAT rate, and attaches the source PDF to the bill. |
| **Create-only by design** | The agent never deletes Odoo records — safe for a system of record. |

---

## Observability & Reporting

| Feature | What it does |
|---|---|
| **Structured logging** | Console (INFO, human-readable) + rotating file `logs/agent.log` (full DEBUG with timestamps + module names). Every stage logs. |
| **Secret masking** | API keys / passwords are masked in logs (prefix + length) — proves *which* credential loaded without leaking it. |
| **Startup config dump** | Every run logs resolved config (masked key, models, thresholds, Odoo wiring) — turns "it failed" into "the key is wrong". |
| **Diagnose-from-logs** | Full exception text on every provider failure (API_KEY_INVALID, 429, 503), so issues are fixable from the log alone — no throwaway scripts. |
| **Review queue** | `outputs/review_queue.csv` (+ a console section) — the human worklist: only items needing review, with status, reason, next action, and a link to the full JSON. Mirror image of the AUTO_POST outbox. |
| **Run report** | `outputs/run_report.json` + a color-coded console table summarizing every invoice and the status tally. |
| **Per-invoice JSON** | `outputs/<pdf>.json` — full record: extraction + validation + decision + Odoo payload + audit line. |

---

## Cost & Token Tracking

| Feature | What it does |
|---|---|
| **Token capture** | Reads Gemini `usage_metadata` per call — input (prompt) and output (response + thinking tokens, derived as total − prompt). |
| **Per-attempt accounting** | Sums tokens across *all* attempts (retries/repairs/fallback all cost money), keeping per-model detail for correct pricing. |
| **Editable pricing** | Per-model rates in `data/model_pricing.csv` (read fresh each run) — same editable-CSV pattern as the supplier list. |
| **SME cost report** | `outputs/token_usage.csv` — one row per PDF: datetime, decision, vendor, invoice #, model, tokens (in/out/total), cost, currency. |
| **Trust flag** | A `priced` column marks rows as `yes` (trusted rate) or `PARTIAL` (rate missing or a flagged estimate, e.g. preview models) so estimated costs aren't mistaken for real ones. |

---

## Auditability

| Feature | What it does |
|---|---|
| **Audit line** | Each invoice gets a one-line audit record (file, decision, model, prompt version, attempts, reasons). |
| **Odoo chatter** | On post, the audit line is written to the bill's chatter; receipts note "already paid". |
| **Source PDF attached** | The original PDF is attached to the Odoo bill so an auditor can open it. |
| **Reproducible decisions** | Deterministic engine + recorded model/prompt version/trace means any decision can be explained and re-derived. |
| **Ledger trail** | The duplicate ledger records every entered bill (vendor, invoice #, hash, filename, timestamp). |

---

## Quality

| Feature | What it does |
|---|---|
| **Offline test suite** | 22 tests cover the decision core, guard edge cases, and Odoo mapping — no API calls needed. Run with `pytest -q`. |
| **Cross-platform** | UTF-8 console handling and atomic ledger writes (with Windows file-lock retry) so it runs cleanly on Windows. |

---

## Key configuration knobs (`.env`)

| Variable | Purpose |
|---|---|
| `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_FALLBACK_MODEL` | LLM credentials + model selection |
| `MAX_RETRIES`, `RETRY_BASE_DELAY`, `MAX_REPAIR_ATTEMPTS` | Resilience policy |
| `CONFIDENCE_THRESHOLD`, `FUZZY_MATCH_THRESHOLD`, `FUZZY_AMBIGUOUS_FLOOR`, `ARITHMETIC_TOLERANCE` | Validation thresholds |
| `ODOO_URL`, `ODOO_DB`, `ODOO_USER`, `ODOO_PASSWORD`, `ODOO_POST_BILLS` | Odoo connection + draft/post mode |
| `LOG_LEVEL`, `LOG_DIR`, `LOG_FILE`, `LOG_MAX_BYTES`, `LOG_BACKUP_COUNT` | Logging |
| `USAGE_CSV`, `REVIEW_CSV` | Output locations for the cost and review reports |
