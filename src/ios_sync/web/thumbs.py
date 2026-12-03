"""Thumbnails from laptop copies. Serving is restricted to manifest-recorded paths."""

from __future__ import annotations

import io
from pathlib import Path

import pillow_heif
from PIL import Image, ImageDraw, ImageOps

pillow_heif.register_heif_opener()

MAX_THUMB = 256  # pixels, longest side (hard cap)


def allowed_path(requested: str, recorded: set[str], roots: list[Path]) -> Path | None:
    """Return the resolved path only if it is recorded in the manifest AND lies under a root.

    The requested string must equal a recorded path exactly (case-insensitive on Windows via
    resolve()), so ``..`` tricks and arbitrary paths never match.
    """
    try:
        candidate = Path(requested).resolve(strict=True)
    except (OSError, ValueError):
        return None
    recorded_resolved = set()
    for r in recorded:
        try:
            recorded_resolved.add(Path(r).resolve())
        except (OSError, ValueError):
            continue
    if candidate not in recorded_resolved:
        return None
    for root in roots:
        try:
            if candidate.is_relative_to(root.resolve()):
                return candidate
        except OSError:
            continue
    return None


def make_thumbnail(path: Path, size: int = MAX_THUMB) -> bytes:
    size = max(16, min(size, MAX_THUMB))
    try:
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im)
            im.thumbnail((size, size))
            out = im.convert("RGB")
    except Exception:  # videos / undecodable: neutral placeholder
        out = Image.new("RGB", (size, size), (60, 60, 60))
        ImageDraw.Draw(out).text((8, size // 2 - 5), path.suffix.upper().lstrip(".") or "FILE")
    buf = io.BytesIO()
    out.save(buf, "JPEG", quality=70)
    return buf.getvalue()
