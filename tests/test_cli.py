from __future__ import annotations

from pathlib import Path

import pytest
from tests.fixtures.make_samples import make_device_tree

from ios_sync import cli
from ios_sync.cli import main
from ios_sync.engine import copy as copy_mod
from ios_sync.engine import gate
from ios_sync.manifest.db import Manifest
from ios_sync.types import ItemState


@pytest.fixture(autouse=True)
def lenient_env(monkeypatch):
    # Sample media are tiny; relax only the size/resolution review thresholds for the test
    # fixtures. Size-mismatch and format checks stay in force.
    monkeypatch.setattr(copy_mod, "probe_duration", lambda p: 1.0)
    real = gate.check_file

    def lenient(df, local, **kw):
        res = real(df, local, min_pixels=0)
        res.reasons = [r for r in res.reasons if "under 20 KB" not in r]
        res.ok = not res.reasons
        return res

    monkeypatch.setattr(gate, "check_file", lenient)


@pytest.fixture
def env(tmp_path: Path):
    phone = tmp_path / "phone"
    tree = make_device_tree(phone)
    common = [
        "--fake-device", str(phone),
        "--data-dir", str(tmp_path / "data"),
        "--archive-root", str(tmp_path / "archive"),
        "--adopt-root", str(tmp_path / "adopt"),
    ]  # fmt: skip
    return tmp_path, phone, tree, common


def run(common, *args) -> int:
    return main([*common, *args])


def manifest_of(tmp_path: Path) -> Manifest:
    return Manifest(tmp_path / "data" / "manifest.db")


def test_end_to_end(env, capsys) -> None:
    tmp_path, phone, tree, common = env
    assert run(common, "scan") == 0
    assert run(common, "plan") == 0
    m = manifest_of(tmp_path)
    chunks = {i.chunk_id for i in m.list_items()}
    assert {"2024-06", "2024-07"} <= chunks  # IMG_0001 in 101APPLE is July

    for chunk in sorted(chunks):
        assert run(common, "copy", "--chunk", chunk) == 0
    assert all(i.state is ItemState.VERIFIED for i in m.list_items())
    assert list((tmp_path / "data" / "backups").glob("manifest-*.db"))

    for chunk in sorted(chunks):
        assert run(common, "verify", "--chunk", chunk) == 0
    items = m.list_items()
    assert len(items) == len(tree)
    assert all(i.state is ItemState.SAFE_TO_DELETE for i in items)
    assert all(Path(i.dest_path).is_relative_to(tmp_path / "archive") for i in items)

    assert run(common, "status") == 0
    out = capsys.readouterr().out
    assert f"safe_to_delete: {len(tree)}" in out and "chunk 2024-07" in out


def test_corrupted_archive_blocks_safe_to_delete(env) -> None:
    tmp_path, phone, tree, common = env
    run(common, "scan")
    run(common, "plan")
    assert run(common, "copy", "--chunk", "2024-06") == 0
    m = manifest_of(tmp_path)
    victim = next(i for i in m.list_items() if i.device_path.endswith("IMG_0002.JPG"))
    p = Path(victim.dest_path)
    p.write_bytes(p.read_bytes()[:-1] + b"X")

    assert run(common, "verify", "--chunk", "2024-06") == 1
    assert not m.items_in_state(ItemState.SAFE_TO_DELETE)
    assert len(m.items_in_state(ItemState.VERIFIED, "2024-06")) > 0


def test_corruption_after_promotion_demotes(env) -> None:
    tmp_path, phone, tree, common = env
    run(common, "scan")
    run(common, "plan")
    run(common, "copy", "--chunk", "2024-07")
    assert run(common, "verify", "--chunk", "2024-07") == 0
    m = manifest_of(tmp_path)
    item = m.items_in_state(ItemState.SAFE_TO_DELETE)[0]
    Path(item.dest_path).write_bytes(b"corrupt")
    assert run(common, "verify", "--chunk", "2024-07") == 1
    assert not m.items_in_state(ItemState.SAFE_TO_DELETE)


def test_convert_to_jpeg_scan_halts(env, capsys) -> None:
    tmp_path, phone, tree, common = env
    assert run(common, "scan") == 0  # history now contains HEIC files
    before = len(manifest_of(tmp_path).list_items())
    assert run(common, "--fake-convert-to-jpeg", "scan") == 3
    assert "Keep Originals" in capsys.readouterr().err
    assert len(manifest_of(tmp_path).list_items()) == before


def test_no_real_device(tmp_path: Path, capsys, monkeypatch) -> None:
    from ios_sync.device import real

    def no_phone(*args: object, **kwargs: object) -> None:
        raise real.DeviceDisconnected("No iPhone found. Check the cable.")

    monkeypatch.setattr(real, "RealDevice", no_phone)  # never touch a real phone in tests
    rc = main(["--data-dir", str(tmp_path / "data"), "scan"])
    assert rc == 4
    assert "No iPhone found" in capsys.readouterr().err


def test_adopt_report(env, capsys) -> None:
    tmp_path, phone, tree, common = env
    adopt = tmp_path / "adopt"
    adopt.mkdir()
    (adopt / "IMG_0002.JPG").write_bytes(tree["DCIM/100APPLE/IMG_0002.JPG"].read_bytes())
    assert run(common, "adopt") == 0
    out = capsys.readouterr().out
    assert "indexed 1" in out and "matched (hash): 1" in out
    assert not list(adopt.glob("*.part*")) and len(list(adopt.iterdir())) == 1


def test_copy_halts_on_truncated_item(env) -> None:
    # a corrupt item halts the chunk, ends FAILED and never reaches safe_to_delete
    tmp_path, phone, tree, common = env
    run(common, "scan")
    run(common, "plan")
    (phone / "DCIM/100APPLE/IMG_0002.JPG").write_bytes(b"not a jpeg" * 10)
    assert run(common, "copy", "--chunk", "2024-06") == 1
    assert run(common, "verify", "--chunk", "2024-06") == 1
    m = manifest_of(tmp_path)
    bad = m.get_item("DCIM/100APPLE/IMG_0002.JPG")
    assert bad.state is ItemState.FAILED
    assert all(
        i.state is not ItemState.SAFE_TO_DELETE
        for i in m.chunk_items("2024-06")
        if i.unit_id == bad.unit_id
    )


def test_scan_and_plan_report_progress(env) -> None:
    from ios_sync.config import load_config

    tmp_path, phone, tree, common = env
    cfg = load_config({"data_dir": tmp_path / "data", "archive_root": tmp_path / "archive"})
    from ios_sync.device.fake import FakeDevice
    from ios_sync.manifest.db import Manifest

    seen: list[tuple[str, int, int | None]] = []
    dev = FakeDevice(phone)
    m = Manifest(cfg.manifest_path)
    s = cli.run_scan(dev, m, progress=lambda *a: seen.append(a))
    assert s.ok and s.listing and seen[-1] == ("listing", s.files, None)
    seen.clear()
    cli.run_plan(dev, m, cfg, listing=s.listing, progress=lambda *a: seen.append(a))
    assert seen[0][0] == "dating" and seen[-1][1] == seen[-1][2]  # finishes at total
