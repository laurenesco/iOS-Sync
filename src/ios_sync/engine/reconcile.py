"""Post-deletion rescan and reconcile (T13)."""

from __future__ import annotations

from pathlib import Path

from ios_sync.device.base import Device
from ios_sync.manifest.db import Manifest
from ios_sync.types import ReconcileReport


def reconcile(device: Device, manifest: Manifest, archive_root: Path) -> ReconcileReport:
    raise NotImplementedError("T13")
