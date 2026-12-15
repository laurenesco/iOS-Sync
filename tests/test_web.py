from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.fixtures.make_samples import make_device_tree

from ios_sync.config import Config
from ios_sync.device.fake import FakeDevice
from ios_sync.engine import copy as copy_mod
from ios_sync.engine import gate
from ios_sync.types import ItemState
from ios_sync.web import app as web_app
from ios_sync.web import assert_loopback, create_app
from ios_sync.web import runner as runner_mod


@pytest.fixture(autouse=True)
def lenient_env(monkeypatch):
    # Same approach as tests/test_cli.py: tiny sample media; size/resolution review relaxed.
    monkeypatch.setattr(copy_mod, "probe_duration", lambda p: 1.0)
    real = gate.check_file

    def lenient(df, local, **kw):
        res = real(df, local, min_pixels=0)
        res.reasons = [r for r in res.reasons if "under 20 KB" not in r]
        res.ok = not res.reasons
        return res

    monkeypatch.setattr(gate, "check_file", lenient)


@pytest.fixture
def phone(tmp_path: Path) -> Path:
    root = tmp_path / "phone"
    make_device_tree(root)
    return root


@pytest.fixture
def client(cfg: Config, phone: Path):
    app = create_app(cfg, lambda: FakeDevice(phone))
    with TestClient(app) as c:
        yield c
    app.state.manifest.close()


def wait_job(client: TestClient, chunk: str, want: str = "done", timeout: float = 20) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/chunks/{chunk}/job").json()
        if j["status"] == want:
            return j
        time.sleep(0.02)
    raise AssertionError(f"job never reached {want}: {j}")


def prepare(client: TestClient) -> list[str]:
    assert client.post("/api/preflight/confirm", json={"confirmed": True}).status_code == 200
    assert client.post("/api/scan").json()["ok"]
    return [c["chunk_id"] for c in client.get("/api/chunks").json()["chunks"]]


def drive(client: TestClient, chunk: str) -> None:
    assert client.post(f"/api/chunks/{chunk}/run").status_code == 200
    wait_job(client, chunk)


# ---------------------------------------------------------------- per-screen APIs
def test_index_and_static(client) -> None:
    assert "ios-sync" in client.get("/").text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/..%2Fapp.py").status_code == 404


def test_page_and_script_are_never_cached(client) -> None:
    for url in ("/", "/static/app.js"):
        assert client.get(url).headers["cache-control"] == "no-store"


def test_preflight_api(client, cfg) -> None:
    p = client.get("/api/preflight").json()
    assert p["device_connected"] and p["gate_ok"] and p["files_on_phone"] > 0
    assert p["free_disk_bytes"] and p["keep_originals_confirmed"] is False
    assert p["can_start"] is False
    client.post("/api/preflight/confirm", json={"confirmed": True})
    assert client.get("/api/preflight").json()["can_start"] is True


def test_preflight_no_device(cfg) -> None:
    def boom():
        raise RuntimeError("no phone")

    with TestClient(create_app(cfg, boom)) as c:
        p = c.get("/api/preflight").json()
        assert p["device_connected"] is False and p["can_start"] is False
        assert c.post("/api/scan").status_code == 503


def test_preflight_gate_halt(cfg, phone) -> None:
    # history of HEIC in the manifest, then a phone that only shows JPEG copies: halt
    app = create_app(cfg, lambda: FakeDevice(phone, convert_to_jpeg=True))
    m = app.state.manifest
    with TestClient(create_app(cfg, lambda: FakeDevice(phone), m)) as c0:
        c0.post("/api/scan")
    with TestClient(app) as c:
        p = c.get("/api/preflight").json()
        assert p["gate_ok"] is False and p["gate_reasons"] and p["can_start"] is False
    assert any(e["kind"] == "gate_halt" for e in m.events())


def test_run_requires_confirmation(client) -> None:
    client.post("/api/scan")
    chunk = client.get("/api/chunks").json()["chunks"][0]["chunk_id"]
    assert client.post(f"/api/chunks/{chunk}/run").status_code == 409
    assert client.post("/api/chunks/nope/run").status_code == 404


