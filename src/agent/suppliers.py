"""Approved Supplier List loading + fuzzy vendor matching.

The LLM lowercases vendor names; supplier-list names are mixed case. We normalize
both sides (strip punctuation + common legal suffixes) before fuzzy comparison so
'functional software, inc. (sentry)' matches list entry 'Functional Software, Inc.'.
"""
from __future__ import annotations

import csv
import logging
import re
from pathlib import Path
from typing import Optional

from rapidfuzz import fuzz

from agent.config import settings
from agent.schema import ConsistencyResult, ExtractedInvoice, SupplierMatch

log = logging.getLogger(__name__)

_SUFFIXES = {
    "ltd", "limited", "inc", "incorporated", "llc", "plc", "pty", "gmbh",
    "sarl", "sa", "ag", "bv", "co", "corp", "corporation", "company", "kk",
}


def _normalize(name: str) -> str:
    if not name:
        return ""
    s = name.lower()
    s = re.sub(r"\(.*?\)", " ", s)          # drop parentheticals e.g. (sentry)
    s = re.sub(r"[^a-z0-9 ]+", " ", s)       # punctuation -> space
    tokens = [t for t in s.split() if t and t not in _SUFFIXES]
    return " ".join(tokens)


def _normalize_brand(name: str) -> str:
    """Like _normalize but KEEPS words inside parentheticals (the brand), so a
    brand shorthand like 'sentry' can still match 'Functional Software, Inc.
    (Sentry)'. Used only with token_set_ratio (subset-tolerant)."""
    if not name:
        return ""
    s = re.sub(r"[^a-z0-9 ]+", " ", name.lower())
    tokens = [t for t in s.split() if t and t not in _SUFFIXES]
    return " ".join(tokens)


# Map the SME-friendly CSV column headers (same as the source spreadsheet) to the
# internal field names the code uses. SMEs edit the CSV in Excel/Sheets; as long
# as these column headers stay, adding/approving a supplier needs no code change.
_HEADER_MAP = {
    "Supplier ID": "supplier_id",
    "Vendor (Partner) Name": "vendor_name",
    "Registered / Legal Name": "legal_name",
    "Category": "category",
    "Status": "status",
    "Default Payment Terms": "default_payment_terms",
    "Currency": "currency",
    "VAT / Tax ID": "vat_tax_id",
    "Date Approved": "date_approved",
    "Approved By": "approved_by",
    "Notes": "notes",
}


def load_suppliers(path: Optional[str] = None) -> list[dict]:
    """Read the Approved Supplier List from CSV at call time (no caching), so a
    freshly edited list is picked up on the next run without any code change.
    Tolerant of the Excel UTF-8 BOM and surrounding whitespace."""
    p = Path(path) if path else settings.suppliers_path
    if not p.exists():
        log.error("Approved Supplier List not found at %s - all vendors will be "
                  "treated as new (REVIEW_NEW_VENDOR_SE).", p)
        return []
    suppliers: list[dict] = []
    with open(p, newline="", encoding="utf-8-sig") as f:
        for raw in csv.DictReader(f):
            rec = {
                _HEADER_MAP.get((k or "").strip(), (k or "").strip()):
                    (v.strip() if isinstance(v, str) else v)
                for k, v in raw.items()
            }
            if not rec.get("vendor_name"):
                continue  # skip blank / note rows
            rec["_norm_vendor"] = _normalize(rec.get("vendor_name", ""))
            rec["_norm_legal"] = _normalize(rec.get("legal_name", ""))
            rec["_brand_vendor"] = _normalize_brand(rec.get("vendor_name", ""))
            suppliers.append(rec)
    log.debug("Loaded %d approved supplier(s) from %s", len(suppliers), p)
    return suppliers


