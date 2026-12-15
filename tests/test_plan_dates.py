"""Planning reads only an image header for its capture date, and never guesses from a short read."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from PIL import Image
from tests.fixtures.make_samples import _exif

from ios_sync import cli
from ios_sync.device.fake import FakeDevice
from ios_sync.types import DateSource, Unit

TAKEN = datetime(2024, 6, 15, 10, 30, 0)


class CountingDevice:
    """Wraps a device and counts the bytes read from it."""

    def __init__(self, inner: FakeDevice) -> None:
        self.inner = inner
        self.bytes_read = 0

    def list_files(self):
        return self.inner.list_files()

    def open(self, path: str):
        fh = self.inner.open(path)
        outer = self

        class Counted:
            def read(self, n: int = -1) -> bytes:
                data = fh.read(n)
                outer.bytes_read += len(data)
                return data

            def __enter__(self):
                return self

            def __exit__(self, *exc: object) -> None:
                fh.close()

        return Counted()  # type: ignore[return-value]


def big_jpeg(path: Path, date: datetime | None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    noise = Image.frombytes("RGB", (1600, 1600), os.urandom(1600 * 1600 * 3))  # incompressible
    noise.save(path, "JPEG", quality=95, exif=_exif(date))


def unit_for(device: FakeDevice, rel: str) -> Unit:
    files = tuple(f for f in device.list_files() if f.path == rel)
    return Unit(unit_id="u", files=files, kind="photo")


def test_large_image_with_exif_reads_only_the_header(tmp_path: Path) -> None:
    phone = tmp_path / "phone"
    big_jpeg(phone / "DCIM/100APPLE/IMG_0001.JPG", TAKEN)
    dev = FakeDevice(phone)
    unit = unit_for(dev, "DCIM/100APPLE/IMG_0001.JPG")
    assert unit.files[0].size > 2 * cli._HEADER_BYTES  # noqa: SLF001
    counting = CountingDevice(dev)
    got = cli.unit_capture_date(counting, unit, tmp_path / "work")  # type: ignore[arg-type]
    assert got.value == TAKEN and got.source == DateSource.EXIF
    assert counting.bytes_read <= cli._HEADER_BYTES  # noqa: SLF001


def test_large_image_without_exif_falls_back_to_full_read(tmp_path: Path) -> None:
    phone = tmp_path / "phone"
    big_jpeg(phone / "DCIM/100APPLE/IMG_0002.JPG", None)
    dev = FakeDevice(phone)
    unit = unit_for(dev, "DCIM/100APPLE/IMG_0002.JPG")
    counting = CountingDevice(dev)
    got = cli.unit_capture_date(counting, unit, tmp_path / "work")  # type: ignore[arg-type]
    assert got.source == DateSource.FILE_MTIME  # honest fallback, same as a full read
    assert counting.bytes_read >= unit.files[0].size  # read the whole file before settling


def test_small_image_is_read_whole(tmp_path: Path) -> None:
    phone = tmp_path / "phone"
    p = phone / "DCIM/100APPLE/IMG_0003.JPG"
    p.parent.mkdir(parents=True)
    Image.new("RGB", (64, 48)).save(p, "JPEG", exif=_exif(TAKEN))
    dev = FakeDevice(phone)
    got = cli.unit_capture_date(dev, unit_for(dev, "DCIM/100APPLE/IMG_0003.JPG"), tmp_path / "w")
    assert got.value == TAKEN and got.source == DateSource.EXIF