def test_chunk_list(client) -> None:
    chunks = prepare(client)
    body = client.get("/api/chunks").json()
    assert {"2024-06", "2024-07"} <= set(chunks)
    assert all(c["status"] == "planned" for c in body["chunks"])


def test_sse_progress_and_report(client) -> None:
    chunk = prepare(client)[0]
    assert client.post(f"/api/chunks/{chunk}/run").status_code == 200
    with client.stream("GET", f"/api/chunks/{chunk}/events") as r:
        text = "".join(r.iter_text())
    events = [ln.split(": ", 1)[1] for ln in text.splitlines() if ln.startswith("event: ")]
    assert events[0] == "start" and events[-1] == "done" and "progress" in events
    last = json.loads(text.strip().splitlines()[-1].split("data: ", 1)[1])
    assert last["ok"] is True and last["done"] == last["total"]

    rep = client.get(f"/api/chunks/{chunk}/report").json()
    assert rep["verified"] == rep["total"] and rep["clean"] is True
    assert client.get("/api/chunks/nope/report").status_code == 404


def test_report_flags_unverified(client) -> None:
    chunks = prepare(client)
    rep = client.get(f"/api/chunks/{chunks[0]}/report").json()
    assert rep["clean"] is False and rep["flagged"][0]["reason"] == "not verified yet"


def test_pause_resume(client, monkeypatch) -> None:
    chunks = prepare(client)
    chunk = max(chunks, key=lambda c: len(client.app.state.manifest.chunk_items(c)))
    real = runner_mod.copy_unit
    calls = {"n": 0}

    def wrapped(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            client.app.state.runner.pause(chunk)
        return real(*a, **kw)

    monkeypatch.setattr(runner_mod, "copy_unit", wrapped)
    client.post(f"/api/chunks/{chunk}/run")
    paused = wait_job(client, chunk, "paused")
    assert paused["done"] == 1 < paused["total"]
    assert client.get("/api/chunks").json()["active_job"]["status"] == "paused"
    client.post(f"/api/chunks/{chunk}/resume")
    done = wait_job(client, chunk)
    assert done["done"] == done["total"]
    assert client.post("/api/chunks/zzz/pause").status_code == 404


def test_deletion_screen_and_reverify_gate(client, cfg) -> None:
    chunks = prepare(client)
    chunk = chunks[0]
    drive(client, chunk)
    d = client.get(f"/api/chunks/{chunk}/deletion").json()
    assert d["safe_count"] == 0 and d["unlocked"] is False and d["instructions"] is None

    rv = client.post(f"/api/chunks/{chunk}/reverify").json()
    assert rv["passed"] and rv["unlocked"]
    d = client.get(f"/api/chunks/{chunk}/deletion").json()
    assert d["safe_count"] > 0 and d["unlocked"] and d["keep_on_phone"] == []
    assert d["date_range"]["first"] and d["date_range"]["last"]
    assert all(i["thumb"] for i in d["safe_items"])
    text = " ".join(d["instructions"]).lower()
    assert "empty" not in text and "leave recently deleted alone" in text
    img = client.get(d["safe_items"][0]["thumb"])
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg"

    # corrupt one laptop copy: re-verify fails, instructions lock again
    m = client.app.state.manifest
    victim = next(
        i
        for i in m.chunk_items(chunk)
        if i.device_path.endswith(".JPG") or i.device_path.endswith(".HEIC")
    )
    p = Path(victim.dest_path)
    p.write_bytes(p.read_bytes()[:-1] + b"X")
    rv = client.post(f"/api/chunks/{chunk}/reverify").json()
    assert rv["passed"] is False and rv["failures"] and rv["unlocked"] is False
    d = client.get(f"/api/chunks/{chunk}/deletion").json()
    assert d["unlocked"] is False and d["instructions"] is None
    assert any(i["state"] == ItemState.VERIFIED.value for i in d["keep_on_phone"])


def test_full_chunk_via_ui(client, cfg) -> None:
    chunks = prepare(client)
    for chunk in chunks:
        drive(client, chunk)
        assert client.post(f"/api/chunks/{chunk}/reverify").json()["unlocked"]
    m = client.app.state.manifest
    assert all(i.state is ItemState.SAFE_TO_DELETE for i in m.list_items())
    assert all(Path(i.dest_path).is_relative_to(cfg.archive_root) for i in m.list_items())
    statuses = {c["status"] for c in client.get("/api/chunks").json()["chunks"]}
    assert statuses == {"safe_to_delete"}
    kinds = {e["kind"] for e in client.get("/api/events").json()["events"]}
    assert {"scan", "plan", "copy_done", "verify"} <= kinds


def test_events_api(client) -> None:
    prepare(client)
    body = client.get("/api/events").json()
    assert body["total"] == len(body["events"]) and body["total"] > 0
    only = client.get("/api/events", params={"kind": "scan"}).json()
    assert {e["kind"] for e in only["events"]} == {"scan"}


def test_reconcile_endpoint_runs_engine(client) -> None:
    r = client.post("/api/reconcile")
    body = r.json()
    assert r.status_code == 200
    assert body["ok"] is True and body["alerts"] == []


def test_reconcile_hook_is_pluggable(client, monkeypatch) -> None:
    from ios_sync.types import ReconcileReport

    monkeypatch.setattr(web_app, "reconcile_hook", lambda d, m, c: ReconcileReport(alerts=["x"]))
    r = client.post("/api/reconcile")
    assert r.status_code == 200 and r.json()["alerts"] == ["x"]


def test_no_delete_endpoints(client) -> None:
    for route in client.app.routes:
        assert "delete" not in getattr(route, "path", "")
        assert "DELETE" not in getattr(route, "methods", set())


# ---------------------------------------------------------------- security
def test_host_binding_refused() -> None:
    assert_loopback("127.0.0.1")
    for bad in ("0.0.0.0", "localhost", "192.168.1.5", "::", ""):
        with pytest.raises(ValueError):
            assert_loopback(bad)


def test_main_refuses_non_loopback(tmp_path, monkeypatch) -> None:
    started = []
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: started.append(k))
    with pytest.raises(ValueError):
        web_app.main(["--data-dir", str(tmp_path / "d"), "--host", "0.0.0.0"])
    assert not started
    assert web_app.main(["--data-dir", str(tmp_path / "d")]) == 0
    assert started[0]["host"] == "127.0.0.1"


