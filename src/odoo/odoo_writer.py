"""The tail — write Vendor Bills into Odoo via XML-RPC.

Consumes the Odoo-ready payloads the heart emits to outbox/ and creates
`account.move` records (move_type='in_invoice'). Kept fully decoupled from the
extraction pipeline: it only needs the JSON payloads, so it can run on a
different schedule / machine / against a different Odoo.

Design choices (assumptions noted for the brief):
  - Idempotent: before creating, search for an existing bill with the same
    (partner, ref, move_type). If found, skip - never double-enter. This mirrors
    the heart's duplicate ledger, but enforced at the system of record too.
  - Vendor partner auto-resolved/created (res.partner, supplier_rank=1).
  - Bills are created as DRAFT by default (ODOO_POST_BILLS=0). Auto-posting to
    'posted' is opt-in, because posting needs valid accounting config and is the
    irreversible step a human may want to gate.
  - Audit trail: the agent's audit line is posted to the bill's chatter
    (message_post) - the brief's audit-logging requirement.
  - Already-paid docs (receipts): we still create the bill for the record and
    note in chatter that it was already paid; we do NOT fabricate a payment.
"""
from __future__ import annotations

import base64
import json
import logging
import xmlrpc.client
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from agent.config import settings

log = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# Pure mapping (no network) - unit-testable
# --------------------------------------------------------------------------- #
def build_move_vals(payload: dict, partner_id: int,
                    currency_id: Optional[int],
                    tax_ids: Optional[list] = None) -> dict:
    """Map an outbox odoo_payload dict to Odoo account.move create() vals.
    If tax_ids is given, apply them to every line so Odoo computes the taxed
    total (e.g. Communere's 20% VAT)."""
    lines = []
    for li in payload.get("invoice_line_ids", []):
        line = {
            "name": li.get("name") or "/",
            "quantity": li.get("quantity") or 1.0,
            "price_unit": li.get("price_unit") or 0.0,
        }
        if tax_ids:
            line["tax_ids"] = [(6, 0, tax_ids)]
        lines.append((0, 0, line))
    vals = {
        "move_type": payload.get("move_type", "in_invoice"),
        "partner_id": partner_id,
        "ref": payload.get("ref") or False,
        "invoice_date": payload.get("invoice_date") or False,
        "invoice_date_due": payload.get("invoice_date_due") or False,
        "invoice_line_ids": lines,
        "narration": payload.get("narration") or "",
    }
    if currency_id:
        vals["currency_id"] = currency_id
    return vals


def build_attachment_vals(filename: str, pdf_bytes: bytes, move_id: int) -> dict:
    """ir.attachment vals that link the source PDF to the bill (shows in the
    bill's attachment/preview panel and chatter)."""
    return {
        "name": filename,
        "datas": base64.b64encode(pdf_bytes).decode("ascii"),
        "res_model": "account.move",
        "res_id": move_id,
        "mimetype": "application/pdf",
    }


# --------------------------------------------------------------------------- #
# XML-RPC client
# --------------------------------------------------------------------------- #
class OdooError(Exception):
    pass


@dataclass
class PostResult:
    payload_file: str
    status: str                 # created | posted | skipped_duplicate | error
    move_id: Optional[int] = None
    ref: Optional[str] = None
    partner: Optional[str] = None
    message: str = ""


