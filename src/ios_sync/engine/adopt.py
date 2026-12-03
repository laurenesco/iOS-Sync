"""Adopt the existing archive, read-only (T09)."""

from __future__ import annotations

from pathlib import Path

from ios_sync.device.base import Device
from ios_sync.manifest.db import Manifest
from ios_sync.types import AdoptReport


def index_archive(root: Path, manifest: Manifest) -> int:
    raise NotImplementedError("T09")


def match_device(device: Device, manifest: Manifest) -> AdoptReport:
    raise NotImplementedError("T09")
