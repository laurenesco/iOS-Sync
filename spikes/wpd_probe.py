"""Spike: list DCIM and copy N files via Windows Portable Devices (comtypes), with SHA-256.

Standalone, read-only toward the phone, not imported by the package.

    python spikes/wpd_probe.py --count 20 --out <scratch-dir>
    python spikes/wpd_probe.py --dry-run-folder <folder-with-DCIM> --count 5

comtypes is imported lazily, so --dry-run-folder works without it installed.
The WPD code path is UNTESTED against a real phone (written blind); expect to
fix small COM details on first run and note them in the decision record.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterator
from pathlib import Path

from afc_probe import FORBIDDEN_OUT, FolderSource, probe  # sibling file in spikes/


class WpdSource:
    """Real source: iPhone as a WPD device ("Internal Storage" > DCIM). Read calls only."""

    def __init__(self) -> None:
        import comtypes.client  # lazy
        from comtypes import GUID

        self.cc = comtypes.client
        self.api = comtypes.client.GetModule("PortableDeviceApi.dll")
        self.types = comtypes.client.GetModule("PortableDeviceTypes.dll")
        self.GUID = GUID
        mgr = comtypes.client.CreateObject(
            "{0AF10CEC-2ECD-4B92-9581-34F6AE0637F3}", interface=self.api.IPortableDeviceManager
        )
        mgr.RefreshDeviceList()
        ids = self._device_ids(mgr)
        if not ids:
            raise RuntimeError("No portable device found. Unlock the phone and tap Trust.")
        self.device_id = ids[0]
        dev = comtypes.client.CreateObject(
            "{728A21C5-3D9E-48D7-9810-864848F0F404}", interface=self.api.IPortableDevice
        )
        values = comtypes.client.CreateObject(
            "{0C15D503-D017-47CE-9016-7B3F978721CC}", interface=self.api.IPortableDeviceValues
        )
        dev.Open(self.device_id, values)
        self.dev = dev
        self.content = dev.Content()
        self.props = self.content.Properties()
        print(f"Connected WPD device id (not logged further): {len(self.device_id)} chars")

    def _device_ids(self, mgr):
        import ctypes

        count = ctypes.c_ulong(0)
        mgr.GetDevices(None, ctypes.byref(count))
        if count.value == 0:
            return []
        arr = (ctypes.c_wchar_p * count.value)()
        mgr.GetDevices(arr, ctypes.byref(count))
        return list(arr)

    def _name_and_size(self, obj_id: str) -> tuple[str, int, bool]:
        # WPD_OBJECT_ORIGINAL_FILE_NAME {EF6B490D-5CD8-437A-AFFC-DA8B60EE4A3C},12
        # WPD_OBJECT_SIZE               {EF6B490D-5CD8-437A-AFFC-DA8B60EE4A3C},11
        # WPD_OBJECT_CONTENT_TYPE       {EF6B490D-5CD8-437A-AFFC-DA8B60EE4A3C},7
        guid = self.GUID("{EF6B490D-5CD8-437A-AFFC-DA8B60EE4A3C}")
        vals = self.props.GetValues(obj_id, None)

        def key(pid: int):
            k = self.types._tagpropertykey()  # noqa: SLF001
            k.fmtid, k.pid = guid, pid
            return k

        name = vals.GetStringValue(key(12))
        try:
            size = int(vals.GetUnsignedLargeIntegerValue(key(11)))
        except Exception:
            size = 0
        ctype = vals.GetGuidValue(key(7))
        is_folder = str(ctype).upper() in (
            "{27E2E392-A111-48E0-AB0C-E17705A05F85}",  # WPD_CONTENT_TYPE_FOLDER
            "{99ED0160-17FF-4C44-9D98-1D7A6F941921}",  # WPD_CONTENT_TYPE_FUNCTIONAL_OBJECT
        )
        return name, size, is_folder

    def _children(self, obj_id: str) -> Iterator[str]:
        enum = self.content.EnumObjects(0, obj_id, None)
        while True:
            ids, fetched = enum.Next(32)
            if not fetched:
                return
            yield from ids[:fetched]

    def list_files(self) -> Iterator[tuple[str, int]]:
        """Walk storage > DCIM only. Yields paths like DCIM/100APPLE/IMG_0001.HEIC."""
        self._ids: dict[str, str] = {}
        # Children of the device root are storage objects ("Internal Storage").
        stack = [("", child, True) for child in self._children("DEVICE")]
        while stack:
            prefix, oid, is_storage = stack.pop()
            for child in self._children(oid):
                name, size, is_folder = self._name_and_size(child)
                if is_storage and name != "DCIM":
                    continue  # only DCIM is ever read
                path = f"{prefix}/{name}" if prefix else name
                if is_folder:
                    stack.append((path, child, False))
                else:
                    self._ids[path] = child
                    yield path, size

    def read(self, path: str) -> Iterator[bytes]:
        # WPD_RESOURCE_DEFAULT {E81E79BE-34F0-41BF-B53F-F1A06AE87842},0
        res = self.content.Transfer()
        key = self.types._tagpropertykey()  # noqa: SLF001
        key.fmtid, key.pid = self.GUID("{E81E79BE-34F0-41BF-B53F-F1A06AE87842}"), 0
        stream, optimal = res.GetStream(self._ids[path], key, 0, 0)  # STGM_READ = 0
        while True:
            data, got = stream.RemoteRead(min(max(optimal, 65536), 1 << 20))
            if not got:
                return
            yield bytes(data[:got])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--count", type=int, default=20, help="files to copy and hash")
    ap.add_argument("--out", type=Path, help="scratch dir to save copies (optional)")
    ap.add_argument("--list-only", action="store_true", help="list DCIM, copy nothing")
    ap.add_argument(
        "--dry-run-folder", type=Path, help="use this folder (with DCIM/) instead of a phone"
    )
    ap.add_argument("--json", type=Path, help="write the result rows to this JSON file")
    args = ap.parse_args(argv)

    if args.out is not None and any(s in str(args.out.resolve()).lower() for s in FORBIDDEN_OUT):
        print("Refusing: --out must not be inside the photo archive folders.", file=sys.stderr)
        return 2
    if args.dry_run_folder is not None:
        if not (args.dry_run_folder / "DCIM").is_dir():
            print(f"No DCIM folder in {args.dry_run_folder}", file=sys.stderr)
            return 2
        source = FolderSource(args.dry_run_folder)
        print(f"DRY RUN against folder {args.dry_run_folder}")
    else:
        try:
            source = WpdSource()
        except ImportError:
            print("comtypes is not installed: pip install comtypes", file=sys.stderr)
            return 2
    rows = probe(source, args.count, args.out, args.list_only)
    if args.json:
        args.json.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
