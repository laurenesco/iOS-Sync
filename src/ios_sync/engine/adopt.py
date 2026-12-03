"""Adopt the existing archive, read-only (T09).

``adopt_root`` is opened for reading only: files are listed, stat'ed and read. Nothing is
ever written, renamed, touched or deleted there (CLAUDE.md rule 2).

Matching never changes item state. The transition table has no path into ADOPTED yet, so
matches are only reported and logged (event kind ``adopt_match``).
"""

from __future__ import annotations

import hashlib
import os
from datetime import UTC, date, datetime
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from ios_sync.device.base import Device
from ios_sync.manifest.db import Manifest
from ios_sync.types import AdoptReport

_CHUNK = 1024 * 1024


def _hash_stream(fh: BinaryIO) -> str:
    h = hashlib.sha256()
    while block := fh.read(_CHUNK):
        h.update(block)
    return h.hexdigest()


def index_archive(root: Path, manifest: Manifest) -> int:
    """Hash every file under ``root`` (read-only) into the adopted table; return the count."""
    count = 0
    for dirpath, _dirs, files in os.walk(root):
        for name in sorted(files):
            path = Path(dirpath) / name
            with path.open("rb") as fh:
                digest = _hash_stream(fh)
            manifest.add_adopted(str(path), digest, path.stat().st_size)
            count += 1
    return count


def _day(ts: float) -> date:
    return datetime.fromtimestamp(ts, tz=UTC).date()


def match_device(device: Device, manifest: Manifest) -> AdoptReport:
    """Match device files to adopted files by SHA-256.

    ``matched``: device paths whose hash equals an adopted file. ``possible``: device paths
    with no hash match but the same name, size and (UTC) date as an adopted file; report
    only. ``laptop_only``: adopted paths no device file matched.
    """
    adopted = manifest.list_adopted()
    by_key: dict[tuple[str, int], list[str]] = {}
    for path, _sha, size in adopted:
        by_key.setdefault((Path(path).name.lower(), size), []).append(path)

    report = AdoptReport()
    matched_laptop: set[str] = set()
    for f in device.list_files():
        digest: str | None = None
        try:
            with device.open(f.path) as fh:
                digest = _hash_stream(fh)
        except OSError:
            manifest.log_event("adopt_unreadable", {"device_path": f.path})
        hits = manifest.adopted_by_sha(digest) if digest else []
        if hits:
            report.matched.append(f.path)
            matched_laptop.update(p for p, _size in hits)
            manifest.log_event(
                "adopt_match",
                {"device_path": f.path, "sha256": digest, "laptop_paths": [p for p, _ in hits]},
            )
            continue
        candidates = by_key.get((PurePosixPath(f.path).name.lower(), f.size), [])
        for cand in candidates:
            try:
                same_day = (
                    f.mtime is not None
                    and _day(os.stat(cand).st_mtime) == f.mtime.astimezone(UTC).date()
                )
            except OSError:
                continue
            if same_day:
                report.possible.append(f.path)
                break

    report.laptop_only = sorted(p for p, _s, _z in adopted if p not in matched_laptop)
    return report