class OdooClient:
    def __init__(self, url=None, db=None, user=None, password=None):
        self.url = (url or settings.odoo_url).rstrip("/")
        self.db = db or settings.odoo_db
        self.user = user or settings.odoo_user
        self.password = password or settings.odoo_password
        self.uid: Optional[int] = None
        self._models = None

    # -- connection -------------------------------------------------------- #
    def connect(self) -> int:
        log.info("Connecting to Odoo at %s (db=%s, user=%s)",
                 self.url, self.db, self.user)
        try:
            common = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/common")
            self.uid = common.authenticate(self.db, self.user, self.password, {})
        except Exception as e:  # noqa: BLE001
            log.error("Could not reach Odoo at %s: %s", self.url, e)
            raise OdooError(f"Could not reach Odoo at {self.url}: {e}") from e
        if not self.uid:
            log.error("Odoo auth failed for user '%s' on db '%s' "
                      "(check ODOO_DB/ODOO_USER/ODOO_PASSWORD).", self.user, self.db)
            raise OdooError(
                f"Authentication failed for user '{self.user}' on db '{self.db}'. "
                f"Check ODOO_DB / ODOO_USER / ODOO_PASSWORD.")
        self._models = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/object")
        log.info("Connected to Odoo (uid=%s)", self.uid)
        return self.uid

    def _kw(self, model, method, args, kwargs=None):
        return self._models.execute_kw(
            self.db, self.uid, self.password, model, method, args, kwargs or {})

    # -- lookups ----------------------------------------------------------- #
    def currency_id(self, code: Optional[str]) -> Optional[int]:
        if not code:
            return None
        res = self._kw("res.currency", "search_read",
                       [[["name", "=", code.upper()]]],
                       {"fields": ["id"], "limit": 1, "context": {"active_test": False}})
        return res[0]["id"] if res else None

    def ensure_partner(self, name: str, vat: Optional[str] = None) -> int:
        """Find a vendor partner by (case-insensitive) name, else create it."""
        found = self._kw("res.partner", "search_read",
                         [[["name", "=ilike", name]]], {"fields": ["id"], "limit": 1})
        if found:
            return found[0]["id"]
        vals = {"name": name, "supplier_rank": 1, "company_type": "company"}
        if vat:
            vals["vat"] = vat
        return self._kw("res.partner", "create", [vals])

    def find_existing_bill(self, partner_id: int, ref: Optional[str]) -> Optional[int]:
        if not ref:
            return None
        res = self._kw("account.move", "search_read",
                       [[["move_type", "=", "in_invoice"],
                         ["partner_id", "=", partner_id],
                         ["ref", "=", ref]]],
                       {"fields": ["id"], "limit": 1})
        return res[0]["id"] if res else None

    def ensure_purchase_tax(self, rate: float) -> Optional[int]:
        """Find a purchase tax at this percent rate, or create one. Lets bills
        carry the invoice's actual VAT rate even without a fiscal localization."""
        if not rate:
            return None
        found = self._kw("account.tax", "search_read",
                         [[["type_tax_use", "=", "purchase"],
                           ["amount_type", "=", "percent"], ["amount", "=", rate]]],
                         {"fields": ["id"], "limit": 1})
        if found:
            return found[0]["id"]
        return self._kw("account.tax", "create", [{
            "name": f"{rate:g}% (auto)", "amount": rate,
            "amount_type": "percent", "type_tax_use": "purchase",
        }])

    def attach_pdf(self, move_id: int, filename: str, pdf_bytes: bytes) -> int:
        """Attach the source PDF to the bill so an auditor can open the original."""
        return self._kw("ir.attachment", "create",
                        [build_attachment_vals(filename, pdf_bytes, move_id)])

    # -- main action ------------------------------------------------------- #
    def post_payload(self, payload: dict, payload_file: str = "",
                     audit_log: str = "", already_paid: bool = False,
                     pdf_bytes: Optional[bytes] = None,
                     pdf_name: str = "") -> PostResult:
        partner_name = payload.get("partner_hint") or "Unknown Vendor"
        ref = payload.get("ref")
        log.info("Posting bill: file=%s vendor='%s' ref=%s",
                 payload_file, partner_name, ref)
        try:
            partner_id = self.ensure_partner(partner_name)
            log.debug("Resolved partner '%s' -> id=%s", partner_name, partner_id)

            existing = self.find_existing_bill(partner_id, ref)
            if existing:
                log.info("Skipping %s: bill already exists (move_id=%s, ref=%s)",
                         payload_file, existing, ref)
                return PostResult(payload_file, "skipped_duplicate", move_id=existing,
                                  ref=ref, partner=partner_name,
                                  message="A bill with this vendor+ref already exists.")

            cid = self.currency_id(payload.get("currency"))
            tax_ids = None
            rate = payload.get("tax_rate")
            if rate:
                tid = self.ensure_purchase_tax(rate)
                tax_ids = [tid] if tid else None
            vals = build_move_vals(payload, partner_id, cid, tax_ids=tax_ids)
            move_id = self._kw("account.move", "create", [vals])
            log.info("Created account.move id=%s (ref=%s, currency_id=%s, tax_ids=%s)",
                     move_id, ref, cid, tax_ids)

            # Attach the source PDF (best-effort).
            if pdf_bytes:
                try:
                    self.attach_pdf(move_id, pdf_name or "invoice.pdf", pdf_bytes)
                    log.debug("Attached PDF '%s' to move_id=%s", pdf_name, move_id)
                except Exception as e:  # noqa: BLE001
                    log.warning("Could not attach PDF to move_id=%s: %s", move_id, e)

            # Audit trail -> chatter.
            body = audit_log or "Created by invoice agent."
            if already_paid:
                body += (" NOTE: source document was already paid (receipt/charged); "
                         "no payable expected - register payment manually if required.")
            try:
                self._kw("account.move", "message_post", [[move_id]], {"body": body})
            except Exception as e:  # noqa: BLE001 - chatter is best-effort
                log.warning("Could not post audit chatter to move_id=%s: %s", move_id, e)

            status = "created"
            if settings.odoo_post_bills:
                self._kw("account.move", "action_post", [[move_id]])
                status = "posted"

            log.info("Bill %s for %s: move_id=%s ref=%s", status,
                     payload_file, move_id, ref)
            return PostResult(payload_file, status, move_id=move_id, ref=ref,
                              partner=partner_name,
                              message=f"{status} as {payload.get('move_type')}")
        except OdooError:
            raise
        except Exception as e:  # noqa: BLE001
            log.error("Failed to post %s (ref=%s): %s", payload_file, ref, e)
            return PostResult(payload_file, "error", ref=ref, partner=partner_name,
                              message=str(e))


