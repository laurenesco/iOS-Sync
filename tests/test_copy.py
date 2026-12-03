from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from tests.fixtures.make_samples import make_device_tree, make_heic

from ios_sync.device.fake import FakeDevice
from ios_sync.engine import copy as copy_mod
from ios_sync.engine.copy import TMP_DIRNAME, copy_unit
from ios_sync.engine.pairing import group_units
from ios_sync.manifest.db import Manifest
from ios_sync.types import ItemState, Unit


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


@pytest.fixture
def env(tmp_path: Path):
    phone = tmp_path / "phone"
    tree = make_device_tree(phone)
    archive = tmp_path / "archive"
    manifest = Manifest(tmp_path / "data" / "manifest.db")
    return phone, tree, archive, manifest


def unit_for(device, manifest: Manifest, path: str) -> Unit:
    units = group_units(device.list_files())
    manifest.upsert_discovered(units)
    return next(u for u in units if any(f.path == path for f in u.files))


@pytest.fixture(autouse=True)
def fake_probe(monkeypatch):
    monkeypatch.setattr(copy_mod, "probe_duration", lambda p: 1.0)


def no_temp(archive: Path) -> None:
    assert not (archive / TMP_DIRNAME).exists()
    assert not list(archive.rglob("*.part*"))


def test_happy_path_photo(env) -> None:
    phone, tree, archive, manifest = env
    p = "DCIM/100APPLE/IMG_0002.JPG"
    res = copy_unit(FakeDevice(phone), unit_for(FakeDevice(phone), manifest, p), archive, manifest)
    assert len(res) == 1 and res[0].ok
    assert res[0].dest_path == archive / "2024" / "06" / "IMG_0002.JPG"
    assert res[0].sha256 == sha(tree[p]) == sha(res[0].dest_path)
    assert set(res[0].checks) >= {
        "stream_hash",
        "size",
        "fsync_rename",
        "reread_hash",
        "second_device_read",
        "decode",
    }
    assert all(res[0].checks.values())
    item = manifest.get_item(p)
    assert item.state is ItemState.VERIFIED
    assert item.sha256 == res[0].sha256
    no_temp(archive)


def test_live_photo_unit_and_aae(env) -> None:
    phone, tree, archive, manifest = env
    dev = FakeDevice(phone)
    unit = unit_for(dev, manifest, "DCIM/100APPLE/IMG_0006.HEIC")
    assert len(unit.files) == 3
    res = copy_unit(dev, unit, archive, manifest)
    assert [r.ok for r in res] == [True, True, True]
    assert len({r.dest_path.parent for r in res}) == 1  # together
    assert all(m.state is ItemState.VERIFIED for m in manifest.unit_members(unit.unit_id))
    no_temp(archive)


def test_no_date_flag(env) -> None:
    phone, _, archive, manifest = env
    dev = FakeDevice(phone)
    p = "DCIM/100APPLE/IMG_0004.HEIC"
    res = copy_unit(dev, unit_for(dev, manifest, p), archive, manifest)
    assert res[0].ok
    assert "date_fallback" in manifest.get_item(p).flags


def test_name_collision_gets_suffix(env) -> None:
    phone, tree, archive, manifest = env
    dev = FakeDevice(phone)
    a = copy_unit(dev, unit_for(dev, manifest, "DCIM/100APPLE/IMG_0001.HEIC"), archive, manifest)
    b = copy_unit(dev, unit_for(dev, manifest, "DCIM/101APPLE/IMG_0001.HEIC"), archive, manifest)
    assert a[0].ok and b[0].ok
    assert a[0].dest_path != b[0].dest_path
    assert sha(a[0].dest_path) == sha(tree["DCIM/100APPLE/IMG_0001.HEIC"])
    assert sha(b[0].dest_path) == sha(tree["DCIM/101APPLE/IMG_0001.HEIC"])


