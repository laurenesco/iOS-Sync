"""Full-quality gate (T07)."""

from __future__ import annotations

from pathlib import Path

from ios_sync.types import DeviceFile, GateResult


def preflight(listing: list[DeviceFile], history_has_heic: bool) -> GateResult:
    raise NotImplementedError("T07")


def check_file(device_file: DeviceFile, local_path: Path) -> GateResult:
    raise NotImplementedError("T07")
