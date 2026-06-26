#!/usr/bin/env python3
"""The tail — push AUTO_POST bills from outbox/ into Odoo.

Run this AFTER `python main.py` has produced AUTO_POST payloads in outbox/, and
AFTER you have a local Odoo running with .env configured (see ODOO_SETUP.md).

Usage:
    python post_to_odoo.py --check        # test the Odoo connection only
    python post_to_odoo.py                # post every outbox/*.odoo.json
    python post_to_odoo.py outbox/01_AWS.odoo.json   # post one file

Decoupled from extraction on purpose: it only reads the JSON payloads, so the
heart (Gemini) does not need to run on the same machine or at the same time.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from agent.config import settings                       # noqa: E402
from agent.logging_setup import log_startup_config, setup_logging  # noqa: E402
from odoo.odoo_writer import (OdooClient, OdooError, POSTED_OK,  # noqa: E402
                              PostResult, archive_outbox_file, post_payload_file)

log = logging.getLogger("odoo.post")


def _setup_help() -> None:
    print("ERROR: Odoo connection is not configured.")
    print("  1) Bring up Odoo locally  -> see ODOO_SETUP.md")
    print("  2) In .env set: ODOO_URL, ODOO_DB, ODOO_USER, ODOO_PASSWORD")
    print("     (optional) ODOO_POST_BILLS=1 to confirm bills, 0 to leave as draft")
    print("  3) python post_to_odoo.py --check")


def _collect(arg: str | None) -> list[Path]:
    if arg:
        p = Path(arg)
        return [p] if p.exists() else []
    return sorted(settings.outbox_dir.glob("*.odoo.json"))


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="post_to_odoo.py",
                                 description="Push AUTO_POST bills from outbox/ into Odoo.")
    ap.add_argument("file", nargs="?", help="A single outbox .odoo.json (default: all).")
    ap.add_argument("--check", action="store_true", help="Test the Odoo connection and exit.")
    args = ap.parse_args(argv)

    setup_logging()
    log.info("=== post_to_odoo run starting ===")
    log_startup_config()

    if not settings.has_odoo:
        log.error("Odoo is not configured (need ODOO_URL/DB/USER/PASSWORD).")
        _setup_help()
        return 2

    client = OdooClient()
    try:
        uid = client.connect()
    except OdooError as e:
        log.error("Odoo connection failed: %s", e)
        print(f"✗ {e}")
        return 2
    print(f"✓ Connected to Odoo at {settings.odoo_url} (db='{settings.odoo_db}', uid={uid})")
    if args.check:
        return 0

    files = _collect(args.file)
    if not files:
        log.warning("No payloads found in %s - nothing to post.", settings.outbox_dir)
        print(f"No payloads found in {settings.outbox_dir} "
              f"(run `python main.py` first to produce AUTO_POST bills).")
        return 0
    log.info("Posting %d bill(s) (mode=%s)", len(files),
             "POST" if settings.odoo_post_bills else "DRAFT")

    print(f"Posting {len(files)} bill(s) "
          f"(mode={'POST' if settings.odoo_post_bills else 'DRAFT'})...\n")
    results: list[PostResult] = []
    for f in files:
        r = post_payload_file(client, f)
        results.append(r)
        if r.status in POSTED_OK:
            archive_outbox_file(f)            # keep the outbox to genuine pending
        icon = {"created": "✓", "posted": "✓", "skipped_duplicate": "≡", "error": "✗"}.get(r.status, "?")
        print(f"  {icon} {f.name:<28} {r.status:<18} "
              f"move_id={r.move_id} ref={r.ref}  {r.message}")

    # summary + report
    tally: dict[str, int] = {}
    for r in results:
        tally[r.status] = tally.get(r.status, 0) + 1
    log.info("=== post complete: %d bill(s), by_status=%s ===", len(results), tally)
    print("\nSummary:", ", ".join(f"{k}={v}" for k, v in sorted(tally.items())))

    report = {
        "odoo_url": settings.odoo_url, "db": settings.odoo_db,
        "mode": "post" if settings.odoo_post_bills else "draft",
        "by_status": tally,
        "results": [r.__dict__ for r in results],
    }
    out = settings.outputs_dir / "tail_report.json"
    settings.outputs_dir.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Tail report -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