# --------------------------------------------------------------------------- #
# Outbox helpers (shared by main.py's auto-post step and post_to_odoo.py)
# --------------------------------------------------------------------------- #
# Statuses that mean "this bill is now accounted for in Odoo" - safe to archive
# so it isn't re-scanned on every future run. 'error' is NOT here: a failed post
# stays in the outbox and is retried next time Odoo is reachable.
POSTED_OK = {"created", "posted", "skipped_duplicate"}


def archive_outbox_file(path: Path) -> Optional[Path]:
    """Move a successfully-posted payload to outbox/posted/ so it stays out of the
    next run's flush (Odoo idempotency would skip it anyway, but archiving keeps
    the outbox bounded and leaves an audit trail of what was posted)."""
    dest_dir = settings.outbox_dir / "posted"
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / path.name
        path.replace(dest)           # atomic within the same filesystem
        log.debug("Archived posted payload %s -> %s", path.name, dest)
        return dest
    except OSError as e:
        log.warning("Could not archive %s to %s: %s", path.name, dest_dir, e)
        return None


def post_payload_file(client: OdooClient, path: Path) -> PostResult:
    """Read one outbox *.odoo.json, locate its source PDF in the inbox (to attach),
    and post it through the given connected client."""
    obj = json.loads(path.read_text(encoding="utf-8"))
    src_name = obj.get("source_file", "")
    pdf_path = settings.inbox_dir / src_name if src_name else None
    pdf_bytes = pdf_path.read_bytes() if (pdf_path and pdf_path.exists()) else None
    return client.post_payload(
        payload=obj.get("odoo_payload", obj),    # tolerate old flat format
        payload_file=path.name,
        audit_log=obj.get("audit_log", ""),
        already_paid=obj.get("already_paid", False),
        pdf_bytes=pdf_bytes,
        pdf_name=src_name,
    )
