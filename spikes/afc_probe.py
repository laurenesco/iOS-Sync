"""Spike: list DCIM and copy N files over AFC (pymobiledevice3), with SHA-256 and format detection.

Standalone, read-only toward the phone, not imported by the package.

    python spikes/afc_probe.py --count 20 --out <scratch-dir>
    python spikes/afc_probe.py --dry-run-folder <folder-with-DCIM> --count 5

pymobiledevice3 is imported lazily, so --dry-run-folder works without it installed.
Written to the pymobiledevice3 4.x/5.x AFC API; if a call differs in your version,
the traceback will say which one. Report that in the runbook results.
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import sys
from collections.abc import Iterator
from pathlib import Path

CHUNK = 1024 * 1024
FORBIDDEN_OUT = (
    "pictures\\iphone",
    "pictures\\from_iphone",
    "pictures/iphone",
    "pictures/from_iphone",
)


def detect_format(head: bytes) -> str:
    """Detect a media format from the first bytes of a file."""
    if head[:3] == b"\xff\xd8\xff":
        return "JPEG"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "PNG"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"):
            return "HEIC"
        if brand == b"qt  ":
            return "MOV"
        if brand in (b"mp41", b"mp42", b"isom", b"avc1", b"M4V "):
            return "MP4"
        return f"ISO-BMFF({brand.decode('latin-1')})"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "TIFF/DNG"
    if head[:5] == b"<?xml" or head[:6] == b"<plist":
        return "XML/AAE"
    return "UNKNOWN"


class FolderSource:
    """Dry-run source: a local folder shaped like a phone root (read-only)."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def list_files(self) -> Iterator[tuple[str, int]]:
        dcim = self.root / "DCIM"
        for p in sorted(dcim.rglob("*")):
            if p.is_file():
                yield p.relative_to(self.root).as_posix(), p.stat().st_size

    def read(self, path: str) -> Iterator[bytes]:
        with (self.root / path).open("rb") as f:
            while block := f.read(CHUNK):
                yield block


_LOOP = None


def _resolve(value):
    """Run awaitables on ONE persistent event loop.

    Newer pymobiledevice3 versions are async and tie the device connection to the loop that
    opened it, so a fresh asyncio.run() per call breaks with "Event loop is closed".
    """
    if inspect.isawaitable(value):
        import asyncio

        global _LOOP
        if _LOOP is None:
            _LOOP = asyncio.new_event_loop()
            asyncio.set_event_loop(_LOOP)
        return _LOOP.run_until_complete(value)
    return value


class AfcSource:
    """Real source: iPhone over USB via pymobiledevice3 AFC (read calls only)."""

    def __init__(self) -> None:
        from pymobiledevice3.lockdown import create_using_usbmux  # lazy
        from pymobiledevice3.services.afc import AfcService  # lazy

        self.lockdown = _resolve(create_using_usbmux())
        self.afc = AfcService(self.lockdown)
        print(f"Connected: {self.lockdown.display_name}  iOS {self.lockdown.product_version}")

    def list_files(self) -> Iterator[tuple[str, int]]:
        stack = ["DCIM"]
        while stack:
            d = stack.pop()
            for name in sorted(_resolve(self.afc.listdir(d))):
                if name in (".", ".."):
                    continue
                p = f"{d}/{name}"
                st = _resolve(self.afc.stat(p))
                if st.get("st_ifmt") == "S_IFDIR":
                    stack.append(p)
                else:
                    yield p, int(st["st_size"])

    def read(self, path: str) -> Iterator[bytes]:
        yield _resolve(self.afc.get_file_contents(path))


def probe(source, count: int, out: Path | None, list_only: bool) -> list[dict]:
    files = list(source.list_files())
    print(f"DCIM listing: {len(files)} files")
    ext_counts: dict[str, int] = {}
    for p, _ in files:
        ext = Path(p).suffix.lower() or "(none)"
        ext_counts[ext] = ext_counts.get(ext, 0) + 1
    print("Extensions:", ", ".join(f"{k}={v}" for k, v in sorted(ext_counts.items())))
    if list_only:
        return []
    rows = []
    # Spread samples across the listing so both photos and videos get covered.
    step = max(1, len(files) // max(1, count))
    for path, size in files[::step][:count]:
        h = hashlib.sha256()
        got = 0
        head = b""
        sink = None
        if out is not None:
            dest = out / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            sink = dest.open("wb")
        try:
            for block in source.read(path):
                if len(head) < 16:
                    head += block[: 16 - len(head)]
                h.update(block)
                got += len(block)
                if sink:
                    sink.write(block)
        finally:
            if sink:
                sink.close()
        fmt = detect_format(head)
        ext = Path(path).suffix.lstrip(".").upper()
        flag = "" if got == size else "  SIZE MISMATCH"
        if ext in ("HEIC", "JPG", "JPEG", "MOV", "MP4", "PNG") and fmt != "UNKNOWN":
            norm = {"JPG": "JPEG"}.get(ext, ext)
            if norm != fmt and not (norm == "MOV" and fmt == "MP4"):
                flag += "  EXT/FORMAT MISMATCH"
        row = {
            "path": path,
            "device_size": size,
            "bytes_received": got,
            "sha256": h.hexdigest(),
            "format": fmt,
            "flag": flag.strip(),
        }
        rows.append(row)
        print(
            f"{path}\n  device_size={size} received={got} sha256={row['sha256']} format={fmt}{flag}"
        )
    heic = sum(1 for r in rows if r["format"] == "HEIC")
    print(
        f"\nSummary: {len(rows)} sampled, {heic} HEIC, {sum(1 for r in rows if r['flag'])} flagged"
    )
    return rows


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
            source = AfcSource()
        except ImportError:
            print("pymobiledevice3 is not installed: pip install pymobiledevice3", file=sys.stderr)
            return 2
    rows = probe(source, args.count, args.out, args.list_only)
    if args.json:
        args.json.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
