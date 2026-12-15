# ios-sync

A local tool for moving photos and videos off an iPhone onto a Windows laptop at full original quality, in verified chunks. Phone copies are cleared only after the laptop copies are proven safe.

**Status:** engine, CLI, local web UI and the real iPhone adapter (AFC, read-only) are built. Next is the pilot run (T14) on a small chunk. See [PLAN.md](PLAN.md) and [docs/TASKS.md](docs/TASKS.md).

## Principles
- Full-quality originals only. Any sign of conversion or compression stops the run.
- A file is cleared from the phone only after it is hash-verified, re-read and decoded on the laptop.
- The tool never deletes from the phone itself. You do, guided by the UI.
- Photos and the manifest database never go into this repo.

## Requirements
- Python 3.13
- `ffprobe` (from FFmpeg) must be on `PATH` for video validation.

## Development
```
pip install -e .[dev]
python -m pytest
python -m ruff check .
```

## User guide

### Using a real iPhone
Leave `--fake-device` off and the tool talks to the phone over USB (AFC, read-only). Before you run anything:
- Plug in the cable, unlock the phone, keep the screen awake, and tap **Trust** if asked.
- Set **Settings > Photos > Transfer to Mac or PC** to **Keep Originals**.

The tool tells you if the phone is locked, not trusted or disconnected. It only ever reads; there is no code path that deletes from the phone. Use `--fake-device <folder>` (a folder with a `DCIM/` tree) to try the workflow safely first. Why AFC was chosen: [docs/decisions/0001-device-access.md](docs/decisions/0001-device-access.md).

### Setup
```
pip install -e .[dev]
```
This installs the `ios-sync` command. You can also use `python -m ios_sync.cli`.

### Settings
Defaults live in `src/ios_sync/config.py`. Override them, from weakest to strongest, with:
1. `ios-sync.toml` in the data directory
2. `IOS_SYNC_<KEY>` environment variables (for example `IOS_SYNC_ARCHIVE_ROOT`)
3. Command-line flags (`--data-dir`, `--archive-root`, `--adopt-root`)

| Key | Default |
|---|---|
| `archive_root` | `C:\Users\laesc\Pictures\iPhone` (new copies go here) |
| `adopt_root` | `C:\Users\laesc\Pictures\from_iphone` (read-only) |
| `data_dir` | `%LOCALAPPDATA%\ios-sync` (holds `manifest.db`, backups, logs) |
| `chunk_max_files` / `chunk_max_bytes` | 1000 files / 10 GiB |
| `web_port` | 8765 (the web server is always bound to 127.0.0.1) |

### Try it safely with a fake phone
Point all three paths at a scratch location so nothing touches your real folders:
```
ios-sync --fake-device C:\Temp\fakephone --data-dir C:\Temp\data --archive-root C:\Temp\archive --adopt-root C:\Temp\adopt scan
```
Put these flags before the command name. Reuse the same flags for every command below.

### Workflow (command line)
| Step | Command | What it does |
|---|---|---|
| 1 | `scan` | Lists the phone, groups Live Photos into units, runs the full-quality gate. It halts if it sees signs of conversion or compression. |
| 2 | `adopt` | Hashes the existing archive in `adopt_root` (read-only) and matches it to phone items, so their phone copies can be cleared too. |
| 3 | `plan` | Assigns units to monthly chunks. |
| 4 | `copy --chunk <id>` | Copies one chunk and verifies each file (hash, re-read, second device read, decode). |
| 5 | `verify --chunk <id>` | Same-day re-verify. Items that pass become `SAFE_TO_DELETE`. |
| 6 | Delete on the phone | Do this by hand, in the Photos app, for the `SAFE_TO_DELETE` items only. The tool never deletes from the phone. |
| 7 | `reconcile` | Rescans the phone. Verified items that are gone become `DELETED_CONFIRMED`. Anything missing that was not safe triggers an alert. Restore those from Recently Deleted. |

`status` shows item counts per state and per chunk at any time.

### Workflow (web UI)
```
python -m ios_sync.web --fake-device C:\Temp\fakephone --data-dir C:\Temp\data --archive-root C:\Temp\archive --adopt-root C:\Temp\adopt
```
Then open http://127.0.0.1:8765. The UI covers preflight, chunk selection, live copy progress, the verification report, a guided deletion screen (it lists only `SAFE_TO_DELETE` items, with thumbnails and a "keep on phone" list), and the event log. The server refuses to bind to anything but the loopback address.

### Safety notes
- Do not empty Recently Deleted on the phone until reconcile reports everything as confirmed.
- Back up `manifest.db`. The tool also backs it up after every chunk.
- Never point tests or experiments at `Pictures\from_iphone` or `Pictures\iPhone`. Use scratch folders as above.
