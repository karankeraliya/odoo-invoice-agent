"""Deterministic decision engine. NO LLM.

An ordered list of rules; each returns a Decision or None. The first rule that
fires wins -> that defines the precedence:

    ERROR -> DUPLICATE -> INCOMPLETE -> NEW_VENDOR_SE -> LOW_CONFIDENCE -> AUTO_POST

Each rule is a tiny, independently unit-testable function. Same input always
yields the same decision (auditable, reproducible).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Optional

from agent.config import settings
from agent.schema import (ConsistencyResult, Decision, ExtractedInvoice,
                          GuardResult, Status, SupplierMatch)

log = logging.getLogger(__name__)


@dataclass
class DecisionContext:
    ok: bool                       # extraction succeeded
    error: str
    extraction: Optional[ExtractedInvoice]
    guard: Optional[GuardResult]
    supplier: SupplierMatch
    is_duplicate: bool
    duplicate_ref: Optional[str] = None
    consistency: Optional[ConsistencyResult] = None


def _rule_error(ctx: DecisionContext) -> Optional[Decision]:
    if ctx.ok and ctx.extraction is not None:
        return None
    return Decision(
        status=Status.ERROR,
        reasons=[ctx.error or "Extraction failed; no usable data."],
        next_action="Technical failure - route to engineering/ops; retry once "
                    "resolved. Do NOT post.",
        requires_human=True,
    )


def _rule_duplicate(ctx: DecisionContext) -> Optional[Decision]:
    if not ctx.is_duplicate:
        return None
    inv = ctx.extraction
    ref = inv.invoice_number if inv else "?"
    msg = f"Invoice '{ref}' from this vendor was already entered"
    if ctx.duplicate_ref:
        msg += f" ({ctx.duplicate_ref})"
    return Decision(
        status=Status.REVIEW_DUPLICATE,
        reasons=[msg + "."],
        next_action="Do not post. Likely a resend/reminder of an already-booked "
                    "bill; confirm and discard.",
        requires_human=True,
    )


def _rule_incomplete(ctx: DecisionContext) -> Optional[Decision]:
    missing = ctx.guard.missing_mandatory if ctx.guard else []
    if not missing:
        return None
    return Decision(
        status=Status.REVIEW_INCOMPLETE,
        reasons=[f"Mandatory field(s) missing: {', '.join(missing)}."],
        next_action="Do not post. Notify AP to obtain the missing data / a "
                    "corrected invoice from the vendor.",
        requires_human=True,
    )


def _rule_new_vendor(ctx: DecisionContext) -> Optional[Decision]:
    m = ctx.supplier
    if m.status == "matched" and m.approved:
        return None
    if m.status == "ambiguous":
        return None  # handled by low-confidence rule (needs human to confirm vendor)
    inv = ctx.extraction
    vendor = inv.vendor_name if inv else "unknown"
    if m.status == "matched" and not m.approved:
        return Decision(
            status=Status.REVIEW_NEW_VENDOR_SE,
            reasons=[f"Vendor '{vendor}' is on the list but Status="
                     f"'{m.supplier_status}', not Approved."],
            next_action="Route to Finance/Procurement: supplier not in Approved "
                        "state. Do not post until re-approved.",
            requires_human=True,
        )
    return Decision(
        status=Status.REVIEW_NEW_VENDOR_SE,
        reasons=[f"Vendor '{vendor}' is not on the Approved Supplier List "
                 f"(best match score {m.score})."],
        next_action="Route to Finance/Procurement for Supplier Evaluation (SE). "
                    "Once approved & added, re-process this invoice.",
        requires_human=True,
    )


def _rule_suspicious(ctx: DecisionContext) -> Optional[Decision]:
    """Approved vendor, but the invoice contradicts their registered profile in
    the Approved Supplier List (e.g. unexpected currency)."""
    if not ctx.consistency or not ctx.consistency.mismatches:
        return None
    return Decision(
        status=Status.REVIEW_SUSPICIOUS,
        reasons=ctx.consistency.mismatches,
        next_action="Do not post. Invoice contradicts the supplier's registered "
                    "profile - verify authenticity with Finance before proceeding.",
        requires_human=True,
    )


def _rule_low_confidence(ctx: DecisionContext) -> Optional[Decision]:
    reasons = []
    inv = ctx.extraction
    if ctx.supplier.status == "ambiguous":
        reasons.append(
            f"Vendor match is ambiguous (score {ctx.supplier.score} ~ "
            f"'{ctx.supplier.matched_name}'); needs human confirmation.")
    if inv and inv.confidence.overall < settings.confidence_threshold:
        reasons.append(
            f"Extraction confidence {inv.confidence.overall:.2f} is below "
            f"threshold {settings.confidence_threshold:.2f}.")
    if ctx.guard and not ctx.guard.arithmetic_ok:
        d = ctx.guard.arithmetic_detail
        reasons.append(
            f"Arithmetic mismatch: computed {d.get('computed_total')} vs stated "
            f"{d.get('stated_total')}.")
    if not reasons:
        return None
    return Decision(
        status=Status.REVIEW_LOW_CONFIDENCE,
        reasons=reasons,
        next_action="Hold for human verification before posting.",
        requires_human=True,
    )


def _rule_auto_post(ctx: DecisionContext) -> Decision:
    inv = ctx.extraction
    note = ""
    if inv and (inv.already_paid or inv.document_type == "receipt"):
        note = " Document is already paid (receipt/charged) - bill posted with " \
               "amount due 0 for the audit trail."
    return Decision(
        status=Status.AUTO_POST,
        reasons=["Complete, vendor approved, not a duplicate, confident, "
                 "arithmetic consistent." + note],
        next_action="Emit Odoo account.move (Vendor Bill) payload to outbox.",
        requires_human=False,
    )


_RULES: list[Callable[[DecisionContext], Optional[Decision]]] = [
    _rule_error,
    _rule_duplicate,
    _rule_incomplete,
    _rule_new_vendor,
    _rule_suspicious,
    _rule_low_confidence,
]


def decide(ctx: DecisionContext) -> Decision:
    for rule in _RULES:
        verdict = rule(ctx)
        if verdict is not None:
            log.debug("Decision: rule %s fired -> %s",
                      rule.__name__, verdict.status)
            return verdict
    verdict = _rule_auto_post(ctx)
    log.debug("Decision: no review rule fired -> %s", verdict.status)
    return verdict