def test_duplicate_points_at_existing_without_writing(env) -> None:
    phone, tree, archive, manifest = env
    p = "DCIM/100APPLE/IMG_0002.JPG"
    existing = archive / "2024" / "06" / "IMG_0002.JPG"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(tree[p].read_bytes())
    mtime = existing.stat().st_mtime_ns
    dev = FakeDevice(phone)
    res = copy_unit(dev, unit_for(dev, manifest, p), archive, manifest)
    assert res[0].ok and res[0].dest_path == existing
    assert existing.stat().st_mtime_ns == mtime
    assert sorted(x.name for x in existing.parent.iterdir()) == ["IMG_0002.JPG"]
    assert manifest.get_item(p).state is ItemState.VERIFIED
    assert "duplicate" in manifest.get_item(p).flags
    no_temp(archive)


def test_truncation_never_verified(env) -> None:
    phone, _, archive, manifest = env
    p = "DCIM/100APPLE/IMG_0002.JPG"
    dev = FakeDevice(phone, truncate={p: 100})
    res = copy_unit(dev, unit_for(dev, manifest, p), archive, manifest)
    assert not res[0].ok and res[0].checks["size"] is False
    assert manifest.get_item(p).state is ItemState.FAILED
    assert not any(archive.rglob("IMG_0002*"))
    no_temp(archive)


def test_flaky_read_retried_once(env) -> None:
    phone, _, archive, manifest = env
    p = "DCIM/100APPLE/IMG_0002.JPG"
    dev = FakeDevice(phone, flaky={p: 1})
    res = copy_unit(dev, unit_for(dev, manifest, p), archive, manifest)
    assert res[0].ok
    assert manifest.get_item(p).state is ItemState.VERIFIED


def test_flaky_read_twice_fails(env) -> None:
    phone, _, archive, manifest = env
    p = "DCIM/100APPLE/IMG_0002.JPG"
    dev = FakeDevice(phone, flaky={p: 2})
    res = copy_unit(dev, unit_for(dev, manifest, p), archive, manifest)
    assert not res[0].ok and res[0].checks["stream_hash"] is False
    assert manifest.get_item(p).state is ItemState.FAILED
    no_temp(archive)
    # a later run succeeds (FAILED -> COPYING retry)
    res = copy_unit(dev, unit_for(dev, manifest, p), archive, manifest)
    assert res[0].ok and manifest.get_item(p).state is ItemState.VERIFIED


def test_corrupt_file_never_verified(tmp_path: Path) -> None:
    phone = tmp_path / "phone"
    good = make_heic(phone / "DCIM" / "100APPLE" / "IMG_9000.HEIC")
    data = good.read_bytes()
    good.write_bytes(data[:40] + b"\x00" * (len(data) - 40))  # same size, garbage body
    archive = tmp_path / "archive"
    manifest = Manifest(tmp_path / "m.db")
    dev = FakeDevice(phone)
    p = "DCIM/100APPLE/IMG_9000.HEIC"
    res = copy_unit(dev, unit_for(dev, manifest, p), archive, manifest)
    assert not res[0].ok and res[0].checks["decode"] is False
    assert manifest.get_item(p).state is ItemState.FAILED
    assert not any(archive.rglob("IMG_9000*"))
    no_temp(archive)


def test_second_read_mismatch_fails(env) -> None:
    phone, _, archive, manifest = env
    p = "DCIM/100APPLE/IMG_0002.JPG"

    class Unstable(FakeDevice):
        calls = 0

        def open(self, path):
            self.calls += 1
            fh = super().open(path)
            if self.calls == 1:
                return fh
            return type(fh)(fh.read()[:-1] + b"\x00")

    dev = Unstable(phone)
    res = copy_unit(dev, unit_for(dev, manifest, p), archive, manifest)
    assert not res[0].ok and res[0].checks["second_device_read"] is False
    assert manifest.get_item(p).state is ItemState.FAILED


