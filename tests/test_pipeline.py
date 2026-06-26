"""Offline test suite for the decision core.

These tests do NOT call Gemini. They feed hand-built ExtractedInvoice fixtures
(transcribed from the 8 sample PDFs) through the real guard -> supplier-match ->
duplicate -> decide path, proving the heart produces the correct status for every
sample before a single API call is made.

Run:  pytest -q
"""
import tempfile
from pathlib import Path

from agent.decide import DecisionContext, decide
from agent.ledger import Ledger
from agent.schema import (Confidence, ExtractedInvoice, LineItem, Status,
                          SupplierMatch)
from agent.suppliers import consistency_check, match_vendor
from agent.validate import guard


# --------------------------------------------------------------------------- #
# Fixtures transcribed from the sample PDFs (what a correct Gemini run yields).
# --------------------------------------------------------------------------- #
def _inv(**kw) -> ExtractedInvoice:
    base = dict(
        document_type="invoice", vendor_name=None, vendor_legal_name=None,
        vendor_tax_id=None, invoice_number=None, invoice_date=None, due_date=None,
        payment_terms=None, currency=None, subtotal=None, tax_amount=0.0,
        total_amount=None, already_paid=False, line_items=[],
        confidence=Confidence(overall=0.97, vendor_name=0.97, invoice_number=0.97,
                              invoice_date=0.97, total_amount=0.97),
        warnings=[],
    )
    base.update(kw)
    return ExtractedInvoice(**base)


AWS = _inv(
    vendor_name="amazon web services emea sarl", invoice_number="EUINGB26-2041785",
    invoice_date="2026-04-30", payment_terms="charged to card ending 4421",
    currency="USD", subtotal=3072.24, tax_amount=0.0, total_amount=3072.24,
    already_paid=True,
    line_items=[LineItem(description="amazon ec2", quantity=1, unit_price=1842.66, amount=1842.66),
                LineItem(description="amazon s3", quantity=1, unit_price=612.40, amount=612.40),
                LineItem(description="cloudfront", quantity=1, unit_price=327.18, amount=327.18),
                LineItem(description="aws support", quantity=1, unit_price=290.00, amount=290.00)],
)
GOOGLE = _inv(
    vendor_name="google cloud emea limited", invoice_number="3920184473",
    invoice_date="2026-04-30", due_date="2026-05-30", payment_terms="net 30",
    currency="EUR", subtotal=3813.80, tax_amount=0.0, total_amount=3813.80,
    line_items=[LineItem(description="compute engine", quantity=1, unit_price=2410.55, amount=2410.55),
                LineItem(description="bigquery", quantity=1, unit_price=988.20, amount=988.20),
                LineItem(description="networking", quantity=1, unit_price=415.05, amount=415.05)],
)
ATLASSIAN = _inv(
    vendor_name="atlassian pty ltd", invoice_number="AT-558210",
    invoice_date="2026-04-17", due_date="2026-05-17", payment_terms="net 30",
    currency="USD", subtotal=6875.00, tax_amount=0.0, total_amount=6875.00,
    line_items=[LineItem(description="jira", quantity=1, unit_price=3850.00, amount=3850.00),
                LineItem(description="confluence", quantity=1, unit_price=3025.00, amount=3025.00)],
)
SENTRY = _inv(
    document_type="receipt", vendor_name="functional software, inc. (sentry)",
    vendor_legal_name="functional software, inc.", invoice_number="2026-3391",
    invoice_date="2026-04-12", payment_terms="paid - visa ending 4421",
    currency="USD", subtotal=312.00, tax_amount=0.0, total_amount=312.00,
    already_paid=True,
    line_items=[LineItem(description="sentry team plan", quantity=1, unit_price=312.00, amount=312.00)],
)
COMMUNERE = _inv(
    vendor_name="communere ltd", invoice_number="CMN-0091",
    invoice_date="2026-05-01", due_date="2026-05-15", payment_terms="net 14",
    currency="GBP", subtotal=5340.00, tax_amount=1068.00, total_amount=6408.00,
    line_items=[LineItem(description="clinical content", quantity=1, unit_price=4200.00, amount=4200.00),
                LineItem(description="editorial review", quantity=12, unit_price=95.00, amount=1140.00)],
)
NORTHWIND = _inv(
    vendor_name="northwind office supplies ltd", invoice_number="7741",
    invoice_date="2026-04-28", due_date="2026-05-28", payment_terms="net 30",
    currency="GBP", subtotal=1832.50, tax_amount=366.50, total_amount=2199.00,
    line_items=[LineItem(description="chair", quantity=4, unit_price=189.00, amount=756.00),
                LineItem(description="desk", quantity=2, unit_price=415.00, amount=830.00),
                LineItem(description="stationery", quantity=1, unit_price=246.50, amount=246.50)],
)
GITHUB_NO_NUM = _inv(
    vendor_name="github, inc.", invoice_number=None,  # MISSING
    invoice_date="2026-05-03", due_date="2026-06-02", payment_terms="net 30",
    currency="USD", subtotal=6555.00, tax_amount=0.0, total_amount=6555.00,
    line_items=[LineItem(description="github enterprise", quantity=1, unit_price=5250.00, amount=5250.00),
                LineItem(description="advanced security", quantity=1, unit_price=1305.00, amount=1305.00)],
)


