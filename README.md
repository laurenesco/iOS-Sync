# ios-sync

A local tool for moving photos and videos off an iPhone onto a Windows laptop at full original quality, in verified chunks. Phone copies are cleared only after the laptop copies are proven safe.

**Status:** planning. See [PLAN.md](PLAN.md).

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
