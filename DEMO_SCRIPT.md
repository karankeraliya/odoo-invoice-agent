# DEMO SCRIPT — Automated Odoo Invoicing Agent

A single-sheet runsheet for the ~10-minute walkthrough. **DO** = what to click/run.
**SAY** = the line to deliver. Keep the terminal and a browser (Odoo) side by side.

---

## 0. BEFORE THE CALL (5 min prep, off-camera)

**DO** — get to a clean, predictable state:
```bash
cd "/d/Karan/zcode/odoo proj/odoo-invoice-agent"
source .venv/Scripts/activate
# (optional, cleanest Odoo) fresh DB with NO demo data:
#   cd deploy/odoo && docker compose down -v && docker compose up -d
#   -> recreate 'huma' at http://localhost:8069 (Demo data OFF), install Invoicing
# reset agent state so the live run is the full story:
rm -f store/ledger.json outputs/*.json outbox/*.json
```
Have open and ready:
- **Terminal** in the project folder, venv active.
- **Browser tab 1**: Odoo → Invoicing → **Vendors → Bills**.
- **Browser tab 2 (optional)**: `DESIGN.md` for the architecture diagram.
- A PDF open (e.g. `data/inbox/08_GitHub_missing_number.pdf`) to show a raw input.

Confirm Odoo is up: `python post_to_odoo.py --check` → should print `✓ Connected`.

---

## 1. FRAME THE PROBLEM (45s)

**SAY:** "Vendor invoices arrive as PDFs — Amazon, Google, Atlassian, and so on —
and today someone keys each one into Odoo by hand. I built an agent that does that
end to end, but, just as importantly, **knows when to stop and ask a human**.
I focused on the hardest, highest-risk part — the extract-validate-decide core —
and stubbed the email inbox and wired a real Odoo write on the other side."

---

## 2. ARCHITECTURE IN ONE BREATH (1.5 min)

**DO:** show the pipeline (from `DESIGN.md` or just describe).

**SAY:** "Four stages. **Ingest** a PDF — I mock the email inbox as a folder.
**Extract** with Gemini — I send the PDF straight to the model, which also
normalizes dates to ISO, names to lowercase, currency to ISO codes. **Validate**
in plain Python — completeness, the arithmetic, and cross-checks against the
Approved Supplier List. **Decide** deterministically, then either write a Vendor
Bill to Odoo or flag it.

The one decision I'd underline: **the LLM extracts, but it never decides.** Gemini
gives me structured data plus a confidence score; a deterministic rules engine
makes the post-or-flag call. Compliance can't hinge on a model that might answer
differently next time — this way the decision is auditable, reproducible, and I
unit-test it without spending a token."

---

## 3. LIVE RUN — THE HEART (2.5 min)

**DO:**
```bash
python main.py
```
**SAY (while it runs):** "It's making real Gemini calls on all eight sample
invoices now."

**DO:** point at the results table, walk the **Decision** column.

**SAY:** "Eight invoices, and the sample pack is designed to hit every rule:
- **Five auto-post** — complete, approved vendor, not duplicates, confident.
- **Northwind → NEW_VENDOR_SE** — it's not on the Approved Supplier List, so I do
  not post it; it routes to a Supplier Evaluation.
- **The Atlassian resend → DUPLICATE** — same invoice number as one I already
  processed this run; caught by the ledger.
- **GitHub → INCOMPLETE** — the PDF genuinely has no invoice number, so it's held
  for a human. Crucially, the model returned *null* and a confidence of zero — it
  didn't invent one. That 'never fabricate' behavior is the whole game in finance."

**DO (optional):** open `outputs/08_GitHub_missing_number.json`.
**SAY:** "Every decision is explained — `reasons`, a `next_action`, the supplier
match, and the audit line. This JSON is exactly what flows downstream."

---

## 4. SHOW THE SUPPLIER-LIST CONTROLS (1 min)

