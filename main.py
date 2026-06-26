#!/usr/bin/env python3
"""Invoice Extraction & Validation Agent — orchestrator (the only thing you run).

Usage:
    python main.py                # process every PDF in data/inbox/  (default)
    python main.py path/to.pdf    # process a single PDF (convenience)

Pipeline per invoice:
    ingest -> llm_service.extract -> validate (guard) -> supplier match
           -> duplicate check -> decide -> write output (+ outbox if AUTO_POST)

Reads all config (API key, model, fallback, thresholds) from .env — see
.env.example. With no GEMINI_API_KEY set it stops early with instructions, so the
'head'/'tail' folks can wire things up without surprises.
"""
from __future__ import annotations

import argparse
import hashlib
import logging
import sys
from pathlib import Path

# Force UTF-8 console so vendor names / em-dashes / • render cleanly on Windows.
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

# --- make `agent` importable without installation -------------------------- #
sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from agent.config import settings                       # noqa: E402
from agent.decide import DecisionContext, decide        # noqa: E402
from agent.ingest import PdfItem, is_readable_pdf, scan_inbox  # noqa: E402
from agent.ledger import Ledger                          # noqa: E402
from agent.llm_service import LLMService                 # noqa: E402
from agent.logging_setup import log_startup_config, setup_logging  # noqa: E402
from agent.report import (build_result, print_review_summary,  # noqa: E402
                          print_run_report, utc_now, write_invoice_output,
                          write_outbox, write_run_report)
from agent.review_queue import write_review_queue         # noqa: E402
from agent.schema import SupplierMatch, Status           # noqa: E402
from agent.suppliers import consistency_check, match_vendor  # noqa: E402
from agent.usage_log import append_usage_row             # noqa: E402
from agent.validate import guard                         # noqa: E402

log = logging.getLogger("agent.main")


def _error_result(item: PdfItem, llm: LLMService, message: str):
    """Build the result for a pre-LLM technical failure (unreadable PDF).
    Returns (result, outcome, decision) so the caller can also log usage (0 tokens,
    0 cost) - the SME cost report should still show the file was handled."""
    from agent.llm_service import ExtractionOutcome
    outcome = ExtractionOutcome(
        ok=False, prompt_version=getattr(llm, "_version", "?"),
        error=message, trace=[f"ingest: {message}"],
    )
    ctx = DecisionContext(
        ok=False, error=message, extraction=None, guard=None,
        supplier=SupplierMatch(), is_duplicate=False,
    )
    decision = decide(ctx)
    return build_result(item, outcome, ctx, decision), outcome, decision


def process_item(item: PdfItem, llm: LLMService, ledger: Ledger) -> dict:
    log.info("Processing %s (sha256=%s..., %d bytes)",
             item.filename, item.sha256[:12], len(item.data))

    # Tier-1: cheap PDF sanity check before spending an LLM call.
    readable, why = is_readable_pdf(item)
    if not readable:
        log.error("%s: unreadable PDF (%s) - skipping LLM, decision=ERROR",
                  item.filename, why)
        result, outcome, decision = _error_result(item, llm, f"Unreadable PDF: {why}")
        write_invoice_output(item, result)
        append_usage_row(item, outcome, decision, utc_now())
        return result

    # Extraction (real Gemini call, with repair/fallback inside).
    outcome = llm.extract_invoice(item.data)
    inv = outcome.extraction
    if outcome.ok:
        log.info("%s: extracted vendor='%s' invoice='%s' total=%s %s "
                 "(model=%s, attempts=%d)", item.filename,
                 inv.vendor_name, inv.invoice_number, inv.total_amount,
                 inv.currency, outcome.model_used, outcome.attempts)
    else:
        log.error("%s: extraction FAILED after %d attempt(s): %s",
                  item.filename, outcome.attempts, outcome.error)
        log.debug("%s: llm trace = %s", item.filename, outcome.trace)

    supplier = match_vendor(inv.vendor_name) if inv else SupplierMatch()
    consistency = consistency_check(inv, supplier) if inv else None

    is_dup = False
    dup_ref = None
    if inv and inv.invoice_number:
        if ledger.is_duplicate_file(item.sha256) or ledger.is_duplicate_identity(
            inv.vendor_name or "", inv.invoice_number
        ):
            is_dup = True
            prior = ledger.prior_for(inv.vendor_name or "", inv.invoice_number)
            dup_ref = f"previously: {prior['filename']}" if prior else None
            log.warning("%s: duplicate detected (%s)", item.filename,
                        dup_ref or "same identity already in ledger")

    ctx = DecisionContext(
        ok=outcome.ok, error=outcome.error, extraction=inv, guard=outcome.guard,
        supplier=supplier, is_duplicate=is_dup, duplicate_ref=dup_ref,
        consistency=consistency,
    )
    decision = decide(ctx)
    log.info("%s: decision=%s (%s)", item.filename, decision.status,
             "; ".join(decision.reasons))
    result = build_result(item, outcome, ctx, decision)

    out = write_invoice_output(item, result)
    log.debug("%s: wrote result -> %s", item.filename, out)
    append_usage_row(item, outcome, decision, utc_now())
    if decision.status == Status.AUTO_POST:
        box = write_outbox(item, result)
        log.info("%s: AUTO_POST -> outbox %s", item.filename, box)
        # Record so a later resend (or re-run) is caught as a duplicate.
        ledger.record(
            vendor_name=inv.vendor_name or "", invoice_number=inv.invoice_number or "",
            file_hash=item.sha256, filename=item.filename, posted_at=utc_now(),
        )
        log.debug("%s: recorded in ledger (%s::%s)", item.filename,
                  inv.vendor_name, inv.invoice_number)
    return result


