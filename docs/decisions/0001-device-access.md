# 0001 — Device access (AFC vs WPD)

Status: **decided (provisional): AFC via pymobiledevice3**

## Decision

Use AFC through `pymobiledevice3` for the real device adapter (T11).

## Evidence (iPhone 13, iOS 18.5, transfer mode: Keep Originals)

- AFC lists the full `DCIM` tree with real device paths (`DCIM/120APPLE/IMG_0002.MP4`):
  20,431 files (10,072 HEIC, 8,098 MOV, 1,365 PNG, 738 JPG, 89 JPEG, 30 AAE, 18 WEBP, 16 MP4, 5 GIF).
- A 20-file sample spread across the listing: bytes received equalled device-reported size for
  every file, HEIC files really were HEIC, nothing flagged.
- Two sampled MOV files (`IMG_5982.MOV`, `IMG_0020.MOV`) were reported `UNKNOWN` by the spike's
  magic-byte check although sizes matched. The real gate must not treat an unrecognised MOV header
  as a failure by itself.
- WPD works as far as listing, but exposes virtual month folders (`202406_a`, `202406_b`, ...)
  instead of `DCIM/100APPLE/...`. The manifest, duplicate-name handling and Live Photo pairing
  need the real device paths, so WPD is a poor fit.

## Why not WPD

Wrong folder layout (above), fragile COM code, and no advantage once AFC proved it returns
original bytes. `spikes/wpd_probe.py` lists but is not finished and is not planned to be.

## Still open (revisit later)

- **Automatic mode not tested.** The phone is too full to risk changing the transfer setting.
  When there is free space, switch *Transfer to Mac or PC* to Automatic, rerun
  `spikes/afc_probe.py` into a fresh folder, and compare SHA-256 values for the same files against
  the Keep Originals run. Expectation: AFC is unaffected because it reads files directly, but this
  is unverified. Set the phone back to Keep Originals afterwards.
- Until then the quality gate (T07) is the safeguard: it halts on signs of conversion.

## Notes

- pymobiledevice3 is async in current versions. The adapter must run all calls on one persistent
  event loop; a new `asyncio.run()` per call breaks the connection ("Event loop is closed").
- The phone must be unlocked and trusted during runs.
