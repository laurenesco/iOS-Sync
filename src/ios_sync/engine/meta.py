"""Capture-date extraction (T05)."""

from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from PIL import Image
from pillow_heif import register_heif_opener

from ios_sync.types import CaptureDate, DateSource

register_heif_opener()

IMAGE_EXTS = frozenset({".heic", ".heif", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".dng"})
VIDEO_EXTS = frozenset({".mov", ".mp4", ".m4v"})

_EXIF_IFD = 0x8769
_DATETIME_ORIGINAL = 0x9003
_OFFSET_TIME_ORIGINAL = 0x9011
_OFFSET_RE = re.compile(r"^([+-])(\d{2}):?(\d{2})$")


def run_ffprobe(path: Path) -> dict[str, Any] | None:
    """Run ffprobe and return its JSON, or None when ffprobe is missing or fails.

    This is the only place that spawns a subprocess; tests mock it.
    """
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", str(path)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def parse_offset(text: str | None) -> int | None:
    """Parse '+02:00' / '-0700' into minutes; None when absent or malformed."""
    if not text:
        return None
    m = _OFFSET_RE.match(text.strip())
    if not m:
        return None
    minutes = int(m.group(2)) * 60 + int(m.group(3))
    return -minutes if m.group(1) == "-" else minutes


def _exif_date(path: Path) -> CaptureDate | None:
    try:
        with Image.open(path) as img:
            exif = img.getexif()
            ifd = exif.get_ifd(_EXIF_IFD)
    except Exception:
        return None
    raw = ifd.get(_DATETIME_ORIGINAL)
    if not raw:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("ascii", "ignore")
    try:
        value = datetime.strptime(str(raw).strip("\x00 "), "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None
    offset = ifd.get(_OFFSET_TIME_ORIGINAL)
    if isinstance(offset, bytes):
        offset = offset.decode("ascii", "ignore")
    return CaptureDate(
        value, parse_offset(str(offset).strip("\x00 ") if offset else None), DateSource.EXIF
    )


def _quicktime_date(path: Path) -> CaptureDate | None:
    data = run_ffprobe(path)
    if not data:
        return None
    tags = {k.lower(): v for k, v in (data.get("format", {}).get("tags") or {}).items()}
    raw = tags.get("com.apple.quicktime.creationdate")
    if raw:
        # e.g. 2024-05-01T12:34:56-0700 (local time plus offset)
        m = re.match(
            r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.\d+)?([+-]\d{2}:?\d{2}|Z)?$",
            str(raw).strip(),
        )
        if m:
            value = datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")
            tz = m.group(2)
            offset = 0 if tz == "Z" else parse_offset(tz)
            return CaptureDate(value, offset, DateSource.QUICKTIME)
    raw = tags.get("creation_time")
    if raw:
        # Container time is UTC; the local zone is unknown, so offset is recorded as 0.
        m = re.match(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})", str(raw))
        if m:
            value = datetime.strptime(f"{m.group(1)}T{m.group(2)}", "%Y-%m-%dT%H:%M:%S")
            return CaptureDate(value, 0, DateSource.QUICKTIME)
    return None


def capture_date(path: Path, fallback_mtime: datetime | None) -> CaptureDate:
    """EXIF for images, QuickTime for videos, else the file mtime (FILE_MTIME)."""
    ext = path.suffix.lower()
    found: CaptureDate | None = None
    if ext in IMAGE_EXTS:
        found = _exif_date(path)
    elif ext in VIDEO_EXTS:
        found = _quicktime_date(path)
    if found is not None:
        return found
    if fallback_mtime is None:
        raise ValueError(f"no capture date in {path.name} and no fallback mtime given")
    offset = fallback_mtime.utcoffset()
    return CaptureDate(
        fallback_mtime.replace(tzinfo=None),
        int(offset.total_seconds() // 60) if offset is not None else None,
        DateSource.FILE_MTIME,
    )
