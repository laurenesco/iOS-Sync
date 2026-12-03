"""Copy and verify one unit (T06). Implements the chain in PLAN.md section 6.

Per file: stream-hash from the device into a temp file (inside ``archive_root`` so the final
rename is on the same volume), size check, fsync, decode check of the temp bytes, publish by
atomic rename (never overwriting), re-read hash of the published file, second device read.
Only then is the item moved to VERIFIED. Nothing here goes beyond VERIFIED.

Notes
-----
* Decode runs on the temp file before publishing so a corrupt file never lands in the
  archive. The re-read hash then proves the published bytes equal the decoded bytes.
* The archive is never deleted from, so a file that fails *after* publishing stays on disk
  and the item is FAILED; a retry finds it by hash and re-verifies it as an existing copy.
* Publishing: an exclusive-create placeholder claims the destination name (so a concurrent
  writer cannot take it), then ``os.replace`` swaps our temp file over our own placeholder.
* Crash safety: the temp name is derived from the device path, and a stale temp for the same
  item is removed at the start of the next run.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
from pathlib import Path, PurePosixPath
from typing import Any

from PIL import Image
from pillow_heif import register_heif_opener

from ios_sync.device.base import Device
from ios_sync.engine.meta import IMAGE_EXTS, VIDEO_EXTS, capture_date, run_ffprobe
from ios_sync.engine.placement import dest_path
from ios_sync.manifest.db import Manifest
from ios_sync.types import (
    CaptureDate,
    DateSource,
    DeviceFile,
    ItemState,
    Unit,
    VerifyResult,
)

register_heif_opener()

TMP_DIRNAME = ".ios-sync-tmp"
_BLOCK = 1024 * 1024
_ATTEMPTS = 2  # one retry for transient device errors / short reads
_DONE_STATES = {
    ItemState.VERIFIED,
    ItemState.ADOPTED,
    ItemState.SAFE_TO_DELETE,
    ItemState.DELETED_CONFIRMED,
}


class _Failure(Exception):
    def __init__(self, message: str, checks: dict[str, bool]) -> None:
        super().__init__(message)
        self.checks = checks


def probe_duration(path: Path) -> float | None:
    """Duration in seconds via ffprobe, or None when ffprobe is missing or the file is bad.

    Module-level so tests can monkeypatch it.
    """
    data: dict[str, Any] | None = run_ffprobe(path)
    if not data:
        return None
    try:
        return float(data["format"]["duration"])
    except (KeyError, TypeError, ValueError):
        return None


def _decode(path: Path, original_name: str) -> None:
    """Raise ValueError when the media cannot be decoded. Non-media files are skipped."""
    ext = PurePosixPath(original_name).suffix.lower()
    if ext in IMAGE_EXTS:
        with Image.open(path) as img:
            img.load()
    elif ext in VIDEO_EXTS:
        duration = probe_duration(path)
        if duration is None:
            raise ValueError("ffprobe unavailable or could not read the video")
        if not duration > 0:
            raise ValueError("video duration is not greater than 0")


def _is_media(name: str) -> bool:
    ext = PurePosixPath(name).suffix.lower()
    return ext in IMAGE_EXTS or ext in VIDEO_EXTS


def _hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(_BLOCK), b""):
            h.update(block)
    return h.hexdigest()


def _hash_device(device: Device, path: str, dest: Path | None = None) -> tuple[str, int]:
    """Hash the device file, optionally writing it (and fsyncing) to ``dest``."""
    h = hashlib.sha256()
    total = 0
    with contextlib.ExitStack() as stack:
        src = stack.enter_context(device.open(path))
        out = stack.enter_context(dest.open("wb")) if dest is not None else None
        for block in iter(lambda: src.read(_BLOCK), b""):
            h.update(block)
            total += len(block)
            if out is not None:
                out.write(block)
        if out is not None:
            out.flush()
            os.fsync(out.fileno())
    return h.hexdigest(), total


def _fsync_dir(folder: Path) -> None:
    if os.name == "nt":  # directories cannot be opened for fsync on Windows
        return
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _existing_copy(root: Path, date: CaptureDate, filename: str, sha256: str) -> Path:
    """Locate the identical file that made dest_path() report a duplicate."""
    folder = root / f"{date.value.year:04d}" / f"{date.value.month:02d}"
    plain = folder / filename
    if plain.exists() and _hash_file(plain) == sha256:
        return plain
    stem, dot, ext = filename.rpartition(".")
    if not dot:
        stem, ext = filename, ""
    return folder / f"{stem}__{sha256[:8]}{dot}{ext}"


def _publish(tmp: Path, dest: Path) -> None:
    """Move ``tmp`` to ``dest`` without ever replacing a file we did not create."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL)  # raises if the name is taken
    os.close(fd)
    try:
        os.replace(tmp, dest)  # replaces only our own empty placeholder
    except BaseException:
        with contextlib.suppress(OSError):
            dest.unlink()  # remove our own empty placeholder
        raise
    _fsync_dir(dest.parent)


