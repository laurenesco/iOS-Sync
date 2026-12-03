# Shared interfaces

These contracts let tasks be built in parallel. Task T01 creates them in code exactly as written here. After T01 merges, changes need the user's approval.

## Package layout

```
src/ios_sync/
  types.py            # shared dataclasses and enums (below)
  config.py           # Config loading
  device/
    base.py           # Device protocol, DeviceFile, DeviceInfo
    fake.py           # FakeDevice (folder-backed, for tests)
    real.py           # real adapter (after the Phase 0 spike)
  manifest/
    db.py             # Manifest class
    schema.sql
  engine/
    meta.py           # capture-date extraction
    pairing.py        # Live Photo grouping into units
    placement.py      # destination path + collision handling
    gate.py           # full-quality gate
    copy.py           # copy + verify one unit
    chunks.py         # chunk planner
    adopt.py          # adopt existing archive
    reconcile.py      # post-deletion rescan
  cli.py
  web/
tests/
```

## `types.py`

```python
class ItemState(StrEnum):
    DISCOVERED = "discovered"
    COPYING = "copying"
    COPIED = "copied"
    VERIFIED = "verified"
    ADOPTED = "adopted"
    SAFE_TO_DELETE = "safe_to_delete"
    DELETED_CONFIRMED = "deleted_confirmed"
    FAILED = "failed"

class DateSource(StrEnum):
    EXIF = "exif"            # DateTimeOriginal
    QUICKTIME = "quicktime"  # CreationDate
    FILE_MTIME = "file_mtime"  # fallback; item gets flag "date_fallback"

@dataclass(frozen=True)
class DeviceFile:
    path: str              # POSIX, relative to device root, e.g. "DCIM/100APPLE/IMG_0001.HEIC"
    size: int              # bytes, as reported by the device
    mtime: datetime | None

@dataclass(frozen=True)
class Unit:
    unit_id: str           # stable: sha1 of sorted member paths
    files: tuple[DeviceFile, ...]  # 1 file, or HEIC+MOV(+AAE) for Live Photos
    kind: Literal["photo", "video", "live_photo", "other"]

@dataclass(frozen=True)
class CaptureDate:
    value: datetime        # naive local camera time
    utc_offset_minutes: int | None
    source: DateSource

@dataclass
class GateResult:
    ok: bool
    reasons: list[str]     # human-readable; shown in the UI when ok is False

@dataclass
class VerifyResult:
    ok: bool
    sha256: str | None
    dest_path: Path | None
    checks: dict[str, bool]  # "stream_hash", "size", "fsync_rename", "reread_hash", "second_device_read", "decode"
    error: str | None
```

## Allowed state transitions

```
DISCOVERED     -> COPYING
COPYING        -> COPIED | FAILED
COPIED         -> VERIFIED | FAILED
FAILED         -> COPYING            (retry)
ADOPTED        -> VERIFIED
VERIFIED       -> SAFE_TO_DELETE     (only via a same-day re-verify of the chunk)
SAFE_TO_DELETE -> VERIFIED           (re-verify failed or chunk reopened)
SAFE_TO_DELETE -> DELETED_CONFIRMED  (rescan: gone from phone AND laptop copy re-verifies)
```

A Live Photo unit is `SAFE_TO_DELETE` only when every member file is.

## `device/base.py`

```python
@dataclass(frozen=True)
class DeviceInfo:
    name: str
    id_hash: str           # sha256 of the device UDID; never store the raw UDID
    connected: bool

class Device(Protocol):
    def info(self) -> DeviceInfo: ...
    def list_files(self) -> Iterator[DeviceFile]: ...   # DCIM only
    def open(self, path: str) -> BinaryIO: ...          # read-only stream
    # Intentionally no delete/write/move. See CLAUDE.md rule 1.
```

`FakeDevice(root: Path)` serves the files under `root/DCIM/...`. It can inject faults for tests: `truncate={path: n_bytes}`, `flaky={path: n_failures}`, `convert_to_jpeg=True` (simulates *Automatic* transfer mode).

## `manifest/db.py`

```python
class Manifest:
    def __init__(self, path: Path): ...            # SQLite, WAL mode, creates schema
    def upsert_discovered(self, units: Iterable[Unit]) -> None: ...
    def get_item(self, device_path: str) -> ItemRow | None: ...
    def items_in_state(self, state: ItemState, chunk_id: str | None = None) -> list[ItemRow]: ...
    def transition(self, device_path: str, new: ItemState, **fields) -> None: ...  # enforces the table above; raises on illegal moves
    def record_verify(self, device_path: str, result: VerifyResult) -> None: ...
    def assign_chunk(self, unit_id: str, chunk_id: str) -> None: ...
    def log_event(self, kind: str, detail: dict) -> None: ...   # append-only
    def backup(self, dest_dir: Path) -> Path: ...                # copy of the db, timestamped
```

Tables: `items` (one row per device file), `units`, `chunks`, `events` (append-only), `adopted` (laptop path, sha256, size for each file in `from_iphone`).

## Engine function signatures

```python
# meta.py
def capture_date(path: Path, fallback_mtime: datetime | None) -> CaptureDate: ...

# pairing.py
def group_units(files: Iterable[DeviceFile]) -> list[Unit]: ...

# placement.py
def dest_path(root: Path, date: CaptureDate, filename: str, sha256: str) -> Path | None: ...
    # Returns None when an identical file (same sha256) already exists there (duplicate).
    # Adds "__<first 8 hash chars>" before the extension when the name is taken by different content.

# gate.py
def preflight(listing: list[DeviceFile], history_has_heic: bool) -> GateResult: ...
def check_file(device_file: DeviceFile, local_path: Path) -> GateResult: ...

# copy.py
def copy_unit(device: Device, unit: Unit, archive_root: Path, manifest: Manifest) -> list[VerifyResult]: ...

# chunks.py
def plan_chunks(units: list[tuple[Unit, CaptureDate]], max_files: int = 1000, max_bytes: int = 10 * 1024**3) -> list[Chunk]: ...
    # Group by capture month, split oversized months, never split a unit.

# adopt.py
def index_archive(root: Path, manifest: Manifest) -> int: ...      # read-only hashing of from_iphone
def match_device(device: Device, manifest: Manifest) -> AdoptReport: ...

# reconcile.py
def reconcile(device: Device, manifest: Manifest, archive_root: Path) -> ReconcileReport: ...
    # Lists items gone from the phone that were NOT safe_to_delete as alerts.
```

## Config (`config.py`)

| Key | Default |
|---|---|
| `archive_root` | `C:\Users\laesc\Pictures\iPhone` |
| `adopt_root` | `C:\Users\laesc\Pictures\from_iphone` |
| `data_dir` | `%LOCALAPPDATA%\ios-sync` (manifest, backups, logs) |
| `chunk_max_files` | `1000` |
| `chunk_max_bytes` | `10 GiB` |
| `second_device_read` | `true` |
| `web_host` / `web_port` | `127.0.0.1` / `8765` |

Overridable with an `ios-sync.toml` file in `data_dir` or with environment variables `IOS_SYNC_<KEY>`. Tests always override `archive_root`, `adopt_root` and `data_dir` to `tmp_path`.
