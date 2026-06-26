"""Append-only per-PDF token + cost log (CSV) - the SME-facing cost report.

One row per processed PDF: when, which file, the decision, vendor/invoice for
context, the model(s) used, token counts, and the computed cost. Append-only and
self-describing (header written once) so it opens cleanly in Excel/Sheets and can
be handed to an SME as-is. Cost uses the editable rates in data/model_pricing.csv
(see agent.cost).
"""
from __future__ import annotations

import csv
import logging
from typing import Optional

from agent.config import settings
from agent.cost import cost_for

log = logging.getLogger(__name__)

_COLUMNS = [
    "datetime", "pdf", "decision", "vendor", "invoice_number",
    "model", "attempts", "input_tokens", "output_tokens", "total_tokens",
    "cost", "currency", "priced",
]


def append_usage_row(item, outcome, decision, when: str,
                     rates: Optional[dict] = None) -> None:
    """Append one usage/cost row for a processed PDF. Never raises into the
    pipeline - a logging failure must not fail an invoice."""
    try:
        cost, currency, priced_ok = cost_for(outcome.usages, rates=rates)
        inv = outcome.extraction
        models = sorted({u.get("model") for u in outcome.usages if u.get("model")})
        row = {
            "datetime": when,
            "pdf": item.filename,
            "decision": decision.status,
            "vendor": (inv.vendor_name if inv else "") or "",
            "invoice_number": (inv.invoice_number if inv else "") or "",
            "model": ", ".join(models) if models else (outcome.model_used or ""),
            "attempts": outcome.attempts,
            "input_tokens": outcome.input_tokens,
            "output_tokens": outcome.output_tokens,
            "total_tokens": outcome.total_tokens,
            "cost": f"{cost:.6f}",
            "currency": currency,
            # yes = every model priced from a trusted rate; PARTIAL = a rate was
            # missing or a flagged estimate (verify before trusting the cost).
            "priced": "yes" if priced_ok else "PARTIAL",
        }
        path = settings.usage_csv_path
        path.parent.mkdir(parents=True, exist_ok=True)
        write_header = not path.exists()
        with open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=_COLUMNS)
            if write_header:
                w.writeheader()
            w.writerow(row)
        log.info("%s: tokens in=%d out=%d total=%d cost=%.6f %s (priced=%s) -> %s",
                 item.filename, outcome.input_tokens, outcome.output_tokens,
                 outcome.total_tokens, cost, currency, row["priced"], path.name)
    except Exception as e:  # noqa: BLE001 - usage logging must never break a run
        log.error("Failed to write usage row for %s: %s", item.filename, e)