def test_path_traversal_refused(client, cfg, tmp_path) -> None:
    chunk = prepare(client)[0]
    drive(client, chunk)
    m = client.app.state.manifest
    good = next(i.dest_path for i in m.chunk_items(chunk))
    assert client.get("/api/thumb", params={"path": good}).status_code == 200

    secret = tmp_path / "secret.jpg"
    secret.write_bytes(b"x")
    cases = [
        str(secret),  # exists, not recorded
        str(Path(good).parent / ".." / ".." / ".." / "secret.jpg"),
        str(Path(good).parent / ".." / Path(good).parent.name / Path(good).name) + "/../x",
        "C:/Windows/win.ini",
        "../../etc/passwd",
        "",
    ]
    for c in cases:
        assert client.get("/api/thumb", params={"path": c}).status_code == 404, c

    # a recorded path that lies OUTSIDE the archive/adopt roots is still refused
    m.add_adopted(str(secret), "0" * 64, 1)
    assert client.get("/api/thumb", params={"path": str(secret)}).status_code == 404
    # an adopted file inside adopt_root is allowed
    cfg.adopt_root.mkdir(parents=True, exist_ok=True)
    from tests.fixtures.make_samples import make_jpeg

    adopted = make_jpeg(cfg.adopt_root / "a.jpg")
    m.add_adopted(str(adopted), "1" * 64, adopted.stat().st_size)
    assert client.get("/api/thumb", params={"path": str(adopted)}).status_code == 200


def test_thumbnail_size_capped(client) -> None:
    from io import BytesIO

    from PIL import Image

    chunk = prepare(client)[0]
    drive(client, chunk)
    good = client.app.state.manifest.chunk_items(chunk)[0].dest_path
    r = client.get("/api/thumb", params={"path": good, "size": 100000})
    assert max(Image.open(BytesIO(r.content)).size) <= 256



