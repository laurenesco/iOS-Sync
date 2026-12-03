# 0001 — Device access (AFC vs WPD)

Status: **pending phone results**

Decision: not yet made. Run the T02 spike scripts per `spikes/RUNBOOK.md` with the real
phone, then record here:

- Which method (pymobiledevice3 AFC or Windows Portable Devices) returns byte-identical
  HEIC/HEVC originals in *Keep Originals* mode.
- What each method returns in *Automatic* mode, and how reliably that is detected.
- Any driver, Trust-prompt or locking problems seen.
- The chosen adapter for T11.
