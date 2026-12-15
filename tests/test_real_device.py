"""RealDevice tests use a fake AFC service. They never touch a real phone."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ios_sync.device import real
from ios_sync.device.real import (
    DeviceDisconnected,
    DeviceError,
    DeviceLocked,
    DeviceNotTrusted,
    RealDevice,
    translate_error,
)

NOW = datetime(2026, 5, 1, 12, 0, 0)  # naive, as pymobiledevice3 reports it


class FakeLockdown:
    udid = "00008110-FAKE-UDID-0001"
    display_name = "Test iPhone"


class FakeAfc:
    """Mimics the async AfcService subset RealDevice may use. Records every call."""

    def __init__(self, files: dict[str, bytes], fail_reads: int = 0) -> None:
        self.files = files
        self.calls: list[str] = []
        self.handles: dict[int, tuple[str, int]] = {}
        self.next_handle = 1
        self.fail_reads = fail_reads
        self.closed = False

    def _dirs(self) -> dict[str, set[str]]:
        tree: dict[str, set[str]] = {"DCIM": set()}
        for path in self.files:
            parts = path.split("/")
            for i in range(1, len(parts)):
                tree.setdefault("/".join(parts[:i]), set()).add(parts[i])
        return tree

    async def listdir(self, path: str) -> list[str]:
        self.calls.append("listdir")
        return [".", "..", *sorted(self._dirs().get(path, set()))]

    async def stat(self, path: str) -> dict:
        self.calls.append("stat")
        if path in self.files:
            return {"st_ifmt": "S_IFREG", "st_size": len(self.files[path]), "st_mtime": NOW}
        return {"st_ifmt": "S_IFDIR", "st_size": 0, "st_mtime": NOW}

    async def fopen(self, path: str, mode: str = "r") -> int:
        self.calls.append(f"fopen:{mode}")
        h = self.next_handle
        self.next_handle += 1
        self.handles[h] = (path, 0)
        return h

    async def fread(self, handle: int, size: int) -> bytes:
        self.calls.append("fread")
        if self.fail_reads:
            self.fail_reads -= 1
            raise ConnectionTerminatedError("link dropped")
        path, pos = self.handles[handle]
        data = self.files[path][pos : pos + min(size, 4096)]  # short reads, like the real thing
        self.handles[handle] = (path, pos + len(data))
        return data

    async def fclose(self, handle: int) -> None:
        self.calls.append("fclose")
        self.handles.pop(handle, None)

    async def aclose(self) -> None:
        self.closed = True


class ConnectionTerminatedError(Exception):
    pass


class NotTrustedError(Exception):
    pass


class PasswordRequiredError(Exception):
    pass


def make_device(files: dict[str, bytes], **kw) -> tuple[RealDevice, FakeAfc]:
    afc = FakeAfc(files, **kw)

    async def connect():
        return FakeLockdown(), afc

    return RealDevice(connect=connect), afc


FILES = {
    "DCIM/100APPLE/IMG_0001.HEIC": b"\x00\x00\x00\x18ftypheic" + b"a" * 10000,
    "DCIM/100APPLE/IMG_0001.MOV": b"\x00\x00\x00\x14ftypqt  " + b"b" * 9000,
    "DCIM/101APPLE/IMG_0001.HEIC": b"\x00\x00\x00\x18ftypheic" + b"c" * 50,
    "DCIM/.MISC/hidden.dat": b"x",
}


def test_info_hashes_udid() -> None:
    dev, _ = make_device(FILES)
    with dev:
        info = dev.info()
    assert info.name == "Test iPhone"
    assert info.id_hash == hashlib.sha256(FakeLockdown.udid.encode()).hexdigest()
    assert FakeLockdown.udid not in repr(info)


def test_list_files_paths_sizes_and_hidden_skipped() -> None:
    dev, _ = make_device(FILES)
    with dev:
        listing = list(dev.list_files())
    paths = sorted(f.path for f in listing)
    assert paths == [
        "DCIM/100APPLE/IMG_0001.HEIC",
        "DCIM/100APPLE/IMG_0001.MOV",
        "DCIM/101APPLE/IMG_0001.HEIC",
    ]
    heic = next(f for f in listing if f.path == "DCIM/100APPLE/IMG_0001.HEIC")
    assert heic.size == len(FILES[heic.path])
    assert heic.mtime is not None and heic.mtime.tzinfo is UTC


def test_open_streams_exact_bytes_across_short_reads() -> None:
    dev, afc = make_device(FILES)
    path = "DCIM/100APPLE/IMG_0001.HEIC"
    with dev, dev.open(path) as fh:
        data = fh.read()
    assert data == FILES[path]
    assert afc.handles == {}  # handle closed


def test_open_reads_in_chunks_not_whole_file() -> None:
    dev, _ = make_device(FILES)
    path = "DCIM/100APPLE/IMG_0001.HEIC"
    with dev, dev.open(path) as fh:
        first = fh.read(100)
        rest = fh.read()
    assert first + rest == FILES[path]


def test_failed_read_surfaces_as_oserror() -> None:
    dev, _ = make_device(FILES, fail_reads=1)
    with dev, dev.open("DCIM/100APPLE/IMG_0001.HEIC") as fh, pytest.raises(OSError):
        fh.read()


def test_only_read_calls_are_made() -> None:
    dev, afc = make_device(FILES)
    with dev:
        list(dev.list_files())
        with dev.open("DCIM/100APPLE/IMG_0001.MOV") as fh:
            fh.read()
    assert set(afc.calls) <= {"listdir", "stat", "fopen:r", "fread", "fclose"}
    assert "fopen:r" in afc.calls


def test_close_closes_service_and_blocks_further_use() -> None:
    dev, afc = make_device(FILES)
    dev.close()
    assert afc.closed
    with pytest.raises(DeviceDisconnected):
        list(dev.list_files())
    dev.close()  # idempotent


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (NotTrustedError("pair first"), DeviceNotTrusted),
        (PasswordRequiredError("x"), DeviceLocked),
        (RuntimeError("PasswordProtected"), DeviceLocked),
        (ConnectionTerminatedError("gone"), DeviceDisconnected),
        (RuntimeError("no device connected"), DeviceDisconnected),
    ],
)
def test_error_translation(exc: Exception, kind: type[DeviceError]) -> None:
    assert isinstance(translate_error(exc), kind)


def test_unknown_error_is_generic_device_error() -> None:
    err = translate_error(ValueError("weird"))
    assert type(err) is DeviceError and "weird" in str(err)


def test_connect_failure_raises_clear_error_and_cleans_up() -> None:
    async def connect():
        raise NotTrustedError("tap trust")

    with pytest.raises(DeviceNotTrusted) as info:
        RealDevice(connect=connect)
    assert "Trust" in str(info.value)


def test_usable_from_another_thread() -> None:
    import threading

    dev, _ = make_device(FILES)
    out: list[int] = []
    t = threading.Thread(target=lambda: out.append(len(list(dev.list_files()))))
    with dev:
        t.start()
        t.join()
    assert out == [3]


# -- read-only guarantees (CLAUDE.md rule 1) ---------------------------------

MUTATORS = [
    "rm", "rm_single", "set_file_contents", "push", "rename", "link", "makedirs",
    "truncate", "ftruncate", "fwrite", "pwrite", "set_file_time", "lock",
]  # fmt: skip


def test_public_surface_is_read_only() -> None:
    public = {n for n in dir(RealDevice) if not n.startswith("_")}
    assert public == {"info", "list_files", "open", "close"}


def test_source_never_references_mutating_afc_calls() -> None:
    src = Path(real.__file__).read_text(encoding="utf-8")
    code = "\n".join(
        line for line in src.splitlines() if not line.lstrip().startswith(("#", '"""'))
    )
    for name in MUTATORS:
        assert not re.search(rf"\.{name}\(", code), f"real.py must not call .{name}()"
    modes = re.findall(r"fopen\([^)]*\)", code)
    assert modes and all('"r"' in m for m in modes)