def _tmp_path(archive_root: Path, device_path: str, suffix: str) -> Path:
    key = hashlib.sha1(device_path.encode()).hexdigest()[:16]
    return archive_root / TMP_DIRNAME / f"{key}.part{suffix}"


def _verify_file(
    device: Device,
    df: DeviceFile,
    archive_root: Path,
    shared_date: CaptureDate | None,
    second_read: bool,
    checks: dict[str, bool],
) -> tuple[Path, str, CaptureDate, bool]:
    """Run the chain. Returns (dest, sha256, date, is_duplicate); raises _Failure."""
    name = PurePosixPath(df.path).name
    tmp = _tmp_path(archive_root, df.path, PurePosixPath(name).suffix)
    tmp.parent.mkdir(parents=True, exist_ok=True)
    try:

        def fail(msg: str) -> _Failure:
            return _Failure(msg, dict(checks))

        # 1 + 2: stream hash into temp, size match (one retry for flaky or short reads)
        sha = ""
        for attempt in range(_ATTEMPTS):
            try:
                sha, total = _hash_device(device, df.path, tmp)
            except OSError as exc:
                checks["stream_hash"] = False
                error = f"device read failed: {exc}"
            else:
                checks["stream_hash"] = True
                checks["size"] = total == df.size
                if checks["size"]:
                    break
                error = f"size mismatch: got {total} bytes, device reports {df.size}"
            if attempt == _ATTEMPTS - 1:
                raise fail(error)

        # decode the temp bytes before they can reach the archive
        try:
            _decode(tmp, name)
        except Exception as exc:
            checks["decode"] = False
            raise fail(f"decode failed: {exc}") from exc
        if _is_media(name):
            checks["decode"] = True

        date = shared_date or capture_date(tmp, df.mtime)

        # 3: durable write (fsync done while streaming), atomic no-overwrite rename
        try:
            target = dest_path(archive_root, date, name, sha)
            if target is None:
                dest = _existing_copy(archive_root, date, name, sha)
                duplicate = True
            else:
                _publish(tmp, target)
                dest, duplicate = target, False
        except OSError as exc:
            checks["fsync_rename"] = False
            raise fail(f"could not publish: {exc}") from exc
        checks["fsync_rename"] = True

        # 4: re-read hash from disk (fresh open)
        try:
            again = _hash_file(dest)
        except OSError as exc:
            checks["reread_hash"] = False
            raise fail(f"re-read failed: {exc}") from exc
        checks["reread_hash"] = again == sha
        if again != sha:
            raise fail("re-read hash does not match the streamed hash")

        # 5: second device read
        if second_read:
            second = ""
            for attempt in range(_ATTEMPTS):
                try:
                    second, total = _hash_device(device, df.path)
                except OSError as exc:
                    error = f"second device read failed: {exc}"
                else:
                    if total == df.size:
                        break
                    error = f"second device read was short: {total} of {df.size} bytes"
                if attempt == _ATTEMPTS - 1:
                    checks["second_device_read"] = False
                    raise fail(error)
            checks["second_device_read"] = second == sha
            if second != sha:
                raise fail("second device read hash does not match")
        return dest, sha, date, duplicate
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            tmp.parent.rmdir()  # only succeeds when no other temp files remain


