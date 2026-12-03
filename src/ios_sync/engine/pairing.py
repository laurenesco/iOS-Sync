"""Live Photo grouping into units (T05)."""

from __future__ import annotations

import hashlib
import posixpath
import re
from collections import defaultdict
from collections.abc import Iterable
from typing import Literal

from ios_sync.engine.meta import IMAGE_EXTS, VIDEO_EXTS
from ios_sync.types import DeviceFile, Unit

# IMG_E1234 is the edited rendering of IMG_1234.
_EDIT_RE = re.compile(r"^(.*_)E(\d+)$", re.IGNORECASE)


def _base_key(path: str) -> tuple[str, str]:
    folder = posixpath.dirname(path).upper()
    stem = posixpath.splitext(posixpath.basename(path))[0].upper()
    m = _EDIT_RE.match(stem)
    if m:
        stem = m.group(1) + m.group(2)
    return folder, stem


def _kind(files: list[DeviceFile]) -> Literal["photo", "video", "live_photo", "other"]:
    exts = {posixpath.splitext(f.path)[1].lower() for f in files}
    has_img = bool(exts & IMAGE_EXTS)
    has_vid = bool(exts & VIDEO_EXTS)
    if has_img and has_vid:
        return "live_photo"
    if has_img:
        return "photo"
    if has_vid:
        return "video"
    return "other"


def group_units(files: Iterable[DeviceFile]) -> list[Unit]:
    """Group files by (folder, base name). Same names in different folders stay apart."""
    groups: dict[tuple[str, str], dict[str, DeviceFile]] = defaultdict(dict)
    for f in files:
        groups[_base_key(f.path)][f.path] = f
    units: list[Unit] = []
    for members in groups.values():
        ordered = sorted(members.values(), key=lambda f: f.path)
        kind = _kind(ordered)
        if kind == "other" and len(ordered) > 1:
            # Without a media file, sidecars are not tied to anything: one unit each.
            parts = [[f] for f in ordered]
        else:
            parts = [ordered]
        for part in parts:
            uid = hashlib.sha1("\n".join(f.path for f in part).encode()).hexdigest()
            units.append(Unit(uid, tuple(part), _kind(part)))
    units.sort(key=lambda u: u.files[0].path)
    return units
