"""Offline tests for the Odoo tail's pure mapping (no server needed)."""
import base64

from odoo.odoo_writer import build_attachment_vals, build_move_vals


_PAYLOAD = {
    "move_type": "in_invoice",
    "ref": "AT-558210",
    "partner_hint": "atlassian pty ltd",
    "invoice_date": "2026-04-17",
    "invoice_date_due": "2026-05-17",
    "currency": "USD",
    "invoice_line_ids": [
        {"name": "jira", "quantity": 1.0, "price_unit": 3850.0},
        {"name": "confluence", "quantity": 1.0, "price_unit": 3025.0},
    ],
    "amount_total": 6875.0,
    "narration": "Auto-extracted by invoice agent | prompt v1.1.0",
}


def test_build_move_vals_basic():
    vals = build_move_vals(_PAYLOAD, partner_id=42, currency_id=7)
    assert vals["move_type"] == "in_invoice"
    assert vals["partner_id"] == 42
    assert vals["ref"] == "AT-558210"
    assert vals["invoice_date"] == "2026-04-17"
    assert vals["invoice_date_due"] == "2026-05-17"
    assert vals["currency_id"] == 7
    assert vals["narration"].startswith("Auto-extracted")


def test_line_items_use_odoo_tuple_command():
    vals = build_move_vals(_PAYLOAD, partner_id=1, currency_id=None)
    assert len(vals["invoice_line_ids"]) == 2
    cmd, zero, line = vals["invoice_line_ids"][0]
    assert (cmd, zero) == (0, 0)            # (0,0,{...}) = create new line
    assert line == {"name": "jira", "quantity": 1.0, "price_unit": 3850.0}


def test_tax_ids_applied_to_each_line():
    vals = build_move_vals(_PAYLOAD, partner_id=1, currency_id=1, tax_ids=[9])
    for _, _, line in vals["invoice_line_ids"]:
        assert line["tax_ids"] == [(6, 0, [9])]


def test_no_tax_ids_when_none():
    vals = build_move_vals(_PAYLOAD, partner_id=1, currency_id=1, tax_ids=None)
    for _, _, line in vals["invoice_line_ids"]:
        assert "tax_ids" not in line


def test_no_currency_id_omitted():
    vals = build_move_vals(_PAYLOAD, partner_id=1, currency_id=None)
    assert "currency_id" not in vals       # falls back to company currency


def test_missing_due_date_becomes_false():
    p = dict(_PAYLOAD); p["invoice_date_due"] = None
    vals = build_move_vals(p, partner_id=1, currency_id=1)
    assert vals["invoice_date_due"] is False   # Odoo-friendly empty value


def test_build_attachment_vals():
    vals = build_attachment_vals("01_AWS.pdf", b"%PDF-1.7 hello", move_id=5)
    assert vals["name"] == "01_AWS.pdf"
    assert vals["res_model"] == "account.move" and vals["res_id"] == 5
    assert vals["mimetype"] == "application/pdf"
    assert base64.b64decode(vals["datas"]) == b"%PDF-1.7 hello"   # round-trips
