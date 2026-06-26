# Automated Odoo Invoicing Agent — Extraction & Validation Core

An AI agent that ingests vendor-invoice PDFs, extracts the key fields with
**Gemini**, validates them against finance controls, and decides whether to
**auto-post a vendor bill** or **flag it for a human** — with a full audit trail.

This repo implements **the heart of the system** end to end. The email "head" and
the Odoo "tail" are stubbed behind clean seams (see `DESIGN.md` §1).

```
ingest → extract (Gemini) → validate (Python) → decide → emit JSON / flag
```

## What's real vs. stubbed

| Piece | State | Notes |
|-------|-------|-------|
| Approved Supplier List | **Real** | `data/approved_suppliers.csv`, SME-editable, read live each run |
| Ingest from inbox | **Real** | scans `data/inbox/` (mock email); sha256 + PDF sanity check |
| Gemini extraction | **Real** | PDF sent directly to Gemini, structured JSON out |
| Normalization | **Real** | done by Gemini (ISO dates, lowercase names, ISO-4217), verified in Python |
| Validation + decision | **Real** | deterministic, unit-tested, no LLM |
| Duplicate ledger | **Real** | JSON, atomic writes |
| Odoo write (tail) | **Real*** | `post_to_odoo.py` creates `account.move` Vendor Bills via XML-RPC + chatter audit. *Needs a local Odoo running (see `ODOO_SETUP.md`). |
| Email monitoring | **Stubbed** | the `data/inbox/` folder |

## Quick start

```bash
# 1. install
pip install -r requirements.txt

# 2. configure  (copy the template, then edit .env)
cp .env.example .env
#   set at minimum:
#     GEMINI_API_KEY=<your key from https://aistudio.google.com/apikey>
#     GEMINI_MODEL=gemini-2.5-flash
#     GEMINI_FALLBACK_MODEL=gemini-2.5-pro

# 3. run (processes every PDF in data/inbox/)
python main.py

# ...or a single file
python main.py data/inbox/06_Northwind.pdf
```

Outputs:
- `outputs/<invoice>.json` — full result: extraction + validation + decision + Odoo payload + audit line
- `outputs/run_report.json` + a console table — run summary
- `outbox/<invoice>.odoo.json` — self-contained Odoo-ready record, **AUTO_POST only**

### Push the bills into Odoo (the tail)

Bring up a local Odoo and configure `.env` first — see **`ODOO_SETUP.md`**. Then:
```bash
python post_to_odoo.py --check     # verify the connection
python post_to_odoo.py             # create Vendor Bills from outbox/
```
Creates `account.move` (Vendor Bill) records via XML-RPC, auto-resolves/creates the
vendor partner, posts the audit line to the bill's chatter, and **skips duplicates**
(same vendor+ref). Draft by default; set `ODOO_POST_BILLS=1` to auto-confirm.

## Test (no API key needed)

The decision core is fully covered offline with transcribed fixtures of the 8
sample invoices:

```bash
pytest -q        # 13 tests: every sample's expected status + guard edge cases
```

## Configuration (`.env`)

| Variable | Purpose | Default |
|----------|---------|---------|
| `GEMINI_API_KEY` | Gemini key | — (required) |
| `GEMINI_MODEL` | primary model | `gemini-2.5-flash` |
| `GEMINI_FALLBACK_MODEL` | backup on failure/rate-limit | `gemini-2.5-pro` |
| `MAX_RETRIES` | transport retries per model (429/5xx) | 3 |
| `RETRY_BASE_DELAY` | backoff base seconds | 2 |
| `MAX_REPAIR_ATTEMPTS` | repair re-prompts per model | 1 |
| `CONFIDENCE_THRESHOLD` | below → REVIEW_LOW_CONFIDENCE | 0.80 |
| `FUZZY_MATCH_THRESHOLD` | confident vendor match (0–100) | 88 |
| `FUZZY_AMBIGUOUS_FLOOR` | grey-band floor → human review | 70 |
| `ARITHMETIC_TOLERANCE` | Σlines±tax vs total tolerance | 0.05 |

## Decision outcomes

| Status | Meaning |
|--------|---------|
| `AUTO_POST` | complete · approved · unique · confident · arithmetic OK → emit Odoo bill |
| `REVIEW_DUPLICATE` | invoice number (or exact file) already entered |
| `REVIEW_INCOMPLETE` | a mandatory field is missing on the document |
| `REVIEW_NEW_VENDOR_SE` | vendor not on Approved Supplier List → Supplier Evaluation |
| `REVIEW_SUSPICIOUS` | approved vendor, but invoice contradicts their registered profile (e.g. currency) |
| `REVIEW_LOW_CONFIDENCE` | shaky extraction, ambiguous vendor, or bad arithmetic |
| `ERROR` | technical failure (unreadable PDF, LLM unavailable) |

## Project layout

```
main.py                     # run the heart (ingest -> extract -> validate -> decide)
post_to_odoo.py             # run the tail (outbox -> Odoo Vendor Bills via XML-RPC)
deploy/odoo/docker-compose.yml   # local Odoo for the demo
ODOO_SETUP.md               # how to bring up Odoo + configure .env
data/inbox/                 # drop PDFs here (mock email)
data/approved_suppliers.csv      # SME-editable in Excel/Sheets; read at runtime
prompts/registry.yaml       # active prompt version
prompts/extraction/v1.0.0.md
src/agent/
  config.py  schema.py  ingest.py
  gemini_service.py  llm_service.py     # provider-swappable LLM layer
  suppliers.py  validate.py  decide.py  ledger.py  report.py
outputs/  outbox/  store/ledger.json
tests/test_pipeline.py
DESIGN.md                   # architecture, decisions, edge cases, what-next
task.md  progress.md        # build tracking
```

## Notes

- **Adding/approving a supplier:** open `data/approved_suppliers.csv` in
  Excel/Sheets, add a row (keep the column headers), save. It's read at runtime —
  no code change, no restart logic. A vendor previously flagged
  `REVIEW_NEW_VENDOR_SE` will auto-post on the next run once added with
  `Status = Approved`.
- AI usage: **Claude** built the system; **Gemini** runs the extraction. See
  `DESIGN.md` §9.