def _post_auto_bills(results: list[dict]) -> None:
    """Auto-post step so a single `python main.py` does extract -> decide -> post.

    Flushes the WHOLE outbox (this run's new AUTO_POST bills PLUS any stranded
    from an earlier run when Odoo was down). Connection is checked first: if Odoo
    isn't configured or isn't reachable, we log it and stop - the bills stay in
    the outbox and are retried next time. Successfully-posted payloads are moved
    to outbox/posted/ so they aren't re-scanned; failures stay for retry.
    Re-posting is safe regardless (Odoo idempotency -> skipped_duplicate)."""
    files = sorted(settings.outbox_dir.glob("*.odoo.json"))
    if not files:
        log.info("Odoo: outbox is empty - nothing to post.")
        print("\nOdoo: no bills to post.")
        return

    # How many are new this run vs carried over from a previous (failed) run.
    new_stems = {Path(r["source"]["file"]).stem for r in results
                 if r["decision"]["status"] == Status.AUTO_POST}
    new = sum(1 for f in files if f.name[:-len(".odoo.json")] in new_stems)
    carried = len(files) - new
    log.info("Odoo: %d bill(s) in outbox to post (%d new this run, %d carried over).",
             len(files), new, carried)

    if not settings.has_odoo:
        log.warning("Odoo not configured (.env ODOO_URL/DB/USER/PASSWORD); "
                    "%d bill(s) left in %s. Configure Odoo or run post_to_odoo.py "
                    "later.", len(files), settings.outbox_dir)
        print(f"\nOdoo: NOT configured - {len(files)} bill(s) waiting in "
              f"{settings.outbox_dir} (see ODOO_SETUP.md).")
        return

    # Check the connection FIRST; only post if it succeeds.
    from odoo.odoo_writer import (OdooClient, OdooError, archive_outbox_file,
                                  POSTED_OK, post_payload_file)

    client = OdooClient()
    try:
        client.connect()
    except OdooError as e:
        log.error("Odoo NOT reachable - skipping post; %d bill(s) remain in %s. %s",
                  len(files), settings.outbox_dir, e)
        print(f"\nOdoo: NOT reachable - {len(files)} bill(s) left in outbox. {e}")
        return

    mode = "POST" if settings.odoo_post_bills else "DRAFT"
    log.info("Odoo connected - posting %d bill(s) (mode=%s)...", len(files), mode)
    print(f"\nOdoo: connected - posting {len(files)} bill(s) (mode={mode})...")
    tally: dict[str, int] = {}
    for f in files:
        pr = post_payload_file(client, f)
        tally[pr.status] = tally.get(pr.status, 0) + 1
        if pr.status in POSTED_OK:
            archive_outbox_file(f)            # keep the outbox to genuine pending
        icon = {"created": "OK", "posted": "OK", "skipped_duplicate": "=",
                "error": "X"}.get(pr.status, "?")
        print(f"  [{icon}] {f.name:<30} {pr.status:<18} "
              f"move_id={pr.move_id}  {pr.message}")
    log.info("Odoo post complete: by_status=%s", tally)
    print("Odoo summary:", ", ".join(f"{k}={v}" for k, v in sorted(tally.items())))


