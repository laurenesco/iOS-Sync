"""Copy and verify one unit (T06)."""

from __future__ import annotations

from pathlib import Path

from ios_sync.device.base import Device
from ios_sync.manifest.db import Manifest
from ios_sync.types import Unit, VerifyResult


def copy_unit(
    device: Device, unit: Unit, archive_root: Path, manifest: Manifest
) -> list[VerifyResult]:
    raise NotImplementedError("T06")