def _decide(inv: ExtractedInvoice, ledger: Ledger) -> str:
    """Replicate main.process_item's decision path (no LLM)."""
    g = guard(inv.model_dump())
    supplier = match_vendor(inv.vendor_name)
    consistency = consistency_check(inv, supplier)
    is_dup = bool(inv.invoice_number) and ledger.is_duplicate_identity(
        inv.vendor_name or "", inv.invoice_number)
    ctx = DecisionContext(ok=True, error="", extraction=inv, guard=g,
                          supplier=supplier, is_duplicate=is_dup,
                          consistency=consistency)
    d = decide(ctx)
    if d.status == Status.AUTO_POST:
        ledger.record(inv.vendor_name or "", inv.invoice_number or "",
                      "hash", "file.pdf", "2026-06-25T00:00:00Z")
    return d.status


def _fresh_ledger() -> Ledger:
    tmp = Path(tempfile.mkdtemp()) / "ledger.json"
    return Ledger(path=tmp)


# --------------------------------------------------------------------------- #
# Per-sample expected statuses
# --------------------------------------------------------------------------- #
def test_happy_paths_auto_post():
    led = _fresh_ledger()
    assert _decide(AWS, led) == Status.AUTO_POST
    assert _decide(GOOGLE, led) == Status.AUTO_POST
    assert _decide(COMMUNERE, led) == Status.AUTO_POST


def test_sentry_receipt_auto_posts_paid():
    led = _fresh_ledger()
    assert _decide(SENTRY, led) == Status.AUTO_POST


def test_northwind_new_vendor():
    led = _fresh_ledger()
    assert _decide(NORTHWIND, led) == Status.REVIEW_NEW_VENDOR_SE


def test_github_missing_invoice_number():
    led = _fresh_ledger()
    assert _decide(GITHUB_NO_NUM, led) == Status.REVIEW_INCOMPLETE


def test_atlassian_duplicate_sequence():
    led = _fresh_ledger()
    assert _decide(ATLASSIAN, led) == Status.AUTO_POST          # first time
    assert _decide(ATLASSIAN, led) == Status.REVIEW_DUPLICATE   # resend (#07)


def test_full_inbox_order():
    """Process all 8 in filename order, assert the full expected status set."""
    led = _fresh_ledger()
    seq = [
        (AWS, Status.AUTO_POST),
        (GOOGLE, Status.AUTO_POST),
        (ATLASSIAN, Status.AUTO_POST),
        (SENTRY, Status.AUTO_POST),
        (COMMUNERE, Status.AUTO_POST),
        (NORTHWIND, Status.REVIEW_NEW_VENDOR_SE),
        (ATLASSIAN, Status.REVIEW_DUPLICATE),     # 07 resend
        (GITHUB_NO_NUM, Status.REVIEW_INCOMPLETE),  # 08
    ]
    for inv, expected in seq:
        assert _decide(inv, led) == expected


# --------------------------------------------------------------------------- #
# Guard / edge-case unit tests
# --------------------------------------------------------------------------- #
def test_guard_flags_non_iso_date_as_retryable():
    g = guard(AWS.model_copy(update={"invoice_date": "30/04/2026"}).model_dump())
    assert g.retryable and any("ISO" in e for e in g.hard_errors)


def test_guard_flags_malformed_currency():
    g = guard(AWS.model_copy(update={"currency": "US$"}).model_dump())
    assert g.retryable and any("currency" in e for e in g.hard_errors)


def test_currency_against_supplier_list_is_suspicious():
    """AWS is registered USD in the excel; an AWS invoice in EUR is suspicious."""
    led = _fresh_ledger()
    eur_aws = AWS.model_copy(update={"currency": "EUR"})
    assert _decide(eur_aws, led) == Status.REVIEW_SUSPICIOUS


def test_matching_currency_still_auto_posts():
    led = _fresh_ledger()
    assert _decide(GOOGLE, led) == Status.AUTO_POST   # EUR == registered EUR


def test_guard_flags_non_lowercase_name():
    g = guard(AWS.model_copy(update={"vendor_name": "Amazon Web Services"}).model_dump())
    assert g.retryable and any("lowercase" in e for e in g.hard_errors)


def test_missing_field_is_not_retryable():
    g = guard(GITHUB_NO_NUM.model_dump())
    assert not g.retryable                       # absent invoice# is a business gap
    assert "invoice_number" in g.missing_mandatory


def test_arithmetic_mismatch_triggers_low_confidence():
    led = _fresh_ledger()
    bad = COMMUNERE.model_copy(update={"total_amount": 9999.99})
    assert _decide(bad, led) == Status.REVIEW_LOW_CONFIDENCE


def test_low_confidence_flag():
    led = _fresh_ledger()
    shaky = AWS.model_copy(update={
        "confidence": Confidence(overall=0.40)})
    assert _decide(shaky, led) == Status.REVIEW_LOW_CONFIDENCE


def test_error_when_extraction_failed():
    ctx = DecisionContext(ok=False, error="LLM failed", extraction=None,
                          guard=None, supplier=SupplierMatch(), is_duplicate=False)
    assert decide(ctx).status == Status.ERROR
