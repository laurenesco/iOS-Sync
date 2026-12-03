from __future__ import annotations

import hashlib
import io
from pathlib import Path

import pytest
from PIL import Image
from tests.fixtures import make_samples as ms

from ios_sync.device.base import Device
from ios_sync.device.fake import FakeDevice


@pytest.fixture
def tree(tmp_path: Path) -> dict[str, Path]:
    return ms.make_device_tree(tmp_path)


def test_listing_and_open(tmp_path: Path, tree: dict[str, Path]) -> None:
    dev: Device = FakeDevice(tmp_path)
    files = {f.path: f for f in dev.list_files()}
    assert set(files) == set(tree)
    for path, real in tree.items():
        assert files[path].size == real.stat().st_size
        assert files[path].mtime is not None and files[path].mtime.tzinfo is not None
        with dev.open(path) as fh:
            assert fh.read() == real.read_bytes()


def test_sample_variety(tmp_path: Path, tree: dict[str, Path]) -> None:
    paths = set(tree)
    assert {"DCIM/100APPLE/IMG_0001.HEIC", "DCIM/101APPLE/IMG_0001.HEIC"} <= paths
    assert tree["DCIM/100APPLE/IMG_0001.HEIC"].read_bytes() != (
        tree["DCIM/101APPLE/IMG_0001.HEIC"].read_bytes()
    )
    assert "DCIM/100APPLE/IMG_0006.AAE" in paths
    assert "DCIM/100APPLE/IMG_0003.PNG" in paths
    for p in tree.values():
        if p.suffix == ".HEIC" and p.name != "IMG_0004.HEIC":
            with Image.open(p) as img:
                assert img.getexif().get_ifd(0x8769).get(0x9003)
    with Image.open(tree["DCIM/100APPLE/IMG_0004.HEIC"]) as img:
        assert not img.getexif().get_ifd(0x8769).get(0x9003)


def test_info_hides_raw_udid(tmp_path: Path) -> None:
    info = FakeDevice(tmp_path).info()
    assert info.connected and len(info.id_hash) == 64


def test_empty_device(tmp_path: Path) -> None:
    assert list(FakeDevice(tmp_path).list_files()) == []


def test_missing_and_escaping_paths(tmp_path: Path, tree: dict[str, Path]) -> None:
    dev = FakeDevice(tmp_path)
    for bad in ("DCIM/100APPLE/NOPE.JPG", "DCIM/../secret", "/etc/passwd", "other/x.jpg"):
        with pytest.raises(FileNotFoundError):
            dev.open(bad)


def test_read_only_surface() -> None:
    for name in ("delete", "remove", "write", "move", "rename", "unlink"):
        assert not hasattr(FakeDevice, name)


def test_truncate_fault(tmp_path: Path, tree: dict[str, Path]) -> None:
    path = "DCIM/100APPLE/IMG_0002.JPG"
    dev = FakeDevice(tmp_path, truncate={path: 100})
    listed = {f.path: f for f in dev.list_files()}[path]
    assert listed.size == tree[path].stat().st_size > 100  # device still reports full size
    with dev.open(path) as fh:
        assert len(fh.read()) == 100
    other = "DCIM/100APPLE/IMG_0003.PNG"
    with dev.open(other) as fh:
        assert fh.read() == tree[other].read_bytes()


def test_flaky_fault(tmp_path: Path, tree: dict[str, Path]) -> None:
    path = "DCIM/100APPLE/IMG_0002.JPG"
    dev = FakeDevice(tmp_path, flaky={path: 2})
    for _ in range(2):
        with pytest.raises(OSError):
            dev.open(path)
    with dev.open(path) as fh:
        assert fh.read() == tree[path].read_bytes()
    with dev.open(path) as fh:  # stays healthy
        assert fh.read() == tree[path].read_bytes()


def test_convert_to_jpeg_fault(tmp_path: Path, tree: dict[str, Path]) -> None:
    dev = FakeDevice(tmp_path, convert_to_jpeg=True)
    files = {f.path: f for f in dev.list_files()}
    assert not any(p.lower().endswith(".heic") for p in files)
    assert "DCIM/100APPLE/IMG_0001.JPG" in files
    assert "DCIM/100APPLE/IMG_0005.MOV" in files  # videos untouched
    assert "DCIM/100APPLE/IMG_0006.AAE" in files
    for path, f in files.items():
        with dev.open(path) as fh:
            data = fh.read()
        assert len(data) == f.size
        if path.endswith("_0001.JPG"):
            assert data[:3] == b"\xff\xd8\xff"
            with Image.open(io.BytesIO(data)) as img:
                assert img.format == "JPEG"
    # genuine JPEG/PNG sources are served as-is
    assert (
        files["DCIM/100APPLE/IMG_0002.JPG"].size
        == tree["DCIM/100APPLE/IMG_0002.JPG"].stat().st_size
    )


def test_faults_do_not_modify_source(tmp_path: Path, tree: dict[str, Path]) -> None:
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in tree.values()}
    dev = FakeDevice(tmp_path, truncate={"DCIM/100APPLE/IMG_0002.JPG": 10}, convert_to_jpeg=True)
    for f in dev.list_files():
        dev.open(f.path).read()
    assert before == {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in tree.values()}


@pytest.mark.skipif(not ms.have_ffmpeg(), reason="ffmpeg not installed")
def test_real_video_sample(tmp_path: Path) -> None:
    tree = ms.make_device_tree(tmp_path, real_video=True)
    dev = FakeDevice(tmp_path)
    path = "DCIM/100APPLE/IMG_0007.MOV"
    with dev.open(path) as fh:
        assert fh.read() == tree[path].read_bytes()
    assert tree[path].stat().st_size > 1000
