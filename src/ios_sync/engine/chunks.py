"""Chunk planner (T08)."""

from __future__ import annotations

from ios_sync.types import CaptureDate, Chunk, Unit


def plan_chunks(
    units: list[tuple[Unit, CaptureDate]],
    max_files: int = 1000,
    max_bytes: int = 10 * 1024**3,
) -> list[Chunk]:
    raise NotImplementedError("T08")
