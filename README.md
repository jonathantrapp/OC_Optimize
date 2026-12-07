# OC Optimize

OC Optimize characterizes and tunes an NVIDIA GPU's voltage/frequency (V/F) curve and memory clock under supervision, built on a guarded build of [NVOC v0.3.1-alpha.1](https://github.com/Skyworks-Neo/nvoc/tree/v0.3.1-alpha.1). The target is a Windows 11 x64 RTX 3070 Founders Edition (GA104, Samsung 8 GB GDDR6) on NVIDIA driver 617.42.

> **Status (alpha.7).** The hardware paths are tested end to end against a test-only GPU emulator, with fault injection. Alpha.7 is also the first version run on the physical target card: one RTX 3070 FE on driver 617.42, under supervision. See [docs/RELEASE_NOTES_alpha7.md](docs/RELEASE_NOTES_alpha7.md) for what was measured, including a profile that passed compute validation but crashed in games. On any other setup, treat your first run as integration validation and follow the [supervised Windows procedure](docs/windows-validation.md). Results from a GPU are labelled `HARDWARE_MEASURED`; results from the test-only GPU emulator are labelled `EMULATED`; simulator output is labelled `SIMULATED`.

## What it does on hardware

| Stage | Command | Writes |
|---|---|---|
| Installation check | `doctor` | none |
| Stock readback | `hardware-check` | none |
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
- Profiles are data files (`.json` plus an NVOC curve `.csv`). They are never applied at startup, and there is no persistent-apply command. Tiers: `screening` → `extended` (multi-workload confirmation at the locked voltage) → `daily-candidate` (whole curve passed CUDA, Vulkan, mixed, load transitions, VRAM and a heat soak).
- The app never changes TDR settings and never deliberately triggers a crash.

## Install (Windows)

Download a release and verify it, with no toolchain needed. The native bundle includes `nvoc-cli.exe`, the CUDA+Vulkan stressor, the NVRTC runtime DLLs and a hash manifest.

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -Version <release-tag>   # or -Archive <zip> -Sha256 <hash>
oc-optimize.cmd doctor
```

To build it yourself, run `scripts\build-native.ps1`. It installs the pinned Rust toolchain, verifies the upstream commit and submodule, applies `patches/nvoc-guarded-interface.patch`, runs the Rust tests and downloads the hash-pinned NVRTC wheel. CI builds the same bundle on `windows-latest` (`.github/workflows/ci.yml`). The Linux build and cross-build script is `scripts/build-native.sh`.

## Simulator, benchmark and dashboard (any OS)

Python 3.11+ standard library only.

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

[Supervised Windows validation](docs/windows-validation.md) · [Architecture, units and data formats](docs/architecture.md) · [NVOC source audit and patch](docs/upstream-audit.md)
