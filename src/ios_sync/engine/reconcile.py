"""Post-deletion rescan and reconcile (T13). PLAN.md section 7, step 5.

Read-only toward the phone and the archives. The only state change is
``Manifest.transition(..., DELETED_CONFIRMED)`` (CLAUDE.md rule 6).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from ios_sync.device.base import Device
from ios_sync.manifest.db import Manifest
from ios_sync.types import ItemRow, ItemState, ReconcileReport


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _is_under(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def _laptop_copy_problem(item: ItemRow, archive_root: Path, adopted: set[str]) -> str | None:
    """None if the laptop copy exists at a trusted location and re-hashes to the record."""
    if not item.sha256 or not item.dest_path:
        return "no recorded hash or laptop path"
    path = Path(item.dest_path)
    if not (_is_under(path, archive_root) or item.dest_path in adopted):
        return f"laptop copy is outside the archive: {path}"
    try:
        if not path.is_file():
            return f"laptop copy missing: {path}"
        if _sha256_file(path) != item.sha256:
            return f"laptop copy hash differs from the recorded hash: {path}"
    except OSError as exc:
        return f"laptop copy unreadable ({exc})"
    return None


def reconcile(device: Device, manifest: Manifest, archive_root: Path) -> ReconcileReport:
    """Compare the manifest with the phone's current listing.

    - still on the phone: ``still_present`` (state untouched)
    - gone, SAFE_TO_DELETE, laptop copy re-verifies: ``confirmed`` (DELETED_CONFIRMED)
    - gone, SAFE_TO_DELETE, laptop copy fails re-verify: ``alerts`` (not confirmed)
    - gone, any other state except DELETED_CONFIRMED: ``alerts`` (restore from Recently Deleted)

    A Live Photo whose members are only partly gone is handled per item.
    """
    on_phone = {f.path for f in device.list_files()}
    adopted = {p for p, _sha, _size in manifest.list_adopted()}
    report = ReconcileReport()
    for item in manifest.list_items():
        if item.device_path in on_phone:
            report.still_present.append(item.device_path)
            continue
        if item.state is ItemState.DELETED_CONFIRMED:
            continue
        if item.state is not ItemState.SAFE_TO_DELETE:
            report.alerts.append(item.device_path)
            manifest.log_event(
                "reconcile_alert",
                {
                    "device_path": item.device_path,
                    "state": item.state.value,
                    "reason": "gone from phone but not safe_to_delete",
                },
            )
            continue
        problem = _laptop_copy_problem(item, archive_root, adopted)
        if problem:
            report.alerts.append(item.device_path)
            manifest.log_event(
                "reconcile_alert",
                {
                    "device_path": item.device_path,
                    "state": item.state.value,
                    "reason": "gone from phone, laptop copy failed re-verify",
                    "problem": problem,
                },
            )
            continue
        manifest.transition(item.device_path, ItemState.DELETED_CONFIRMED)
        report.confirmed.append(item.device_path)
    manifest.log_event(
        "reconcile",
        {
            "confirmed": len(report.confirmed),
            "alerts": len(report.alerts),
            "still_present": len(report.still_present),
        },
    )
    return report
