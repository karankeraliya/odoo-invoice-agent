"""Pydantic data contract.

Two concerns, kept separate:
  1. ExtractedInvoice  - exactly what the LLM is asked to return (already normalized).
  2. ValidationResult / Decision - what the deterministic engine produces.

The Odoo-ready account.move payload (OdooBill) lives in odoo.schema.
"""
from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field


# --------------------------------------------------------------------------- #
# 1. LLM extraction contract
# --------------------------------------------------------------------------- #
class LineItem(BaseModel):
    description: str = ""
    quantity: float = 1.0
    unit_price: float = 0.0
    amount: float = 0.0


class Confidence(BaseModel):
    """Model self-reported confidence (0.0-1.0). Used for REVIEW_LOW_CONFIDENCE."""
    overall: float = 0.0
    vendor_name: float = 0.0
    invoice_number: float = 0.0
    invoice_date: float = 0.0
    total_amount: float = 0.0


class ExtractedInvoice(BaseModel):
    """What Gemini returns. All normalization (ISO dates, lowercase names,
    ISO-4217 currency, numeric amounts) is the model's responsibility per the
    prompt; validate.py independently verifies it actually happened."""

    document_type: str = "invoice"           # invoice | receipt | credit_note | other
    vendor_name: Optional[str] = None         # lowercase
    vendor_legal_name: Optional[str] = None    # lowercase
    vendor_tax_id: Optional[str] = None
    invoice_number: Optional[str] = None       # receipt # maps here for receipts
    invoice_date: Optional[str] = None         # ISO-8601 YYYY-MM-DD
    due_date: Optional[str] = None             # ISO-8601 or null (paid/receipt)
    payment_terms: Optional[str] = None
    currency: Optional[str] = None             # ISO-4217 e.g. USD/EUR/GBP
    subtotal: Optional[float] = None
    tax_amount: Optional[float] = None
    total_amount: Optional[float] = None
    already_paid: bool = False
    line_items: List[LineItem] = Field(default_factory=list)
    confidence: Confidence = Field(default_factory=Confidence)
    warnings: List[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# 2. Validation + decision
# --------------------------------------------------------------------------- #
class SupplierMatch(BaseModel):
    status: str = "none"          # matched | ambiguous | none
    approved: bool = False
    supplier_id: Optional[str] = None
    matched_name: Optional[str] = None
    score: float = 0.0
    supplier_status: Optional[str] = None   # e.g. "Approved" / "Suspended"
    # Expected profile pulled from the Approved Supplier List (the source of truth
    # for what an approved vendor's invoices should look like).
    expected_currency: Optional[str] = None
    expected_vat_tax_id: Optional[str] = None
    expected_payment_terms: Optional[str] = None


class ConsistencyResult(BaseModel):
    """Extracted invoice vs. the matched supplier's expected profile (the excel)."""
    checked: bool = False
    mismatches: List[str] = Field(default_factory=list)   # hard -> REVIEW_SUSPICIOUS
    warnings: List[str] = Field(default_factory=list)      # soft -> surfaced only


class GuardResult(BaseModel):
    """Output of validate.py. `retryable` flags formatting failures that a
    repair re-prompt could fix (vs. genuine business gaps that it cannot)."""
    parsed: bool = False
    retryable: bool = False              # True -> worth a repair re-prompt
    hard_errors: List[str] = Field(default_factory=list)    # format violations
    missing_mandatory: List[str] = Field(default_factory=list)
    arithmetic_ok: bool = True
    arithmetic_detail: dict = Field(default_factory=dict)


class Decision(BaseModel):
    status: str                          # AUTO_POST | REVIEW_* | ERROR
    reasons: List[str] = Field(default_factory=list)
    next_action: str = ""
    requires_human: bool = True


# --------------------------------------------------------------------------- #
# Decision status constants
# --------------------------------------------------------------------------- #
class Status:
    AUTO_POST = "AUTO_POST"
    REVIEW_DUPLICATE = "REVIEW_DUPLICATE"
    REVIEW_INCOMPLETE = "REVIEW_INCOMPLETE"
    REVIEW_NEW_VENDOR_SE = "REVIEW_NEW_VENDOR_SE"
    REVIEW_SUSPICIOUS = "REVIEW_SUSPICIOUS"
    REVIEW_LOW_CONFIDENCE = "REVIEW_LOW_CONFIDENCE"
    ERROR = "ERROR"
