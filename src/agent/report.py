"""Stage 7 - Output. Builds the per-invoice result JSON (extraction + validation
+ decision + Odoo payload) and a run-level report.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from agent.config import settings
from agent.decide import DecisionContext
from agent.schema import Decision, ExtractedInvoice, Status
from odoo.schema import OdooBill, OdooLine

log = logging.getLogger(__name__)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_odoo_bill(inv: ExtractedInvoice, ctx: DecisionContext) -> OdooBill:
    """Map the extraction to an Odoo account.move (Vendor Bill) payload.
    Only meaningful for AUTO_POST, but always built for transparency."""
    amount_due = 0.0 if (inv.already_paid or inv.document_type == "receipt") \
        else inv.total_amount
    # Derive a single line-tax rate from the invoice (assumes uniform tax across
    # lines, which holds for our vendors). 0/None -> no tax mapped.
    tax_rate = None
    if inv.tax_amount and inv.subtotal:
        tax_rate = round(inv.tax_amount / inv.subtotal * 100, 2)
    narration = (
        f"Auto-extracted by invoice agent | prompt v{{prompt_version}} | "
        f"model {{model}} | {utc_now()}"
    )
    return OdooBill(
        move_type="in_invoice",
        ref=inv.invoice_number,
        partner_hint=inv.vendor_name,
        matched_supplier_id=ctx.supplier.supplier_id,
        invoice_date=inv.invoice_date,
        invoice_date_due=inv.due_date,
        currency=inv.currency,
        tax_rate=tax_rate,
        invoice_line_ids=[
            OdooLine(name=li.description, quantity=li.quantity, price_unit=li.unit_price)
            for li in inv.line_items
        ],
        amount_total=inv.total_amount,
        amount_due=amount_due,
        narration=narration,
    )


def build_result(item, outcome, ctx: DecisionContext, decision: Decision) -> dict:
    """Assemble the full per-invoice output object."""
    inv = ctx.extraction
    odoo = build_odoo_bill(inv, ctx) if inv else None
    if odoo:
        odoo.narration = odoo.narration.format(
            prompt_version=outcome.prompt_version or "?",
            model=outcome.model_used or "?",
        )

    result = {
        "source": {
            "file": item.filename,
            "sha256": item.sha256,
            "ingested_at": utc_now(),
            "prompt_version": outcome.prompt_version,
            "model": outcome.model_used,
            "llm_attempts": outcome.attempts,
            "llm_trace": outcome.trace,
        },
        "extraction": inv.model_dump() if inv else None,
        "validation": {
            "completeness": {
                "ok": not (ctx.guard.missing_mandatory if ctx.guard else []),
                "missing_fields": ctx.guard.missing_mandatory if ctx.guard else [],
            },
            "format_guard": {
                "ok": not (ctx.guard.hard_errors if ctx.guard else []),
                "hard_errors": ctx.guard.hard_errors if ctx.guard else [],
            },
            "supplier_match": ctx.supplier.model_dump(),
            "supplier_consistency": ctx.consistency.model_dump() if ctx.consistency else {},
            "duplicate": {
                "is_duplicate": ctx.is_duplicate,
                "prior_ref": ctx.duplicate_ref,
            },
            "arithmetic": ctx.guard.arithmetic_detail if ctx.guard else {},
            "requires_human": decision.requires_human,
        },
        "decision": {
            "status": decision.status,
            "reasons": decision.reasons,
            "next_action": decision.next_action,
        },
        "odoo_payload": odoo.model_dump() if odoo else None,
        "audit_log": _audit_line(item, outcome, decision),
    }
    return result


def _audit_line(item, outcome, decision: Decision) -> str:
    """The exact line we'd post to Odoo chatter for the audit trail."""
    return (
        f"[{utc_now()}] invoice-agent: {item.filename} -> {decision.status}. "
        f"model={outcome.model_used or 'n/a'} prompt=v{outcome.prompt_version} "
        f"attempts={outcome.attempts}. {('; '.join(decision.reasons))}"
    )


def write_invoice_output(item, result: dict) -> Path:
    settings.outputs_dir.mkdir(parents=True, exist_ok=True)
    out = settings.outputs_dir / f"{Path(item.filename).stem}.json"
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    return out


