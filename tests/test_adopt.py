from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

from tests.fixtures.make_samples import make_device_tree

from ios_sync.device.fake import FakeDevice
from ios_sync.engine.adopt import index_archive, match_device
from ios_sync.manifest.db import Manifest
from ios_sync.types import ItemState, Unit


def _snapshot(root: Path) -> dict[str, tuple[str, int]]:
    out = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_file():
            out[rel] = (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
        else:
            out[rel + "/"] = ("", p.stat().st_mtime_ns)
    return out


def _setup(tmp_path: Path):
    tree = make_device_tree(tmp_path / "phone")
    device = FakeDevice(tmp_path / "phone")
    adopt = tmp_path / "from_iphone"
    adopt.mkdir()
    # adopted copies of two device files (one nested) plus a laptop-only file
    shutil.copy2(tree["DCIM/100APPLE/IMG_0002.JPG"], adopt / "IMG_0002.JPG")
    (adopt / "sub").mkdir()
    shutil.copy2(tree["DCIM/100APPLE/IMG_0003.PNG"], adopt / "sub" / "renamed.png")
    (adopt / "only_here.jpg").write_bytes(b"laptop only")
    manifest = Manifest(tmp_path / "data" / "m.db")
    return tree, device, adopt, manifest


def test_adopt_root_untouched(tmp_path: Path) -> None:
    _tree, device, adopt, manifest = _setup(tmp_path)
    before = _snapshot(adopt)
    assert index_archive(adopt, manifest) == 3
    match_device(device, manifest)
    index_archive(adopt, manifest)
    assert _snapshot(adopt) == before


def test_index_and_match(tmp_path: Path) -> None:
    tree, device, adopt, manifest = _setup(tmp_path)
    assert index_archive(adopt, manifest) == 3
    assert len(manifest.list_adopted()) == 3
    report = match_device(device, manifest)
    assert sorted(report.matched) == ["DCIM/100APPLE/IMG_0002.JPG", "DCIM/100APPLE/IMG_0003.PNG"]
    assert report.laptop_only == [str(adopt / "only_here.jpg")]
    assert report.possible == []
    assert len(manifest.events("adopt_match")) == 2


def test_possible_only_and_no_state_change(tmp_path: Path) -> None:
    tree, device, adopt, manifest = _setup(tmp_path)
    # same name, size and date, different bytes
    src = tree["DCIM/100APPLE/IMG_0002.JPG"]
    data = bytearray(src.read_bytes())
    data[-1] ^= 0xFF
    fake = adopt / "IMG_0002.JPG"
    fake.write_bytes(bytes(data))
    os.utime(fake, ns=(src.stat().st_atime_ns, src.stat().st_mtime_ns))
    units = [Unit(unit_id=f.path, files=(f,), kind="photo") for f in device.list_files()]
    manifest.upsert_discovered(units)
    index_archive(adopt, manifest)
    report = match_device(device, manifest)
    assert "DCIM/100APPLE/IMG_0002.JPG" in report.possible
    assert "DCIM/100APPLE/IMG_0002.JPG" not in report.matched
    assert str(fake) in report.laptop_only
    assert {i.state for i in manifest.list_items()} == {ItemState.DISCOVERED}
