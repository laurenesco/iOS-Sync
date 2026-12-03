from __future__ import annotations

import importlib

import pytest

MODULES = [
    "ios_sync",
    "ios_sync.types",
    "ios_sync.config",
    "ios_sync.cli",
    "ios_sync.device.base",
    "ios_sync.device.fake",
    "ios_sync.device.real",
    "ios_sync.manifest.db",
    "ios_sync.engine.meta",
    "ios_sync.engine.pairing",
    "ios_sync.engine.placement",
    "ios_sync.engine.gate",
    "ios_sync.engine.copy",
    "ios_sync.engine.chunks",
    "ios_sync.engine.adopt",
    "ios_sync.engine.reconcile",
    "ios_sync.web",
]


@pytest.mark.parametrize("name", MODULES)
def test_imports(name: str) -> None:
    importlib.import_module(name)


def test_cfg_fixture_uses_tmp(cfg, tmp_path) -> None:
    for p in (cfg.archive_root, cfg.adopt_root, cfg.data_dir):
        assert tmp_path in p.parents
    assert cfg.web_host == "127.0.0.1"


def test_device_protocol_is_read_only() -> None:
    from ios_sync.device.base import Device

    names = {n for n in vars(Device) if not n.startswith("_")}
    assert names == {"info", "list_files", "open"}


def test_load_config_overrides(tmp_path) -> None:
    from ios_sync.config import load_config

    c = load_config({"data_dir": tmp_path, "web_port": "9000"})
    assert c.web_port == 9000 and c.data_dir == tmp_path
