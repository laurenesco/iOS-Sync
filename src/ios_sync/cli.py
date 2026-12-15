"""Command line interface (T10): scan, plan, copy, verify, adopt, reconcile, status.

Exit codes: 0 ok, 1 failure (copy/verify/gate failure on a chunk or item), 2 usage error
(argparse), 3 session halted by the full-quality gate, 4 device unavailable.

The ``run_*`` functions hold the logic and return result objects, so the web UI (T12) and
reconcile (T13) can reuse them without going through argparse. Nothing here deletes from,
writes to or moves anything on the phone (CLAUDE.md rule 1); state changes go through
``Manifest.transition()`` only (rule 6).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import sys
import tempfile
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from ios_sync.config import Config, load_config
from ios_sync.device.base import Device
from ios_sync.device.fake import FakeDevice
from ios_sync.engine import gate
from ios_sync.engine.adopt import index_archive, match_device
from ios_sync.engine.chunks import plan_chunks
from ios_sync.engine.copy import copy_unit
from ios_sync.engine.meta import IMAGE_EXTS, capture_date
from ios_sync.engine.pairing import group_units
from ios_sync.engine.reconcile import reconcile
from ios_sync.manifest.db import Manifest
from ios_sync.types import (
    AdoptReport,
    CaptureDate,
    DateSource,
    DeviceFile,
    GateResult,
    ItemState,
    Unit,
)

# progress(phase, done, total): total is None when unknown (for example while listing).
Progress = Callable[[str, int, int | None], None]

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_GATE_HALT = 3
EXIT_NO_DEVICE = 4

_HEIC_EXTS = {".heic", ".heif", ".hevc"}


class DeviceUnavailable(RuntimeError):
    """No usable device (not connected, locked, or not trusted). The message says what to do."""


# --------------------------------------------------------------------------- helpers


def open_device(
    fake_device: Path | None, *, convert_to_jpeg: bool = False
) -> Device:  # public: reused by T12/T13
    if fake_device is None:
        from ios_sync.device.real import DeviceError, RealDevice  # lazy: needs pymobiledevice3

        try:
            return RealDevice()
        except DeviceError as exc:
            raise DeviceUnavailable(str(exc)) from exc
    return FakeDevice(Path(fake_device), convert_to_jpeg=convert_to_jpeg)


def history_has_heic(manifest: Manifest) -> bool:
    """True if the manifest or the adopted archive has ever contained a HEIC/HEVC file."""
    for item in manifest.list_items():
        if PurePosixPath(item.device_path).suffix.lower() in _HEIC_EXTS:
            return True
    return any(Path(p).suffix.lower() in _HEIC_EXTS for p, _s, _z in manifest.list_adopted())


def run_preflight(
    device: Device, manifest: Manifest, progress: Progress | None = None
) -> tuple[list[DeviceFile], GateResult]:
    listing: list[DeviceFile] = []
    for f in device.list_files():
        listing.append(f)
        if progress and len(listing) % 100 == 0:
            progress("listing", len(listing), None)
    if progress:
        progress("listing", len(listing), None)
    result = gate.preflight(listing, history_has_heic(manifest))
    if not result.ok:
        manifest.log_event("gate_halt", {"stage": "preflight", "reasons": result.reasons})
    return listing, result


# --------------------------------------------------------------------------- scan


@dataclass
class ScanResult:
    ok: bool
    files: int = 0
    units: int = 0
    new_items: int = 0
    reasons: list[str] = field(default_factory=list)
    listing: list[DeviceFile] = field(default_factory=list, repr=False, compare=False)


def run_scan(device: Device, manifest: Manifest, progress: Progress | None = None) -> ScanResult:
    listing, result = run_preflight(device, manifest, progress)
    if not result.ok:
        return ScanResult(False, files=len(listing), reasons=result.reasons)
    units = group_units(listing)
    before = len(manifest.list_items())
    manifest.upsert_discovered(units)
    new = len(manifest.list_items()) - before
    manifest.log_event("scan", {"files": len(listing), "units": len(units), "new_items": new})
    return ScanResult(True, files=len(listing), units=len(units), new_items=new, listing=listing)


# --------------------------------------------------------------------------- plan


# Where an image's EXIF date lives is near the start of the file, so planning only needs the
# first part. Measured on 58 real iPhone files (HEIC, JPEG, PNG): 256 KiB always gave the same
# date as the whole file. 1 MiB leaves margin.
_HEADER_BYTES = 1024 * 1024


def _download(device: Device, path: str, dest: Path, limit: int | None = None) -> None:
    got = 0
    with device.open(path) as src, dest.open("wb") as out:
        while block := src.read(1024 * 1024 if limit is None else min(1024 * 1024, limit - got)):
            out.write(block)
            got += len(block)
            if limit is not None and got >= limit:
                break


def unit_capture_date(device: Device, unit: Unit, work_dir: Path) -> CaptureDate:
    """Capture date of a unit, read before copying.

    Uses the representative file (the still image of a Live Photo, else the first file) from
    the device into a temp file under ``work_dir`` (never the archive), and extracts the date the
    same way the copy engine will. For images only the first MiB is fetched; if that does not
    contain a real EXIF date the whole file is fetched, so a short read can never silently
    produce a modification-time date. Videos are fetched whole.
    """
    rep = next((f for f in unit.files if PurePosixPath(f.path).suffix.lower() in IMAGE_EXTS), None)
    rep = rep or unit.files[0]
    work_dir.mkdir(parents=True, exist_ok=True)
    suffix = PurePosixPath(rep.path).suffix
    with tempfile.TemporaryDirectory(dir=work_dir) as tmp:
        local = Path(tmp) / f"probe{suffix}"
        if suffix.lower() in IMAGE_EXTS and rep.size > _HEADER_BYTES:
            _download(device, rep.path, local, limit=_HEADER_BYTES)
            found = capture_date(local, rep.mtime)
            if found.source == DateSource.EXIF:
                return found
        _download(device, rep.path, local)
        return capture_date(local, rep.mtime)


@dataclass
class PlanResult:
    chunks: dict[str, int] = field(default_factory=dict)  # chunk_id -> unit count
    skipped_planned: int = 0
    errors: list[str] = field(default_factory=list)


def run_plan(
    device: Device,
    manifest: Manifest,
    cfg: Config,
    *,
    listing: list[DeviceFile] | None = None,
    progress: Progress | None = None,
) -> PlanResult:
    """Assign units to chunks. Pass ``listing`` (from the scan) to avoid listing the phone again."""
    units = group_units(listing if listing is not None else device.list_files())
    manifest.upsert_discovered(units)
    result = PlanResult()
    todo: list[Unit] = []
    for unit in units:
        members = [manifest.get_item(f.path) for f in unit.files]
        if any(m is not None and m.chunk_id for m in members):
            result.skipped_planned += 1
        else:
            todo.append(unit)
    dated: list[tuple[Unit, CaptureDate]] = []
    work = cfg.data_dir / "tmp"
    for i, unit in enumerate(todo):
        if progress:
            progress("dating", i, len(todo))
        try:
            dated.append((unit, unit_capture_date(device, unit, work)))
        except (OSError, ValueError) as exc:
            result.errors.append(f"{unit.files[0].path}: cannot determine date ({exc})")
    if progress:
        progress("dating", len(todo), len(todo))
    for chunk in plan_chunks(dated, cfg.chunk_max_files, cfg.chunk_max_bytes):
        for unit in chunk.units:
            manifest.assign_chunk(unit.unit_id, chunk.chunk_id)
        result.chunks[chunk.chunk_id] = len(chunk.units)
    manifest.log_event("plan", {"chunks": result.chunks, "errors": result.errors})
    return result


# --------------------------------------------------------------------------- copy


def units_for_chunk(
    device: Device,
    manifest: Manifest,
    chunk_id: str,
    listing: list[DeviceFile] | None = None,
) -> tuple[list[Unit], int]:
    """Units of ``chunk_id`` found on the device, and the number of chunk units missing.

    Pass ``listing`` (from preflight) to avoid listing the phone a second time.
    """
    wanted = {i.unit_id for i in manifest.chunk_items(chunk_id)}
    source = listing if listing is not None else device.list_files()
    found = [u for u in group_units(source) if u.unit_id in wanted]
    return found, len(wanted) - len(found)


@dataclass
class CopyResult:
    ok: bool
    copied_units: int = 0
    total_units: int = 0
    halted: bool = False
    reasons: list[str] = field(default_factory=list)


def run_copy(device: Device, manifest: Manifest, cfg: Config, chunk_id: str) -> CopyResult:
    if not manifest.chunk_items(chunk_id):
        return CopyResult(False, reasons=[f"unknown or empty chunk: {chunk_id}"])
    listing, pre = run_preflight(device, manifest)
    if not pre.ok:
        return CopyResult(False, halted=True, reasons=pre.reasons)
    wanted = {i.unit_id for i in manifest.chunk_items(chunk_id)}
    units = [u for u in group_units(listing) if u.unit_id in wanted]
    res = CopyResult(True, total_units=len(wanted))
    if len(units) != len(wanted):
        res.ok = False
        res.reasons.append(f"{len(wanted) - len(units)} unit(s) of the chunk are not on the phone")

    for unit in units:
        results = copy_unit(
            device, unit, cfg.archive_root, manifest, second_device_read=cfg.second_device_read
        )
        problems: list[str] = []
        for df, vr in zip(unit.files, results, strict=True):
            if not vr.ok or vr.dest_path is None:
                problems.append(f"{df.path}: {vr.error or 'not verified'}")
                continue
            g = gate.check_file(df, vr.dest_path)
            if not g.ok:
                problems.extend(g.reasons)
        if problems:
            manifest.log_event(
                "chunk_halt", {"chunk_id": chunk_id, "unit_id": unit.unit_id, "reasons": problems}
            )
            res.ok, res.halted = False, True
            res.reasons.extend(problems)
            break
        res.copied_units += 1

    backup = manifest.backup(cfg.data_dir / "backups")
    manifest.log_event("copy_done", {"chunk_id": chunk_id, "ok": res.ok, "backup": backup.name})
    return res


# --------------------------------------------------------------------------- verify


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


@dataclass
class VerifyChunkResult:
    ok: bool
    promoted: int = 0
    failures: list[str] = field(default_factory=list)  # laptop copies that no longer verify
    excluded: list[str] = field(default_factory=list)  # items not VERIFIED ("keep on phone")


def run_verify(manifest: Manifest, chunk_id: str) -> VerifyChunkResult:
    """Same-day re-hash of every laptop copy in the chunk; promote only if ALL pass.

    Only units whose members are all VERIFIED (or already SAFE_TO_DELETE) are considered;
    others are reported in ``excluded``. If any considered copy fails, nothing is promoted
    and units that were already SAFE_TO_DELETE and fail go back to VERIFIED. Needs no device.
    """
    items = manifest.chunk_items(chunk_id)
    res = VerifyChunkResult(ok=True)
    if not items:
        res.ok = False
        res.failures.append(f"unknown or empty chunk: {chunk_id}")
        return res
    ok_states = {ItemState.VERIFIED, ItemState.SAFE_TO_DELETE}
    by_unit: dict[str, list] = {}
    for it in items:
        by_unit.setdefault(it.unit_id, []).append(it)

    eligible = []
    for members in by_unit.values():
        if all(m.state in ok_states for m in members):
            eligible.extend(members)
        else:
            res.excluded.extend(f"{m.device_path} ({m.state.value})" for m in members)

    bad_units: set[str] = set()
    for it in eligible:
        reason = None
        if not it.sha256 or not it.dest_path:
            reason = "no recorded hash or path"
        else:
            path = Path(it.dest_path)
            try:
                if _sha256_file(path) != it.sha256:
                    reason = "laptop copy hash changed"
                else:
                    g = gate.check_file(DeviceFile(it.device_path, it.size, None), path)
                    if not g.ok:
                        reason = "; ".join(g.reasons)
            except OSError as exc:
                reason = f"laptop copy unreadable ({exc})"
        if reason:
            bad_units.add(it.unit_id)
            res.failures.append(f"{it.device_path}: {reason}")

    if bad_units:
        res.ok = False
        for it in eligible:
            if it.unit_id in bad_units and it.state is ItemState.SAFE_TO_DELETE:
                manifest.transition(it.device_path, ItemState.VERIFIED)
        manifest.log_event("verify_failed", {"chunk_id": chunk_id, "failures": res.failures})
        return res

    for it in eligible:
        current = manifest.get_item(it.device_path)  # a unit's members move together
        if current is not None and current.state is ItemState.VERIFIED:
            manifest.transition(it.device_path, ItemState.SAFE_TO_DELETE)
    res.promoted = sum(1 for it in eligible if it.state is ItemState.VERIFIED)
    if res.excluded:
        res.ok = False  # chunk incomplete: some items must stay on the phone
    manifest.log_event(
        "verify", {"chunk_id": chunk_id, "promoted": res.promoted, "excluded": res.excluded}
    )
    return res


# --------------------------------------------------------------------------- status


def status_counts(manifest: Manifest) -> tuple[Counter[str], dict[str, Counter[str]]]:
    """(counts per state, {chunk_id: counts per state}); unplanned items are chunk '-'."""
    total: Counter[str] = Counter()
    per_chunk: dict[str, Counter[str]] = {}
    for it in manifest.list_items():
        total[it.state.value] += 1
        per_chunk.setdefault(it.chunk_id or "-", Counter())[it.state.value] += 1
    return total, per_chunk


# --------------------------------------------------------------------------- argparse


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ios-sync", description=__doc__.splitlines()[0])
    p.add_argument("--fake-device", type=Path, metavar="DIR", help="use a folder as the phone")
    p.add_argument(
        "--fake-convert-to-jpeg",
        action="store_true",
        help="with --fake-device: simulate Automatic transfer mode (for testing the gate)",
    )
    p.add_argument("--data-dir", type=Path, help="manifest, backups and logs (config: data_dir)")
    p.add_argument("--archive-root", type=Path, help="live archive (config: archive_root)")
    p.add_argument("--adopt-root", type=Path, help="adopted archive (config: adopt_root)")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("scan", help="list the phone, group units, run the quality gate")
    sub.add_parser("plan", help="assign unplanned units to monthly chunks")
    for name, text in (("copy", "copy and verify a chunk"), ("verify", "same-day re-verify")):
        c = sub.add_parser(name, help=text)
        c.add_argument("--chunk", required=True, metavar="ID")
    sub.add_parser("adopt", help="index the adopted archive and match it to the phone (report)")
    sub.add_parser("reconcile", help="rescan the phone after deleting; confirm or alert")
    sub.add_parser("status", help="item counts per state and per chunk")
    return p


def _config(args: argparse.Namespace) -> Config:
    overrides: dict[str, object] = {}
    for key in ("data_dir", "archive_root", "adopt_root"):
        if getattr(args, key) is not None:
            overrides[key] = getattr(args, key)
    return load_config(overrides)


def _print_adopt(report: AdoptReport, indexed: int) -> None:
    print(f"indexed {indexed} adopted file(s)")
    print(f"matched (hash): {len(report.matched)}")
    print(f"possible (name+size+date, NOT verified): {len(report.possible)}")
    print(f"laptop only: {len(report.laptop_only)}")
    print("note: ADOPTED state transition is not available; this is a report only")


def print_red_alert(alerts: Sequence[str]) -> None:
    bar = "!" * 70
    print(bar, file=sys.stderr)
    print("RED ALERT: items are gone from the phone but were NOT confirmed safe.", file=sys.stderr)
    print("Open Photos > Albums > Recently Deleted NOW and restore these items", file=sys.stderr)
    print("(iOS keeps them for 30 days). Then rescan and re-verify.", file=sys.stderr)
    print(bar, file=sys.stderr)
    for p in alerts:
        print(f"  RESTORE: {p}", file=sys.stderr)


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = _config(args)
    cmd: str = args.command

    manifest = Manifest(cfg.manifest_path)
    try:
        if cmd == "status":
            total, per_chunk = status_counts(manifest)
            print("items by state:")
            for state, n in sorted(total.items()):
                print(f"  {state}: {n}")
            for chunk, counts in sorted(per_chunk.items()):
                print(f"chunk {chunk}: " + ", ".join(f"{s}={n}" for s, n in sorted(counts.items())))
            return EXIT_OK

        if cmd == "verify":
            v = run_verify(manifest, args.chunk)
            print(f"promoted to safe_to_delete: {v.promoted}")
            for line in v.failures:
                print(f"FAILED: {line}", file=sys.stderr)
            for line in v.excluded:
                print(f"keep on phone: {line}", file=sys.stderr)
            return EXIT_OK if v.ok else EXIT_FAILURE

        try:
            device = open_device(args.fake_device, convert_to_jpeg=args.fake_convert_to_jpeg)
        except DeviceUnavailable as exc:
            print(f"error: {exc}", file=sys.stderr)
            return EXIT_NO_DEVICE

        if cmd == "scan":
            s = run_scan(device, manifest)
            if not s.ok:
                print("HALT: full-quality gate failed. Nothing was recorded.", file=sys.stderr)
                for r in s.reasons:
                    print(f"  - {r}", file=sys.stderr)
                return EXIT_GATE_HALT
            print(f"{s.files} files, {s.units} units, {s.new_items} new")
            return EXIT_OK
        if cmd == "plan":
            pr = run_plan(device, manifest, cfg)
            for cid, n in sorted(pr.chunks.items()):
                print(f"chunk {cid}: {n} unit(s)")
            for e in pr.errors:
                print(f"error: {e}", file=sys.stderr)
            return EXIT_FAILURE if pr.errors else EXIT_OK
        if cmd == "copy":
            c = run_copy(device, manifest, cfg, args.chunk)
            print(f"copied {c.copied_units}/{c.total_units} unit(s)")
            for r in c.reasons:
                print(f"  - {r}", file=sys.stderr)
            if c.halted:
                print("HALT: chunk stopped; see reasons above.", file=sys.stderr)
            return EXIT_OK if c.ok else EXIT_FAILURE
        if cmd == "adopt":
            n = index_archive(cfg.adopt_root, manifest)
            _print_adopt(match_device(device, manifest), n)
            return EXIT_OK
        if cmd == "reconcile":
            rep = reconcile(device, manifest, cfg.archive_root)
            print(f"confirmed deleted: {len(rep.confirmed)}")
            for p in rep.confirmed:
                print(f"  {p}")
            print(f"still on phone: {len(rep.still_present)}")
            print(f"alerts: {len(rep.alerts)}")
            if rep.alerts:
                print_red_alert(rep.alerts)
                return EXIT_FAILURE
            return EXIT_OK
        return EXIT_FAILURE  # unreachable: argparse enforces the command
    finally:
        with contextlib.suppress(Exception):
            manifest.close()


if __name__ == "__main__":
    sys.exit(main())
