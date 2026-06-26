"""The human worklist - one CSV row per invoice that needs review.

The mirror image of the AUTO_POST outbox: AUTO_POST bills flow to Odoo, while
everything that needs a human (REVIEW_* / ERROR) is collected here so an AP clerk
/ SME can open ONE file and see what needs attention, why, and the recommended
next action. Rewritten each run so it always reflects the latest batch; the
per-invoice JSONs keep the full history and detail.
"""
from __future__ import annotations

import csv
import logging
from pathlib import Path
from typing import Optional

from agent.config import settings
from agent.schema import Status

log = logging.getLogger(__name__)

_COLUMNS = [
    "datetime", "pdf", "status", "vendor", "invoice_number",
    "total", "currency", "reason", "next_action", "details_json",
]


def _needs_review(result: dict) -> bool:
    return result["decision"]["status"] != Status.AUTO_POST


def write_review_queue(results: list[dict], when: str) -> Optional[Path]:
    """(Re)write outputs/review_queue.csv with only the items needing review.

    Always writes (header even when empty) so a fully auto-posted batch is shown
    as an explicitly empty queue rather than a stale file from a previous run.
    Returns the path, and the count is logged."""
    review = [r for r in results if _needs_review(r)]
    path = settings.review_queue_path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=_COLUMNS)
            w.writeheader()
            for r in review:
                ext = r.get("extraction") or {}
                dec = r["decision"]
                total = ext.get("total_amount")
                details = settings.outputs_dir / f"{Path(r['source']['file']).stem}.json"
                w.writerow({
                    "datetime": when,
                    "pdf": r["source"]["file"],
                    "status": dec["status"],
                    "vendor": ext.get("vendor_name") or "",
                    "invoice_number": ext.get("invoice_number") or "",
                    "total": total if total is not None else "",
                    "currency": ext.get("currency") or "",
                    "reason": "; ".join(dec.get("reasons") or []),
                    "next_action": dec.get("next_action") or "",
                    "details_json": str(details),
                })
        log.info("Review queue: %d invoice(s) need review -> %s", len(review), path)
        return path
    except OSError as e:
        log.error("Could not write review queue to %s: %s", path, e)
        return None
