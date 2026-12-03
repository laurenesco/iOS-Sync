# ios-sync — Project Plan

Move ~10,000 photos and videos off an iPhone onto this Windows laptop **at full original quality**, in chunks. Only clear them from the phone after each file is **verified saved** on the laptop.

Status: **Plan approved, ready to build** · Last updated: 2026-12-03

Build work is split into agent-sized tasks in [docs/TASKS.md](docs/TASKS.md). The shared code contracts are in [docs/INTERFACES.md](docs/INTERFACES.md), and the rules every contributor follows are in [CLAUDE.md](CLAUDE.md).

---

## 1. Goals and non-negotiables

| # | Requirement | How it is enforced |
|---|---|---|
| N1 | **Full quality only.** The original bytes captured by the phone are what gets saved. If anything suggests the phone or the transfer is compressing or converting files, **stop and notify** before copying further. | Pre-flight quality gate (§5) runs before every session and after every chunk. Any failure halts the run and is shown in the UI. |
| N2 | **Delete on the phone only after the file is stable and saved.** | A file is only marked `SAFE_TO_DELETE` after the full verification chain (§6). The UI only ever lists `SAFE_TO_DELETE` items for deletion, and a rescan afterward confirms that nothing unverified went missing. |
| N3 | **Never delete anything automatically.** | The tool has no code path that deletes from the phone. You delete by hand on the phone, guided by the UI. |
| N4 | **Never modify or move the laptop copies once they are verified.** | The archive is write-once. Adopted files in `Pictures/from_iphone` stay where they are. |

### Non-goals (for now)
- Installer / packaging for other people. That is **Phase 6**, later.
- Mac support.
- iCloud. **iCloud Photos is off** on this phone, so the phone is the only source of truth.
- A second backup copy. Your chosen bar is "laptop only, verified" (see §11 risk R6).

---

## 2. Decisions made

| Topic | Decision |
|---|---|
| iCloud Photos | **Off.** The phone holds the only originals. Deleting on the phone is permanent once "Recently Deleted" is emptied. |
| Transfer | **USB cable + Python tool.** No Windows Photos app, no iCloud for Windows. |
| "Stable and saved" | **Verified on the laptop only:** hash match, re-read from disk, and a successful decode (§6). |
| Deletion | **You delete by hand on the phone, guided by the UI.** |
| UI | **Local web app** (Python backend, browser page at `http://127.0.0.1:<port>`). For you only for now. |
| Existing 805 files in `Pictures/from_iphone` | **Adopt them.** Match them against the phone by hash, so their phone copies can be cleared too. They stay in place. |
| Destination layout | **`Pictures/iPhone/YYYY/MM/<original filename>`**, using the capture date. |
| Repo contents | Code, plan and docs only. **No photos, manifests or device data in git.** |

### Confirmed defaults (approved 2026-12-03)
- **Destination root:** `C:\Users\laesc\Pictures\iPhone\`. Laptop has ~462 GB free; 10k items is expected to be roughly 30–80 GB.
- **Chunk size:** one calendar month per chunk by default, capped at ~1,000 files or ~10 GB, whichever comes first. You can change this in the UI.
- **Live Photos:** the `.HEIC` and its paired `.MOV` are kept together and treated as one unit. A unit is only `SAFE_TO_DELETE` when **both** halves are verified.
- **Edits:** `.AAE` sidecar files (your Photos edits) are copied alongside their originals. The tool does **not** render edited versions (see open question Q2).
- **Name collisions:** if `IMG_1234.HEIC` already exists at the destination with **different** content, the new file is saved as `IMG_1234__<8-char-hash>.HEIC`. With identical content it is a duplicate and is not copied twice.
- **Capture date:** taken from EXIF `DateTimeOriginal` (photos) or QuickTime `CreationDate` (videos). If neither exists, the phone's file timestamp is used and the item is flagged `date_fallback` in the manifest.

---

## 3. Architecture

```
iPhone ──USB──▶ device layer ──▶ copy engine ──▶ Pictures/iPhone/YYYY/MM/...
                     │                │
                     ▼                ▼
               quality gate      verifier (hash, re-read, decode)
                     │                │
                     └──────▶ manifest (SQLite) ◀── adopt existing files
                                      │
                                      ▼
                         local web UI (127.0.0.1)
                                      │
                                      ▼
                     you delete on phone ──▶ rescan + reconcile
