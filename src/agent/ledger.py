"""JSON duplicate-detection ledger.

Records every bill that gets entered (AUTO_POST). Duplicate detection keys on
(normalized vendor, invoice_number) per the brief. file_hash is also stored so
an identical re-send of the exact same PDF is caught even before the LLM runs.

Atomic write (temp file + os.replace) so a crash mid-write can't corrupt it.
Note in DESIGN.md: a JSON file is fine for this prototype; SQLite/Postgres is
the production upgrade for concurrency/scale.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Optional

from agent.config import settings
from agent.suppliers import _normalize

log = logging.getLogger(__name__)


def _key(vendor_name: str, invoice_number: str) -> str:
    return f"{_normalize(vendor_name)}::{(invoice_number or '').strip().lower()}"


class Ledger:
    def __init__(self, path: Optional[Path] = None):
        self.path = path or settings.ledger_path
        self._entries: list[dict] = []
        self._keys: set[str] = set()
        self._hashes: set[str] = set()
        self._load()

    def _load(self) -> None:
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                self._entries = data.get("entries", [])
            except (json.JSONDecodeError, OSError) as e:
                log.error("Ledger %s is unreadable (%s) - starting empty; "
                          "duplicate detection may miss prior bills.", self.path, e)
                self._entries = []
        else:
            log.debug("Ledger %s does not exist yet - starting empty.", self.path)
        for e in self._entries:
            self._keys.add(_key(e.get("vendor_name", ""), e.get("invoice_number", "")))
            if e.get("file_hash"):
                self._hashes.add(e["file_hash"])
        log.debug("Ledger loaded: %d entr(ies) from %s", len(self._entries), self.path)

    def is_duplicate_identity(self, vendor_name: str, invoice_number: str) -> bool:
        if not invoice_number:
            return False
        return _key(vendor_name, invoice_number) in self._keys

    def is_duplicate_file(self, file_hash: str) -> bool:
        return bool(file_hash) and file_hash in self._hashes

    def prior_for(self, vendor_name: str, invoice_number: str) -> Optional[dict]:
        k = _key(vendor_name, invoice_number)
        for e in self._entries:
            if _key(e.get("vendor_name", ""), e.get("invoice_number", "")) == k:
                return e
        return None

    def record(self, vendor_name: str, invoice_number: str,
               file_hash: str, filename: str, posted_at: str) -> None:
        entry = {
            "vendor_name": vendor_name,
            "invoice_number": invoice_number,
            "file_hash": file_hash,
            "filename": filename,
            "posted_at": posted_at,
        }
        self._entries.append(entry)
        self._keys.add(_key(vendor_name, invoice_number))
        if file_hash:
            self._hashes.add(file_hash)
        self._flush()
        log.debug("Ledger recorded: %s::%s (file=%s)",
                  vendor_name, invoice_number, filename)

    def _flush(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"entries": self._entries}, indent=2, ensure_ascii=False)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
            # Atomic rename, with a short retry for transient Windows AccessDenied
            # (AV / search indexer briefly locking the destination).
            for attempt in range(5):
                try:
                    os.replace(tmp, self.path)
                    return
                except PermissionError:
                    if attempt == 4:
                        # Last resort: direct overwrite (non-atomic but correct).
                        log.warning("Ledger atomic rename kept failing (locked?); "
                                    "fell back to direct overwrite of %s", self.path)
                        self.path.write_text(payload, encoding="utf-8")
                        return
                    time.sleep(0.05 * (attempt + 1))
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
