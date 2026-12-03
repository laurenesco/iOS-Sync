"""Destination path and collision handling (T05)."""

from __future__ import annotations

import hashlib
from pathlib import Path

from ios_sync.types import CaptureDate


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def dest_path(root: Path, date: CaptureDate, filename: str, sha256: str) -> Path | None:
    """Return root/YYYY/MM/filename; None when an identical file already exists (duplicate).

    When the name is taken by different content, "__<first 8 hash chars>" is added before the
    extension. Read-only: nothing is created or modified here.
    """
    sha256 = sha256.lower()
    folder = root / f"{date.value.year:04d}" / f"{date.value.month:02d}"
    plain = folder / filename
    if not plain.exists():
        return plain
    if _sha256_file(plain) == sha256:
        return None
    stem, dot, ext = filename.rpartition(".")
    if not dot:
        stem, ext = filename, ""
    suffixed = folder / f"{stem}__{sha256[:8]}{dot}{ext}"
    if suffixed.exists():
        if _sha256_file(suffixed) == sha256:
            return None
        raise FileExistsError(f"{suffixed} exists with different content despite hash suffix")
    return suffixed
