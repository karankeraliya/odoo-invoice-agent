# Task List — Invoice Extraction & Validation Core ("the Heart")

Status legend: [ ] todo · [~] in progress · [x] done · [!] blocked

## Phase 0 — Scaffold & data
- [x] Create repo structure (data/inbox, prompts, src/agent, store, outputs, outbox, tests)
- [x] Copy 8 sample PDFs into data/inbox/
- [x] Convert Approved Supplier List.xlsx -> data/approved_suppliers.csv (11 suppliers, SME-editable)
- [x] task.md + progress.md tracking files
- [x] .env.example (blank GEMINI_API_KEY, GEMINI_MODEL, GEMINI_FALLBACK_MODEL, thresholds)
- [x] .gitignore, requirements.txt
- [x] config.py (loads .env, defaults, paths)

## Phase 1 — Contract (schema + prompt)
- [x] src/agent/schema.py (Pydantic: LineItem, ExtractedInvoice, ValidationResult, Decision, OdooBill, InvoiceResult)
- [x] prompts/extraction/v1.0.0.md (master extraction+normalization prompt)
- [x] prompts/registry.yaml (active version + changelog)

## Phase 2 — LLM layer (2 files)
- [x] src/agent/gemini_service.py (PDF bytes -> Gemini structured output; retries; 429 backoff; model fallback)
- [x] src/agent/llm_service.py (provider-agnostic interface; delegates to gemini_service)

## Phase 3 — Core logic
- [x] src/agent/ingest.py (scan inbox, sha256 hash, dedupe-by-file)
- [x] src/agent/suppliers.py (load json, normalize, fuzzy match w/ rapidfuzz)
- [x] src/agent/validate.py (Python guard: ISO dates, ISO currency, numeric amounts, lowercase names, completeness, arithmetic)
- [x] src/agent/decide.py (ordered first-match-wins rules -> status)
- [x] src/agent/ledger.py (JSON ledger, atomic write, duplicate detection)
- [x] src/agent/report.py (per-invoice JSON + run report json/console)

## Phase 4 — Orchestrator
- [x] main.py (scan inbox -> pipeline -> output; reads .env)

## Phase 5 — Test & iterate
- [x] tests/ golden expected status per sample PDF (offline decide/validate tests)
- [ ] Run on all 8 PDFs with REAL Gemini key (BLOCKED: awaiting user's GEMINI_API_KEY)
- [ ] Iterate prompt to v1.1.0 if any sample misses expected status
- [x] DESIGN.md (architecture, decisions, trade-offs, edge cases, what-next)
- [x] README.md (real vs stubbed, how to run, AI-usage notes)

## Phase 6 — Tail (Odoo writer) — BUILT
- [x] config + .env: ODOO_URL/DB/USER/PASSWORD/POST_BILLS
- [x] src/agent/odoo_writer.py (build_move_vals pure + OdooClient XML-RPC:
      auth, ensure_partner, currency_id, find_existing_bill, post_payload, chatter)
- [x] post_to_odoo.py CLI (--check, single file, or all outbox/; tail_report.json)
- [x] self-contained outbox records (payload + audit_log + already_paid)
- [x] deploy/odoo/docker-compose.yml + ODOO_SETUP.md (Windows/Docker guide)
- [x] tests/test_odoo_mapping.py (4 tests, no server) -> 19/19 total pass
- [ ] LIVE verify against user's local Odoo (BLOCKED: user bringing up Odoo via Docker)

## Deferred (documented, not built)
- Head: real email/IMAP monitoring (mocked by folder)
- Tail polish: attach source PDF to bill, map taxes, register payment for paid receipts
- Credit notes / negative totals -> flag only
- Multi-page / multi-invoice PDFs -> flag only