def _item_from_path(p: Path) -> PdfItem:
    data = p.read_bytes()
    return PdfItem(path=p, filename=p.name,
                   sha256=hashlib.sha256(data).hexdigest(), data=data)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="main.py",
        description="Invoice extraction & validation agent. Two modes:",
        epilog=(
            "modes:\n"
            "  inbox  (default)  python main.py            process every PDF in data/inbox/\n"
            "  single            python main.py FILE.pdf   process one PDF only\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "pdf", nargs="?", default=None,
        help="Path to a single PDF (SINGLE mode). Omit to process the whole inbox.",
    )
    parser.add_argument(
        "--no-post", action="store_true",
        help="Skip the Odoo auto-post step (just extract/decide; bills stay in outbox).",
    )
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = _parse_args(argv)

    setup_logging()
    log.info("=== invoice-agent run starting ===")
    log_startup_config()

    if not settings.has_api_key:
        log.error("GEMINI_API_KEY is not set - cannot run. See .env.example.")
        print("ERROR: GEMINI_API_KEY is not set.")
        print("  1) cp .env.example .env")
        print("  2) put your key in .env (GEMINI_API_KEY=...), set GEMINI_MODEL,")
        print("     e.g. GEMINI_MODEL=gemini-2.5-flash, GEMINI_FALLBACK_MODEL=gemini-2.5-pro")
        print("  3) pip install -r requirements.txt")
        print("  4) python main.py            (inbox)   |   python main.py FILE.pdf  (single)")
        return 2

    # --- select mode & build the work set ---------------------------------- #
    if args.pdf:                                   # SINGLE mode
        p = Path(args.pdf)
        if not p.exists() or not p.is_file():
            log.error("No such file: %s", p)
            print(f"No such file: {p}")
            return 2
        if p.suffix.lower() != ".pdf":
            log.error("Not a PDF: %s", p)
            print(f"Not a PDF: {p}")
            return 2
        items = [_item_from_path(p)]
        mode = f"SINGLE ({p.name})"
    else:                                          # INBOX mode (default)
        items = list(scan_inbox())
        mode = f"INBOX ({settings.inbox_dir})"

    if not items:
        log.warning("No PDFs found in %s - nothing to do.", settings.inbox_dir)
        print(f"No PDFs found in {settings.inbox_dir}")
        return 0

    llm = LLMService(validator=guard)
    ledger = Ledger()

    log.info("Mode: %s - %d invoice(s) to process", mode, len(items))
    print(f"Mode: {mode}")
    print(f"Processing {len(items)} invoice(s) "
          f"(model={settings.gemini_model}, fallback={settings.gemini_fallback_model})...\n")
    results = []
    for item in items:
        print(f"  • {item.filename} ...", flush=True)
        results.append(process_item(item, llm, ledger))

    report_path = write_run_report(results)
    by_status: dict[str, int] = {}
    for r in results:
        s = r["decision"]["status"]
        by_status[s] = by_status.get(s, 0) + 1
    log.info("=== run complete: %d invoice(s), by_status=%s ===",
             len(results), by_status)
    review_path = write_review_queue(results, utc_now())
    print_run_report(results)
    print_review_summary(results)
    print(f"\nPer-invoice JSON -> {settings.outputs_dir}")
    print(f"Run report       -> {report_path}")
    if review_path:
        print(f"Review queue     -> {review_path}")
    print(f"Auto-post outbox -> {settings.outbox_dir}")

    # Auto-post step: extract -> decide -> post, all in one command.
    if args.no_post:
        log.info("Odoo auto-post skipped (--no-post).")
        print("\nOdoo: auto-post skipped (--no-post).")
    else:
        _post_auto_bills(results)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
