from __future__ import annotations

from pathlib import Path

import pytest
from tests.fixtures.make_samples import make_device_tree

from ios_sync.cli import main
from ios_sync.device.fake import FakeDevice
from ios_sync.engine import copy as copy_mod
from ios_sync.engine import gate
from ios_sync.engine.reconcile import reconcile
from ios_sync.manifest.db import Manifest
from ios_sync.types import ItemState


@pytest.fixture(autouse=True)
def lenient_env(monkeypatch):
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
    for step in (["scan"], ["plan"]):
        assert main([*common, *step]) == 0
    m = Manifest(tmp_path / "data" / "manifest.db")
    for chunk in sorted({i.chunk_id for i in m.list_items()}):
        assert main([*common, "copy", "--chunk", chunk]) == 0
        assert main([*common, "verify", "--chunk", chunk]) == 0
    return tmp_path, phone, tree, common, m


def test_gone_and_safe_is_confirmed(env) -> None:
    tmp_path, phone, tree, common, m = env
    gone = "DCIM/100APPLE/IMG_0002.JPG"
    (phone / gone).unlink()
    rep = reconcile(FakeDevice(phone), m, tmp_path / "archive")
    assert rep.confirmed == [gone] and not rep.alerts
    assert gone not in rep.still_present and len(rep.still_present) == len(tree) - 1
    assert m.get_item(gone).state is ItemState.DELETED_CONFIRMED
    assert all(
        i.state is ItemState.SAFE_TO_DELETE for i in m.list_items() if i.device_path != gone
    )
    assert m.events("reconcile")
    # idempotent: already confirmed items are neither alerts nor confirmed again
    again = reconcile(FakeDevice(phone), m, tmp_path / "archive")
    assert not again.confirmed and not again.alerts


def test_still_present_untouched(env) -> None:
    tmp_path, phone, tree, common, m = env
    before = {i.device_path: i.state for i in m.list_items()}
    rep = reconcile(FakeDevice(phone), m, tmp_path / "archive")
    assert not rep.confirmed and not rep.alerts
    assert sorted(rep.still_present) == sorted(tree)
    assert {i.device_path: i.state for i in m.list_items()} == before


def test_gone_but_not_safe_alerts(env) -> None:
    tmp_path, phone, tree, common, m = env
    victim = "DCIM/100APPLE/IMG_0002.JPG"
    m.transition(victim, ItemState.VERIFIED)  # demoted, e.g. re-verify failed
    (phone / victim).unlink()
    rep = reconcile(FakeDevice(phone), m, tmp_path / "archive")
    assert rep.alerts == [victim] and not rep.confirmed
    assert m.get_item(victim).state is ItemState.VERIFIED
    assert any(e["detail"]["device_path"] == victim for e in m.events("reconcile_alert"))


def test_gone_safe_but_laptop_copy_fails_reverify_alerts(env) -> None:
    tmp_path, phone, tree, common, m = env
    victim = "DCIM/100APPLE/IMG_0002.JPG"
    dest = Path(m.get_item(victim).dest_path)
    dest.write_bytes(b"corrupted")
    (phone / victim).unlink()
    rep = reconcile(FakeDevice(phone), m, tmp_path / "archive")
    assert rep.alerts == [victim] and not rep.confirmed
    assert m.get_item(victim).state is ItemState.SAFE_TO_DELETE

    dest.unlink()  # missing laptop copy is also an alert
    assert reconcile(FakeDevice(phone), m, tmp_path / "archive").alerts == [victim]


def test_cli_reconcile_exit_codes(env, capsys) -> None:
    tmp_path, phone, tree, common, m = env
    assert main([*common, "reconcile"]) == 0
    (phone / "DCIM/100APPLE/IMG_0002.JPG").unlink()
    assert main([*common, "reconcile"]) == 0
    assert "confirmed deleted: 1" in capsys.readouterr().out

    victim = "DCIM/100APPLE/IMG_0001.HEIC"
    m.transition(victim, ItemState.VERIFIED)
    (phone / victim).unlink()
    assert main([*common, "reconcile"]) == 1
    cap = capsys.readouterr()
    assert "RED ALERT" in cap.err and victim in cap.err and "Recently Deleted" in cap.err
