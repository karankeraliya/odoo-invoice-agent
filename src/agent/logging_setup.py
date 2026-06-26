"""Central logging configuration — the single place that decides where logs go.

Every module just does `log = logging.getLogger(__name__)` and logs; this module
wires the destinations once at startup:
  - console : human-readable, level = LOG_LEVEL (default INFO)
  - file    : logs/agent.log, full DEBUG, with timestamps + module names,
              rotated so it stays bounded (LOG_MAX_BYTES x LOG_BACKUP_COUNT)

The point of all this: when something breaks (a bad API key, an Odoo auth
failure, a malformed PDF), the file log alone should explain *why* — no
throwaway diagnostic scripts. `mask()` keeps secrets out of the log while still
proving which credential actually loaded, and `log_startup_config()` dumps the
resolved config on every run so a misconfiguration is visible immediately.
"""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

from agent.config import settings

_CONSOLE_FMT = "%(levelname)-7s %(name)s: %(message)s"
_FILE_FMT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"

_configured = False


def mask(secret: str | None) -> str:
    """Mask a secret for safe logging: show a short prefix/suffix + length, so
    the log proves *which* credential loaded without leaking it.

    >>> mask("AIzaSyABC...wxyz")  # -> 'AIzaSy...wxyz (NN chars)'
    """
    if not secret:
        return "<empty>"
    s = str(secret)
    n = len(s)
    if n <= 10:                       # too short to reveal anything safely
        return f"<set, {n} chars>"
    return f"{s[:6]}...{s[-4:]} ({n} chars)"


def setup_logging(force: bool = False) -> logging.Logger:
    """Configure the root logger once (idempotent). Call at program start, before
    any pipeline work. `force=True` re-applies (used by tests)."""
    global _configured
    root = logging.getLogger()
    if _configured and not force:
        return root

    console_level = getattr(logging, settings.log_level, logging.INFO)
    root.setLevel(logging.DEBUG)              # root passes everything; handlers filter
    for h in list(root.handlers):             # clear prior/library handlers
        root.removeHandler(h)

    console = logging.StreamHandler()
    console.setLevel(console_level)
    console.setFormatter(logging.Formatter(_CONSOLE_FMT))
    root.addHandler(console)

    try:
        settings.log_dir.mkdir(parents=True, exist_ok=True)
        path = settings.log_dir / settings.log_file
        fileh = RotatingFileHandler(
            path, maxBytes=settings.log_max_bytes,
            backupCount=settings.log_backup_count, encoding="utf-8",
        )
        fileh.setLevel(logging.DEBUG)
        fileh.setFormatter(logging.Formatter(_FILE_FMT))
        root.addHandler(fileh)
        logging.getLogger(__name__).debug("File logging -> %s", path)
    except OSError as e:                       # console-only fallback, never fatal
        root.warning("Could not open log file in %s: %s (console logging only)",
                     settings.log_dir, e)

    # Quiet noisy third-party transport DEBUG (connection open/close churn) so our
    # own DEBUG stays readable. httpx stays at INFO - it logs the actual HTTP
    # status (e.g. the 400 behind a bad key), which is genuinely useful.
    for noisy in ("httpcore", "urllib3", "google_genai.types"):
        logging.getLogger(noisy).setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.INFO)

    _configured = True
    return root


def log_startup_config() -> None:
    """Dump the resolved configuration once at startup. This single block is what
    turns 'it just failed' into 'the key is wrong / Odoo isn't wired' — masked
    secrets, models, thresholds, and which optional integrations are configured."""
    log = logging.getLogger("agent.config")
    log.info("LLM: model=%s fallback=%s", settings.gemini_model,
             settings.gemini_fallback_model)
    log.info("LLM: GEMINI_API_KEY=%s present=%s",
             mask(settings.gemini_api_key), settings.has_api_key)
    log.debug("Retry: max_retries=%s base_delay=%ss max_repair_attempts=%s",
              settings.max_retries, settings.retry_base_delay,
              settings.max_repair_attempts)
    log.debug("Thresholds: confidence=%s fuzzy_match=%s fuzzy_floor=%s arith_tol=%s",
              settings.confidence_threshold, settings.fuzzy_match_threshold,
              settings.fuzzy_ambiguous_floor, settings.arithmetic_tolerance)
    log.info("Odoo: configured=%s url=%s db=%s user=%s password=%s post_bills=%s",
             settings.has_odoo, settings.odoo_url, settings.odoo_db or "<unset>",
             settings.odoo_user or "<unset>", mask(settings.odoo_password),
             settings.odoo_post_bills)
    log.debug("Paths: inbox=%s outputs=%s outbox=%s ledger=%s suppliers=%s",
              settings.inbox_dir, settings.outputs_dir, settings.outbox_dir,
              settings.ledger_path, settings.suppliers_path)
