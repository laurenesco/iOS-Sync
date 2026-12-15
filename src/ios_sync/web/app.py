"""FastAPI app for the local UI (T12).

Security: the server binds to 127.0.0.1 only (CLAUDE.md rule 7; ``assert_loopback``). The
device is used read-only; there is no delete/write/move toward the phone anywhere. State
changes go through ``Manifest.transition()`` via the cli helpers (rule 6). Files are served
only if their path is recorded in the manifest and lies under archive_root or adopt_root.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from ios_sync import cli
from ios_sync.config import Config, load_config
from ios_sync.device.base import Device
from ios_sync.manifest.db import Manifest
from ios_sync.types import ItemState, ReconcileReport
from ios_sync.web.runner import JobRunner
from ios_sync.web.thumbs import allowed_path, make_thumbnail

LOOPBACK = "127.0.0.1"
STATIC_DIR = Path(__file__).parent / "static"


def assert_loopback(host: str) -> None:
    """Refuse to serve on anything but 127.0.0.1 (CLAUDE.md rule 7)."""
    if host != LOOPBACK:
        raise ValueError(f"refusing to bind to {host!r}: the web UI is 127.0.0.1 only")


def reconcile_hook(device: Device, manifest: Manifest, cfg: Config) -> ReconcileReport:
    """Rescan the phone and reconcile (PLAN.md section 7, step 5)."""
    from ios_sync.engine.reconcile import reconcile

    return reconcile(device, manifest, cfg.archive_root)


def _free_space(path: Path) -> int | None:
    p = path
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return None


def _capture_dates(manifest: Manifest, chunk_id: str) -> dict[str, str]:
    """device_path -> capture_date (read-only connection; the column is not in ItemRow)."""
    try:
        con = sqlite3.connect(f"file:{manifest.path.as_posix()}?mode=ro", uri=True)
    except sqlite3.Error:
        return {}
    try:
        rows = con.execute(
            "SELECT device_path, capture_date FROM items WHERE chunk_id = ?", (chunk_id,)
        ).fetchall()
    except sqlite3.Error:
        return {}
    finally:
        con.close()
    return {p: d for p, d in rows if d}


def _thumb_url(dest_path: str | None) -> str | None:
    if not dest_path:
        return None
    from urllib.parse import quote

    return "/api/thumb?path=" + quote(dest_path, safe="")


# Local single-user app: never let the browser keep a stale copy of the page or script.
NO_CACHE = {"Cache-Control": "no-store"}


class SharedDevice:
    """One phone connection for the whole app, instead of a new one per request.

    Calling it returns the shared device, connecting on first use. A cheap probe (the first
    directory entries) detects an unplugged or locked phone; the dead connection is closed and
    the next call reconnects. ``close()`` runs at shutdown.
    """

    def __init__(self, factory: Callable[[], Device]) -> None:
        self._factory = factory
        self._device: Device | None = None
        self._lock = threading.Lock()

    def __call__(self) -> Device:
        with self._lock:
            if self._device is not None and not self._alive(self._device):
                self._drop()
            if self._device is None:
                self._device = self._factory()
            return self._device

    def close(self) -> None:
        with self._lock:
            self._drop()

    @staticmethod
    def _alive(device: Device) -> bool:
        try:
            next(iter(device.list_files()), None)
            return True
        except Exception:  # noqa: BLE001 - any failure means "reconnect"
            return False

    def _drop(self) -> None:
        device, self._device = self._device, None
        close = getattr(device, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001 - never block shutdown or reconnect
                pass


class ScanJob:
    """Scan + plan running in the background, with progress the page can poll."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._reset()

    def _reset(self) -> None:
        self.status = "idle"  # idle | running | done | failed
        self.phase = ""
        self.done = 0
        self.total: int | None = None
        self.started = 0.0
        self.phase_started = 0.0
        self.result: dict | None = None
        self.error: str | None = None

    def begin(self) -> bool:
        with self._lock:
            if self.status == "running":
                return False
            self._reset()
            self.status = "running"
            self.started = self.phase_started = time.monotonic()
            return True

    def update(self, phase: str, done: int, total: int | None) -> None:
        with self._lock:
            if phase != self.phase:
                self.phase, self.phase_started = phase, time.monotonic()
            self.done, self.total = done, total

    def finish(self, result: dict) -> None:
        with self._lock:
            self.result, self.status = result, "done"

    def fail(self, message: str) -> None:
        with self._lock:
            self.error, self.status = message, "failed"

    def snapshot(self) -> dict:
        with self._lock:
            now = time.monotonic()
            elapsed = now - self.started if self.started else 0.0
            eta = None
            if self.status == "running" and self.total and self.done >= 20:
                eta = (now - self.phase_started) / self.done * (self.total - self.done)
            return {
                "status": self.status,
                "phase": self.phase,
                "done": self.done,
                "total": self.total,
                "elapsed_seconds": round(elapsed),
                "eta_seconds": None if eta is None else round(eta),
                "result": self.result,
                "error": self.error,
            }


