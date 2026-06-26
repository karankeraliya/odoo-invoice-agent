# Bringing up a local Odoo (for the tail)

The agent writes Vendor Bills into Odoo over **XML-RPC**. You need a local Odoo
running first. Docker is the cleanest path on Windows; a manual install also works.

---

## Option A — Docker (recommended)

### 1. Install Docker Desktop
Install **Docker Desktop for Windows** (https://www.docker.com/products/docker-desktop/),
launch it, and wait until it says "Engine running". (WSL2 backend is fine.)

### 2. Start Odoo + Postgres
From the project root, in Git Bash or PowerShell:
```bash
cd deploy/odoo
docker compose up -d
```
First run pulls the images (a few minutes). Check both are up:
```bash
docker compose ps
```

### 3. Create the database
1. Open **http://localhost:8069** in your browser.
2. You'll see "Create Database". Fill in:
   - **Master Password**: `admin` (the image default; fine for local)
   - **Database Name**: `huma`  ← remember this; it's your `ODOO_DB`
   - **Email**: `admin@huma.local`  ← this is your login = `ODOO_USER`
   - **Password**: pick one  ← this is your `ODOO_PASSWORD`
   - Country: United Kingdom (sets GBP nicely), check "Demo data" is **off**.
3. Click **Create database**. It logs you in.

### 4. Install the Invoicing/Accounting app
Vendor Bills (`account.move`, type `in_invoice`) need the accounting module.
- Go to **Apps**, remove the "Apps" filter, search **Invoicing**, click **Activate**
  (Community edition). This installs the `account` module.

### 5. (If testing EUR/GBP/USD) enable multi-currency
Our sample invoices span USD/EUR/GBP. To let bills carry their own currency:
- **Settings → Accounting → Currencies → Multi-Currencies**: enable it.
- **Settings → Accounting → Currencies**: make sure USD, EUR, GBP are **active**.
- If you skip this, the agent still creates the bill — it just falls back to the
  company currency and notes it (it never crashes on an unknown currency).

### 6. Point the agent at Odoo
In your `.env`:
```
ODOO_URL=http://localhost:8069
ODOO_DB=huma
ODOO_USER=admin@huma.local
ODOO_PASSWORD=<the password you chose>
ODOO_POST_BILLS=0      # 0 = create as draft (recommended for the demo), 1 = auto-post
```

### 7. Verify + run the tail
```bash
python post_to_odoo.py --check     # should print: ✓ Connected to Odoo ...
python main.py                      # produce AUTO_POST payloads in outbox/
python post_to_odoo.py             # create the Vendor Bills in Odoo
```
Then in Odoo: **Accounting → Vendors → Bills** — you'll see the created bills, each
with the agent's audit line in the chatter.

### Useful Docker commands
```bash
docker compose logs -f odoo     # watch logs
docker compose stop             # stop (keeps data)
docker compose down             # stop + remove containers (keeps named volumes)
docker compose down -v          # also wipe the database volumes (fresh start)
```

---

## Option B — Native install (no Docker)
Use the official Windows installer from https://www.odoo.com/page/download
(installs Odoo + PostgreSQL). Then create the `huma` database via the same web UI
at http://localhost:8069 and follow steps 3–7 above. Docker is preferred because
it's reproducible and easy to reset.

---

## Notes / assumptions
- **Draft by default.** `ODOO_POST_BILLS=0` creates bills in *draft* so a human can
  review before posting — matching the "human-in-the-loop" spirit. Set `=1` to
  auto-confirm during the demo.
- **Idempotent.** The tail skips a bill if one with the same vendor + reference
  already exists, so re-running won't double-enter.
- **Already-paid receipts** (AWS/Sentry) are still recorded as bills with a chatter
  note; we don't fabricate a payment. Register payment manually if you want the
  balance cleared.