def write_outbox(item, result: dict) -> Optional[Path]:
    """AUTO_POST only: drop a self-contained record where the tail picks it up.
    Self-contained = payload + audit line + paid flag, so odoo_writer needs
    nothing but this file."""
    if result["decision"]["status"] != Status.AUTO_POST:
        return None
    settings.outbox_dir.mkdir(parents=True, exist_ok=True)
    obj = {
        "source_file": result["source"]["file"],
        "audit_log": result["audit_log"],
        "already_paid": bool((result["extraction"] or {}).get("already_paid")),
        "odoo_payload": result["odoo_payload"],
    }
    out = settings.outbox_dir / f"{Path(item.filename).stem}.odoo.json"
    out.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
    return out


def write_run_report(results: list[dict]) -> Path:
    settings.outputs_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, int] = {}
    for r in results:
        s = r["decision"]["status"]
        summary[s] = summary.get(s, 0) + 1
    report = {
        "run_at": utc_now(),
        "total": len(results),
        "by_status": summary,
        "invoices": [
            {
                "file": r["source"]["file"],
                "vendor": (r["extraction"] or {}).get("vendor_name"),
                "invoice_number": (r["extraction"] or {}).get("invoice_number"),
                "total": (r["extraction"] or {}).get("total_amount"),
                "currency": (r["extraction"] or {}).get("currency"),
                "status": r["decision"]["status"],
                "reasons": r["decision"]["reasons"],
            }
            for r in results
        ],
    }
    out = settings.outputs_dir / "run_report.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    log.debug("Wrote run report -> %s (by_status=%s)", out, summary)
    return out


def print_run_report(results: list[dict]) -> None:
    """Console summary. Uses rich if available, else plain text."""
    rows = [
        (
            r["source"]["file"],
            (r["extraction"] or {}).get("vendor_name") or "-",
            (r["extraction"] or {}).get("invoice_number") or "-",
            f'{(r["extraction"] or {}).get("currency") or ""} '
            f'{(r["extraction"] or {}).get("total_amount") or ""}'.strip() or "-",
            r["decision"]["status"],
        )
        for r in results
    ]
    try:
        from rich.console import Console
        from rich.table import Table

        color = {
            Status.AUTO_POST: "green",
            Status.REVIEW_DUPLICATE: "yellow",
            Status.REVIEW_INCOMPLETE: "yellow",
            Status.REVIEW_NEW_VENDOR_SE: "magenta",
            Status.REVIEW_SUSPICIOUS: "red",
            Status.REVIEW_LOW_CONFIDENCE: "yellow",
            Status.ERROR: "red",
        }
        console = Console()
        table = Table(title="Invoice Agent — Run Report", show_lines=False)
        for col in ("File", "Vendor", "Invoice #", "Total", "Decision"):
            table.add_column(col)
        for f, v, n, t, s in rows:
            table.add_row(f, v, n, t, f"[{color.get(s,'white')}]{s}[/]")
        console.print(table)
    except ImportError:
        print("\n=== Invoice Agent — Run Report ===")
        for f, v, n, t, s in rows:
            print(f"  {f:<28} {v:<32} {n:<16} {t:<14} -> {s}")
    # status tally
    tally: dict[str, int] = {}
    for r in results:
        tally[r["decision"]["status"]] = tally.get(r["decision"]["status"], 0) + 1
    print("\nSummary:", ", ".join(f"{k}={v}" for k, v in sorted(tally.items())))


def print_review_summary(results: list[dict]) -> None:
    """Console worklist: the invoices that need a human, with the recommended
    next action. Printed right after the run report so review items never just
    scroll by unnoticed among the auto-posted ones."""
    review = [r for r in results if r["decision"]["status"] != Status.AUTO_POST]
    if not review:
        print("\nNo invoices need review - all auto-posted.")
        return
    print(f"\n{len(review)} invoice(s) need review (see outputs/review_queue.csv):")
    for r in review:
        dec = r["decision"]
        action = (dec.get("next_action") or "").split(". ")[0]
        if len(action) > 55:
            action = action[:52] + "..."
        print(f"   - {r['source']['file']:<30} {dec['status']:<22} -> {action}")