class _CountingDevice:
    """Stand-in device that records connect/close and can be made to fail its probe."""

    made: list = []

    def __init__(self, phone: Path) -> None:
        self._inner = FakeDevice(phone)
        self.closed = False
        self.dead = False
        _CountingDevice.made.append(self)

    def info(self):
        return self._inner.info()

    def list_files(self):
        if self.dead:
            raise OSError("phone unplugged")
        return self._inner.list_files()

    def open(self, path: str):
        return self._inner.open(path)

    def close(self) -> None:
        self.closed = True


def test_one_phone_connection_is_shared_and_closed_on_shutdown(cfg: Config, phone: Path) -> None:

    _CountingDevice.made = []
    with TestClient(create_app(cfg, lambda: _CountingDevice(phone))) as c:
        for _ in range(3):
            assert c.get("/api/preflight").json()["device_connected"]
        assert c.post("/api/scan").status_code == 200
        assert len(_CountingDevice.made) == 1  # not one per request
        assert not _CountingDevice.made[0].closed
    assert _CountingDevice.made[0].closed  # closed at shutdown


def test_dead_connection_is_replaced(cfg: Config, phone: Path) -> None:

    _CountingDevice.made = []
    with TestClient(create_app(cfg, lambda: _CountingDevice(phone))) as c:
        assert c.get("/api/preflight").json()["device_connected"]
        _CountingDevice.made[0].dead = True  # phone unplugged
        assert c.get("/api/preflight").json()["device_connected"]  # reconnected
        assert len(_CountingDevice.made) == 2
        assert _CountingDevice.made[0].closed and not _CountingDevice.made[1].closed


def wait_scan(client, timeout: float = 30.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        snap = client.get("/api/scan/progress").json()
        if snap["status"] in ("done", "failed"):
            return snap
        time.sleep(0.05)
    raise AssertionError("scan did not finish")


def test_scan_job_reports_progress_and_result(client) -> None:
    assert client.get("/api/scan/progress").json()["status"] == "idle"
    assert client.post("/api/scan/start").json() == {"started": True}
    snap = wait_scan(client)
    assert snap["status"] == "done" and snap["error"] is None
    assert snap["phase"] == "dating" and snap["done"] == snap["total"]  # ended at 100%
    assert snap["result"]["ok"] and snap["result"]["chunks"]
    assert snap["result"]["units"] > 0


def test_scan_after_job_finds_nothing_new_to_plan(client) -> None:
    client.post("/api/scan/start")
    job = wait_scan(client)["result"]
    again = client.post("/api/scan").json()  # the older blocking endpoint still works
    assert again["units"] == job["units"] and again["new_items"] == 0
    assert again["chunks"] == {}  # everything was already planned by the job


def test_scan_job_gate_halt_is_reported(cfg: Config, phone: Path) -> None:
    with TestClient(create_app(cfg, lambda: FakeDevice(phone))) as c:
        c.post("/api/scan/start")
        assert wait_scan(c)["result"]["ok"]  # history now contains HEIC
    with TestClient(create_app(cfg, lambda: FakeDevice(phone, convert_to_jpeg=True))) as c:
        c.post("/api/scan/start")
        snap = wait_scan(c)
        assert snap["status"] == "done" and snap["result"]["ok"] is False
        assert snap["result"]["reasons"]


def test_scan_job_failure_is_reported(cfg: Config) -> None:
    def boom():
        raise RuntimeError("phone locked")

    with TestClient(create_app(cfg, boom)) as c:
        c.post("/api/scan/start")
        snap = wait_scan(c)
    assert snap["status"] == "failed" and "phone locked" in snap["error"]


def test_scan_job_only_runs_once_at_a_time() -> None:
    job = web_app.ScanJob()
    assert job.begin() is True
    assert job.begin() is False  # already running
    job.update("dating", 50, 100)
    snap = job.snapshot()
    assert snap["status"] == "running" and snap["done"] == 50 and snap["total"] == 100
    assert snap["eta_seconds"] is not None
    job.finish({"ok": True})
    assert job.begin() is True  # can start again after it finishes