def match_vendor(vendor_name: Optional[str],
                 suppliers: Optional[list[dict]] = None) -> SupplierMatch:
    """Best fuzzy match of an extracted vendor name against the approved list.

    status: matched (>= threshold) | ambiguous (grey band) | none.
    approved is True only when matched AND the supplier's Status == 'Approved'.
    """
    if not vendor_name:
        log.debug("Vendor match: no vendor_name extracted -> status=none")
        return SupplierMatch(status="none", approved=False, score=0.0)

    suppliers = suppliers if suppliers is not None else load_suppliers()
    target = _normalize(vendor_name)
    target_brand = _normalize_brand(vendor_name)

    best, best_score = None, 0.0
    for s in suppliers:
        score = max(
            fuzz.token_sort_ratio(target, s["_norm_vendor"]),
            fuzz.token_sort_ratio(target, s["_norm_legal"]),
            # subset-tolerant: a brand shorthand ('sentry') still matches the
            # full registered name that contains it.
            fuzz.token_set_ratio(target_brand, s.get("_brand_vendor", "")),
        )
        if score > best_score:
            best, best_score = s, score

    hi = settings.fuzzy_match_threshold
    lo = settings.fuzzy_ambiguous_floor

    if best is None or best_score < lo:
        log.info("Vendor match: '%s' -> none (best score %.1f < floor %.0f)",
                 vendor_name, best_score, lo)
        return SupplierMatch(status="none", approved=False, score=round(best_score, 1))

    # Pull the expected profile straight from the Approved Supplier List row.
    profile = dict(
        supplier_id=best.get("supplier_id"), matched_name=best.get("vendor_name"),
        supplier_status=best.get("status"), score=round(best_score, 1),
        expected_currency=best.get("currency"),
        expected_vat_tax_id=best.get("vat_tax_id"),
        expected_payment_terms=best.get("default_payment_terms"),
    )

    if best_score < hi:
        log.info("Vendor match: '%s' -> ambiguous '%s' (score %.1f, in [%.0f,%.0f))",
                 vendor_name, profile["matched_name"], best_score, lo, hi)
        return SupplierMatch(status="ambiguous", approved=False, **profile)

    is_approved = str(best.get("status", "")).strip().lower() == "approved"
    log.info("Vendor match: '%s' -> matched '%s' (score %.1f, status=%s, approved=%s)",
             vendor_name, profile["matched_name"], best_score,
             profile["supplier_status"], is_approved)
    return SupplierMatch(status="matched", approved=is_approved, **profile)


def _norm_id(v: str) -> str:
    """Normalize a VAT/tax id for comparison: keep alphanumerics, uppercase."""
    return re.sub(r"[^a-z0-9]+", "", (v or "").lower())


def _norm_terms(v: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (v or "").lower())


def consistency_check(inv: ExtractedInvoice, match: SupplierMatch) -> ConsistencyResult:
    """Validate the extracted invoice against the matched supplier's expected
    profile from the Approved Supplier List. Only meaningful for an approved
    match (unknown/ambiguous vendors are handled by other rules first).

    currency mismatch -> hard mismatch (drives REVIEW_SUSPICIOUS).
    VAT-id / payment-terms mismatch -> soft warning (text varies; surfaced only).
    """
    res = ConsistencyResult()
    if not (match.status == "matched" and match.approved):
        return res
    res.checked = True
    log.debug("Consistency check vs supplier '%s' (expected currency=%s)",
              match.matched_name, match.expected_currency)

    # Currency (hard) ------------------------------------------------------ #
    if inv.currency and match.expected_currency:
        if inv.currency.upper() != match.expected_currency.upper():
            res.mismatches.append(
                f"currency '{inv.currency}' does not match this supplier's "
                f"registered currency '{match.expected_currency}'")

    # VAT / Tax ID (soft) -------------------------------------------------- #
    if inv.vendor_tax_id and match.expected_vat_tax_id:
        a, b = _norm_id(inv.vendor_tax_id), _norm_id(match.expected_vat_tax_id)
        if a and b and a not in b and b not in a:
            res.warnings.append(
                f"VAT/Tax ID '{inv.vendor_tax_id}' differs from the registered "
                f"'{match.expected_vat_tax_id}'")

    # Payment terms (soft) ------------------------------------------------- #
    if inv.payment_terms and match.expected_payment_terms:
        a, b = _norm_terms(inv.payment_terms), _norm_terms(match.expected_payment_terms)
        if a and b and a not in b and b not in a:
            res.warnings.append(
                f"payment terms '{inv.payment_terms}' differ from the registered "
                f"default '{match.expected_payment_terms}'")

    if res.mismatches:
        log.warning("Consistency: hard mismatch(es) %s", res.mismatches)
    if res.warnings:
        log.info("Consistency: soft warning(s) %s", res.warnings)
    return res
