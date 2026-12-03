from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path

import pytest

from ios_sync.engine.placement import dest_path
from ios_sync.types import CaptureDate, DateSource

DATE = CaptureDate(datetime(2024, 3, 9, 10, 0, 0), None, DateSource.EXIF)


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def test_free_name(tmp_path: Path) -> None:
    p = dest_path(tmp_path, DATE, "IMG_0001.HEIC", sha(b"a"))
    assert p == tmp_path / "2024" / "03" / "IMG_0001.HEIC"
    assert not p.parent.exists()  # read-only: creates nothing


def test_duplicate_returns_none(tmp_path: Path) -> None:
    d = tmp_path / "2024" / "03"
    d.mkdir(parents=True)
    (d / "IMG_0001.HEIC").write_bytes(b"same")
    assert dest_path(tmp_path, DATE, "IMG_0001.HEIC", sha(b"same")) is None


def test_different_content_gets_suffix(tmp_path: Path) -> None:
    d = tmp_path / "2024" / "03"
    d.mkdir(parents=True)
    (d / "IMG_0001.HEIC").write_bytes(b"old")
    h = sha(b"new")
    p = dest_path(tmp_path, DATE, "IMG_0001.HEIC", h)
    assert p == d / f"IMG_0001__{h[:8]}.HEIC"
    assert (d / "IMG_0001.HEIC").read_bytes() == b"old"


def test_duplicate_of_already_suffixed_copy(tmp_path: Path) -> None:
    d = tmp_path / "2024" / "03"
    d.mkdir(parents=True)
    (d / "IMG_0001.HEIC").write_bytes(b"old")
    h = sha(b"new")
    (d / f"IMG_0001__{h[:8]}.HEIC").write_bytes(b"new")
    assert dest_path(tmp_path, DATE, "IMG_0001.HEIC", h) is None


def test_suffixed_name_with_other_content_raises(tmp_path: Path) -> None:
    d = tmp_path / "2024" / "03"
    d.mkdir(parents=True)
    (d / "IMG_0001.HEIC").write_bytes(b"old")
    h = sha(b"new")
    (d / f"IMG_0001__{h[:8]}.HEIC").write_bytes(b"other")
    with pytest.raises(FileExistsError):
        dest_path(tmp_path, DATE, "IMG_0001.HEIC", h)


def test_uppercase_hash_accepted(tmp_path: Path) -> None:
    d = tmp_path / "2024" / "03"
    d.mkdir(parents=True)
    (d / "A.JPG").write_bytes(b"x")
    assert dest_path(tmp_path, DATE, "A.JPG", sha(b"x").upper()) is None


def test_no_extension(tmp_path: Path) -> None:
    d = tmp_path / "2024" / "03"
    d.mkdir(parents=True)
    (d / "README").write_bytes(b"old")
    h = sha(b"new")
    assert dest_path(tmp_path, DATE, "README", h) == d / f"README__{h[:8]}"


def test_month_padding(tmp_path: Path) -> None:
    d = CaptureDate(datetime(2019, 1, 1), None, DateSource.FILE_MTIME)
    assert dest_path(tmp_path, d, "x.jpg", sha(b"")) == tmp_path / "2019" / "01" / "x.jpg"
