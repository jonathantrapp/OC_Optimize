# Tester guide: read-only diagnostics for your NVIDIA GPU

Thank you for helping. This guide collects a **read-only** report from your
card. Nothing in it changes clocks, voltages, power limits or fans. It is
stage R of the [validation program](validation-program.md); later stages
(which do write) are done only with a maintainer, never from this guide.

You need Windows 10 or 11 x64 and an NVIDIA GPU with a current driver. You
do not need Python or any developer tools. Desktop cards and laptop GPUs are
both welcome; say which one you have when you send the report.

## 1. Get the app

Download `oc-optimize-windows-x64.zip` and `SHA256SUMS` from the release
page, then check the download (PowerShell):

```powershell
(Get-FileHash .\oc-optimize-windows-x64.zip -Algorithm SHA256).Hash.ToLower()
```

The value must equal the line for the zip in `SHA256SUMS`. Unzip it anywhere,
for example `C:\Tools\OC Optimize`. See [install.md](install.md) for the
installer option.

## 2. Prepare the card

- Close MSI Afterburner, EVGA Precision and similar tools, or reset them to
  stock (no curve, no offsets, no profile applied at startup).
- Leave the PC idle: close games and video players.

## 3. Find your GPU's UUID

```powershell
nvidia-smi --query-gpu=name,uuid --format=csv,noheader
```

The UUID starts with `GPU-`. It is used to select the card. **It is not
written into the report.**

## 4. Run the checks

From the unzipped folder:

```powershell
.\oc-optimize.cmd doctor --json doctor.json
.\oc-optimize.cmd diagnostic-export --gpu GPU-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx --out diagnostics.json
```

Or in the desktop app (`OC Optimize.cmd`, or `oc-optimize\OC Optimize.exe`
started with `--gpu GPU-...`): **Diagnostics → Export…**.

The export takes about 10 seconds.

**Please make two exports, from two different boots** (for example today and
after the next restart). A card needs passing exports from two boots before
it can move on (stage R). Each export carries a `boot-…` reference: a one-way
hash, so it shows that two exports came from different boots without
recording when the PC started.

You can see what a maintainer will see before you send anything:

```powershell
.\oc-optimize.cmd compat-report diagnostics-1.json diagnostics-2.json
```

It checks six capability areas, each `pass`, `fail` or `missing`:

| Area | What it looks at |
|---|---|
| `vf_topology` | the stock voltage/frequency table: enough points, ordered, on your architecture's clock grid |
| `nvapi_controls` | clock offsets and voltage boost can be read and are at stock; the app's native files verified |
| `memory_domains` | memory type, vendor, size and memory clock reported |
| `effective_clock` | the *effective* clock (what the card really runs) and the target clock reported |
| `sensors` | temperature, power, power limit and voltage in every sample (hotspot is noted if absent) |
| `board_constraints` | a steady power limit, idle power below it, no emergency stop latched |

A `fail` in `nvapi_controls` usually means another tuning tool still has an
offset applied: reset it and export again. The report never makes a card
writable, whatever it says; it only tells the maintainers whether the card
is ready for the supervised stages.

## 5. Check what you are sending

Open `diagnostics.json` in a text editor. It contains:

- the app version and Windows version (no computer or user name);
- the card's name, chip, BIOS version, memory type, vendor and size, driver
  version and PCI device/subsystem IDs;
- a pseudonym `gpu-…` (a one-way hash of the UUID, so several reports from
  one card can be grouped);
- the support level the app assigns and why;
- the stock voltage/frequency table, current offsets and voltage boost;
- ten idle telemetry samples (temperatures, power, voltage, clocks);
- whether the app's emergency stop is latched.

It does not contain the GPU UUID, serial numbers, PCI bus location, your user
or computer name, or any file path. The app checks the finished file for your
UUID, user name, computer name and home folder and refuses to save it if any
appears. Please still read it before sending.

Do **not** send `doctor.json` as is: it contains file paths. Send only its
`native` block's `manifest_ok` and `interface_ok` values, or paste the lines
the command printed after removing paths.

## 6. Send it

Open a new issue with the **Card diagnostics report** form
(Issues → New issue). It asks for the card, desktop or laptop, board partner,
driver and app version. Attach `diagnostics.json` in the form.

## What happens next

A maintainer checks the report against stage R. A card that passes stays
**read-only** in the app. Moving beyond that requires supervised testing
with a special build (stages S1–S3 of the validation program) and a code
change; it never happens automatically and never from a setting.
