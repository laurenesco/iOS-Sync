"""Real iPhone adapter over AFC (pymobiledevice3). Decision: docs/decisions/0001-device-access.md.

READ-ONLY by construction (CLAUDE.md rule 1). The only AFC calls used are ``listdir``, ``stat``,
``fopen(..., "r")``, ``fread``, ``fclose`` and ``aclose``. Nothing here deletes, writes, renames
or moves, and ``tests/test_real_device.py`` fails if a mutating AFC call name appears in this file.

pymobiledevice3 is async and ties the phone connection to the event loop that opened it, so all
calls run on ONE dedicated loop in a background thread. That also makes the adapter safe to call
from any thread, including inside a running web server.

The raw UDID is hashed for ``DeviceInfo`` and never logged or stored.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import threading
from collections.abc import Callable, Coroutine, Iterator
from datetime import UTC, datetime
from typing import Any, BinaryIO

from ios_sync.device.base import DeviceInfo
from ios_sync.types import DeviceFile

_READ_CHUNK = 1024 * 1024
_NOT_TRUSTED = {
    "NotTrustedError",
    "NotPairedError",
    "PairingError",
    "FatalPairingError",
    "UserDeniedPairingError",
    "PairingDialogResponsePendingError",
    "InvalidHostIDError",
}
_DISCONNECTED = {
    "NoDeviceConnectedError",
    "ConnectionFailedToUsbmuxdError",
    "ConnectionFailedError",
    "ConnectionTerminatedError",
    "BadDevError",
}


class DeviceError(RuntimeError):
    """The phone cannot be used right now. The message says what to do about it."""


class DeviceNotTrusted(DeviceError):
    pass


class DeviceLocked(DeviceError):
    pass


class DeviceDisconnected(DeviceError):
    pass


def translate_error(exc: BaseException) -> DeviceError:
    """Map a pymobiledevice3 (or OS) failure to a clear, actionable DeviceError.

    Matches on class name and message text, not imports, so it works for any library version.
    """
    name = type(exc).__name__
    low = str(exc).lower()
    if name == "PasswordRequiredError" or "passwordprotected" in low or "locked" in low:
        return DeviceLocked("The iPhone is locked. Unlock it and keep the screen awake.")
    if name in _NOT_TRUSTED or "trust" in low:
        return DeviceNotTrusted(
            "The iPhone does not trust this computer. Unlock it, tap Trust when asked, "
            "and enter the passcode."
        )
    if name in _DISCONNECTED or "no device" in low:
        return DeviceDisconnected(
            "No iPhone found. Check the cable, unlock the phone, and reconnect it."
        )
    return DeviceError(f"iPhone error ({name}): {exc}")


async def _usbmux_connect() -> tuple[Any, Any]:
    from pymobiledevice3.lockdown import create_using_usbmux  # lazy: only for a real phone
    from pymobiledevice3.services.afc import AfcService

    lockdown = await create_using_usbmux()
    return lockdown, AfcService(lockdown)


class _AfcReader(io.RawIOBase):
    """Sequential read-only stream over one AFC file handle."""

    def __init__(self, device: RealDevice, handle: int, path: str) -> None:
        super().__init__()
        self._device = device
        self._handle: int | None = handle
        self._path = path

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        if self._handle is None:
            raise ValueError("I/O operation on closed file")
        want = min(len(buffer), _READ_CHUNK)
        try:
            data = self._device._run(self._device._afc.fread(self._handle, want))
        except DeviceError as exc:
            raise OSError(f"read failed for {self._path}: {exc}") from exc
        n = len(data)
        buffer[:n] = data
        return n

    def close(self) -> None:
        if not self.closed and self._handle is not None:
            handle, self._handle = self._handle, None
            try:
                self._device._run(self._device._afc.fclose(handle))
            except Exception:  # noqa: BLE001 - closing must not mask the real error
                pass
        super().close()


class RealDevice:
    """Read-only view of the phone's DCIM folder. Implements the Device protocol."""

    def __init__(
        self,
        *,
        connect: Callable[[], Coroutine[Any, Any, tuple[Any, Any]]] = _usbmux_connect,
    ) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._loop.run_forever, name="ios-sync-afc", daemon=True
        )
        self._thread.start()
        self._closed = False
        try:
            self._lockdown, self._afc = self._run(connect())
        except BaseException:
            self.close()
            raise

    # -- Device protocol ---------------------------------------------------

    def info(self) -> DeviceInfo:
        udid = str(self._lockdown.udid)
        return DeviceInfo(
            name=str(self._lockdown.display_name),
            id_hash=hashlib.sha256(udid.encode()).hexdigest(),
            connected=not self._closed,
        )

    def list_files(self) -> Iterator[DeviceFile]:
        """DCIM only, deterministic order. Hidden entries (such as ``.MISC``) are skipped."""
        stack = ["DCIM"]
        while stack:
            folder = stack.pop()
            for name in sorted(self._run(self._afc.listdir(folder))):
                if name.startswith("."):
                    continue
                path = f"{folder}/{name}"
                st = self._run(self._afc.stat(path))
                kind = st.get("st_ifmt")
                if kind == "S_IFDIR":
                    stack.append(path)
                elif kind == "S_IFREG":
                    yield DeviceFile(path, int(st["st_size"]), _to_utc(st.get("st_mtime")))

    def open(self, path: str) -> BinaryIO:
        """Read-only stream. Raises OSError on failure, like a local file."""
        try:
            handle = self._run(self._afc.fopen(path, "r"))
        except DeviceError as exc:
            raise OSError(f"cannot open {path}: {exc}") from exc
        reader = _AfcReader(self, handle, path)
        return io.BufferedReader(reader, buffer_size=_READ_CHUNK)  # type: ignore[return-value]

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        afc = getattr(self, "_afc", None)
        if afc is not None and hasattr(afc, "aclose"):
            try:
                asyncio.run_coroutine_threadsafe(afc.aclose(), self._loop).result(timeout=10)
            except Exception:  # noqa: BLE001
                pass
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=10)
        if not self._loop.is_running():
            self._loop.close()

    def __enter__(self) -> RealDevice:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- internals ---------------------------------------------------------

    def _run(self, coro: Coroutine[Any, Any, Any]) -> Any:
        if self._closed:
            coro.close()
            raise DeviceDisconnected("The device connection is closed.")
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result()
        except DeviceError:
            raise
        except Exception as exc:
            raise translate_error(exc) from exc


def _to_utc(value: object) -> datetime | None:
    """AFC reports a naive datetime in this computer's local time; store timezone-aware UTC."""
    if not isinstance(value, datetime):
        return None
    return value.astimezone(UTC)
