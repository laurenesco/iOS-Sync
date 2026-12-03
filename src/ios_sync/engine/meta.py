"""Capture-date extraction (T05)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from ios_sync.types import CaptureDate


def capture_date(path: Path, fallback_mtime: datetime | None) -> CaptureDate:
    raise NotImplementedError("T05")