def create_app(
    cfg: Config,
    device_factory: Callable[[], Device],
    manifest: Manifest | None = None,
) -> FastAPI:
    shared = SharedDevice(device_factory)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        shared.close()  # release the phone connection on shutdown

    app = FastAPI(title="ios-sync", docs_url=None, redoc_url=None, lifespan=lifespan)
    manifest = manifest or Manifest(cfg.manifest_path)
    runner = JobRunner(manifest, cfg, shared)
    state = {"keep_originals_confirmed": False, "reverified": {}}
    app.state.manifest, app.state.runner, app.state.cfg = manifest, runner, cfg
    app.state.ui = state

    def get_device() -> Device:
        try:
            return shared()
        except Exception as exc:
            raise HTTPException(503, f"device unavailable: {exc}") from exc

    def chunk_or_404(chunk_id: str) -> list:
        items = manifest.chunk_items(chunk_id)
        if not items:
            raise HTTPException(404, f"unknown chunk: {chunk_id}")
        return items

    # ------------------------------------------------------------------ pages
    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", headers=NO_CACHE)

    @app.get("/static/{name}", include_in_schema=False)
    def static_file(name: str) -> FileResponse:
        target = (STATIC_DIR / name).resolve()
        if target.parent != STATIC_DIR.resolve() or not target.is_file():
            raise HTTPException(404)
        return FileResponse(target, headers=NO_CACHE)

    # ------------------------------------------------------------------ pre-flight
    @app.get("/api/preflight")
    def preflight() -> dict:
        free = _free_space(cfg.archive_root)
        out: dict = {
            "device_connected": False,
            "device_name": None,
            "gate_ok": None,
            "gate_reasons": [],
            "files_on_phone": None,
            "keep_originals_confirmed": state["keep_originals_confirmed"],
            "free_disk_bytes": free,
            "can_start": False,
        }
        try:
            device = shared()
            info = device.info()
        except Exception as exc:
            out["gate_reasons"] = [f"device unavailable: {exc}"]
            return out
        out["device_connected"] = bool(info.connected)
        out["device_name"] = info.name
        if info.connected:
            listing, res = cli.run_preflight(device, manifest)
            out.update(gate_ok=res.ok, gate_reasons=res.reasons, files_on_phone=len(listing))
        out["can_start"] = bool(out["gate_ok"] and state["keep_originals_confirmed"])
        return out

    @app.post("/api/preflight/confirm")
    def confirm(body: dict = Body(...)) -> dict:  # noqa: B008
        value = bool(body.get("confirmed"))
        state["keep_originals_confirmed"] = value
        manifest.log_event("keep_originals_confirmed", {"confirmed": value})
        return {"keep_originals_confirmed": value}

    scan_job = ScanJob()

    def run_scan_job() -> None:
        try:
            device = shared()
            s = cli.run_scan(device, manifest, progress=scan_job.update)
            if not s.ok:
                scan_job.finish({"ok": False, "reasons": s.reasons})
                return
            p = cli.run_plan(device, manifest, cfg, listing=s.listing, progress=scan_job.update)
            scan_job.finish(
                {
                    "ok": not p.errors,
                    "files": s.files,
                    "units": s.units,
                    "new_items": s.new_items,
                    "chunks": p.chunks,
                    "errors": p.errors,
                }
            )
        except Exception as exc:  # noqa: BLE001 - report any failure on the page
            scan_job.fail(str(exc))

    @app.post("/api/scan/start")
    def scan_start() -> dict:
        if not scan_job.begin():
            return {"started": False, "already_running": True}
        threading.Thread(target=run_scan_job, name="ios-sync-scan", daemon=True).start()
        return {"started": True}

    @app.get("/api/scan/progress")
    def scan_progress() -> dict:
        return scan_job.snapshot()

    @app.post("/api/scan")
    def scan() -> dict:
        device = get_device()
        s = cli.run_scan(device, manifest)
        if not s.ok:
            return JSONResponse(  # type: ignore[return-value]
                {"ok": False, "reasons": s.reasons}, status_code=409
            )
        p = cli.run_plan(device, manifest, cfg)
        return {
            "ok": not p.errors,
            "files": s.files,
            "units": s.units,
            "new_items": s.new_items,
            "chunks": p.chunks,
            "errors": p.errors,
        }

    # ------------------------------------------------------------------ chunks
    def chunk_status(counts: Counter) -> str:
        total = sum(counts.values())
        if not total:
            return "empty"
        if counts.get("failed"):
            return "needs_attention"
        if counts.get("deleted_confirmed") == total:
            return "deleted"
        if counts.get("safe_to_delete") == total:
            return "safe_to_delete"
        if counts.get("verified", 0) + counts.get("safe_to_delete", 0) == total:
            return "verified"
        if counts.get("discovered") == total:
            return "planned"
        return "in_progress"

    @app.get("/api/chunks")
    def chunks() -> dict:
        total, per_chunk = cli.status_counts(manifest)
        rows = [
            {
                "chunk_id": cid,
                "counts": dict(c),
                "items": sum(c.values()),
                "status": chunk_status(c),
            }
            for cid, c in sorted(per_chunk.items())
            if cid != "-"
        ]
        active = runner.active()
        return {
            "chunks": rows,
            "totals": dict(total),
            "unplanned": sum(per_chunk.get("-", Counter()).values()),
            "active_job": active.snapshot() if active else None,
        }

    # ------------------------------------------------------------------ run a chunk
    @app.post("/api/chunks/{chunk_id}/run")
    def run_chunk(chunk_id: str) -> dict:
        chunk_or_404(chunk_id)
        if not state["keep_originals_confirmed"]:
            raise HTTPException(409, "confirm the Keep Originals checklist first")
        try:
            return runner.start(chunk_id).snapshot()
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/chunks/{chunk_id}/pause")
    def pause(chunk_id: str) -> dict:
        try:
            return runner.pause(chunk_id).snapshot()
        except KeyError as exc:
            raise HTTPException(404, "no running job for this chunk") from exc

    @app.post("/api/chunks/{chunk_id}/resume")
    def resume(chunk_id: str) -> dict:
        try:
            return runner.resume(chunk_id).snapshot()
        except KeyError as exc:
            raise HTTPException(404, "no running job for this chunk") from exc

    @app.get("/api/chunks/{chunk_id}/job")
    def job_status(chunk_id: str) -> dict:
        job = runner.jobs.get(chunk_id)
        if job is None:
            raise HTTPException(404, "no job for this chunk")
        return job.snapshot()

    @app.get("/api/chunks/{chunk_id}/events")
    def job_events(chunk_id: str) -> StreamingResponse:
        job = runner.jobs.get(chunk_id)
        if job is None:
            raise HTTPException(404, "no job for this chunk")

        def stream() -> Iterator[str]:
            idx = 0
            while True:
                with job.cond:
                    while idx >= len(job.events):
                        if not job.cond.wait(timeout=15):
                            break
                    batch = job.events[idx:]
                    idx += len(batch)
                if not batch:
                    yield ": keep-alive\n\n"
                    continue
                for ev in batch:
                    yield f"event: {ev['event']}\ndata: {json.dumps(ev)}\n\n"
                    if ev["event"] == "done":
                        return

        return StreamingResponse(stream(), media_type="text/event-stream")

    # ------------------------------------------------------------------ verification report
    @app.get("/api/chunks/{chunk_id}/report")
    def report(chunk_id: str) -> dict:
        items = chunk_or_404(chunk_id)
        counts = Counter(i.state.value for i in items)
        good = {ItemState.VERIFIED, ItemState.SAFE_TO_DELETE, ItemState.DELETED_CONFIRMED}
        flagged = [
            {
                "device_path": i.device_path,
                "state": i.state.value,
                "flags": i.flags,
                "size": i.size,
                "reason": "failed"
                if i.state is ItemState.FAILED
                else ("flagged for review" if i.flags else "not verified yet"),
            }
            for i in items
            if i.state not in good or i.flags
        ]
        return {
            "chunk_id": chunk_id,
            "counts": dict(counts),
            "total": len(items),
            "verified": sum(1 for i in items if i.state in good),
            "flagged": flagged,
            "clean": not flagged,
        }

    # ------------------------------------------------------------------ guided deletion
    def today() -> str:
        return datetime.now(UTC).date().isoformat()

    def unlocked(chunk_id: str, safe_count: int) -> bool:
        return state["reverified"].get(chunk_id) == today() and safe_count > 0

    @app.post("/api/chunks/{chunk_id}/reverify")
    def reverify(chunk_id: str) -> dict:
        chunk_or_404(chunk_id)
        res = cli.run_verify(manifest, chunk_id)
        passed = not res.failures
        state["reverified"].pop(chunk_id, None)
        safe = [i for i in manifest.chunk_items(chunk_id) if i.state is ItemState.SAFE_TO_DELETE]
        if passed and safe:
            state["reverified"][chunk_id] = today()
        return {
            "passed": passed and bool(safe),
            "promoted": res.promoted,
            "failures": res.failures,
            "excluded": res.excluded,
            "unlocked": unlocked(chunk_id, len(safe)),
        }

    @app.get("/api/chunks/{chunk_id}/deletion")
    def deletion(chunk_id: str) -> dict:
        items = chunk_or_404(chunk_id)
        safe = [i for i in items if i.state is ItemState.SAFE_TO_DELETE]
        keep = [i for i in items if i.state is not ItemState.SAFE_TO_DELETE]
        dates = _capture_dates(manifest, chunk_id)
        safe_dates = sorted(dates[i.device_path] for i in safe if i.device_path in dates)
        is_unlocked = unlocked(chunk_id, len(safe))
        out: dict = {
            "chunk_id": chunk_id,
            "safe_count": len(safe),
            "safe_bytes": sum(i.size for i in safe),
            "date_range": {
                "first": safe_dates[0] if safe_dates else None,
                "last": safe_dates[-1] if safe_dates else None,
            },
            "safe_items": [
                {
                    "device_path": i.device_path,
                    "name": i.device_path.rsplit("/", 1)[-1],
                    "size": i.size,
                    "captured": dates.get(i.device_path),
                    "thumb": _thumb_url(i.dest_path),
                }
                for i in safe
            ],
            "keep_on_phone": [
                {
                    "device_path": i.device_path,
                    "name": i.device_path.rsplit("/", 1)[-1],
                    "state": i.state.value,
                    "captured": dates.get(i.device_path),
                }
                for i in keep
                if i.state is not ItemState.DELETED_CONFIRMED
            ],
            "unlocked": is_unlocked,
            "instructions": None,
        }
        if is_unlocked:
            first, last = out["date_range"]["first"], out["date_range"]["last"]
            out["instructions"] = [
                f"Open Photos on the iPhone and find items from {first or 'the chunk start'} "
                f"to {last or 'the chunk end'}.",
                f"Match the {len(safe)} thumbnails above, then select and delete only those.",
                "Do NOT select anything on the keep-on-phone list.",
                "Leave Recently Deleted alone: iOS clears it by itself after 30 days, "
                "which is the safety buffer.",
                "Reconnect the phone and run the rescan below to reconcile.",
            ]
        return out

    # ------------------------------------------------------------------ thumbnails
    @app.get("/api/thumb")
    def thumb(path: str = Query(...), size: int = Query(256)) -> Response:
        recorded = {i.dest_path for i in manifest.list_items() if i.dest_path}
        recorded |= {p for p, _s, _z in manifest.list_adopted()}
        target = allowed_path(path, recorded, [cfg.archive_root, cfg.adopt_root])
        if target is None:
            raise HTTPException(404, "not found")
        return Response(make_thumbnail(target, size), media_type="image/jpeg")

    # ------------------------------------------------------------------ event log
    @app.get("/api/events")
    def events(kind: str | None = None, limit: int = 500) -> dict:
        rows = manifest.events(kind)
        return {"total": len(rows), "events": rows[-max(1, min(limit, 5000)) :]}

    # ------------------------------------------------------------------ rescan / reconcile
    @app.post("/api/reconcile")
    def reconcile() -> JSONResponse:
        try:
            rep = reconcile_hook(get_device(), manifest, cfg)
        except NotImplementedError:
            return JSONResponse(
                {"ok": False, "message": "rescan/reconcile is not wired yet"}, status_code=501
            )
        manifest.log_event("web_reconcile", {"alerts": len(rep.alerts)})
        return JSONResponse(
            {
                "ok": not rep.alerts,
                "confirmed": rep.confirmed,
                "alerts": rep.alerts,
                "still_present": rep.still_present,
            }
        )

    return app


def main(argv: Sequence[str] | None = None) -> int:
    import uvicorn

    p = argparse.ArgumentParser(prog="python -m ios_sync.web")
    p.add_argument("--fake-device", type=Path, metavar="DIR", help="use a folder as the phone")
    p.add_argument("--data-dir", type=Path)
    p.add_argument("--archive-root", type=Path)
    p.add_argument("--adopt-root", type=Path)
    p.add_argument("--host", default=None, help="must be 127.0.0.1")
    args = p.parse_args(argv)
    overrides: dict[str, object] = {
        k: getattr(args, k) for k in ("data_dir", "archive_root", "adopt_root")
        if getattr(args, k) is not None
    }  # fmt: skip
    if args.host is not None:
        overrides["web_host"] = args.host
    cfg = load_config(overrides)
    assert_loopback(cfg.web_host)
    fake = args.fake_device
    app = create_app(cfg, lambda: cli.open_device(fake))
    uvicorn.run(app, host=cfg.web_host, port=cfg.web_port, log_level="info")
    return 0
