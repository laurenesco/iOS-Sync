"""Background chunk copy job with pause/resume and a replayable event stream (SSE source).

Copies unit by unit through ``copy_unit`` (the same engine ``cli.run_copy`` uses) so progress
and pause points exist between units. Read-only toward the phone.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

from ios_sync import cli
from ios_sync.config import Config
from ios_sync.device.base import Device
from ios_sync.engine import gate
from ios_sync.engine.copy import copy_unit
from ios_sync.manifest.db import Manifest
from ios_sync.types import ItemState

_DONE_STATES = {
    ItemState.VERIFIED,
    ItemState.SAFE_TO_DELETE,
    ItemState.DELETED_CONFIRMED,
    ItemState.ADOPTED,
}


@dataclass
class Job:
    chunk_id: str
    status: str = "running"  # running | paused | done | failed
    total: int = 0
    done: int = 0
    reasons: list[str] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    cond: threading.Condition = field(default_factory=threading.Condition)
    resume_flag: threading.Event = field(default_factory=threading.Event)
    pause_requested: bool = False

    def emit(self, kind: str, **data: object) -> None:
        with self.cond:
            self.events.append({"event": kind, "chunk_id": self.chunk_id, **data})
            self.cond.notify_all()

    def snapshot(self) -> dict:
        return {
            "chunk_id": self.chunk_id,
            "status": self.status,
            "total": self.total,
            "done": self.done,
            "reasons": list(self.reasons),
        }

    @property
    def finished(self) -> bool:
        return self.status in {"done", "failed"}


class JobRunner:
    def __init__(
        self, manifest: Manifest, cfg: Config, device_factory: Callable[[], Device]
    ) -> None:
        self.manifest, self.cfg, self.device_factory = manifest, cfg, device_factory
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def active(self) -> Job | None:
        return next((j for j in self.jobs.values() if not j.finished), None)

    def start(self, chunk_id: str) -> Job:
        with self._lock:
            if self.active() is not None:
                raise RuntimeError("another chunk is already running")
            job = Job(chunk_id)
            job.resume_flag.set()
            self.jobs[chunk_id] = job
        threading.Thread(target=self._run, args=(job,), daemon=True).start()
        return job

    def pause(self, chunk_id: str) -> Job:
        job = self._running(chunk_id)
        job.pause_requested = True
        job.resume_flag.clear()
        return job

    def resume(self, chunk_id: str) -> Job:
        job = self._running(chunk_id)
        job.pause_requested = False
        job.resume_flag.set()
        return job

    def _running(self, chunk_id: str) -> Job:
        job = self.jobs.get(chunk_id)
        if job is None or job.finished:
            raise KeyError(chunk_id)
        return job

    # ------------------------------------------------------------------ worker
    def _run(self, job: Job) -> None:
        try:
            self._copy(job)
        except Exception as exc:  # report, never crash the thread silently
            job.reasons.append(f"unexpected error: {exc}")
            job.status = "failed"
            self.manifest.log_event(
                "chunk_halt", {"chunk_id": job.chunk_id, "reasons": job.reasons}
            )
        job.emit("done", ok=job.status == "done", **job.snapshot())

    def _copy(self, job: Job) -> None:
        m, cfg, cid = self.manifest, self.cfg, job.chunk_id
        wanted = m.chunk_items(cid)
        if not wanted:
            job.reasons.append(f"unknown or empty chunk: {cid}")
            job.status = "failed"
            return
        device = self.device_factory()
        listing, pre = cli.run_preflight(device, m)
        if not pre.ok:
            job.reasons.extend(pre.reasons)
            job.status = "failed"
            return
        units, missing = cli.units_for_chunk(device, m, cid, listing)
        job.total = len(units) + missing
        if missing:
            job.reasons.append(f"{missing} unit(s) of the chunk are not on the phone")
        m.log_event("web_copy_start", {"chunk_id": cid, "units": job.total})
        job.emit("start", **job.snapshot())

        for unit in units:
            if not job.resume_flag.is_set():
                job.status = "paused"
                job.emit("paused", **job.snapshot())
                job.resume_flag.wait()
                job.status = "running"
                job.emit("resumed", **job.snapshot())
            members = [m.get_item(f.path) for f in unit.files]
            if all(x is not None and x.state in _DONE_STATES for x in members):
                job.done += 1
                job.emit("progress", unit_id=unit.unit_id, skipped=True, **job.snapshot())
                continue
            results = copy_unit(
                device, unit, cfg.archive_root, m, second_device_read=cfg.second_device_read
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
                m.log_event(
                    "chunk_halt", {"chunk_id": cid, "unit_id": unit.unit_id, "reasons": problems}
                )
                job.reasons.extend(problems)
                job.status = "failed"
                job.emit("problem", reasons=problems)
                break
            job.done += 1
            job.emit("progress", unit_id=unit.unit_id, skipped=False, **job.snapshot())
        else:
            job.status = "done" if not missing else "failed"

        with contextlib.suppress(Exception):
            backup = m.backup(cfg.data_dir / "backups")
            m.log_event(
                "copy_done",
                {"chunk_id": cid, "ok": job.status == "done", "backup": backup.name},
            )
