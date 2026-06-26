"""Pure-Python guard over the LLM output. NO LLM here.

Two kinds of findings, deliberately separated:
  - hard_errors  -> the model failed to FORMAT/NORMALIZE as instructed
                    (date not ISO, bad currency, non-numeric amount, name not
                    lowercase, unparseable JSON). These are *retryable*: a repair
                    re-prompt / stronger model could fix them.
  - missing_mandatory -> a required business field is genuinely absent in the
                    document (e.g. GitHub has no invoice number). NOT retryable;
                    flows to decide.py as REVIEW_INCOMPLETE.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime

from agent.config import settings
from agent.schema import ExtractedInvoice, GuardResult

log = logging.getLogger(__name__)

# The format guard only checks that currency is a *well-formed* 3-letter code
# (i.e. Gemini normalized a symbol like '$' into a code). It is intentionally NOT
# a business check: WHICH currency is valid for a given vendor is decided against
# the Approved Supplier List (suppliers.consistency_check), not a list we maintain.
_CURRENCY_CODE = re.compile(r"^[A-Z]{3}$")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Business-mandatory fields (brief's "Data to extract").
_MANDATORY = [
    "vendor_name", "invoice_number", "invoice_date",
    "total_amount", "currency", "payment_terms",
]


def _is_iso_date(v: str) -> bool:
    if not _ISO_DATE.match(v or ""):
        return False
    try:
        datetime.strptime(v, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def guard(raw: dict) -> GuardResult:
    """Validate a raw LLM JSON dict. Designed to be injected into LLMService."""
    res = GuardResult()

    # 1. Structural parse -------------------------------------------------- #
    try:
        inv = ExtractedInvoice(**raw)
    except Exception as e:  # noqa: BLE001
        res.parsed = False
        res.retryable = True
        res.hard_errors = [f"JSON did not match schema: {e}"]
        log.warning("Guard: JSON did not match schema: %s", e)
        return res
    res.parsed = True

    hard: list[str] = []

    # 2. Format / normalization guards (retryable) ------------------------- #
    if inv.invoice_date and not _is_iso_date(inv.invoice_date):
        hard.append(f"invoice_date '{inv.invoice_date}' is not ISO-8601 YYYY-MM-DD")
    if inv.due_date and not _is_iso_date(inv.due_date):
        hard.append(f"due_date '{inv.due_date}' is not ISO-8601 YYYY-MM-DD")
    if inv.currency and not _CURRENCY_CODE.match(inv.currency):
        hard.append(f"currency '{inv.currency}' is not a well-formed 3-letter code "
                    f"(expected an uppercase ISO-4217 code, e.g. USD)")
    for fld in ("subtotal", "tax_amount", "total_amount"):
        val = getattr(inv, fld)
        if val is not None and not _is_number(val):
            hard.append(f"{fld} '{val}' is not numeric")
    for name_fld in ("vendor_name", "vendor_legal_name"):
        val = getattr(inv, name_fld)
        if val and val != val.lower():
            hard.append(f"{name_fld} '{val}' is not lowercase")

    res.hard_errors = hard
    res.retryable = bool(hard)

    # 3. Completeness (business gap, NOT retryable) ------------------------ #
    missing = []
    for fld in _MANDATORY:
        val = getattr(inv, fld)
        if val is None or (isinstance(val, str) and not val.strip()):
            missing.append(fld)
    if not inv.line_items:
        missing.append("line_items")
    # due_date required only when the bill is actually payable.
    payable = not (inv.already_paid or inv.document_type == "receipt")
    if payable and not inv.due_date:
        missing.append("due_date")
    res.missing_mandatory = missing

    # 4. Arithmetic sanity ------------------------------------------------- #
    res.arithmetic_ok, res.arithmetic_detail = _check_arithmetic(inv)

    log.debug("Guard: parsed=%s retryable=%s hard_errors=%s missing=%s arithmetic_ok=%s",
              res.parsed, res.retryable, res.hard_errors, res.missing_mandatory,
              res.arithmetic_ok)
    if res.hard_errors:
        log.warning("Guard: format/normalization issues %s", res.hard_errors)
    if res.missing_mandatory:
        log.info("Guard: missing mandatory field(s) %s", res.missing_mandatory)
    if not res.arithmetic_ok:
        log.warning("Guard: arithmetic mismatch %s", res.arithmetic_detail)
    return res


def _check_arithmetic(inv: ExtractedInvoice) -> tuple[bool, dict]:
    if inv.total_amount is None or not inv.line_items:
        return True, {"checked": False, "reason": "insufficient data"}
    line_sum = round(sum((li.amount or 0.0) for li in inv.line_items), 2)
    base = inv.subtotal if inv.subtotal is not None else line_sum
    tax = inv.tax_amount or 0.0
    computed = round(base + tax, 2)
    ok = abs(computed - inv.total_amount) <= settings.arithmetic_tolerance
    return ok, {
        "checked": True,
        "line_sum": line_sum,
        "subtotal": inv.subtotal,
        "tax": tax,
        "computed_total": computed,
        "stated_total": inv.total_amount,
        "matches": ok,
    }
