"""Stage 1 - Ingest. Mocks the email 'head': scans data/inbox/ for PDFs.

A real IMAP poller would produce the same PderItem records (path/bytes/hash);
nothing downstream needs to change when the head is built.
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from agent.config import settings

log = logging.getLogger(__name__)


@dataclass
class PdfItem:
    path: Path
    filename: str
    sha256: str
    data: bytes


def _looks_like_pdf(data: bytes) -> bool:
    return data[:5] == b"%PDF-"


def scan_inbox(inbox: Path | None = None) -> Iterator[PdfItem]:
    """Yield PdfItem for every .pdf in the inbox, sorted by filename so the
    duplicate sequence (03 before 07) is deterministic."""
    inbox = inbox or settings.inbox_dir
    if not inbox.exists():
        log.warning("Inbox %s does not exist - no PDFs to scan.", inbox)
        return
    paths = sorted(inbox.glob("*.pdf"))
    log.info("Scanned inbox %s: %d PDF(s)", inbox, len(paths))
    for path in paths:
        data = path.read_bytes()
        yield PdfItem(
            path=path,
            filename=path.name,
            sha256=hashlib.sha256(data).hexdigest(),
            data=data,
        )


def is_readable_pdf(item: PdfItem) -> tuple[bool, str]:
    """Cheap pre-LLM sanity check (Tier-1 edge cases)."""
    if not item.data:
        return False, "empty file (0 bytes)"
    if not _looks_like_pdf(item.data):
        return False, "not a PDF (bad magic header)"
    return True, ""
