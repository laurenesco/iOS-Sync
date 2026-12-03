# Task breakdown

Each task is sized for one agent session. Every agent first reads [CLAUDE.md](../CLAUDE.md), [PLAN.md](../PLAN.md) and [INTERFACES.md](INTERFACES.md), then the brief below.

**Legend:** 🧑 = needs you or the physical phone · 🤖 = an agent can do it end to end.

## Dependency waves

| Wave | Tasks (parallel within a wave) | Needs |
|---|---|---|
| 0 | T01 scaffold · T02 device spike scripts | nothing |
| 1 | T03 fake device · T04 manifest · T05 metadata & placement | T01 merged |
| 2 | T06 copy & verify · T07 quality gate · T08 chunk planner · T09 adopt | T03, T04, T05 merged |
| 3 | T10 CLI · T11 real device adapter | wave 2 merged; T11 also needs the T02 decision 🧑 |
| 4 | T12 web UI · T13 reconcile | T10 merged |
| 5 | T14 pilot run 🧑 | everything |

---

## T01 — Scaffold and contracts 🤖
**Files:** `pyproject.toml`, `src/ios_sync/__init__.py`, `types.py`, `config.py`, `device/base.py`, empty module stubs for every file in INTERFACES.md, `tests/conftest.py`.
**Do:** create the package exactly per INTERFACES.md. Stubs raise `NotImplementedError`. Set up pytest and ruff config. `conftest.py` provides a `cfg` fixture with all roots under `tmp_path`.
**Dependencies allowed:** `fastapi`, `uvicorn`, `pillow`, `pillow-heif`, `pytest`, `ruff`. Note in README that `ffprobe` must be on PATH.
**Done when:** `pip install -e .[dev]`, `pytest` (trivial import tests) and `ruff check .` all pass.

## T02 — Device access spike 🤖 then 🧑
**Files:** `spikes/` only (not imported by the package).
**Do:** write two standalone scripts that list `DCIM` and copy N files with SHA-256 hashes:
- `spikes/afc_probe.py` using `pymobiledevice3` (AFC).
- `spikes/wpd_probe.py` using the Windows Portable Devices API through `comtypes`.

Each script prints, per file: path, device-reported size, bytes received, hash, and detected format (from magic bytes). Include a `RUNBOOK.md` telling the user exactly how to run each with the phone in both *Keep Originals* and *Automatic* modes.
**Then 🧑:** you run them with the phone. The results decide the adapter. Record the decision in `docs/decisions/0001-device-access.md`.
**Done when:** both scripts run against a folder-backed dry-run mode without a phone, and the runbook is clear.

## T03 — FakeDevice and test fixtures 🤖
**Files:** `device/fake.py`, `tests/fixtures/` (generator script only, no binary media committed), `tests/test_fake_device.py`.
**Do:** implement `FakeDevice` with the fault injection in INTERFACES.md. Write `tests/fixtures/make_samples.py` that generates small valid HEIC, JPEG, PNG and MOV/MP4 files at test time (Pillow / pillow-heif for images; ffmpeg for a 1-second video, skipping video tests if ffmpeg is absent). Include Live Photo pairs, an `.AAE` file, a file with no EXIF date, and duplicate names in different `xxxAPPLE` folders.
**Done when:** tests exercise every fault mode.

## T04 — Manifest 🤖
**Files:** `manifest/db.py`, `manifest/schema.sql`, `tests/test_manifest.py`.
**Do:** implement `Manifest` per INTERFACES.md, with WAL mode, the state-transition table enforced in `transition()` (illegal moves raise), the append-only `events` table, and `backup()`.
**Done when:** tests cover every legal and illegal transition, the Live Photo unit rule, and backup/restore.

## T05 — Metadata, pairing and placement 🤖
**Files:** `engine/meta.py`, `engine/pairing.py`, `engine/placement.py`, matching tests.
**Do:** EXIF `DateTimeOriginal` + `OffsetTimeOriginal` for images; QuickTime `CreationDate` for videos via `ffprobe`; `FILE_MTIME` fallback. Live Photo grouping by base name in the same folder (`IMG_1234.HEIC` + `IMG_1234.MOV` + optional `IMG_E1234`/`.AAE`). Placement per INTERFACES.md, including duplicate detection and collision suffixes.
**Done when:** tests cover every date source, pairing edge cases (names repeating across `100APPLE`/`101APPLE`) and both collision outcomes.

