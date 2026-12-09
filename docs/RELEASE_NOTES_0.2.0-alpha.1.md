# OC Optimize 0.2.0-alpha.1: release notes

Pre-release. Supervised hardware use only. Writes remain limited to one
validated board: RTX 3070 Founders Edition (GA104, PCI 10DE:2484 /
10DE:146B, Samsung GDDR6 8 GB) on NVIDIA driver 617.42, Windows 11 x64.
Every other recognised NVIDIA GPU is read-only. See the
[hardware compatibility matrix](hardware-compatibility.md).

## Physical validation (2026-12-08)

The published build (commit `32b667f`, zip SHA-256 `1402508d…`) was validated on one
RTX 3070 FE, driver 617.42, with the owner at the PC. The only writes were underclocks
(the gate's own small offsets and a −30 MHz trial); nothing raised clocks, voltage or power.

| Check | Result |
|---|---|
| Integration gate, fan on automatic | Stopped by the hotspot stop during the **stock** Vulkan reference. The watchdog verified stock; `hardware-recover` cleared the latch |
| Integration gate (CLI, hotspot stop raised to 95 °C with `--hotspot-c`), GPU fan at 100 % | **Passed** (hotspot peak 92.2 °C, 219 W) |
| Stop during a workload | Passed: exit 130, trial rolled back, stock verified |
| Stop near the rollback (3 tries) | All passed: exit 130, rollback verified. The logs do not prove a stop landed inside the rollback itself |
| Desktop app: safety check with a Stop, then a full run | Passed; a Stop during the final rollback let the rollback finish, as designed |
| Final state | Stock, idle, no emergency-stop latch, no pending trials |
| Deliberate controller kill mid-trial | **Not run** on this build (covered by emulator tests only) |

Limits of this evidence:
- One card, one driver. Tuning evidence (V/F and VRAM scans, profile validation, game holds)
  exists only for this RTX 3070 FE ([alpha.7 notes](RELEASE_NOTES_alpha7.md) and later runs).
  Other GPU configurations have synthetic (simulated or emulated) evidence only.
- **Cooling matters.** On this card the stock Vulkan reference reaches 92–95 °C hotspot; the gate
  passed only with the GPU fan at 100 %. Expect the hotspot stop on warm or dusty cards.
- **PCIe slot current.** At the stock 220 W limit this card drew up to about 6.0 A through the
  slot's 12 V pins (specification 5.5 A); a 240 W test reached about 6.6 A. OC Optimize never
  raises the power limit; the observation is why it should stay at stock.
- No software can guarantee that an overclock is stable or prevent every driver reset or system
  crash. Profiles are evidence that a card passed specific tests, not a guarantee.

## New

### Desktop app (Windows)
- PySide6 app over the unchanged backend: Monitor, History, Benchmarks,
  Optimize (guided and advanced), Curve, Profiles, Stability, Diagnostics.
- Every hardware command runs in a separate job host through the same
  backend code as the CLI. Stop (Ctrl+.), closing the window or the GUI
  crashing all lead to the backend's verified return to stock.
- Provenance on every number and chart (`SIMULATED`, `EMULATED`,
  `HARDWARE_MEASURED`); safety state (support level, gate, emergency stop,
  job) always visible in the device bar.
- Starts in a simulated session that cannot reach a GPU. `--gpu <UUID>`
  watches a real card read-only; writes need a validated card and the gate.

### Portable Windows x64 build
- `OC Optimize.exe` (windowed), `oc-optimize-host.exe` (job host) and
  `oc-optimize.exe` (CLI) share one runtime. No Python, Qt or developer tools
  needed. Icon and version resources on all three.
- Third-party license texts and notices in `licenses\` (Python, Qt and
  PySide6 under LGPL-3.0, PyInstaller, NVOC, NVRTC).
- `scripts\install.ps1` adds a Start Menu shortcut (no admin rights).

### Multi-GPU groundwork (read-only)
- Capability model (`devices.py`): `validated`, `read-only` or `unsupported`
  from the card's identity; only `validated` may write, and writes still need
  the gate. Pascal to Blackwell are recognised read-only.
- `diagnostic-export` (CLI and Diagnostics → Export…): a sanitized,
  read-only report of a card for the [validation program](validation-program.md).
  Allowlisted fields only; the GPU UUID is replaced by a one-way pseudonym;
  the export is refused if it would contain the UUID, user name, computer
  name or home folder. [Tester guide](tester-guide.md).

### Privacy and supply chain
- Pre-commit hook, CI workflow and release gate for secrets and personal
  data (`tools/privacy_check.py`, Gitleaks); GitHub Actions pinned to commit
  SHAs; build tools pinned (`packaging/requirements-build.txt`).

## Fixes found while preparing this release

### Stop requests during rollback (safety)
A Stop from the GUI could latch the emergency stop with
`rollback unverified: KeyboardInterrupt`, leaving a pending trial that needed
Recover, although the GPU was at stock. A seeded stop harness (GUI launch
flags, 16 random stop times) reproduced it in 4 of 16 runs on the previous
code and 0 of 16 after the fix, source and frozen job host. Three causes:
- NVOC was terminated when a stop arrived while it ran (possibly mid driver
  write). A stop now waits for the running command, still bounded by the
  8 s watchdog timeout, and takes effect after it.
- A stop during the post-trial rollback abandoned the rollback. The rollback
  now completes and verifies stock first; a second stop still latches the
  emergency stop, as before.
- The trial was then left pending with the watchdog armed. It is now
  disarmed and the trial journaled before the stop takes effect.
The final rollback of every supervised command follows the same rule.
`tests/test_stop_points.py` stops the backend at each lifecycle point.

### Found in the first supervised physical attempt (2026-12-08)
The release candidate was taken to the reference RTX 3070 FE. Three integration-gate attempts
did not pass, and none of them wrote a non-stock value that stayed on the card:
- **Administrator rights.** NVAPI refuses clock writes from a process that is not elevated
  (`NVAPI_INVALID_USER_PRIVILEGE`), including the watchdog's restore writes. The gate ran its
  stock references and failed at the first write. Hardware-writing commands and the GUI's jobs
  now check for elevation before any workload and stop with an actionable message. Read-only
  commands and emulated jobs need no elevation; OC Optimize never elevates itself.
- **CUDA - Force P2 State.** With this driver profile setting On, the memory workloads never
  reached P0, so the gate could not check memory offsets. The gate now runs its VRAM reference
  first and stops before any write with a message naming the setting. OC Optimize never changes
  driver settings. Evidence: one GA104 card, driver 617.42.
- **Hotspot at stock.** A stock reference reached the 93 °C default hotspot stop. The stop
  worked as designed: it latched, and `hardware-recover` cleared it. The default is unchanged.
  `--hotspot-c` accepts up to 95 °C for operators who accept that margin; see
  [troubleshooting](troubleshooting.md).

### Other
- V/F and VRAM scans print each trial's outcome with its reason (for example why a point was
  inconclusive) and a summary per voltage bin.
- After a failed candidate, the stock re-check uses a 15 s hang grace instead of 45 s, so a hung
  stressor no longer costs two full grace periods.
- An unreadable journal stops with a message saying that nothing was written and what to do;
  the file is left unchanged.
- The GUI's "Trial left pending" banner no longer disappears while a job runs if the trial was
  pending before that job started.
- A supervised command whose last trial tripped the hardware watchdog (for
  example the 78 °C thermal stop) journaled every trial, verified stock and
  then **exited successfully with the emergency stop latched** and no
  message; the GUI's status bar showed the latch, the command line did not.
  The command now fails with "Emergency stop latched during this command".
  Found with the frozen job host and an injected thermal fault.
- Desktop app memory grew about 10 MB an hour on a live page: the
  status-bar memory meter built a new ctypes type on every update (found by a
  3-hour soak). The types are built once now.
- `scripts\uninstall.ps1`: removes exactly what `install.ps1` recorded
  (files, shortcut, PATH entry) and keeps `local\` unless `-RemoveData`;
  refuses a folder without an install record or a running installation.
- Documentation renders (`--render`) no longer open the installed app's
  journal and profiles, which could put the local user's hardware history
  into screenshots.
- `privacy_check --archive` reports PyInstaller archive entries or PYZ
  modules it cannot read instead of passing them.
- `build-windows.ps1` builds from a `git archive` export (it passed
  PyInstaller an empty `SOURCE_DATE_EPOCH`).
- GUI jobs stop when the GUI goes away (end of file on the host's stdin),
  not only on an explicit stop; all output is delivered before "finished";
  closing the window waits for the rollback.
- Job host: after a stop, the frozen build could not start NVOC for the
  final rollback (stale Win32 standard-input handle, WinError 6); the
  emergency stop latched. The host now sets the handle explicitly.
- Job host output is UTF-8 (the GUI showed "°C" as a replacement character).
- A stop that arrives while the backend is still starting exits cleanly (130).
- Emulator tests: sample counts that held under CPU load (memtest and VRAM
  screens), without changing any backend check.

## Upgrading from 0.1.0-alpha.7
- Re-run the integration gate before any write: gates are bound to the app
  version. Profiles and journals are kept (`local\`).
- The native bundle is unchanged (interface `oc-optimize-nvoc/3 4c05f97`).

## Known limitations
- Physical evidence is from one RTX 3070 FE on driver 617.42 (see above). The
  deliberate controller-kill test was not run on this build.
- Hardware writes need an elevated process (Run as administrator).
- CUDA - Force P2 State must be Off for the gate and the VRAM scan. OC
  Optimize detects it but does not change it.
- The GUI has no setting for the temperature stops; GUI jobs use the
  defaults (78 °C core, 93 °C hotspot). The CLI accepts `--core-c` up to
  80 °C and `--hotspot-c` up to 95 °C.
- Other NVIDIA GPUs are read-only, and that read-only support has been
  exercised only against synthetic fixtures (simulated boards and
  classification tests), never on those cards.
- Executables are not code-signed (SmartScreen warning).
- The build is pinned but not bit-for-bit reproducible ([release process](release-process.md)).
- Board-power checks are per 0.5 s sample (a single 220.07 W sample on a
  220 W limit stops a hold); unchanged from alpha.7.
- Game stability cannot be proven by the built-in validation plan; game
  holds remain the deciding evidence.

## Measurements (portable build, simulated session)

Windows 11, 20-thread desktop CPU, portable bundle unpacked to a folder with
no Python on PATH, GUI with a fresh work folder. One machine, one run; treat as
indicative.

| Measure | Result |
|---|---|
| Start to main window | 1.5 s first launch after unpacking, then 0.9 s and 0.5 s |
| CPU, Monitor page live (2 Hz) | 1.5 % of one core (0.08 % of the machine) |
| CPU, minimized | 0.03 % of one core |
| Memory, Monitor page live | 102 MB working set, 58 MB private; peak working set 106 MB |
| Private memory over time, Monitor page live | Grew about 10 MB an hour before the memory-meter fix (see Other); the fixed build's soak is in `VERIFICATION.md` |
| Bundle | 93 files, 175 MB unpacked (app 67 MB, native tools 108 MB) |

## Verification
Results for a specific build are recorded in `VERIFICATION.md`, published next
to the zip and `SHA256SUMS`, and tied to the commit and the zip's SHA-256. A
build with no `VERIFICATION.md`, or one whose hash differs, is unverified. The
checks for every candidate:

- `python -m unittest discover -s tests` on the release commit.
- The zip unpacked to a folder with no Python on PATH: `doctor` (manifest and
  interface), `self-test`, `simulate`, `estimate`, every GUI page rendered.
- The frozen job host driven like the GUI drives it: emulated gate, stop,
  closed GUI (stdin end), thermal limit, kill, interrupted gate cannot
  authorize, diagnostic export.
- `tools/privacy_check.py --archive` (reads the PyInstaller archives) and
  Gitleaks on the unpacked zip.
- Install and uninstall into a scratch folder with `scripts/install.ps1` and
  `scripts/uninstall.ps1`.

None of these automated checks involves a physical GPU; the supervised physical
validation is recorded above.
