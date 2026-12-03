"""Shared dataclasses and enums. Contract: docs/INTERFACES.md."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal


class ItemState(StrEnum):
    DISCOVERED = "discovered"
    COPYING = "copying"
    COPIED = "copied"
    VERIFIED = "verified"
    ADOPTED = "adopted"
    SAFE_TO_DELETE = "safe_to_delete"
    DELETED_CONFIRMED = "deleted_confirmed"
    FAILED = "failed"


class DateSource(StrEnum):
    EXIF = "exif"  # DateTimeOriginal
    QUICKTIME = "quicktime"  # CreationDate
    FILE_MTIME = "file_mtime"  # fallback; item gets flag "date_fallback"


@dataclass(frozen=True)
class DeviceFile:
    path: str  # POSIX, relative to device root, e.g. "DCIM/100APPLE/IMG_0001.HEIC"
    size: int  # bytes, as reported by the device
    mtime: datetime | None


@dataclass(frozen=True)
class Unit:
    unit_id: str  # stable: sha1 of sorted member paths
    files: tuple[DeviceFile, ...]  # 1 file, or HEIC+MOV(+AAE) for Live Photos
    kind: Literal["photo", "video", "live_photo", "other"]


@dataclass(frozen=True)
class CaptureDate:
    value: datetime  # naive local camera time
    utc_offset_minutes: int | None
    source: DateSource


@dataclass
class GateResult:
    ok: bool
    reasons: list[str]  # human-readable; shown in the UI when ok is False


@dataclass
class VerifyResult:
    ok: bool
    sha256: str | None
    dest_path: Path | None
    # "stream_hash", "size", "fsync_rename", "reread_hash", "second_device_read", "decode"
    checks: dict[str, bool]
    error: str | None


# --- Types referenced by INTERFACES.md signatures but not spelled out there. ---
# Minimal placeholders so signatures resolve; owning tasks (T04, T08, T09, T13)
# should propose the final shape before changing them.


@dataclass
class ItemRow:
    """One manifest row per device file (T04 owns the final fields)."""

    device_path: str
    unit_id: str
    state: ItemState
    size: int
    sha256: str | None = None
    dest_path: str | None = None
    chunk_id: str | None = None
    flags: list[str] = field(default_factory=list)


@dataclass
class Chunk:
    """A planned batch of units (T08 owns the final fields)."""

    chunk_id: str  # e.g. "2024-12" or "2024-12-a"
    units: list[Unit] = field(default_factory=list)


@dataclass
class AdoptReport:
    """Result of matching the adopted archive to the device (T09)."""

    matched: list[str] = field(default_factory=list)
    laptop_only: list[str] = field(default_factory=list)
    possible: list[str] = field(default_factory=list)


@dataclass
class ReconcileReport:
    """Result of the post-deletion rescan (T13)."""

    confirmed: list[str] = field(default_factory=list)
    alerts: list[str] = field(default_factory=list)  # gone from phone but NOT safe_to_delete
    still_present: list[str] = field(default_factory=list)
