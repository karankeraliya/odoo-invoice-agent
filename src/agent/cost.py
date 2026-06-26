"""Per-model token pricing -> cost.

Rates live in data/model_pricing.csv (model, input_per_1m, output_per_1m,
currency, source) so they can be kept current without code changes - the same
editable-CSV pattern as the Approved Supplier List. Read at call time (no
caching) so an edited rate is picked up on the next run.

Cost = input_tokens/1e6 * input_rate + output_tokens/1e6 * output_rate, summed
per attempt at that attempt's model rate (so mixed-model runs price correctly).
"""
from __future__ import annotations

import csv
import logging
from pathlib import Path
from typing import Optional

from agent.config import settings

log = logging.getLogger(__name__)


def load_pricing(path: Optional[str] = None) -> dict:
    """model (lowercased) -> {input, output, currency, source}."""
    p = Path(path) if path else settings.pricing_path
    rates: dict[str, dict] = {}
    if not p.exists():
        log.warning("Pricing table not found at %s - costs will be reported as 0. "
                    "Create it (see data/model_pricing.csv).", p)
        return rates
    with open(p, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            model = (row.get("model") or "").strip().lower()
            if not model:
                continue
            try:
                rates[model] = {
                    "input": float(row.get("input_per_1m") or 0),
                    "output": float(row.get("output_per_1m") or 0),
                    "currency": (row.get("currency") or "USD").strip() or "USD",
                    "source": (row.get("source") or "").strip(),
                }
            except ValueError:
                log.warning("Bad pricing row for model '%s' - skipped.", model)
    log.debug("Loaded pricing for %d model(s) from %s", len(rates), p)
    return rates


def cost_for(usages: list[dict],
             rates: Optional[dict] = None) -> tuple[float, str, bool]:
    """Compute total cost for a list of per-attempt usages.

    Returns (cost, currency, priced_ok). priced_ok is False if any model used
    had no rate in the table (its tokens are then counted as 0 cost) or its rate
    is a flagged estimate - so the CSV can mark the row as not fully trusted.
    """
    rates = rates if rates is not None else load_pricing()
    total = 0.0
    currency = "USD"
    priced_ok = True
    for u in usages:
        model = (u.get("model") or "").lower()
        r = rates.get(model)
        if not r:
            log.warning("No pricing for model '%s' - counted as 0 cost. "
                        "Add it to %s.", model, settings.pricing_path)
            priced_ok = False
            continue
        if "estimate" in r.get("source", "").lower():
            priced_ok = False    # rate exists but is a placeholder to verify
        currency = r["currency"]
        total += u.get("input_tokens", 0) / 1e6 * r["input"]
        total += u.get("output_tokens", 0) / 1e6 * r["output"]
    return round(total, 6), currency, priced_ok