## T06 — Copy engine and verifier 🤖
**Files:** `engine/copy.py`, `tests/test_copy.py`.
**Do:** implement the full verification chain in PLAN.md §6 for one unit: streaming hash to a temp file in the destination folder, fsync, atomic rename (never overwrite), re-read hash, second device read, decode (pillow-heif for images, `ffprobe` for videos). Update the manifest through `transition()`. Must be safe to interrupt: a re-run after a crash resumes cleanly and leaves no stray temp files.
**Done when:** tests use `FakeDevice` fault modes to show that truncation, flaky reads and corrupt files never reach `VERIFIED`, and that an interrupted run resumes.

## T07 — Full-quality gate 🤖
**Files:** `engine/gate.py`, `tests/test_gate.py`.
**Do:** implement PLAN.md §5: halt when the listing has zero HEIC/HEVC but history has HEIC; per-file extension vs magic-byte vs reported-size mismatches; flag files under 20 KB and images below native camera resolution.
**Done when:** `FakeDevice(convert_to_jpeg=True)` makes `preflight` fail with a clear message, and every per-file check has a test.

## T08 — Chunk planner 🤖
**Files:** `engine/chunks.py`, `tests/test_chunks.py`.
**Do:** group units by capture month; split months that exceed 1,000 files or 10 GiB into `YYYY-MM-a`, `-b`, ...; never split a unit. Chunk ids are stable across rescans.
**Done when:** tests cover caps, splitting, units on month boundaries, and stability.

## T09 — Adopt existing archive 🤖
**Files:** `engine/adopt.py`, `tests/test_adopt.py`.
**Do:** hash every file under `adopt_root` **read-only**, store them in the `adopted` table, then match device items by SHA-256. Name+size+date matches without a hash match are reported as "possible" only and never change state. Produce a report: matched, laptop-only, possible.
**Done when:** a test proves that `adopt_root` is byte-for-byte and mtime-identical before and after a run.

## T10 — CLI 🤖
**Files:** `cli.py`, `tests/test_cli.py`.
**Do:** commands `scan`, `plan`, `copy --chunk <id>`, `verify --chunk <id>` (same-day re-verify → `SAFE_TO_DELETE`), `adopt`, `status`. Plug in `FakeDevice` with `--fake-device <dir>`.
**Done when:** an end-to-end test runs scan → plan → copy → verify on a fake device.

## T11 — Real device adapter 🤖 + 🧑
**Needs:** the T02 decision record.
**Files:** `device/real.py`, `docs/decisions/0001-device-access.md` (updated if needed).
**Do:** implement `Device` with the chosen library. Read-only. Clear errors for "not trusted", "locked" and "disconnected". Raw UDIDs are never logged.
**Then 🧑:** you run `ios-sync scan` with the phone connected and confirm the counts look right.

## T12 — Local web UI 🤖
**Files:** `web/` only, plus its tests.
**Do:** the screens in PLAN.md Phase 3. FastAPI + plain HTML/JS (no build step). Live progress over server-sent events. The guided deletion screen shows only `SAFE_TO_DELETE` items, a thumbnail grid, the date range, and a "keep on phone" list. No step asks you to empty Recently Deleted. Bound to `127.0.0.1`.
**Done when:** a full chunk can be driven through the UI against a `FakeDevice`, with a test for each screen's API.

## T13 — Rescan and reconcile 🤖
**Files:** `engine/reconcile.py`, `tests/test_reconcile.py`, plus wiring into the CLI and UI.
**Do:** PLAN.md §7 step 5. Items gone and `SAFE_TO_DELETE` with a laptop copy that re-verifies → `DELETED_CONFIRMED`. Items gone and not safe → red alert listing them, with instructions to restore from Recently Deleted.
**Done when:** tests cover all three outcomes.

## T14 — Pilot 🧑
Run one ~100-item chunk end to end with the real phone, following PLAN.md Phase 4. Then revisit Q5 (second backup).
