# Alpha.5 stock rollback handoff

> **Superseded.** Historical notes; the current status is in [HANDOFF_PROJECT_STATUS.md](HANDOFF_PROJECT_STATUS.md).

Use [START_HERE.md](START_HERE.md) for the attended integration test. No experimental offsets or locks were applied to the physical card during this investigation.

## What failed

The installed database has 20 trials. The saved 19-trial report predates the last attempt. Both installed Alpha.4 failures and the single extracted-copy failure have a completed CUDA result, no attempted controller writes and a rollback fault of `V/F curve differs from the stock baseline`. Alpha.4 checks stock after every trial, including references. Its new comparison required every configured and default frequency to equal its value before load. The native source reads these clocks from the driver curve and the programmed delta from a separate table. In two earlier stock captures, 75 of 127 frequency pairs moved together with every delta still zero. Replaying a newly captured 20-second CUDA run reproduced this on 81 rows. Alpha.4 did not persist the exact failing rows from the original runs. Temperature and P-state also changed during load, so these measurements do not isolate either as the sole cause.

For the latest installed failure, controller verification failed at 21:52:32 UTC. The still-armed watchdog reported a verified stock restore at 21:52:34. Recovery verified stock, marked the pending trial recovered and cleared the latch at 21:53:03. A subsequent recovery therefore found no pending work. Both database backups passed SQLite integrity checks. The Windows System log contained no Display, nvlddmkm or WHEA events during the 21:44–21:54 UTC failure window.

## Correction

Alpha.5 checks the original point indices and voltages, the independently reported deltas and the simultaneous configured-minus-default frequency at each point. It verifies the requested P0 offsets, locks and protection settings separately. Combined core and point offsets still require a consistent whole-curve representation over the trial. Their physical behavior remains an attended validation dependency. Loaded effective clocks are measured separately.

Trial reports retain the original fault, rollback fault, write attempts and recovery timestamps. A failed rollback latches the GPU and names the trial. New latches record the database path. An interrupted integration gate invalidates an older pass for the same binding. A separate read-only stock workload command can record measured reference trials without creating a gate.

## Measured on the RTX 3070 FE

These bounded runs used the installed native executable, driver 617.42 and factory settings. All five returned a passing native workload result and passed post-load stock verification.

| Workload | Seconds | Samples | Peak core °C | Peak hotspot °C | Peak board W | Workload result |
|---|---:|---:|---:|---:|---:|---|
| CUDA | 20 | 30 | 53.8 | 70.7 | 178.9 | 12.49 billion elements checked |
| VRAM | 20 | 34 | 53.3 | 65.2 | 171.9 | 722 million elements checked |
| Vulkan | 20 | 29 | 63.6 | 87.1 | 218.2 | 133.7 median FPS |
| Mixed | 20 | 30 | 58.3 | 75.5 | 184.1 | 12.65 billion elements checked, 131.45 median FPS |
| CUDA | 120 | 175 | 62.6 | 80.2 | 189.8 | 74.99 billion elements checked |

The locally frozen Windows controller also passed the original 20-second CUDA reference through its normal journal and spawned watchdog, with zero attempted writes. The installed release subsequently read P8, 31.8°C core, 43.0°C hotspot and 18.2 W idle draw. All 127 graphics deltas were zero, the P0 offsets and voltage boost were zero, the locks were clear and the enforced limit was 220 W. The physical write gate has not passed. Memory calibration, watchdog rollback of a real changed setting and journal recovery from an interrupted write still require attendance. No daily profile has been validated.

The private database backups are in `D:\OC-takeover-evidence\20261205T215814Z`. Per-run telemetry, native output and before/during/after curves are in `D:\OC-takeover-evidence\stock-20261205-170148`. The frozen regression result is `D:\OC-Alpha5-build\frozen-stock-regression.json`. The committed fixture contains only anonymous numeric V/F fields.

Release commit [40dd2de](https://github.com/jonathantrapp/OC_Optimize/commit/40dd2de8b65e51644859c4b55f6e1f2371f2d4b5). [Verification workflow](https://github.com/jonathantrapp/OC_Optimize/actions/runs/47575222228). [Alpha.5 release and SHA256SUMS](https://github.com/jonathantrapp/OC_Optimize/releases/tag/v0.1.0-alpha.5).

## Release verification

The tagged commit passed the complete Python suites on Windows and Ubuntu with Python 3.11 and 3.13, the Linux native build and the Windows native packaging job. The local intermediate full run had one stale Alpha.4 version assertion among 140 tests. The corrected version assertion and seven curve/regression checks passed locally, and the tagged software passed CI. The official Windows package passed its frozen watchdog self-test, native manifest and interface checks. Both published archives matched their SHA256SUMS entries.

Installed Windows ZIP SHA-256: `7209db18b7308c2ce5ee835c0a52350f7d8c1223ff667e5f23e8c42b7595bb39`. The installed primary database retained its pre-upgrade SHA-256. The original installation is backed up at `D:\OC-Alpha5-build\installed-before-upgrade`.
