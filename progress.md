# Progress Log

Append-only narrative so we can resume if we run out of tokens mid-build.

## 2026-06-25

- Read brief + all 8 sample PDFs + Approved Supplier List. Confirmed test design:
  - AUTO_POST: AWS, Google, Atlassian, Communere
  - REVIEW_DUPLICATE: Atlassian resend (#07, same inv AT-558210)
  - REVIEW_NEW_VENDOR_SE: Northwind (#06, not on list)
  - REVIEW_INCOMPLETE: GitHub (#08, no invoice number)
  - Sentry (#04) = receipt, already paid -> AUTO_POST with amount due $0
- Locked design with user. Key decisions:
  - Scope = the HEART only. Head (email) mocked by folder; Tail (Odoo) = emit Odoo-ready JSON to outbox/.
  - LLM = Gemini, PDF sent directly (no OCR / no local text extraction). Gemini also normalizes.
  - validate.py = pure Python guard (no LLM). decide.py = deterministic ordered rules, first-match-wins.
  - Storage = JSON files (suppliers + ledger).
  - main.py scans data/inbox/ (folder run mode).
  - Retry: repair re-prompt -> escalate to GEMINI_FALLBACK_MODEL -> ERROR. 429 -> Retry-After/backoff w/ jitter.
  - Confidence scoring kept -> REVIEW_LOW_CONFIDENCE below threshold.
  - 16 edge cases agreed across 3 tiers (technical / normalization-guard / business).
- Scaffolded repo, copied PDFs, converted supplier list -> data/approved_suppliers.json (11 suppliers).

### Build complete (all files written)
- Phase 0-4 done: config, schema, prompt v1.0.0, gemini_service, llm_service, ingest, suppliers,
  validate, decide, ledger, report, main.py, DESIGN.md, README.md.
- Offline test suite (tests/test_pipeline.py) passes: validate + decide + suppliers + ledger logic
  verified against hand-built extraction fixtures for all 8 samples -> correct statuses.

### Verification done (no key needed)
- `pytest -q` -> 13/13 pass (all 8 sample statuses + guard edge cases: non-ISO date,
  bad currency, non-lowercase name, missing-field-not-retryable, arithmetic mismatch,
  low confidence, ERROR path).
- Gemini SDK surface confirmed: google-genai v1.59.0 has genai.Client,
  types.Part.from_bytes, types.GenerateContentConfig -> code is compatible.
- Full pipeline simulated with a STUB provider (real ingest/validate/decide/ledger/report,
  fake LLM): Atlassian->AUTO_POST (+outbox +ledger), Northwind->REVIEW_NEW_VENDOR_SE,
  Atlassian resend->REVIEW_DUPLICATE (caught via ledger). Odoo payload resolves
  matched_supplier_id=SUP-0003 correctly. Tier-1 unreadable-PDF guard verified.
- main.py no-key path prints clear setup instructions and exits.
- Fixed: ledger atomic-write made Windows-AccessDenied robust (retry + fallback).

### Update — supplier-list-driven validation (user request)
- Confirmed no sample-specific hardcoding in runtime code (only comments/tests/data).
- Replaced maintained ISO-4217 currency allowlist with a well-formedness regex
  (^[A-Z]{3}$) in the format guard. WHICH currency is valid now comes from the excel.
- Added suppliers.consistency_check(): extracted invoice vs matched supplier's
  registered profile (currency/VAT/terms from approved_suppliers.json).
  - currency mismatch -> NEW status REVIEW_SUSPICIOUS (anti-fraud).
  - VAT-id / payment-terms mismatch -> soft warnings (text varies; surfaced only).
- decide.py precedence now: ERROR -> DUPLICATE -> INCOMPLETE -> NEW_VENDOR_SE
  -> SUSPICIOUS -> LOW_CONFIDENCE -> AUTO_POST.
- Tests updated + added (currency-vs-excel suspicious, matching currency posts):
  pytest -> 15/15 pass.

### Update — supplier list switched to CSV (user request)
- Approved Supplier List is now data/approved_suppliers.csv (was .json) with the
  same friendly headers as the source Excel, so a Finance/Procurement SME edits it
  in Excel/Sheets - no JSON.
- suppliers.load_suppliers() reads the CSV fresh each run (removed lru_cache),
  maps friendly headers -> internal keys, tolerates UTF-8 BOM. config.suppliers_path
  -> .csv. Deleted the .json.
- PROVEN dynamically: appended a Northwind row to the CSV -> match_vendor returned
  matched/approved with NO code change; reverted -> back to 11. (brief's
  "re-process once approved" flow.)
- pytest -> 15/15 still pass. Docs (README, DESIGN §4) updated.

### Update — two CLI modes + FIRST REAL RUN
- main.py now uses argparse with two explicit modes:
  - INBOX (default):  python main.py            -> processes all of data/inbox/
  - SINGLE:           python main.py FILE.pdf   -> processes one PDF only
  (validates path is an existing .pdf). `python main.py --help` documents both.
- Forced UTF-8 stdout/stderr so vendor names / em-dashes / box chars render on
  Windows consoles (was showing cp1252 mojibake; data was always fine).
- User configured .env: GEMINI_MODEL=gemini-3.1-pro-preview,
  GEMINI_FALLBACK_MODEL=gemini-3-flash-preview, key present.
- FIRST REAL GEMINI CALL (single mode, 02_GoogleCloud.pdf): near-perfect.
  All fields correct, ISO dates, lowercase vendor, EUR, VAT IE 6388047V matched
  SUP-0002 (score 100), consistency OK, arithmetic OK, confidence 0.99,
  1 attempt -> AUTO_POST. Output in outputs/02_GoogleCloud.json.

### FULL INBOX RUN #1 (prompt v1.0.0) -> 7/8
- Miss: Sentry extracted vendor_name="sentry" (brand) -> fuzzy score 35 vs
  "Functional Software, Inc. (Sentry)" -> false REVIEW_NEW_VENDOR_SE.
- Fix (two-pronged):
  1. Prompt v1.1.0: vendor_name must be the COMPLETE header entity name incl.
     legal suffix + parenthetical brand (not a shorthand). registry active -> 1.1.0.
  2. Matcher defense-in-depth: added _normalize_brand + fuzz.token_set_ratio so a
     brand shorthand still resolves (subset-tolerant). Northwind still 'none' (43.6).
- Offline: match_vendor('sentry') -> SUP-0004 (100). pytest 15/15.

### FULL INBOX RUN #2 (prompt v1.1.0) -> 8/8 ALL CORRECT
- AUTO_POST: AWS, Google, Atlassian, Sentry, Communere (5 outbox payloads).
- REVIEW_NEW_VENDOR_SE: Northwind. REVIEW_DUPLICATE: Atlassian_resend.
  REVIEW_INCOMPLETE: GitHub.
- Sentry: vendor_name full, matched SUP-0004 (100), already_paid=True,
  odoo amount_due=0.0 / amount_total=312.0 (paid-doc behavior confirmed).
- Core flow proven end-to-end on real gemini-3.1-pro-preview.

### TAIL BUILT — Odoo writer (XML-RPC)
- src/agent/odoo_writer.py: build_move_vals (pure, tested) + OdooClient
  (authenticate, ensure_partner, currency_id w/ active_test=False, find_existing_bill,
  post_payload). Idempotent (skip same vendor+ref). Audit line -> chatter via
  message_post. Draft by default; ODOO_POST_BILLS=1 -> action_post. Paid receipts
  noted in chatter, no fabricated payment.
- post_to_odoo.py CLI: --check (connection test), single file, or all outbox/.
  Writes outputs/tail_report.json. Graceful setup-help when ODOO_* unset.
- outbox/*.odoo.json now self-contained (source_file, audit_log, already_paid,
  odoo_payload); regenerated the 5 AUTO_POST files from outputs (no Gemini calls).
- config + .env.example: ODOO_URL/DB/USER/PASSWORD/POST_BILLS.
- deploy/odoo/docker-compose.yml (odoo:17 + postgres:16) + ODOO_SETUP.md
  (Docker-on-Windows step-by-step: create 'huma' db, install Invoicing app,
  enable multi-currency, fill .env, --check, run).
- tests: +4 odoo mapping tests -> 19/19 pass. xmlrpc is stdlib (no new deps).

### LIVE ODOO VERIFIED + robustness fixes
- User brought up Odoo (db 'huma') and ran the tail: 5 Vendor Bills CREATED
  (move_id 1-5, draft) for AWS/Google/Atlassian/Sentry/Communere. post_to_odoo
  --check + post both worked. END-TO-END PROVEN (PDF -> Gemini -> validate ->
  decide -> Odoo account.move + chatter).
- Bug found via a live ERROR on Northwind, two fixes:
  1. gemini_service._strip_to_json: the last-resort json.loads of the outermost
     {...} was UNGUARDED -> a truncated body leaked a raw JSONDecodeError that got
     misclassified as a provider error (skipping the repair re-prompt). Now wrapped
     -> raises OutputParseError -> proper repair path. Added max_output_tokens=8192
     (avoid truncation) and temperature=0.3 on repair attempts (escape stuck gens).
  2. Spurious "API key not valid" (400 API_KEY_INVALID) intermittently returned by
     preview endpoints even for a valid key -> now treated as transient (retry w/
     backoff) instead of hard-failing. (We require a non-empty key before running.)
- Confirmed ALL configured models work (gemini-3.1-pro-preview, gemini-3-flash-preview,
  gemini-2.5-flash/pro, gemini-flash-latest); earlier failures were transient.
- Re-ran Northwind single -> REVIEW_NEW_VENDOR_SE (recovered via fallback model).
- pytest 19/19.

### Update — source PDF attached to each Odoo bill
- odoo_writer: build_attachment_vals (pure, tested) + OdooClient.attach_pdf creates
  an ir.attachment (res_model=account.move, res_id=move_id, base64 PDF) -> shows in
  the bill's preview panel + chatter paperclip. Best-effort (won't fail the post).
- post_to_odoo.py reads the source PDF from data/inbox/<source_file> and passes bytes.
- Attaches only on CREATE (not skipped_duplicate). To see it, need fresh bills:
  recreate DB (down -v) or delete the 5 existing draft bills, then re-run tail.
- tests: +1 (build_attachment_vals round-trip) -> 20/20.

### Clean-DB rebuild + tax mapping (done via terminal, agent-driven)
- Recreated Odoo from scratch: docker compose down -v / up -d; initialized db 'huma'
  via CLI (odoo -d huma -i account --without-demo=all --stop-after-init --no-http)
  -> NO demo data. Restarted odoo to load registry. Login is admin/admin (CLI default)
  -> updated .env ODOO_USER=admin (was admin@huma.local). Enabled multi-currency +
  activated USD/EUR/GBP via XML-RPC.
- Added VAT/tax mapping: report.build_odoo_bill derives tax_rate = tax_amount/subtotal;
  OdooBill.tax_rate; odoo_writer.ensure_purchase_tax(rate) find-or-creates a percent
  purchase tax; build_move_vals applies tax_ids per line. tests +2 -> 22/22.
- Re-ran full chain on clean DB: 5 bills created (move_id 6-10), each with source PDF
  attached (ir.attachment) and correct currency. Communere now net 5340 + tax 1068 =
  total 6408 (matches invoice). Others tax 0, totals match. All draft.
- Verified via XML-RPC. Odoo Bills list is now demo-clutter-free.

### Dead-code cleanup (Explore agent + pyflakes)
- Removed (all confirmed unused via cross-file grep):
  - llm_service.py: unused `from pathlib import Path`; ExtractionOutcome.raw field + assigns.
  - gemini_service.py: RawResult.raw_text field (assigned, never read) + its arg.
  - odoo_writer.py: unused `field` import.
  - config.py: Settings.root and Settings.processed_dir (never read) + deleted empty data/processed/.
  - schema.py: SupplierMatch.method (constant 'rapidfuzz', never read).
- KEPT (deliberately, not dead): Confidence per-field scores - they're LLM output
  surfaced in the JSON and used in the narrative (e.g. GitHub invoice_number conf 0.0).
- pyflakes: clean. pytest: 22/22. Live smoke (single PDF) works.

### NEXT (optional)
- Clean demo run: rm -f store/ledger.json outputs/*.json outbox/*.json; python main.py
  (expect 8/8); python post_to_odoo.py (tail skips the 5 already in Odoo = idempotent).
- Tail polish: attach source PDF to bill, map taxes, register payment for paid receipts.
- Head (IMAP) still deferred.
- Awaiting user's GEMINI_API_KEY in .env to run REAL Gemini extraction on the 8 PDFs.
- After first real run: inspect outputs, iterate prompt -> v1.1.0 if any field/status is off.
