"""FakeDevice: folder-backed, read-only device for tests (T03).

Serves the files under ``root/DCIM``. Faults for tests:

* ``truncate={path: n}``: ``open(path)`` yields only the first ``n`` bytes while
  ``list_files`` still reports the real size (a short read).
* ``flaky={path: n}``: the first ``n`` calls to ``open(path)`` raise ``OSError``.
* ``convert_to_jpeg=True``: simulates *Automatic* transfer mode. HEIC files are
  listed as ``.JPG`` with the size of the converted JPEG and are served as JPEG.

There is intentionally no delete/write/move (CLAUDE.md rule 1).
"""

from __future__ import annotations

import hashlib
import io
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from ios_sync.device.base import DeviceInfo
from ios_sync.types import DeviceFile

_HEIC_SUFFIXES = {".heic", ".heif"}


class FakeDevice:
    def __init__(
        self,
        root: Path,
        *,
        truncate: Mapping[str, int] | None = None,
        flaky: Mapping[str, int] | None = None,
        convert_to_jpeg: bool = False,
        name: str = "Fake iPhone",
        connected: bool = True,
    ) -> None:
        self._root = Path(root)
        self._truncate = dict(truncate or {})
        self._flaky_left = dict(flaky or {})
        self._convert = convert_to_jpeg
        self._name = name
        self._connected = connected
        self._converted: dict[str, bytes] = {}

    def info(self) -> DeviceInfo:
        digest = hashlib.sha256(f"fake-udid:{self._name}".encode()).hexdigest()
        return DeviceInfo(name=self._name, id_hash=digest, connected=self._connected)

    def list_files(self) -> Iterator[DeviceFile]:
        dcim = self._root / "DCIM"
        if not dcim.is_dir():
            return
        for real in sorted(p for p in dcim.rglob("*") if p.is_file()):
            rel = real.relative_to(self._root).as_posix()
            mtime = datetime.fromtimestamp(real.stat().st_mtime, tz=UTC)
            if self._is_converted(rel):
                yield DeviceFile(self._jpeg_name(rel), len(self._jpeg_bytes(rel)), mtime)
            else:
                yield DeviceFile(rel, real.stat().st_size, mtime)

    def open(self, path: str) -> BinaryIO:
        if self._flaky_left.get(path, 0) > 0:
            self._flaky_left[path] -= 1
            raise OSError(f"simulated transient read failure: {path}")
        data = self._read(path)
        if path in self._truncate:
            data = data[: self._truncate[path]]
        return io.BytesIO(data)

    # -- internals ---------------------------------------------------------

    def _is_converted(self, rel: str) -> bool:
        return self._convert and PurePosixPath(rel).suffix.lower() in _HEIC_SUFFIXES

    @staticmethod
    def _jpeg_name(rel: str) -> str:
        return str(PurePosixPath(rel).with_suffix(".JPG"))

    def _resolve(self, path: str) -> Path:
        pure = PurePosixPath(path)
        if pure.is_absolute() or ".." in pure.parts or not pure.parts or pure.parts[0] != "DCIM":
            raise FileNotFoundError(path)
        real = self._root.joinpath(*pure.parts)
        if not real.is_file():
            raise FileNotFoundError(path)
        return real

    def _read(self, path: str) -> bytes:
        if self._convert and PurePosixPath(path).suffix.lower() == ".jpg":
            for suffix in (".HEIC", ".heic", ".HEIF", ".heif"):
                source = str(PurePosixPath(path).with_suffix(suffix))
                if self._root.joinpath(*PurePosixPath(source).parts).is_file():
                    return self._jpeg_bytes(source)
        return self._resolve(path).read_bytes()

    def _jpeg_bytes(self, heic_rel: str) -> bytes:
        if heic_rel not in self._converted:
            import pillow_heif
            from PIL import Image

            pillow_heif.register_heif_opener()
            buf = io.BytesIO()
            with Image.open(self._resolve(heic_rel)) as img:
                img.convert("RGB").save(buf, "JPEG", quality=80)
            self._converted[heic_rel] = buf.getvalue()
        return self._converted[heic_rel]