```

| Component | Responsibility |
|---|---|
| **Device layer** | List files in the phone's `DCIM`, read file bytes and metadata (size, timestamps). Read-only. Chosen in the Phase 0 spike (§8). |
| **Quality gate** | Detect conversion or compression before and during transfer (§5). |
| **Copy engine** | Stream each file to a temporary file while hashing it, fsync it, then atomically rename it into `YYYY/MM/`. Chunked and resumable. |
| **Verifier** | Run the post-copy checks (§6) and set each item's state. |
| **Manifest** | SQLite database at `%LOCALAPPDATA%\ios-sync\manifest.db`, outside the repo. It is the single source of truth for every item's state. It is backed up after every chunk. |
| **Web UI** | FastAPI with plain HTML/JS. Bound to `127.0.0.1` only. |

### Proposed stack
- Python 3.13 (already installed).
- `fastapi` + `uvicorn` for the UI server.
- `pillow` + `pillow-heif` to decode photos for verification and read EXIF.
- `ffprobe` (from FFmpeg) to validate videos and read their metadata.
- Device access: `pymobiledevice3` (AFC) **or** the Windows Portable Devices API. The Phase 0 spike decides.
- `pytest` for tests.

---

## 4. Item lifecycle

Every file (and every Live Photo pair, as a unit) moves through these states in the manifest:

```
DISCOVERED → COPYING → COPIED → VERIFIED → SAFE_TO_DELETE → DELETED_CONFIRMED
                 │         │         │
                 └────►  FAILED  ◄───┘     (never eligible for deletion; retried or reported)

