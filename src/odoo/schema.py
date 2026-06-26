"""Odoo-ready payload contract (account.move, Vendor Bill).

The extraction core builds these from an ExtractedInvoice (see agent.report);
the tail (odoo_writer) consumes the serialized form and posts it over XML-RPC.
"""
from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field


class OdooLine(BaseModel):
    name: str
    quantity: float
    price_unit: float


class OdooBill(BaseModel):
    move_type: str = "in_invoice"
    ref: Optional[str] = None                # vendor invoice number
    partner_hint: Optional[str] = None       # vendor name for partner resolution
    matched_supplier_id: Optional[str] = None
    invoice_date: Optional[str] = None
    invoice_date_due: Optional[str] = None
    currency: Optional[str] = None
    tax_rate: Optional[float] = None         # percent, applied to lines (0/None = none)
    invoice_line_ids: List[OdooLine] = Field(default_factory=list)
    amount_total: Optional[float] = None
    amount_due: Optional[float] = None       # 0 when already_paid
    narration: str = ""