def _prepare(manifest: Manifest, df: DeviceFile) -> None:
    """Bring the item to COPYING through allowed transitions."""
    item = manifest.get_item(df.path)
    assert item is not None
    if item.state is ItemState.COPYING:  # interrupted earlier: fail then retry
        manifest.transition(df.path, ItemState.FAILED, last_error="interrupted; resuming")
    elif item.state is ItemState.COPIED:  # published but never verified
        manifest.transition(df.path, ItemState.FAILED, last_error="unverified; re-verifying")
    manifest.transition(df.path, ItemState.COPYING)


def copy_unit(
    device: Device,
    unit: Unit,
    archive_root: Path,
    manifest: Manifest,
    *,
    second_device_read: bool = True,
) -> list[VerifyResult]:
    """Copy and verify every file of ``unit``; return one VerifyResult per file (in unit order).

    Idempotent: verified items are returned as already done, interrupted or failed ones are
    retried. A file reaches VERIFIED only when every check passes.
    """
    archive_root = Path(archive_root)
    if any(manifest.get_item(f.path) is None for f in unit.files):
        manifest.upsert_discovered([unit])

    # Live Photo members share the still image's capture date so they land together.
    shared_date: CaptureDate | None = None
    ordered = sorted(
        unit.files, key=lambda f: PurePosixPath(f.path).suffix.lower() not in IMAGE_EXTS
    )
    results: dict[str, VerifyResult] = {}

    for df in ordered:
        item = manifest.get_item(df.path)
        assert item is not None
        if item.state in _DONE_STATES:
            results[df.path] = VerifyResult(
                ok=True,
                sha256=item.sha256,
                dest_path=Path(item.dest_path) if item.dest_path else None,
                checks={},
                error=None,
            )
            continue

        # a stale temp from a crashed run
        stale = _tmp_path(archive_root, df.path, PurePosixPath(df.path).suffix)
        with contextlib.suppress(OSError):
            stale.unlink(missing_ok=True)

        _prepare(manifest, df)
        checks: dict[str, bool] = {}
        try:
            dest, sha, date, duplicate = _verify_file(
                device,
                df,
                archive_root,
                shared_date if unit.kind == "live_photo" else None,
                second_device_read,
                checks,
            )
        except _Failure as exc:
            results[df.path] = _record_failure(manifest, df.path, str(exc), exc.checks)
            continue
        except Exception as exc:  # unexpected: still never VERIFIED
            results[df.path] = _record_failure(
                manifest, df.path, f"{type(exc).__name__}: {exc}", checks
            )
            continue

        if unit.kind == "live_photo" and shared_date is None:
            shared_date = date
        flags = list(item.flags)
        if date.source is DateSource.FILE_MTIME and "date_fallback" not in flags:
            flags.append("date_fallback")
        if duplicate and "duplicate" not in flags:
            flags.append("duplicate")
        result = VerifyResult(True, sha, dest, dict(checks), None)
        manifest.record_verify(df.path, result)
        manifest.transition(
            df.path,
            ItemState.COPIED,
            sha256=sha,
            dest_path=str(dest),
            capture_date=date.value,
            utc_offset_minutes=date.utc_offset_minutes,
            date_source=date.source.value,
            flags=flags,
        )
        manifest.transition(df.path, ItemState.VERIFIED)
        results[df.path] = result

    return [results[f.path] for f in unit.files]


def _record_failure(
    manifest: Manifest, device_path: str, error: str, checks: dict[str, bool]
) -> VerifyResult:
    result = VerifyResult(False, None, None, dict(checks), error)
    manifest.record_verify(device_path, result)
    manifest.transition(device_path, ItemState.FAILED, last_error=error)
    return result
