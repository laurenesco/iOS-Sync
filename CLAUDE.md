# ios-sync — rules for contributors and agents

Read [PLAN.md](PLAN.md) for the why, [docs/INTERFACES.md](docs/INTERFACES.md) for the shared contracts, and the task brief you were assigned in [docs/TASKS.md](docs/TASKS.md).

## Hard rules (never break these)

1. **No deletion capability toward the phone.** The `Device` interface is read-only. Do not add any delete, rename, write or move method for the device, not even a disabled one.
2. **Never write, move, rename or delete files under these folders from code or tests:**
   - `C:\Users\laesc\Pictures\from_iphone\` (adopted archive; read-only forever)
   - `C:\Users\laesc\Pictures\iPhone\` (the live archive). Only the copy engine writes here, and only new files via temp file + atomic rename. It never overwrites.
3. **Tests never touch real user folders or a real phone.** Use `tmp_path` and `FakeDevice`. Code takes the archive root and manifest path from config, never hard-coded.
4. **Never commit photos, videos, manifests, logs or device identifiers.** `.gitignore` covers the common cases; do not force-add anything.
5. **Never weaken a verification step to make a test pass.** If a check is too strict, raise it with the user.
6. **An item may only reach `SAFE_TO_DELETE` through `manifest.transition()`.** No raw SQL updates to `state` anywhere else.
7. **Bind the web server to `127.0.0.1` only.**

## Conventions

- Python 3.13, `src/` layout, package `ios_sync`.
- Dependencies are declared in `pyproject.toml`. Add new ones only when your task brief allows it.
- `pytest` for tests and `ruff` for lint and format. Both must pass before you finish: `python -m pytest` and `python -m ruff check .`
- Type hints on all public functions.
- Times are timezone-aware UTC in storage. Capture dates keep the camera's local time plus an offset when known.
- Hashes are lowercase hex SHA-256.
- Paths in the manifest are stored as absolute Windows paths (laptop) or POSIX-style device paths (`DCIM/100APPLE/IMG_0001.HEIC`).

## Working on a task

- Work only on the files your task brief lists. If you need to change a shared contract in `docs/INTERFACES.md` or `src/ios_sync/types.py`, stop and ask instead.
- One branch per task: `task/<id>-<slug>` (for example `task/t05-placement`).
- Finish with passing tests and a short summary of what changed and anything left undone.
