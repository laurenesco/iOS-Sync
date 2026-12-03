"""Live Photo grouping into units (T05)."""

from __future__ import annotations

from collections.abc import Iterable

from ios_sync.types import DeviceFile, Unit


def group_units(files: Iterable[DeviceFile]) -> list[Unit]:
    raise NotImplementedError("T05")
