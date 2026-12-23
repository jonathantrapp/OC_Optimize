# OC Optimize 0.2.0-alpha.2: release notes

Pre-release. Supervised hardware use only. Writes remain limited to one
validated board: RTX 3070 Founders Edition (GA104, PCI 10DE:2484 /
10DE:146B, Samsung GDDR6 8 GB) on NVIDIA driver 617.42, Windows 11 x64.
Every other recognised NVIDIA GPU is read-only, as before. See the
[hardware compatibility matrix](hardware-compatibility.md).

## If you use a profile made with an earlier version

Two whole-curve profiles from an earlier version, built with safety margins of
30 and 45 MHz, hung the display driver in real use on the reference RTX 3070
FE. Neither had completed the full validation plan. The 45 MHz one had first
run about 90 minutes of games without a problem. If a profile has ever hung or crashed your PC,
stop using it, whatever its tier says. Profiles validated by 0.2.0-alpha.1 or
earlier never ran the new load drops; validate them again.

**This version does not detect that hang.** On 2026-12-23 both curves were run
through the new load drops on the same card, and both passed (see below). What
triggers the hang is not known.

## Changed

### Validation and profiles
- **Default V/F safety margin: 75 MHz instead of 30.** This is a more careful
  choice, not a measured safe margin. `--margin-mhz` and the Advanced view
  still accept 0 to 300 MHz.
- Whole-curve validation adds 20 sudden load drops: mixed 10 s, a new `light`
  load 20 s, idle 5 s. The light load keeps the card near the top of its curve
  at low power. If it never got there, `daily-candidate` is withheld.
- The app and the documentation say that a pass does not rule out hangs in
  games.

### Desktop app
- An interrupted V/F scan can be resumed from **Optimize** with its original
  settings; finished probes are not repeated.
- A validation stopped by a limit or a tool problem is shown as "Stopped
  early", not "Failed validation".
- A safety check that did not pass names the step, the reason and what to try,
  including the "CUDA - Force P2 State" setting. Other failed jobs show the
  backend's reason.

### Compatibility reports (read-only)
- `compat-report` assesses sanitized diagnostic exports from other cards. It
  never enables writes, and no new card is supported for tuning.
- `diagnostic-export` adds a one-way boot reference, so exports from two boots
  can be told apart.

## Fixed

- **A crashed profile could look tested.** The "Test stability" step was marked
  done after any recorded validation, including one that reset the driver.
- The Optimize page raised an error when a journal had no results yet, as after
  a first safety check.
- Resume was refused when a scan's minimum voltage was given as `700` in one
  run and `700.0` in the other, and the message named the wrong settings.
- The first clock reading of a workload could be compared with the wrong
  voltage and abort a valid trial ("ran above the applied V/F curve").
- After a hung workload was stopped on Windows, a child process could keep its
  log open, and the resulting file error replaced the trial's real outcome. The
  whole process tree is now ended and confirmed.

## For maintainers
- Pushing a tag no longer builds or uploads a release. CI builds a candidate
  with `provenance.json`; a separate, manually started workflow publishes
  exactly the approved bytes as a draft ([release process](release-process.md)).

## Physical evidence

One RTX 3070 FE, driver 617.42, owner at the PC, 2026-12-23. These runs used
**development code from this release cycle, not the release build**:

| Check | Result |
|---|---|
| Integration gate (hotspot stop 95 °C, GPU fan at 100 %) | Passed |
| Curve with a 45 MHz margin and +1000 MHz memory, shortened validation with 20 load drops, fan at 100 % | Passed, no driver reset |
| Curve with a 30 MHz margin and +1000 MHz memory, 20 load drops, then 40 quick load switches, normal fan curve | Passed, no driver reset, although this curve had hung in a game |
| The same curve under the full-load Vulkan step, normal fan curve | Stopped by the 95 °C hotspot limit after about 7 s; stock verified |

Not tested on a physical card: the 75 MHz default margin, resuming a scan from
the app, and the full-length validation plan. They are covered by simulated or
emulated tests only. Physical checks of the release build itself, if any, are
listed in `VERIFICATION.md` for that zip.

## Upgrading
- Run the safety check (integration gate) again: gates are bound to the app
  version. Profiles and journals in `local\` are kept.
- A V/F scan interrupted in an earlier version cannot be resumed in this one.

## Known limitations
- The cause of the driver hangs above is unknown, and validation has not caught
  them. Your own games remain the deciding test.
- Tuning evidence exists for one RTX 3070 FE on one driver. Support for other
  NVIDIA GPUs is read-only and tested against synthetic data only.
- Hardware writes need an elevated process (Run as administrator).
- "CUDA - Force P2 State" must be Off for the gate and memory work. OC Optimize
  detects the setting but does not change it.
- Cooling matters: with its normal fan curve, the reference card reaches the
  hotspot stop under full Vulkan load.
- The app has no setting for the temperature stops; it uses 78 °C core and
  93 °C hotspot. The CLI accepts up to 80 °C and 95 °C.
- Memory scans cannot be resumed from the app, only from the CLI.
- Executables are not code-signed (SmartScreen warning), and the build is
  pinned but not bit-for-bit reproducible.

## Verification
Results for a specific build are recorded in `VERIFICATION.md`, tied to the
commit and the zip's SHA-256. A build whose hash differs is unverified. Check
your download against `SHA256SUMS`.
