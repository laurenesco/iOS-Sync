"""Full-quality gate (T07, PLAN.md section 5).

``preflight`` inspects a whole device listing before a session or after a chunk.
``check_file`` inspects one copied file against what the device reported.
Every failed check adds a human-readable reason; nothing here is ever relaxed
to make a file pass.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from ios_sync.types import DeviceFile, GateResult

# Files smaller than this are treated as probable thumbnails/previews (PLAN.md section 5).
MIN_FILE_BYTES = 20 * 1024

# Images below this many pixels are flagged as probably not the camera original.
# Deliberately conservative: 5 MP sits under every iPhone rear camera (iPhone 4 and
# later) and front camera, so only thumbnails, previews and downscaled copies trip it.
# PNG (screenshots) is never checked for resolution.
MIN_CAMERA_PIXELS = 5_000_000

# Preflight: a "flood" of tiny files (possible optimized-storage stubs) is at least
# this many files AND at least this fraction of the media listing.
TINY_FLOOD_MIN_COUNT = 25
TINY_FLOOD_MIN_FRACTION = 0.25

_HEIC_EXTS = {".heic", ".heif", ".hevc"}
_SIDECAR_EXTS = {".aae"}  # tiny by nature, never size-checked

_JPEG, _PNG, _HEIC, _QT = "JPEG", "PNG", "HEIC/HEIF", "MOV/MP4"
_EXPECTED_KIND = {
    ".jpg": _JPEG,
    ".jpeg": _JPEG,
    ".png": _PNG,
    ".heic": _HEIC,
    ".heif": _HEIC,
    ".mov": _QT,
    ".mp4": _QT,
    ".m4v": _QT,
}
_HEIC_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"}
_RESOLUTION_EXTS = {".jpg", ".jpeg", ".heic", ".heif"}


def _ext(path: str) -> str:
    return PurePosixPath(path).suffix.lower()


def detect_kind(head: bytes) -> str | None:
    """Classify a file from its first bytes. Returns a kind name or None if unknown."""
    if head.startswith(b"\xff\xd8\xff"):
        return _JPEG
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return _PNG
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return _HEIC if head[8:12] in _HEIC_BRANDS else _QT
    return None


def preflight(listing: list[DeviceFile], history_has_heic: bool) -> GateResult:
    """Session-level gate. Fails (halts the run) on signs of converted or stubbed media."""
    reasons: list[str] = []
    media = [f for f in listing if _ext(f.path) not in _SIDECAR_EXTS]

    heic_count = sum(1 for f in media if _ext(f.path) in _HEIC_EXTS)
    if heic_count == 0 and history_has_heic:
        reasons.append(
            "The phone lists no HEIC/HEVC files, but HEIC files have been seen before. "
            'Settings > Photos > "Transfer to Mac or PC" is probably set to Automatic, '
            "which hands over converted JPEG/H.264 copies. Set it to Keep Originals, "
            "reconnect the phone and scan again. No files will be copied until this is fixed."
        )

    tiny = [f for f in media if f.size < MIN_FILE_BYTES]
    flood = len(tiny) >= TINY_FLOOD_MIN_COUNT and len(tiny) >= TINY_FLOOD_MIN_FRACTION * len(media)
    if media and flood:
        reasons.append(
            f"{len(tiny)} of {len(media)} media files are smaller than "
            f"{MIN_FILE_BYTES // 1024} KB. This suggests thumbnails or optimized-storage "
            "stubs instead of originals. Check that iCloud Photos and Optimize Storage are "
            "off and that the phone is unlocked, then scan again."
        )

    return GateResult(ok=not reasons, reasons=reasons)


def check_file(
    device_file: DeviceFile, local_path: Path, *, min_pixels: int = MIN_CAMERA_PIXELS
) -> GateResult:
    """Per-file gate for a copied file. ``min_pixels`` exists only so tests can use tiny samples."""
    name = device_file.path
    ext = _ext(name)
    reasons: list[str] = []

    try:
        actual_size = local_path.stat().st_size
        with local_path.open("rb") as fh:
            head = fh.read(32)
    except OSError as exc:
        return GateResult(False, [f"{name}: cannot read copied file ({exc})."])

    if actual_size != device_file.size:
        reasons.append(
            f"{name}: size mismatch, the device reported {device_file.size} bytes "
            f"but {actual_size} bytes were received."
        )

    expected = _EXPECTED_KIND.get(ext)
    if expected is not None:
        found = detect_kind(head)
        if found != expected:
            reasons.append(
                f"{name}: extension {ext} should be {expected} but the file content "
                f"looks like {found or 'an unrecognised format'}."
            )

    if ext not in _SIDECAR_EXTS and actual_size < MIN_FILE_BYTES:
        reasons.append(
            f"{name}: only {actual_size} bytes (under {MIN_FILE_BYTES // 1024} KB); "
            "this may be a thumbnail or preview, not the original. Review before deleting."
        )

    if ext in _RESOLUTION_EXTS and expected == detect_kind(head):
        reasons.extend(_resolution_reasons(name, local_path, min_pixels))

    return GateResult(ok=not reasons, reasons=reasons)


def _resolution_reasons(name: str, local_path: Path, min_pixels: int) -> list[str]:
    try:
        import pillow_heif
        from PIL import Image

        pillow_heif.register_heif_opener()
        with Image.open(local_path) as img:
            width, height = img.size
    except Exception as exc:  # unreadable image header is itself a finding
        return [f"{name}: image dimensions could not be read ({exc})."]
    if width * height < min_pixels:
        return [
            f"{name}: image is {width}x{height} ({width * height / 1e6:.1f} MP), below the "
            f"{min_pixels / 1e6:.1f} MP camera minimum; it may be a thumbnail or downscaled copy. "
            "Review before deleting."
        ]
    return []
