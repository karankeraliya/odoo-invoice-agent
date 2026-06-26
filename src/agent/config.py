"""Central configuration. Everything tunable lives in .env (see .env.example).

Code defaults are conservative so the system is runnable the moment a key is
added, without forcing the user to fill every variable.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # dotenv optional; env vars still work without it
    def load_dotenv(*_a, **_k):  # type: ignore
        return False

# Project root = two levels up from this file (src/agent/config.py -> repo root)
ROOT = Path(__file__).resolve().parents[2]

# Load .env from the repo root if present
load_dotenv(ROOT / ".env")


def _f(name: str, default: float) -> float:
    val = os.getenv(name, "").strip()
    try:
        return float(val) if val else default
    except ValueError:
        return default


def _i(name: str, default: int) -> int:
    val = os.getenv(name, "").strip()
    try:
        return int(val) if val else default
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    # --- LLM ---
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "").strip()
    gemini_model: str = os.getenv("GEMINI_MODEL", "").strip() or "gemini-2.5-flash"
    gemini_fallback_model: str = (
        os.getenv("GEMINI_FALLBACK_MODEL", "").strip() or "gemini-2.5-pro"
    )

    # --- retry / rate-limit ---
    max_retries: int = _i("MAX_RETRIES", 3)
    retry_base_delay: float = _f("RETRY_BASE_DELAY", 2.0)
    max_repair_attempts: int = _i("MAX_REPAIR_ATTEMPTS", 1)

    # --- logging ---
    # Console verbosity (the file always captures full DEBUG). LOG_DIR/LOG_FILE
    # let you redirect the persisted log; rotation keeps it bounded.
    log_level: str = os.getenv("LOG_LEVEL", "").strip().upper() or "INFO"
    log_file: str = os.getenv("LOG_FILE", "").strip() or "agent.log"
    log_max_bytes: int = _i("LOG_MAX_BYTES", 2_000_000)
    log_backup_count: int = _i("LOG_BACKUP_COUNT", 5)

    # --- Odoo (the tail) ---
    odoo_url: str = os.getenv("ODOO_URL", "").strip() or "http://localhost:8069"
    odoo_db: str = os.getenv("ODOO_DB", "").strip()
    odoo_user: str = os.getenv("ODOO_USER", "").strip()
    odoo_password: str = os.getenv("ODOO_PASSWORD", "").strip()
    # 1 = confirm/post the bill (state=posted); 0 = leave as draft for a human.
    odoo_post_bills: bool = (os.getenv("ODOO_POST_BILLS", "").strip() in ("1", "true", "True"))

    # --- thresholds ---
    confidence_threshold: float = _f("CONFIDENCE_THRESHOLD", 0.80)
    fuzzy_match_threshold: float = _f("FUZZY_MATCH_THRESHOLD", 88)
    fuzzy_ambiguous_floor: float = _f("FUZZY_AMBIGUOUS_FLOOR", 70)
    arithmetic_tolerance: float = _f("ARITHMETIC_TOLERANCE", 0.05)

    # --- paths ---
    inbox_dir: Path = ROOT / "data" / "inbox"
    suppliers_path: Path = ROOT / "data" / "approved_suppliers.csv"
    pricing_path: Path = ROOT / "data" / "model_pricing.csv"
    usage_csv_path: Path = (
        Path(os.getenv("USAGE_CSV", "").strip()) if os.getenv("USAGE_CSV", "").strip()
        else ROOT / "outputs" / "token_usage.csv"
    )
    review_queue_path: Path = (
        Path(os.getenv("REVIEW_CSV", "").strip()) if os.getenv("REVIEW_CSV", "").strip()
        else ROOT / "outputs" / "review_queue.csv"
    )
    prompts_dir: Path = ROOT / "prompts"
    registry_path: Path = ROOT / "prompts" / "registry.yaml"
    outputs_dir: Path = ROOT / "outputs"
    outbox_dir: Path = ROOT / "outbox"
    ledger_path: Path = ROOT / "store" / "ledger.json"
    log_dir: Path = (
        Path(os.getenv("LOG_DIR", "").strip()) if os.getenv("LOG_DIR", "").strip()
        else ROOT / "logs"
    )

    @property
    def has_api_key(self) -> bool:
        return bool(self.gemini_api_key)

    @property
    def has_odoo(self) -> bool:
        return bool(self.odoo_url and self.odoo_db and self.odoo_user and self.odoo_password)


settings = Settings()
