"""Destination path and collision handling (T05)."""

from __future__ import annotations

from pathlib import Path

from ios_sync.types import CaptureDate


def dest_path(root: Path, date: CaptureDate, filename: str, sha256: str) -> Path | None:
    """None when an identical file already exists (duplicate)."""
    raise NotImplementedError("T05")
