from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from ios_sync.engine import meta
from ios_sync.engine.meta import capture_date, parse_offset
from ios_sync.types import DateSource

MTIME = datetime(2020, 1, 2, 3, 4, 5, tzinfo=UTC)


def make_jpeg(path: Path, dt: str | None, offset: str | None = None) -> Path:
    img = Image.new("RGB", (8, 8), "red")
    exif = Image.Exif()
    if dt:
        ifd = exif.get_ifd(0x8769)
        ifd[0x9003] = dt
        if offset:
            ifd[0x9011] = offset
    img.save(path, exif=exif)
    return path


def test_exif_with_offset(tmp_path: Path) -> None:
    p = make_jpeg(tmp_path / "a.jpg", "2024:05:01 12:34:56", "-07:00")
    cd = capture_date(p, MTIME)
    assert cd.value == datetime(2024, 5, 1, 12, 34, 56)
    assert cd.value.tzinfo is None
    assert cd.utc_offset_minutes == -420
    assert cd.source is DateSource.EXIF


def test_exif_without_offset(tmp_path: Path) -> None:
    p = make_jpeg(tmp_path / "a.JPG", "2023:12:31 23:59:59")
    cd = capture_date(p, MTIME)
    assert cd.value == datetime(2023, 12, 31, 23, 59, 59)
    assert cd.utc_offset_minutes is None
    assert cd.source is DateSource.EXIF


def test_image_without_exif_falls_back(tmp_path: Path) -> None:
    p = make_jpeg(tmp_path / "a.jpg", None)
    cd = capture_date(p, MTIME)
    assert cd.source is DateSource.FILE_MTIME
    assert cd.value == datetime(2020, 1, 2, 3, 4, 5)
    assert cd.utc_offset_minutes == 0


def test_corrupt_image_falls_back(tmp_path: Path) -> None:
    p = tmp_path / "bad.jpg"
    p.write_bytes(b"not an image")
    assert capture_date(p, MTIME).source is DateSource.FILE_MTIME


def test_mtime_with_timezone_offset(tmp_path: Path) -> None:
    p = tmp_path / "x.txt"
    p.write_bytes(b"x")
    mt = datetime(2021, 6, 1, 8, 0, tzinfo=timezone(timedelta(hours=2)))
    cd = capture_date(p, mt)
    assert cd.utc_offset_minutes == 120
    assert cd.value == datetime(2021, 6, 1, 8, 0)


def test_no_date_and_no_fallback_raises(tmp_path: Path) -> None:
    p = tmp_path / "x.txt"
    p.write_bytes(b"x")
    with pytest.raises(ValueError):
        capture_date(p, None)


def test_quicktime_creationdate(tmp_path: Path) -> None:
    p = tmp_path / "v.MOV"
    p.write_bytes(b"x")
    probe = {"format": {"tags": {"com.apple.quicktime.creationdate": "2024-05-01T12:34:56-0700"}}}
    with patch.object(meta, "run_ffprobe", return_value=probe):
        cd = capture_date(p, MTIME)
    assert cd.value == datetime(2024, 5, 1, 12, 34, 56)
    assert cd.utc_offset_minutes == -420
    assert cd.source is DateSource.QUICKTIME


def test_quicktime_creation_time_fallback_tag(tmp_path: Path) -> None:
    p = tmp_path / "v.mp4"
    p.write_bytes(b"x")
    probe = {"format": {"tags": {"creation_time": "2024-05-01T19:34:56.000000Z"}}}
    with patch.object(meta, "run_ffprobe", return_value=probe):
        cd = capture_date(p, MTIME)
    assert cd.value == datetime(2024, 5, 1, 19, 34, 56)
    assert cd.utc_offset_minutes == 0
    assert cd.source is DateSource.QUICKTIME


@pytest.mark.parametrize("probe", [None, {}, {"format": {"tags": {}}}])
def test_video_without_date_falls_back(tmp_path: Path, probe: dict | None) -> None:
    p = tmp_path / "v.MOV"
    p.write_bytes(b"x")
    with patch.object(meta, "run_ffprobe", return_value=probe):
        cd = capture_date(p, MTIME)
    assert cd.source is DateSource.FILE_MTIME


def test_ffprobe_missing_returns_none(tmp_path: Path) -> None:
    with patch.object(meta.subprocess, "run", side_effect=FileNotFoundError):
        assert meta.run_ffprobe(tmp_path / "v.mov") is None


def test_parse_offset() -> None:
    assert parse_offset("+05:30") == 330
    assert parse_offset("-0800") == -480
    assert parse_offset("garbage") is None
    assert parse_offset(None) is None


@pytest.mark.skipif(shutil.which("ffprobe") is None, reason="ffprobe not installed")
def test_real_ffprobe_on_non_video_returns_none(tmp_path: Path) -> None:
    p = tmp_path / "v.mov"
    p.write_bytes(b"not a video")
    assert meta.run_ffprobe(p) is None
