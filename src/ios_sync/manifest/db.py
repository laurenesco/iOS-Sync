"""Manifest (SQLite). Implemented in T04."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from ios_sync.types import ItemRow, ItemState, Unit, VerifyResult


class Manifest:
    def __init__(self, path: Path) -> None:
        raise NotImplementedError("T04")

    def upsert_discovered(self, units: Iterable[Unit]) -> None:
        raise NotImplementedError("T04")

    def get_item(self, device_path: str) -> ItemRow | None:
        raise NotImplementedError("T04")

    def items_in_state(self, state: ItemState, chunk_id: str | None = None) -> list[ItemRow]:
        raise NotImplementedError("T04")

    def transition(self, device_path: str, new: ItemState, **fields: object) -> None:
        raise NotImplementedError("T04")

    def record_verify(self, device_path: str, result: VerifyResult) -> None:
        raise NotImplementedError("T04")

    def assign_chunk(self, unit_id: str, chunk_id: str) -> None:
        raise NotImplementedError("T04")

    def log_event(self, kind: str, detail: dict) -> None:
        raise NotImplementedError("T04")

    def backup(self, dest_dir: Path) -> Path:
        raise NotImplementedError("T04")
