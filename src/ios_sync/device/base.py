"""Device protocol. Intentionally read-only: no delete/write/move (CLAUDE.md rule 1)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import BinaryIO, Protocol

from ios_sync.types import DeviceFile

__all__ = ["Device", "DeviceFile", "DeviceInfo"]


@dataclass(frozen=True)
class DeviceInfo:
    name: str
    id_hash: str  # sha256 of the device UDID; never store the raw UDID
    connected: bool


class Device(Protocol):
    def info(self) -> DeviceInfo: ...

    def list_files(self) -> Iterator[DeviceFile]:
        """DCIM only."""
        ...

    def open(self, path: str) -> BinaryIO:
        """Read-only stream."""
        ...
