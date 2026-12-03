from __future__ import annotations

from pathlib import Path

from tests.fixtures.make_samples import make_aae, make_device_tree, make_heic, make_jpeg, make_png

from ios_sync.device.fake import FakeDevice
from ios_sync.engine.gate import (
    MIN_CAMERA_PIXELS,
    MIN_FILE_BYTES,
    check_file,
    preflight,
)
from ios_sync.types import DeviceFile


def df(path: str, size: int) -> DeviceFile:
    return DeviceFile(path, size, None)


def big(path: Path, head: bytes, size: int = 30_000) -> Path:
    path.write_bytes(head + bytes(size - len(head)))
    return path


def real(path: Path) -> DeviceFile:
    return df("DCIM/100APPLE/" + path.name, path.stat().st_size)


# ---- preflight ----


def test_preflight_ok_with_heic(tmp_path: Path) -> None:
    make_device_tree(tmp_path)
    listing = list(FakeDevice(tmp_path).list_files())
    assert preflight(listing, history_has_heic=True).ok


def test_preflight_halts_when_converted_to_jpeg(tmp_path: Path) -> None:
    make_device_tree(tmp_path)
    listing = list(FakeDevice(tmp_path, convert_to_jpeg=True).list_files())
    res = preflight(listing, history_has_heic=True)
    assert not res.ok
    assert "Keep Originals" in res.reasons[0] and "no HEIC/HEVC" in res.reasons[0]


def test_preflight_no_heic_without_history_is_ok() -> None:
    listing = [df("DCIM/100APPLE/IMG_1.JPG", 3_000_000)]
    assert preflight(listing, history_has_heic=False).ok


def test_preflight_empty_listing_with_history_halts() -> None:
    assert not preflight([], history_has_heic=True).ok


def test_preflight_hevc_counts_as_original() -> None:
    assert preflight([df("DCIM/100APPLE/a.HEVC", 5_000_000)], history_has_heic=True).ok


def test_preflight_tiny_file_flood_halts() -> None:
    listing = [df("DCIM/100APPLE/IMG_0.HEIC", 3_000_000)]
    listing += [df(f"DCIM/100APPLE/IMG_{i}.JPG", 4_000) for i in range(30)]
    res = preflight(listing, history_has_heic=True)
    assert not res.ok and "30 of 31" in res.reasons[0]


def test_preflight_few_tiny_files_and_aae_sidecars_are_fine() -> None:
    listing = [df(f"DCIM/100APPLE/IMG_{i}.HEIC", 3_000_000) for i in range(10)]
    listing += [df(f"DCIM/100APPLE/IMG_{i}.AAE", 600) for i in range(100)]
    listing += [df("DCIM/100APPLE/small.JPG", 4_000)]
    assert preflight(listing, history_has_heic=True).ok


# ---- check_file ----


def test_check_file_ok(tmp_path: Path) -> None:
    p = make_jpeg(tmp_path / "a.JPG", size=(300, 200))
    big_jpg = p.read_bytes() + bytes(MIN_FILE_BYTES)  # trailing padding keeps it a valid JPEG
    p.write_bytes(big_jpg)
    assert check_file(real(p), p, min_pixels=1000).ok


def test_check_file_size_mismatch(tmp_path: Path) -> None:
    p = big(tmp_path / "a.JPG", b"\xff\xd8\xff\xe0")
    res = check_file(df("DCIM/100APPLE/a.JPG", 31_000), p, min_pixels=0)
    assert not res.ok and any("size mismatch" in r for r in res.reasons)


def test_check_file_extension_vs_magic(tmp_path: Path) -> None:
    p = big(tmp_path / "a.HEIC", b"\xff\xd8\xff\xe0")  # JPEG bytes named .HEIC
    res = check_file(real(p), p)
    assert not res.ok and any("should be HEIC/HEIF" in r and "JPEG" in r for r in res.reasons)


def test_check_file_unrecognised_content(tmp_path: Path) -> None:
    p = big(tmp_path / "a.PNG", b"garbage!")
    res = check_file(real(p), p)
    assert any("unrecognised format" in r for r in res.reasons)


def test_check_file_real_heic_magic_accepted(tmp_path: Path) -> None:
    p = make_heic(tmp_path / "a.HEIC")
    res = check_file(real(p), p, min_pixels=0)
    assert not any("extension" in r for r in res.reasons)


def test_check_file_under_20kb(tmp_path: Path) -> None:
    p = make_jpeg(tmp_path / "a.JPG", size=(300, 200))
    assert p.stat().st_size < MIN_FILE_BYTES
    res = check_file(real(p), p, min_pixels=0)
    assert not res.ok and any("thumbnail" in r for r in res.reasons)


def test_check_file_aae_sidecar_not_flagged_small(tmp_path: Path) -> None:
    p = make_aae(tmp_path / "IMG_1.AAE")
    assert check_file(real(p), p).ok


def test_check_file_low_resolution_flagged(tmp_path: Path) -> None:
    p = make_jpeg(tmp_path / "a.JPG", size=(320, 240))
    p.write_bytes(p.read_bytes() + bytes(MIN_FILE_BYTES))
    res = check_file(real(p), p)  # default threshold
    assert not res.ok
    assert any("320x240" in r and "camera minimum" in r for r in res.reasons)


def test_check_file_low_resolution_heic_flagged(tmp_path: Path) -> None:
    p = make_heic(tmp_path / "a.HEIC", size=(320, 240))
    res = check_file(real(p), p)
    assert any("320x240" in r for r in res.reasons)


def test_check_file_png_screenshot_not_resolution_flagged(tmp_path: Path) -> None:
    p = make_png(tmp_path / "shot.PNG", size=(200, 200))
    p.write_bytes(p.read_bytes() + bytes(MIN_FILE_BYTES))
    assert check_file(real(p), p).ok


def test_check_file_resolution_at_threshold_ok(tmp_path: Path) -> None:
    p = make_jpeg(tmp_path / "a.JPG", size=(100, 50))
    p.write_bytes(p.read_bytes() + bytes(MIN_FILE_BYTES))
    assert check_file(real(p), p, min_pixels=5000).ok
    assert MIN_CAMERA_PIXELS == 5_000_000


def test_check_file_missing_local_file(tmp_path: Path) -> None:
    res = check_file(df("DCIM/100APPLE/a.JPG", 10), tmp_path / "nope.JPG")
    assert not res.ok and "cannot read" in res.reasons[0]


def test_check_file_collects_multiple_reasons(tmp_path: Path) -> None:
    p = big(tmp_path / "a.HEIC", b"\xff\xd8\xff\xe0", size=1000)
    res = check_file(df("DCIM/100APPLE/a.HEIC", 2000), p)
    assert len(res.reasons) >= 3
