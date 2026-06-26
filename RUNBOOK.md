# RUNBOOK — Automated Odoo Invoicing Agent (setup, run, demo)

> **How to use this doc:** You can paste this whole file into Claude on the web
> and say *"Walk me through this step by step and help me when a command fails."*
> It is self-contained — it explains the project, every command, the output you
> should expect, and how to fix common problems. Follow the Parts in order.
>
> **Environment:** Windows 11, Git Bash terminal, Docker Desktop installed,
> Python 3.11. Commands are written for **Git Bash**; PowerShell alternatives are
> noted where they differ.

---

## 0. What this project is (context for Claude web)

An AI agent that automates entering vendor invoices into Odoo (an ERP). It:

1. **Ingests** invoice PDFs from a folder (`data/inbox/` — this mocks an email inbox).
2. **Extracts** the fields with **Google Gemini** (PDF sent directly to the model,
   which also normalizes dates to ISO, names to lowercase, currency to ISO-4217).
3. **Validates** the result with plain Python (no LLM) — completeness, arithmetic,
   and cross-checks against an **Approved Supplier List** (CSV).
4. **Decides** deterministically: `AUTO_POST` or one of several `REVIEW_*` flags.
5. **Writes** the approved ones into **Odoo** as Vendor Bills (`account.move`) over
   XML-RPC, with an audit trail in the bill's chatter.

The "heart" (steps 1–4) is **done and verified** (8/8 sample invoices produce the
correct decision on real Gemini calls). The "tail" (step 5, Odoo) is **built** and
just needs a local Odoo instance running — that's what most of this runbook covers.

**Decision outcomes you'll see:**
| Status | Meaning |
|--------|---------|
| `AUTO_POST` | complete + approved vendor + not duplicate + confident → create the bill |
| `REVIEW_DUPLICATE` | invoice number already entered |
| `REVIEW_INCOMPLETE` | a required field is missing on the document |
| `REVIEW_NEW_VENDOR_SE` | vendor not on the Approved Supplier List |
| `REVIEW_SUSPICIOUS` | approved vendor but invoice contradicts their profile (e.g. currency) |
| `REVIEW_LOW_CONFIDENCE` | shaky extraction / bad arithmetic |
| `ERROR` | technical failure (unreadable PDF, model unavailable) |

---

## 1. Prerequisites checklist

Run each and confirm you get a version number. (In Git Bash.)

```bash
python --version        # expect Python 3.11.x  (if "not found", try: python3 --version)
docker --version        # expect Docker version 2x.x
git --version           # any recent version
```

- **Docker Desktop must be running** (open it from the Start menu; wait until it
  says "Engine running"). The `docker` command fails if it isn't.
- You need a **Gemini API key**: https://aistudio.google.com/apikey

---

## 2. Project location

All commands below assume you are **inside the project folder**:

```bash
cd "/d/Karan/zcode/odoo proj/odoo-invoice-agent"
```
(That's the Git Bash form of `D:\Karan\zcode\odoo proj\odoo-invoice-agent`.)

---

## PART A — Python environment + run the "heart"

### A1. Create and activate a virtual environment
```bash
python -m venv .venv
source .venv/Scripts/activate      # Git Bash
# PowerShell instead:  .\.venv\Scripts\Activate.ps1
```
You should now see `(.venv)` at the start of your prompt.

### A2. Install dependencies
```bash
pip install -r requirements.txt
```

### A3. Create your .env and add your Gemini key
```bash
cp .env.example .env
```
Open `.env` in an editor and set these (leave the rest as-is for now):
```
GEMINI_API_KEY=<paste your key here>
GEMINI_MODEL=gemini-3.1-pro-preview
GEMINI_FALLBACK_MODEL=gemini-3-flash-preview
```
> If those model names ever error, try `gemini-2.5-flash` / `gemini-2.5-pro`.

### A4. (Optional) run the offline tests — no key or Odoo needed
```bash
pytest -q
```
**Expected:** `19 passed`.

### A5. Run the heart on all 8 sample invoices
```bash
python main.py
```
**Expected:** a table, then a summary like:
```
Summary: AUTO_POST=5, REVIEW_NEW_VENDOR_SE=1, REVIEW_DUPLICATE=1, REVIEW_INCOMPLETE=1
```
This writes:
- `outputs/<invoice>.json` — full result per invoice
- `outputs/run_report.json` — run summary
- `outbox/<invoice>.odoo.json` — the 5 AUTO_POST bills, ready for Odoo

You can also run a single PDF:
```bash
python main.py data/inbox/06_Northwind.pdf
```

✅ **If you got the summary above, the heart works. Continue to Part B.**

---

## PART B — Bring up Odoo locally (Docker)

### B1. Start Odoo + Postgres
```bash
cd deploy/odoo
docker compose up -d
```
First run downloads images (a few minutes). Then confirm both are running:
```bash
docker compose ps
```
**Expected:** two services (`odoo` and `db`) with state `running`/`Up`.

> Watch logs if needed: `docker compose logs -f odoo` (Ctrl-C to stop watching).

### B2. Create the Odoo database (in the browser)
1. Open **http://localhost:8069**
2. You'll see a "Create Database" form. Enter:
   - **Master Password:** `admin`
   - **Database Name:** `huma`
   - **Email:** `admin@huma.local`   ← this is your login
   - **Password:** choose one and remember it
   - **Country:** United Kingdom
   - **Demo data:** leave **unchecked**
3. Click **Create database**. It will log you in after ~30s.

### B3. Install the Invoicing app (enables Vendor Bills)
1. Click **Apps** in the top menu.
2. Remove the default "Apps" filter in the search box.
3. Search **Invoicing** → click **Activate** (Community edition).
   (This installs the `account` module that provides `account.move` Vendor Bills.)

### B4. (Recommended) enable multi-currency
Our samples use USD, EUR and GBP. To keep each bill in its own currency:
1. **Settings → Accounting** (you may need to toggle "Developer/All" features).
2. Find **Multi-Currencies** and enable it; Save.
3. **Accounting → Configuration → Currencies**: make sure **USD, EUR, GBP** are
   toggled **active**.
> If you skip this, bills still get created — they just use the company currency
> and the agent leaves a note. Nothing crashes.

✅ **Odoo is ready when you can see the Accounting menu. Continue to Part C.**

---

## PART C — Point the agent at Odoo

Go back to the project root (leave Docker running):
```bash
cd "/d/Karan/zcode/odoo proj/odoo-invoice-agent"
```
Edit `.env` and set the Odoo block (use the password you chose in B2):
```
ODOO_URL=http://localhost:8069
ODOO_DB=huma
ODOO_USER=admin@huma.local
ODOO_PASSWORD=<the password you chose in B2>
ODOO_POST_BILLS=0
```
- `ODOO_POST_BILLS=0` → bills are created as **draft** (a human posts them). Good
  for the demo. Set to `1` if you want the agent to auto-confirm them.

---

## PART D — Run the tail (create bills in Odoo)

### D1. Test the connection first
```bash
python post_to_odoo.py --check
```
**Expected:** `✓ Connected to Odoo at http://localhost:8069 (db='huma', uid=2)`
(If it fails, see Troubleshooting → "Odoo connection".)

### D2. Post the bills
```bash
python post_to_odoo.py
```
**Expected:** 5 lines like `✓ 01_AWS.odoo.json  created  move_id=...  ref=...`,
then `Summary: created=5`. Writes `outputs/tail_report.json`.

> Re-running is safe — it prints `≡ skipped_duplicate` for bills already created
> (idempotent, keyed on vendor + invoice reference).

### D3. See the bills in Odoo
In the browser: **Accounting → Vendors → Bills**. You should see AWS, Google,
Atlassian, Sentry, Communere. Open one and check the **chatter** (right/bottom
panel) — the agent's audit line is logged there.

✅ **If the bills appear, the full pipeline works end to end. 🎉**

---

## PART E — The full demo flow (what to show on the call)

The whole story in three commands:
```bash
python main.py                 # heart: extract → validate → decide (shows the 8-row table)
# open outputs/08_GitHub_missing_number.json to show a REVIEW flag + reasons
python post_to_odoo.py         # tail: the 5 AUTO_POST bills land in Odoo
# refresh Accounting → Vendors → Bills to show them + chatter audit
```

Suggested 10-minute narrative:
1. **The problem** (30s): vendor invoices arrive as PDFs; someone keys them into
   Odoo by hand. We automate it, and know when to stop and ask a human.
2. **Architecture** (2 min): head (email, mocked by a folder) → **heart** (Gemini
   extract → Python validate → deterministic decide) → tail (Odoo XML-RPC). Key
   decision: *the LLM extracts, but it never decides* — compliance is auditable code.
3. **Live heart run** (2 min): `python main.py`, walk the 8-row table; show that
   each sample exercises a different rule (duplicate, new vendor, missing field,
   paid receipt → $0 due).
4. **Show a flag** (1 min): open a `REVIEW_*` output JSON; point at `reasons` and
   `next_action`, and the supplier cross-check (currency/VAT from the CSV).
5. **Prompt iteration** (1 min): mention the prompt is versioned
   (`prompts/registry.yaml`); v1.0.0 mis-extracted Sentry's vendor name, v1.1.0
   fixed it — captured in the audit trail.
6. **Live tail run** (2 min): `python post_to_odoo.py`, refresh Odoo, open a bill,
   show the chatter audit line.
7. **Trade-offs & next** (1.5 min): what's stubbed (email head), what's deferred
   (credit notes, multi-page PDFs), and production upgrades (DB ledger, attach PDF,
   register payments). See `DESIGN.md`.

---

## TROUBLESHOOTING

### Python / venv
- **`python: command not found`** → try `python3`. If still missing, install
  Python 3.11 and re-open the terminal.
- **`(.venv)` not showing / imports fail** → re-activate:
  `source .venv/Scripts/activate`.
- **`ModuleNotFoundError`** → you didn't `pip install -r requirements.txt` inside
  the activated venv.

### Gemini (heart)
- **`GEMINI_API_KEY is not set`** → you didn't save the key in `.env`, or you're
  running from the wrong folder. `.env` must be in the project root.
- **Model 404 / "model not found"** → the model name in `.env` is wrong for your
  account. Use `GEMINI_MODEL=gemini-2.5-flash`, `GEMINI_FALLBACK_MODEL=gemini-2.5-pro`.
- **`429` / rate limit** → the agent already backs off and falls back to the second
  model automatically; just let it run. If persistent, wait a minute and retry.

### Docker / Odoo startup
- **`docker: command not found` or "Cannot connect to the Docker daemon"** →
  Docker Desktop isn't running. Open it, wait for "Engine running", retry.
- **Port 8069 already in use** → something else uses that port. Edit
  `deploy/odoo/docker-compose.yml`, change `"8069:8069"` to `"8070:8069"`, run
  `docker compose up -d` again, and use `http://localhost:8070` (and set
  `ODOO_URL=http://localhost:8070` in `.env`).
- **Browser shows nothing / 502** → Odoo is still starting; wait 30–60s and
  refresh. Check `docker compose logs -f odoo`.
- **Want a clean slate** → `docker compose down -v` wipes the DB volumes; then
  `docker compose up -d` and recreate the database.

### Odoo connection (the tail)
- **`Authentication failed ...`** → `ODOO_DB`, `ODOO_USER`, or `ODOO_PASSWORD` in
  `.env` don't match what you set in B2. `ODOO_USER` is the **email**
  (`admin@huma.local`), not "admin".
- **`Could not reach Odoo at ...`** → Odoo isn't up, or `ODOO_URL` port is wrong.
  Confirm `docker compose ps` and that http://localhost:8069 loads in the browser.
- **Bill created but no currency** → multi-currency/currencies not enabled (Part
  B4). Harmless — it used the company currency and noted it.
- **`account.move` errors on post** → only happens with `ODOO_POST_BILLS=1` if
  accounting isn't fully configured. Set `ODOO_POST_BILLS=0` to create drafts.

### How to ask Claude web for help
Paste the **exact command you ran** and the **full error text**, plus the relevant
section name from this runbook (e.g. "Part D, step D1"). That's enough context to
diagnose without seeing the code.

---

## QUICK COMMAND REFERENCE

```bash
# --- one-time setup ---
cd "/d/Karan/zcode/odoo proj/odoo-invoice-agent"
python -m venv .venv && source .venv/Scripts/activate
pip install -r requirements.txt
cp .env.example .env          # then edit: GEMINI_API_KEY, GEMINI_MODEL, GEMINI_FALLBACK_MODEL

# --- start Odoo ---
cd deploy/odoo && docker compose up -d && docker compose ps
# create db 'huma' at http://localhost:8069, install Invoicing, enable currencies
cd "/d/Karan/zcode/odoo proj/odoo-invoice-agent"
# edit .env: ODOO_URL / ODOO_DB / ODOO_USER / ODOO_PASSWORD / ODOO_POST_BILLS

# --- run the pipeline ---
pytest -q                     # offline tests (19 passed)
python main.py                # heart: all 8 invoices  (or: python main.py data/inbox/01_AWS.pdf)
python post_to_odoo.py --check   # verify Odoo connection
python post_to_odoo.py        # tail: create Vendor Bills in Odoo

# --- Docker housekeeping ---
docker compose -f deploy/odoo/docker-compose.yml stop     # stop (keep data)
docker compose -f deploy/odoo/docker-compose.yml down -v  # wipe everything
```

---

*Files to read for deeper detail: `README.md` (overview), `DESIGN.md` (architecture,
decisions, edge cases), `ODOO_SETUP.md` (Odoo specifics), `task.md` / `progress.md`
(build status).*
