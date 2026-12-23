# OC Optimize

OC Optimize characterizes and tunes an NVIDIA GPU's voltage/frequency (V/F) curve and memory clock under supervision, built on a guarded build of [NVOC v0.3.1-alpha.1](https://github.com/Skyworks-Neo/nvoc/tree/v0.3.1-alpha.1). The target is a Windows 11 x64 RTX 3070 Founders Edition (GA104, Samsung 8 GB GDDR6) on NVIDIA driver 617.42.

> **Status (0.2.0-alpha.2, pre-release).** OC Optimize has a Windows desktop app and a portable build that needs no Python. This version fixes a crashed profile being shown as tested, resumes interrupted scans and uses a larger default safety margin. **It does not detect every unstable profile:** two curves that hung the driver in real use passed its tests ([0.2.0-alpha.2 notes](docs/RELEASE_NOTES_0.2.0-alpha.2.md)). Writes are possible on **one exact board**: an RTX 3070 Founders Edition on driver 617.42, supervised, after the integration gate passes on that card. Every other recognised NVIDIA GPU is **read-only** (monitoring, curve view, history, diagnostics). That is not universal NVIDIA support; see the [hardware compatibility matrix](docs/hardware-compatibility.md). Physical checks of this build, if any, are listed in its `VERIFICATION.md`. On 2026-12-08 the previous release, 0.2.0-alpha.1 (RC#6, commit `32b667f`, zip SHA-256 `1402508d…`) passed a supervised physical validation on one RTX 3070 FE (driver 617.42): the integration gate, ordinary Stop and rollback tests, and the desktop app's safety check with a Stop and a full run. The deliberate controller-kill test was **not** run. Tuning evidence (V/F and VRAM scans, game holds) exists for that one card only ([0.2.0-alpha.1 notes](docs/RELEASE_NOTES_0.2.0-alpha.1.md), [alpha.7 notes](docs/RELEASE_NOTES_alpha7.md)). Other GPU configurations have synthetic (simulated or emulated) evidence only. No software can guarantee that an overclock is stable or prevent every driver or system crash. Results from a GPU are labelled `HARDWARE_MEASURED`; from the test-only emulator, `EMULATED`; from the simulator, `SIMULATED`.

![Monitor page in a simulated session](docs/screenshots/01-monitor.png)

## Why it exists

Manual overclocking means guessing an offset, running a benchmark and hoping. OC Optimize measures instead: it tests the card one voltage step at a time under hard limits, records every trial, and builds profiles from what passed. Every write is bounded, journaled and rolled back to stock unless you keep the result. The goal is a repeatable, auditable tune for one card, not a one-click overclock for every card.

## How it fits together

```mermaid
flowchart LR
  GUI["Desktop app<br/>(PySide6, never writes)"] -- "job spec, stop line" --> Host["Job host<br/>(separate process)"]
  CLI["CLI<br/>oc-optimize.exe"] --> Backend
  Host --> Backend["Backend: gate, authorization,<br/>arbitration, journal, rollback"]
  Backend -- "bounded commands" --> NVOC["Guarded NVOC<br/>(native, NVAPI)"]
  Backend -- "heartbeat" --> WD["Watchdog process<br/>(own NVOC + journal)"]
  WD -- "rollback on timeout or limit" --> NVOC
  NVOC --> GPU[("NVIDIA GPU")]
  Backend --> Journal[("SQLite journal")]
  WD --> Journal
```

Details: [architecture](docs/architecture.md).

## Is it safe to try?

Plain answers for a first look:

- **Will it change my card?** Only if it is an RTX 3070 Founders Edition on driver 617.42, you run the app as administrator, and the safety check passes on your PC. Every other NVIDIA card gets monitoring only: live clocks, voltage, power and temperatures. Nothing is written.
- **What if it gets too hot?** Every test has hard stops: 78 °C core, 93 °C hotspot, the factory power limit and a voltage ceiling. When a stop trips, the test ends and the card goes back to stock settings.
- **What if I want out?** Press **Stop** (Ctrl+.) at any time, or close the app. It finishes the step it is on, puts the card back on stock settings and checks the readback.
- **What if the PC crashes or loses power mid-test?** A separate watchdog process rolls the card back if the app stops responding. Any test that did not finish is recorded, and no new test can start until **Diagnostics → Recover…** has restored stock and confirmed it.
- **Does it apply anything at boot?** No. A tuned profile is applied only when you choose to.
- **The safety check failed. Now what?** The Optimize page says which step stopped, why, and what to try. The most common cause is heat: on the developer's own card, the stock check only passed with the fans at 100 %.
- **Fine print.** This is alpha software, provided as is under the [Apache 2.0 license](LICENSE). Changing clocks and voltages is at your own risk. Check the download against `SHA256SUMS` before you run it.

Have a different NVIDIA card? A read-only diagnostic report helps us add it: see the [tester guide](docs/tester-guide.md).

## Desktop app (Windows)

Download `oc-optimize-windows-x64.zip` from a release, verify it against `SHA256SUMS`, unzip, and start `OC Optimize.cmd` ([install guide](docs/install.md)). It opens in a simulated session that touches no GPU. Start `oc-optimize\OC Optimize.exe --gpu <UUID>` to watch a real card read-only.

| Page | What it shows or does |
|---|---|
| Monitor | Live telemetry at 2 Hz: clocks, voltage, power, temperatures, limiter, safety envelope |
| History | Journaled trials with their telemetry and raw records |
| Benchmarks | Imported benchmark results, scoped by GPU, power limit and session |
| Optimize | The supervised campaign: gate → V/F scan → VRAM scan → validation, guided or advanced |
| Curve | The V/F curve: stock, current and profile curves, with a draft editor |
| Profiles | Built profiles, their tier and stability evidence |
| Stability | Validation and game-hold evidence for profiles |
| Diagnostics | Safety state, recovery, doctor, watchdog self-test, [diagnostic export](docs/tester-guide.md), events |

The app runs every hardware command through the unchanged backend in a separate job host: same gate, authorization, watchdog, arbitration, journal and rollback as the CLI. Stopping a job (Ctrl+.), closing the window or the app crashing all lead to a verified return to stock. Screenshots of every page: [docs/screenshots](docs/screenshots/).

## What it does on hardware

| Stage | Command | Writes |
|---|---|---|
| Installation check | `doctor` | none |
| Stock readback | `hardware-check` | none |
| Sanitized diagnostics for testers | `diagnostic-export` | none |
| **Integration test (gate)** | `hardware-integration-test --supervised` | small negative offsets, one ~800 mV lock, watchdog and recovery drills |
| Runtime and trial estimate | `estimate` | none |
| Per-voltage V/F characterization | `hardware-vf-scan --supervised` | one point offset plus a voltage lock on that point |
| VRAM characterization | `hardware-vram-scan --supervised --memory-max-mhz N` | P0 memory offset, up to N |
| Daily-use validation of a profile | `hardware-validate-profile --supervised --profile F` | the whole profile curve, with no lock |
| Interrupted-trial recovery | `hardware-recover --supervised` | zeros only |
| Reports | `hardware-report`, `dashboard` | none |

- Experimental writes stay disabled until `hardware-integration-test` passes. A pass only counts for the same GPU UUID, driver version and native binaries (SHA-256), and only for 30 days.
- Voltage bins come from the installed driver's V/F table. Each tested bin is locked with `set-gpc-volt-lock`. Every trial verifies the measured voltage and the effective clock against the target.
- Locks never go above the stock loaded peak voltage measured during the integration test. Voltage boost stays at 0 %. The power limit must read back at the factory 220 W. Temperature limits default to 78 °C core and 93 °C hotspot. The patched NVOC refuses every power, thermal, boost, overvolt, kernel and firmware command.
- An independent watchdog process (its own NVOC connection and journal handle) rolls the card back to stock if the controller stops heartbeating, the deadline passes, telemetry becomes invalid or a limit is crossed. It first latches a per-GPU emergency stop: every native write takes a per-GPU interprocess write lock and re-checks the latch, so no experimental write can follow a watchdog rollback. Only `hardware-recover` clears it. `self-test` checks this without a GPU.
- Failures are classified. An unstable candidate or a recovered driver reset is followed by verified stock rollback and a clean stock baseline before testing continues. Invalid telemetry, failed readback and unverifiable rollback stop the campaign. Anything unverified is left `pending` until `hardware-recover` succeeds.
- Profiles are data files (`.json` plus an NVOC curve `.csv`). They are never applied at startup, and there is no persistent-apply command. Tiers: `screening` → `extended` (multi-workload confirmation at the locked voltage) → `daily-candidate` (whole curve passed CUDA, Vulkan, mixed, sudden load drops, VRAM and a heat soak). A `daily-candidate` can still hang in a game: on the RTX 3070 FE, a curve that had hung the driver in a game passed the load drops (see [Windows validation](docs/windows-validation.md)).
- The app never changes TDR settings and never deliberately triggers a crash.

## Install (Windows)

See [docs/install.md](docs/install.md): portable zip, or the per-user installer `scripts\install.ps1` (hash, manifest and interface checks; Start Menu shortcut; no administrator rights). The native bundle includes `nvoc-cli.exe`, the CUDA+Vulkan stressor, the NVRTC runtime DLLs and a hash manifest.

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -Version <release-tag>   # or -Archive <zip> -Sha256 <hash>
oc-optimize.cmd doctor
```

To build it yourself, see [docs/release-process.md](docs/release-process.md): `scriptsuild-native.ps1` builds the patched NVOC tools (pinned toolchain, verified upstream commit, `patches/nvoc-guarded-interface.patch`, hash-pinned NVRTC), and `packaginguild-windows.ps1` freezes the app and assembles the zip. CI builds the same bundle on `windows-latest`.

## Simulator, benchmark and dashboard (any OS)

Python 3.11+ standard library only (the desktop app additionally needs PySide6: `python -m oc_optimize_gui`).

```text
python -m oc_optimize simulate
python -m oc_optimize report --out out
python -m oc_optimize benchmark --out out/benchmark      # GP vs random / grid / adaptive, measured
python -m oc_optimize estimate --voltage-points 8 --memory-max-mhz 1000
python -m oc_optimize dashboard                           # http://127.0.0.1:3000/
python -m unittest discover -s tests -v
```

The benchmark compares search strategies on synthetic silicon families, seeds and noise levels. It reports measured regret, experiments to reach the optimum, the share of unstable experiments, Pareto hypervolume and noise robustness. In the default configuration, adaptive bracketing (the method the hardware V/F scan uses) had the lowest performance regret. The Gaussian process ran the fewest unstable experiments. Run it yourself rather than relying on this summary.

## Benchmark evidence

```text
python -m oc_optimize import-history C:/benchmarks/steel-nomad.csv
python -m oc_optimize import-3dmark result.xml --configuration cap-900mV --benchmark "Steel Nomad"
```

3DMark XML imports are stored as `hardware-measured` history with the file's SHA-256. The 3DMark export schema isn't published. The importer takes a numeric element whose tag contains "score", and when there is more than one it requires `--score-tag`.

[Hardware compatibility](docs/hardware-compatibility.md) · [Install](docs/install.md) · [Troubleshooting](docs/troubleshooting.md) · [Supervised Windows validation](docs/windows-validation.md) · [Architecture, units and data formats](docs/architecture.md) · [Validation program for other GPUs](docs/validation-program.md) · [Tester guide](docs/tester-guide.md) · [Release process](docs/release-process.md) · [Privacy checks](docs/privacy-checks.md) · [NVOC source audit and patch](docs/upstream-audit.md)
