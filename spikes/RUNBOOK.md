# T02 runbook: device access spike

Goal: find out which method reads the original bytes off the iPhone, and what each one
returns when the phone is set to *Keep Originals* versus *Automatic*. Both scripts are
read-only toward the phone. They never delete, write or move anything on it.

## 0. Setup

1. Install iTunes or Apple Devices from the Microsoft Store (provides the Apple Mobile
   Device driver). Connect the phone by cable, unlock it, tap **Trust** and enter the
   passcode.
2. From the repo root, in a venv: `pip install pymobiledevice3 comtypes`
   (these are spike-only and are not project dependencies).
3. Pick a scratch folder for copies that is NOT inside `Pictures\iPhone` or
   `Pictures\from_iphone` (the scripts refuse those), for example `C:\Users\laesc\Desktop\tmp`.
4. Keep the phone unlocked and awake for the whole run.

## 1. Check the scripts work without a phone (optional)

    python spikes/afc_probe.py --dry-run-folder <folder containing DCIM> --count 5
    python spikes/wpd_probe.py --dry-run-folder <folder containing DCIM> --count 5

## 2. Run with the phone in Keep Originals mode

On the phone: Settings > Photos > bottom of the screen > **Transfer to Mac or PC** >
**Keep Originals**. Reconnect the cable, unlock, Trust if asked.

    python spikes/afc_probe.py --count 20 --out C:\Users\laesc\Desktop\tmp\afc --json C:\Users\laesc\Desktop\tmp\afc.json
    python spikes/wpd_probe.py --count 20 --out C:\Users\laesc\Desktop\tmp\wpd --json C:\Users\laesc\Desktop\tmp\wpd.json

Use `--list-only` first if you only want the DCIM listing and extension counts.

## 3. Run with the phone in Automatic mode

Same setting, choose **Automatic**. Disconnect and reconnect the cable, then repeat step 2
with a different scratch folder (for example `C:\Temp\spike-auto`).

    python spikes/afc_probe.py --count 20 --out C:\Users\laesc\Desktop\tmp\afc-auto --json C:\Users\laesc\Desktop\tmp\afc-auto.json

**Afterwards set the phone back to Keep Originals.**

## 4. What to look at

Per file the scripts print: path, device-reported size, bytes received, SHA-256 and the
detected format (from magic bytes). Flags `SIZE MISMATCH` and `EXT/FORMAT MISMATCH` mean
trouble. The summary line counts HEIC files.

Compare across runs:

- Same files: is the SHA-256 identical between AFC and WPD? Between two runs of the same method?
- Keep Originals: HEIC photos and HEVC .MOV, sizes match. This is the target.
- Automatic: do JPEG files appear in place of HEIC, or do sizes or formats differ? Is it
  visible in the listing (zero HEIC) or only per file?
- Did either method fail on locked phone, Trust prompt, large videos or many files?

## 5. Report back

Paste the console output of all four runs (privacy: it contains filenames but no device
IDs; skim before sharing) plus any error text. Then the decision goes into
`docs/decisions/0001-device-access.md`.

## Known caveats

- `wpd_probe.py` was written without hardware access and uses raw COM calls; the first
  real run may need small fixes.
- `afc_probe.py` targets the pymobiledevice3 AFC service API; if a call name differs in
  your installed version the traceback will show which one.
- These scripts are spikes and are not part of the `ios_sync` package.