def test_second_read_can_be_disabled(env) -> None:
    phone, _, archive, manifest = env
    p = "DCIM/100APPLE/IMG_0002.JPG"
    opens: list[str] = []

    class Counting(FakeDevice):
        def open(self, path):
            opens.append(path)
            return super().open(path)

    dev = Counting(phone)
    res = copy_unit(dev, unit_for(dev, manifest, p), archive, manifest, second_device_read=False)
    assert res[0].ok and len(opens) == 1
    assert "second_device_read" not in res[0].checks


def test_video_decode_checks(env, monkeypatch) -> None:
    phone, _, archive, manifest = env
    dev = FakeDevice(phone)
    p = "DCIM/100APPLE/IMG_0007.MOV"
    unit = unit_for(dev, manifest, p)
    monkeypatch.setattr(copy_mod, "probe_duration", lambda path: None)  # ffprobe missing
    res = copy_unit(dev, unit, archive, manifest)
    assert not res[0].ok and res[0].checks["decode"] is False
    monkeypatch.setattr(copy_mod, "probe_duration", lambda path: 0.0)
    assert not copy_unit(dev, unit, archive, manifest)[0].ok
    monkeypatch.setattr(copy_mod, "probe_duration", lambda path: 2.5)
    res = copy_unit(dev, unit, archive, manifest)
    assert res[0].ok and manifest.get_item(p).state is ItemState.VERIFIED
    no_temp(archive)


def test_rerun_is_idempotent(env) -> None:
    phone, _, archive, manifest = env
    dev = FakeDevice(phone)
    p = "DCIM/100APPLE/IMG_0002.JPG"
    unit = unit_for(dev, manifest, p)
    first = copy_unit(dev, unit, archive, manifest)
    second = copy_unit(dev, unit, archive, manifest)
    assert second[0].ok and second[0].dest_path == first[0].dest_path
    assert len(list(archive.rglob("*.JPG"))) == 1


def test_interrupted_run_resumes(env, monkeypatch) -> None:
    phone, tree, archive, manifest = env
    dev = FakeDevice(phone)
    p = "DCIM/100APPLE/IMG_0002.JPG"
    unit = unit_for(dev, manifest, p)

    # crash right after the file is published, before the manifest moves on
    def boom(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(copy_mod.Manifest, "record_verify", boom)
    with pytest.raises(KeyboardInterrupt):
        copy_unit(dev, unit, archive, manifest)
    monkeypatch.undo()
    assert manifest.get_item(p).state is ItemState.COPYING
    assert (archive / "2024" / "06" / "IMG_0002.JPG").exists()
    no_temp(archive)

    # plus a stale temp left by a hard crash
    stale = copy_mod._tmp_path(archive, p, ".JPG")
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_bytes(b"partial")

    res = copy_unit(dev, unit, archive, manifest)
    assert res[0].ok and manifest.get_item(p).state is ItemState.VERIFIED
    assert len(list(archive.rglob("IMG_0002*"))) == 1
    assert sha(res[0].dest_path) == sha(tree[p])
    no_temp(archive)


def test_archive_never_overwritten(env) -> None:
    phone, tree, archive, manifest = env
    p = "DCIM/100APPLE/IMG_0002.JPG"
    taken = archive / "2024" / "06" / "IMG_0002.JPG"
    taken.parent.mkdir(parents=True)
    taken.write_bytes(b"different, precious content")
    dev = FakeDevice(phone)
    res = copy_unit(dev, unit_for(dev, manifest, p), archive, manifest)
    assert res[0].ok
    assert taken.read_bytes() == b"different, precious content"
    assert res[0].dest_path != taken and res[0].dest_path.name.startswith("IMG_0002__")


def test_publish_refuses_existing(tmp_path: Path) -> None:
    tmp = tmp_path / "t.part"
    tmp.write_bytes(b"new")
    dest = tmp_path / "x" / "f.jpg"
    dest.parent.mkdir()
    dest.write_bytes(b"old")
    with pytest.raises(FileExistsError):
        copy_mod._publish(tmp, dest)
    assert dest.read_bytes() == b"old"
