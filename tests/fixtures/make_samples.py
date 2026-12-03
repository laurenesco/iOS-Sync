"""Generate small valid sample media at test time. No binaries are committed.

Public API:
    have_ffmpeg() -> bool
    make_jpeg(path, *, date=None, size=(64, 48), color=(200, 30, 30)) -> Path
    make_png(path, *, size=(64, 48), color=(30, 30, 200)) -> Path
    make_heic(path, *, date=None, size=(64, 48), color=(30, 200, 30)) -> Path
    make_video(path, *, seconds=1) -> Path          # needs ffmpeg
    make_stub_mov(path, *, seed=b"") -> Path         # tiny fake MOV, no ffmpeg needed
    make_aae(path) -> Path
    make_live_photo(folder, stem, *, date=None, with_aae=False, real_video=False) -> list[Path]
    make_device_tree(root, *, real_video=False) -> dict[str, Path]
"""

from __future__ import annotations

import shutil
import struct
import subprocess
from datetime import datetime
from pathlib import Path

import pillow_heif
from PIL import Image

pillow_heif.register_heif_opener()

DEFAULT_DATE = datetime(2024, 6, 15, 14, 30, 5)


def have_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None


def _exif(date: datetime | None) -> Image.Exif:
    exif = Image.Exif()
    if date is not None:
        stamp = date.strftime("%Y:%m:%d %H:%M:%S")
        exif[0x0132] = stamp  # DateTime
        sub = exif.get_ifd(0x8769)
        sub[0x9003] = stamp  # DateTimeOriginal
        sub[0x9011] = "+02:00"  # OffsetTimeOriginal
    return exif


def _image(size: tuple[int, int], color: tuple[int, int, int]) -> Image.Image:
    img = Image.new("RGB", size, color)
    for x in range(0, size[0], 8):  # a little texture so files are not trivially tiny
        img.putpixel((x, x % size[1]), (255, 255, 255))
    return img


def make_jpeg(
    path: Path,
    *,
    date: datetime | None = DEFAULT_DATE,
    size: tuple[int, int] = (64, 48),
    color: tuple[int, int, int] = (200, 30, 30),
) -> Path:
    """JPEG with EXIF DateTimeOriginal (+02:00 offset) unless ``date`` is None."""
    path.parent.mkdir(parents=True, exist_ok=True)
    _image(size, color).save(path, "JPEG", exif=_exif(date))
    return path


def make_png(
    path: Path, *, size: tuple[int, int] = (64, 48), color: tuple[int, int, int] = (30, 30, 200)
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    _image(size, color).save(path, "PNG")
    return path


def make_heic(
    path: Path,
    *,
    date: datetime | None = DEFAULT_DATE,
    size: tuple[int, int] = (64, 48),
    color: tuple[int, int, int] = (30, 200, 30),
) -> Path:
    """HEIC with EXIF DateTimeOriginal unless ``date`` is None (no EXIF date at all)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    heif = pillow_heif.from_pillow(_image(size, color))
    if date is not None:
        heif.info["exif"] = _exif(date).tobytes()
    heif.save(path, quality=70)
    return path


def make_video(path: Path, *, seconds: int = 1) -> Path:
    """Real 1-second H.264 MOV/MP4 via ffmpeg. Raises RuntimeError without ffmpeg."""
    if not have_ffmpeg():
        raise RuntimeError("ffmpeg not available")
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
         f"testsrc=duration={seconds}:size=64x48:rate=10", "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )  # fmt: skip
    return path


def make_stub_mov(path: Path, *, seed: bytes = b"") -> Path:
    """Tiny QuickTime-looking file (ftyp box + filler). Not decodable; for pairing/copy tests."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ftyp = struct.pack(">I4s4sI4s", 20, b"ftyp", b"qt  ", 0, b"qt  ")
    path.write_bytes(ftyp + b"stub-mov" + seed + bytes(range(64)))
    return path


def make_aae(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict>'
        "<key>adjustmentFormatVersion</key><integer>1</integer></dict></plist>\n",
        encoding="utf-8",
    )
    return path


def make_live_photo(
    folder: Path,
    stem: str,
    *,
    date: datetime | None = DEFAULT_DATE,
    with_aae: bool = False,
    real_video: bool = False,
) -> list[Path]:
    """``<stem>.HEIC`` + ``<stem>.MOV`` (+ ``<stem>.AAE``)."""
    out = [make_heic(folder / f"{stem}.HEIC", date=date)]
    mov = folder / f"{stem}.MOV"
    out.append(make_video(mov) if real_video else make_stub_mov(mov, seed=stem.encode()))
    if with_aae:
        out.append(make_aae(folder / f"{stem}.AAE"))
    return out


def make_device_tree(root: Path, *, real_video: bool = False) -> dict[str, Path]:
    """Populate ``root/DCIM`` with a representative phone. Returns {device_path: real_path}.

    Contents: plain HEIC/JPEG/PNG, a Live Photo pair, a Live Photo with .AAE, a HEIC with
    no EXIF date, a standalone video, and ``IMG_0001.HEIC`` in both 100APPLE and 101APPLE
    with different content.
    """
    a, b = root / "DCIM" / "100APPLE", root / "DCIM" / "101APPLE"
    made: list[Path] = [
        make_heic(a / "IMG_0001.HEIC", color=(10, 200, 10)),
        make_heic(b / "IMG_0001.HEIC", color=(200, 10, 200), date=datetime(2024, 7, 1, 9, 0, 0)),
        make_jpeg(a / "IMG_0002.JPG"),
        make_png(a / "IMG_0003.PNG"),
        make_heic(a / "IMG_0004.HEIC", date=None),
        *make_live_photo(a, "IMG_0005", real_video=real_video),
        *make_live_photo(a, "IMG_0006", with_aae=True, real_video=real_video),
        make_video(a / "IMG_0007.MOV") if real_video else make_stub_mov(a / "IMG_0007.MOV"),
    ]
    return {p.relative_to(root).as_posix(): p for p in made}