**DO:** open `data/approved_suppliers.csv`.
**SAY:** "The list is a **CSV a Finance person edits in Excel** — no code, no
deploy. It's read fresh on every run, so onboarding a vendor is a spreadsheet row.
And it's the source of truth for validation: I match the vendor, then cross-check
the invoice's currency and VAT against that vendor's registered profile. If AWS —
registered in USD — suddenly invoiced in euros, that's flagged **suspicious**."

---

## 5. LIVE RUN — THE TAIL (INTO ODOO) (2.5 min)

**DO:**
```bash
python post_to_odoo.py
```
**SAY:** "Now I push the five approved bills into Odoo over its API."

**DO:** switch to the Odoo tab → **Vendors → Bills** → refresh. Use the search ▾ →
**Group By → Vendor** (or type `atlassian`) to surface the agent's bills.

**SAY:** "Here are the five Vendor Bills the agent created."

**DO:** open the **Atlassian** bill.
**SAY:** "Full header — vendor, the invoice number as the reference, bill date,
due date. The line items came out of the PDF table. And the **chatter** —" (expand
it) "— has the audit line: which model, which **prompt version**, and why it
auto-posted. That's the brief's audit-logging requirement, in Odoo itself."

**SAY:** "They're **drafts** on purpose — the agent prepares, a human posts. And
notice **only the five approved invoices are here** — Northwind, GitHub, and the
duplicate are deliberately absent. That contrast *is* the human-in-the-loop."

**DO (optional, strong):** re-run `python post_to_odoo.py`.
**SAY:** "Run it again — every one says **skipped_duplicate**. It never
double-enters a bill; the guard is enforced both in my ledger and against Odoo."

---

## 6. TRADE-OFFS & WHAT'S NEXT (1 min)

**SAY:** "What I deliberately deferred: the live email head — it's a folder, but
behind the same interface a real IMAP poller would feed. Credit notes and
multi-page PDFs I flag rather than risk a wrong booking. With more time: attach the
source PDF to each bill, register payment for already-paid receipts, and move the
duplicate ledger to a database. I also iterated the prompt live once — v1.0.0
mis-read Sentry's vendor name, v1.1.0 fixed it — and that's versioned and in the
audit trail."

**SAY (close):** "So: a small but complete slice — real extraction, real
compliance logic, real Odoo write — and clear seams for the parts I stubbed."

---

## ANTICIPATED QUESTIONS (crisp answers)

- **"Why Gemini and not Claude?"** — Provider-agnostic by design: `llm_service` is
  the interface, `gemini_service` the only file that knows the SDK. Swap in one file.
- **"How accurate is the extraction?"** — On the 8 samples, field-perfect after the
  v1.1.0 prompt. I guard every field in Python (ISO date, valid currency, numeric
  amounts) and cross-check arithmetic and the supplier profile, so a bad extraction
  gets caught and flagged rather than posted.
- **"What if the LLM hallucinates a value?"** — Three nets: the 'never invent →
  null + low confidence' instruction, the arithmetic check (line items vs total),
  and the confidence threshold. Any of them trips → human review.
- **"What happens when the model call fails?"** — Retries with backoff, then a
  fallback model, then it's flagged ERROR for a human — never a crash, never a
  silent bad post. (Saw this live during the build and it self-recovered.)
- **"How do you stop duplicates?"** — Vendor + invoice number, checked in a
  persistent ledger *and* against existing bills in Odoo before creating.
- **"Is auto-posting safe?"** — Auto-post requires ALL of: complete, approved
  vendor, not duplicate, confident, arithmetic-consistent. Bills land as draft; a
  human confirms. Thresholds are config, not code.
- **"Why CSV for suppliers?"** — A non-technical Finance/Procurement owner can
  maintain it in Excel. Production would be a DB with an approval UI.

---

## IF SOMETHING BREAKS LIVE
- Gemini glitch on a PDF → it'll retry/fallback or flag ERROR; **say** "that's the
  failure path working — it escalates instead of guessing." Re-run that one:
  `python main.py data/inbox/<file>.pdf`.
- Odoo connection → `python post_to_odoo.py --check`; if down, `cd deploy/odoo &&
  docker compose up -d`, wait 30s.
- Worst case, the JSON in `outputs/` already proves the decisions without Odoo.
```