ADOPTED (existing laptop file, hash-matched to the phone) → VERIFIED → ...
```

- `SAFE_TO_DELETE` requires `VERIFIED`, plus a **re-verification run on the same day** that you delete (§7, step 2).
- `DELETED_CONFIRMED` is set only when a rescan shows the item is gone from the phone **and** its laptop copy still verifies.
- If an item that was **not** `SAFE_TO_DELETE` disappears from the phone, the UI raises a **red alert**.

---

## 5. Full-quality gate (N1)

With iCloud off, the phone holds every original. The remaining ways quality can be lost:

| Risk | Detection | Action |
|---|---|---|
| **"Transfer to Mac or PC" set to *Automatic*** (Settings → Photos). Windows then receives converted JPEG/H.264 copies instead of the HEIC/HEVC originals. | 1) Pre-flight checklist in the UI asks you to confirm it is set to **Keep Originals**. 2) Automated check: if the phone's listing contains **zero** `.HEIC`/`.HEVC` files but you've shot HEIC before (your existing archive has 388 HEIC files), the tool **halts**. 3) Per-file check: if a file's extension, magic bytes or size don't match what the device reported, the tool halts. | **Stop and notify.** No files are copied until it is fixed. |
| Size changes in transit | Bytes written must equal the size the device reports. | Item is `FAILED`. Halt the chunk if more than 0 such failures. |
| Truncated or corrupt file | Decode check (§6). | Item is `FAILED`. Retry once, then report it. |
| Thumbnails or previews picked up instead of originals | Only `DCIM/*APPLE/` originals are read. Files under 20 KB, and image dimensions below the camera's native resolution, are flagged for review. | Flag in UI. Block deletion until you review it. |
| Phone storage optimization | Not applicable while iCloud Photos is off. The pre-flight still **checks and warns** if the setting appears enabled (e.g. a sudden appearance of many tiny files). | Stop and notify. |

The gate runs **before** each session and **after** each chunk.

---

## 6. Verification chain ("stable and saved")

A file reaches `VERIFIED` only if **all** of these pass:

1. **Stream hash.** SHA-256 computed while reading from the phone.
2. **Size match.** Bytes on disk equal the size the device reports.
3. **Durable write.** Write to a temp file, `fsync`, then atomic rename into place.
4. **Re-read hash.** Read the file back from disk (a fresh open) and recompute SHA-256. It must match step 1.
5. **Second phone read.** Re-read the file from the phone and hash it again, to catch flaky USB reads. Runs on **every file** (confirmed 2026-12-03).
6. **Decode check.** Photos are fully decoded with Pillow / pillow-heif. Videos are probed with `ffprobe`, and the stream duration must be greater than 0.
7. **Manifest commit.** The hash, size, path and capture date are written to SQLite, and the manifest is backed up.

**Before you delete a chunk,** the tool re-hashes every laptop copy in that chunk to confirm nothing changed on disk since it was verified.

---

## 7. Guided deletion flow (N2, N3)

The UI walks you through each chunk:

1. **Chunk summary.** Date range, counts (photos / videos / Live Photos), size, and any flagged items. Only items that are `SAFE_TO_DELETE` are listed. Flagged or failed items are shown separately as **"keep on phone"**.
2. **Re-verify now.** One button re-hashes the laptop copies for this chunk. The delete instructions unlock only if it passes.
3. **Delete on the phone.** The UI gives the date range and the thumbnail grid to match against the Photos app. If the chunk has exceptions to keep, it lists them by name and date. You select and delete in Photos.
4. **Leave "Recently Deleted" alone.** iOS clears it after 30 days, which is the safety buffer (Q1).
5. **Rescan.** Reconnect if needed, then the tool rescans the phone and reconciles:
   - Items gone and `SAFE_TO_DELETE` → `DELETED_CONFIRMED`.
   - Items gone and **not** `SAFE_TO_DELETE` → **red alert**: "this item was not verified — restore it from Recently Deleted now."
   - Items still present → left as is. You can delete them later.

---

## 8. Phases

### Phase 0 — Spike: device access and quality proof
Goal: prove that originals can be read over USB on this laptop.

- [ ] Confirm the iPhone shows up (Apple Mobile Device service, "Trust This Computer").
- [ ] Try `pymobiledevice3` AFC listing and reading of `DCIM`.
- [ ] Try the Windows Portable Devices API (via `comtypes`) as a fallback.
- [ ] Copy ~20 sample files with each approach. Compare hashes, sizes and formats against the setting (*Keep Originals* vs *Automatic*).
- [ ] Decide the device layer and record the decision in `docs/decisions/0001-device-access.md`.

**Exit criteria:** a chosen method returns byte-identical HEIC/HEVC originals, and *Automatic* mode is reliably detected or bypassed.

### Phase 1 — Core engine (CLI first)
- [ ] Manifest schema and migrations (SQLite).
- [ ] Phone scan: list files, sizes, timestamps, and group Live Photo pairs.
- [ ] Copy engine: temp file → fsync → atomic rename. Resumable after a crash or unplug.
- [ ] Capture-date extraction and `YYYY/MM` placement, with collision handling.
- [ ] Verifier (§6) and quality gate (§5).
- [ ] Chunk planner (by month, with caps).
- [ ] Tests with a fake device backed by a folder of sample files.

**Exit criteria:** `ios-sync copy --chunk 2024-12` copies and verifies one month from the real phone, end to end.

### Phase 2 — Adopt the existing archive
- [ ] Hash all 805 files in `Pictures/from_iphone` (read-only).
- [ ] Match them to phone items by SHA-256. Fall back to name + size + capture date only to **flag** possible matches, never to mark them verified.
- [ ] Matched items → `ADOPTED` → `VERIFIED`, recorded at their current path.
- [ ] Report: matched, laptop-only (not on the phone anymore), and possible near-matches.

**Exit criteria:** an adoption report you have reviewed, and no files moved.

### Phase 3 — Local web UI
- [ ] Pre-flight screen: device connected, trusted, battery, "Keep Originals" checklist, free disk space.
- [ ] Chunk list with each chunk's status.
- [ ] Run a chunk, with live progress (server-sent events) and pause/resume.
- [ ] Verification report per chunk, with flagged items.
- [ ] Guided deletion flow (§7), with a thumbnail grid.
- [ ] Rescan and reconcile, with red-alert handling.
- [ ] Event log (append-only) of every action.

**Exit criteria:** one full chunk done entirely through the UI, including deletion and rescan.

### Phase 4 — Pilot
- [ ] Run one small chunk (~100 items) end to end.
- [ ] Spot-check by opening 10 random photos and 5 videos on the laptop.
- [ ] Review the logs and any edge cases (screenshots, Live Photos, slo-mo, bursts, edited photos).
- [ ] Fix issues before doing the bulk run.

### Phase 5 — Bulk migration
- [ ] Work through the chunks. The UI tracks overall progress (items, GB, chunks done).
- [ ] Final reconciliation: every phone item is `DELETED_CONFIRMED` or deliberately kept.
- [ ] Final full re-hash of the archive.

### Phase 6 — Later: share with others
- [ ] Package as a single `.exe` (e.g. PyInstaller) with bundled FFmpeg.
- [ ] First-run setup for non-technical users.
- [ ] Possibly Mac support.

---

## 9. Repo layout (planned)

```
ios-sync/
  PLAN.md                 ← this file
  README.md
  docs/decisions/         ← one short record per architecture decision
  src/ios_sync/
    device/               ← device access (AFC or WPD) and a fake device for tests
    engine/               ← scan, chunking, copy, verify, quality gate
    manifest/             ← SQLite schema and access
    web/                  ← FastAPI app and static UI
  tests/
  pyproject.toml
```

**Never committed:** photos, `manifest.db`, logs, device identifiers. These are covered by `.gitignore` and by keeping data under `%LOCALAPPDATA%\ios-sync\`.

---

## 10. Resolved questions (2026-12-03)

| # | Question | Decision |
|---|---|---|
| Q1 | Empty **"Recently Deleted"** per chunk? | **No.** Let iOS expire it after 30 days as a safety buffer. The UI does not ask you to empty it. |
| Q2 | **Edited photos:** what is saved? | **Original + `.AAE` only.** No rendered "as edited" copies. |
| Q3 | Include media **outside** the Photos library (WhatsApp, iMessage, Files)? | **No.** Photos library (`DCIM`) only. |
| Q4 | Consolidate the old `from_iphone` folder into `YYYY/MM`? | **No.** It stays as is permanently and is never modified. |
| Q5 | Require a second backup before deletion? | **Not now.** Revisit after the Phase 4 pilot. |
| — | Destination root | `C:\Users\laesc\Pictures\iPhone\YYYY\MM\` |
| — | Chunk size | One month, capped at ~1,000 files or ~10 GB. |
| — | Second phone read | Every file. |

---

## 11. Risks

| # | Risk | Mitigation |
|---|---|---|
| R1 | Windows device access to iPhone is finicky (driver, Trust prompt, phone locking mid-transfer). | Phase 0 spike, resumable copies, and a pre-flight reminder to keep the phone unlocked and plugged in. |
| R2 | *Automatic* transfer mode silently converts files. | Quality gate (§5) halts before copying. |
| R3 | A file is deleted on the phone before it is verified. | Only `SAFE_TO_DELETE` items are shown; same-day re-verify; post-delete rescan with red alert; "Recently Deleted" kept as a 30-day buffer. |
| R4 | Laptop disk failure after phone deletion. | Out of scope by your choice ("laptop only"). See R6. |
| R5 | Manifest corruption. | SQLite in WAL mode, a backup after every chunk, and the manifest can be rebuilt by re-hashing the archive. |
| R6 | **Single copy.** After deletion, the laptop is the only copy of each photo. | Accepted for now. Strongly recommended to revisit (Q5). |
| R7 | Live Photo halves split across chunks. | Pairs are grouped by base name and capture time and always placed in the same chunk. |
