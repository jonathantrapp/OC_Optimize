# Supervised Windows hardware validation

This is the procedure for the first physical runs. The code is tested against a GPU emulator and with fault injection. No physical GPU has been tested with this version. Each stage below has a pass criterion. **Stop at the first stage that does not meet it** and keep the evidence: the SQLite database, the JSON outputs and the Windows event logs.

Scope: Windows 11 x64, RTX 3070 Founders Edition (PCI `0x248410DE`, subsystem `0x146B10DE`), Samsung GDDR6, driver 617.42. Pass `--driver` to name another driver version on purpose. Commands refuse another GPU model.

## 0. Prepare the machine

1. Save your work. Close MSI Afterburner, EVGA Precision, G-Helper, the NVIDIA App's performance overlay tuning and any other tuning tool, and disable their "apply at startup" options. Reset the card to defaults in each tool before closing it. Reboot.
2. Don't change TDR registry settings. OC Optimize never touches them.
3. Ensure good airflow and note the ambient temperature. Stay at the machine for every supervised command. Ctrl+C is always safe: the controller rolls back, and if it can't, the watchdog process does.
4. Get the GPU UUID: `nvidia-smi -L` gives `GPU-xxxxxxxx-…`. In PowerShell: `$gpu = 'GPU-…'`.
5. Keep all evidence in one database: `$db = 'local\windows.sqlite3'`.
6. Open PowerShell with **Run as administrator** before running commands that write GPU settings, including the integration test and recovery. Keep the controller and its watchdog in the same elevated session. Read-only checks can run in a regular PowerShell window.

## 1. Install and self-check (read-only)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -Version <release-tag>
oc-optimize.cmd doctor --json local\doctor.json
oc-optimize.cmd self-test
```

**Pass:** `self-test` prints `Watchdog self-test PASSED` (the watchdog process trips, rolls back, latches the emergency stop and journals, with no GPU involved), and `doctor` reports `interface_ok: true` (`oc-optimize-nvoc/3 4c05f975…`) and `manifest_ok: true`, and the stressor responds. If you build locally instead (`scripts\build-native.ps1`), the same checks apply to `dist\oc-optimize-native`.

## 2. Stock behaviour outside OC Optimize

Run the workloads that matter to you at stock, such as Steel Nomad DX12 (warmed, three runs), the game that previously reset, and 30+ minutes of play. Afterwards:

- Check Reliability Monitor for `LiveKernelEvent 141/117` and the System log for `nvlddmkm` events 13/14/153.
- Optional: export the 3DMark results as XML and run `oc-optimize.cmd --db $db import-3dmark result.xml --configuration stock`.

**Pass:** no reset at stock. If the card resets at stock, diagnose that first. No tuning result is meaningful until it's fixed.

## 3. Read-only hardware snapshot

```powershell
oc-optimize.cmd hardware-check --gpu $gpu --samples 10 --out local\stock-readback.json
```

**Pass:** the JSON shows your UUID, driver, GA104 and Samsung memory. It also shows a power limit of 220 W, voltage boost 0 %, zero P-State deltas, no curve deltas, no locks, a populated GPC V/F table, and both a voltage and an effective graphics clock in every sample.

## 4. Integration test (unlocks experimental writes)

```powershell
oc-optimize.cmd --db $db hardware-integration-test --supervised --gpu $gpu --out local\gate.json
```

About 5–10 minutes. It runs these steps in order and stops at the first failure:

| Step | What happens | Writes |
|---|---|---|
| stock baseline and references | stock CUDA, Vulkan and VRAM workloads; the VRAM workload must run in **P0**; records the stock loaded peak voltage | none |
| V/F point offset round trip | −30 MHz on the point nearest 850 mV with sufficient spacing above its lower-voltage neighbor on both stock captures, idle, read back, roll back | −30 MHz point |
| voltage-point lock under load | locks the driver point nearest 800 mV under Vulkan load; the measured voltage and clock must match the table | lock ≤ 900 mV |
| P0 core offset round trip | −30 MHz core P0 offset, read back, roll back | −30 MHz core |
| memory unit calibration | −200 MHz NVAPI memory delta under the VRAM workload; measures the effective memory clock change | −200 MHz memory |
| independent watchdog rollback | a fresh watchdog process is armed and heartbeats stop; it must restore stock on its own and latch the emergency stop; a further write must be refused; the drill then clears its latch | −30 MHz point |
| journal recovery | a pending journal entry is recovered with `recover()` | −15 MHz point |

All gate writes lower clocks or voltage relative to stock.

**Pass:** `Integration test PASSED`. Record `memory_calibration.clock_ratio` (effective memory MHz per NVAPI MHz) and `stock_peak_voltage_mv` from `local\gate.json`. The pass is bound to the GPU UUID, the driver version, the SHA-256 of both native binaries, the application version and the safety limits, and expires after 30 days. If a later integration test with the same binding fails, writes are disabled again.

Things that can legitimately fail here, and what each means:
- *VRAM workload not in P0*: P0 memory offsets cannot apply in P2. In NVIDIA Profile Inspector, set **CUDA - Force P2 State** to **Off**, apply the change, and rerun the integration test. This resolved the P2 issue on the RTX 3070 FE with driver 617.42. If the VRAM workload still fails the P0 check, stop and keep the gate evidence.
- *NVOC write permission failure*: run the integration test from an administrator PowerShell window. Keep the stdout and stderr excerpts in the failure record if the elevated run still fails.
- *Lock not honoured / clock above the request*: the NVAPI lock path doesn't behave as assumed on this driver. Don't run `hardware-vf-scan`.
- *Watchdog didn't verify rollback*: don't continue. Run `hardware-recover` (section 9).

## 5. Optional: Afterburner memory units (read-only)

To compare with Afterburner values, set a known memory offset (for example +500) in Afterburner. Don't run any load. Then run:

```powershell
oc-optimize.cmd --db $db hardware-memory-units --gpu $gpu --afterburner-offset 500
```

The command reads the NVAPI P0 delta that Afterburner produced and saves the ratio. Reset Afterburner to 0 and close it before continuing. OC Optimize always works in NVAPI P0 delta MHz. The gate's `clock_ratio` gives the effective clock change per NVAPI MHz.

## 6. Plan the budget

```powershell
oc-optimize.cmd estimate --voltage-points 4 --offset-max-mhz 60 --memory-max-mhz 0
```

## 7. First V/F characterization: narrow, then wider

Start with 4 bins and a +60 MHz ceiling:

```powershell
oc-optimize.cmd --db $db hardware-vf-scan --supervised --gpu $gpu --voltage-points 4 --offset-min-mhz -60 --offset-max-mhz 60 --out local\vf-1.json
```

Candidate profiles stay `--margin-mhz` below the highest offset that passed, 75 MHz by default. Up to and including 0.2.0-alpha.1 the default was 30 MHz. Curves built with 30 and 45 MHz hung the driver in real use on the RTX 3070 FE; the 45 MHz one had first run about 90 minutes of games cleanly. 75 MHz is a more careful choice, not a measured safe margin. To resume a scan from an earlier version, pass the margin it was started with.

- Bins are real driver points between `--min-mv` (default 700) and the **measured stock loaded peak**. Locks above that peak are refused.
- Each probe locks one point (`set-gpc-volt-lock`), applies a single-point offset and runs the screen workload. The trial passes only if the measured voltage and effective clock reach the locked point and its target (≥ 80 % of loaded samples). Otherwise it's *inconclusive* and the bin ends `unreachable`.
- Bracketing on a 15 MHz grid: passes expand toward the ceiling, the first failure triggers bisection, and the next bin starts from the neighbour's result. The best pass is re-run as an extended confirmation (CUDA + mixed, 120 s). If confirmation fails, the candidate steps down by 15 MHz.
- After an unstable result or a recovered driver reset, the controller verifies stock readback and then requires a stock CUDA run within 3 % of the session reference before it continues. If that check fails, the campaign stops.
- To resume after an interruption, use `--resume <campaign>` with the **same** settings. Completed trials are replayed, not re-run. A resume with different settings, or a campaign containing another GPU's trials, is refused.

**Pass:** completes with `bins[*].coverage` of `bracketed` or `passed to authorized maximum`, all trials `completed`, `rejected` or `inconclusive` (none `pending` or `aborted`), and profiles in `local\profiles\`. If a bin is `passed to authorized maximum`, widen `--offset-max-mhz` in steps (for example 90, then 150). A pass at a ceiling never authorizes anything above it.

## 8. VRAM characterization: explicit authorization

```powershell
oc-optimize.cmd --db $db hardware-vram-scan --supervised --gpu $gpu --memory-max-mhz 600 --out local\vram-1.json
```

- Values are NVAPI P0 memory delta MHz. Probes start at `--memory-min-mhz` (or one step above 0); offset 0 is the stock reference, reported as `baseline`, not a probe. Only `[min, --memory-max-mhz]` is ever written.
- Every probe runs the VRAM integrity workload: memcpy/memset/transpose/elementwise kernels with slab verification and resident re-checks, plus a light Vulkan load to hold P0. The measured memory clock must match the stock clock plus the calibrated change.
- Integrity errors are *unstable*. A work rate more than 1.5 % below the best lower offset is a *throughput regression* (error-correction replay) and is treated as a failure.
- The screened stable offset, minus a 50 MHz margin, is then heat-soaked: 20 minutes of VRAM work plus 2 minutes mixed. If that fails, the offset steps down by the margin (at least one step), never below the minimum.

**Pass:** `heat_soaked_mhz` is set. Raise `--memory-max-mhz` only after reviewing the probe table.

## 9. Recovery (whenever told to, or after a crash)

```powershell
oc-optimize.cmd --db $db hardware-recover --supervised --gpu $gpu
```

Recovery zeroes every writable knob (lock, curve, memory and core offsets), then verifies stock readback, valid telemetry and the factory power limit, and only then clears a latched emergency stop. While the emergency stop is latched (after any watchdog trip) every experimental write and every supervised command is refused. Use it after any `ControlFailure: Hardware rollback is unverified`, after killing the app, or after a system crash. If recovery itself fails, close all tools and reboot, then run `hardware-check` and confirm stock before doing anything else.

## 10. Validate a profile for daily-use candidacy

Pick a profile from `local\profiles\` (`cap-<mV>mV.json`, roles performance/efficiency/balanced) and run:

```powershell
oc-optimize.cmd --db $db hardware-validate-profile --supervised --gpu $gpu --profile local\profiles\cap-900mV.json
```

This applies the whole curve without a lock and runs CUDA, Vulkan and mixed workloads (180 s each), 20 sudden load drops (mixed 10 s, light 20 s, idle 5 s), VRAM if the profile has a memory offset, and a 20-minute mixed heat soak. Throughout, the voltage must stay at or below the cap and the clock must never exceed the curve. A pass with the default durations (at least 60 s per workload and a 10-minute soak) makes the profile `daily-candidate`, provided the light load reached the top of the curve; otherwise the drops did not test it and the tier is withheld. Profiles validated by 0.2.0-alpha.1 or earlier never ran these load drops: validate them again. Any later validation that does not pass revokes that tier. A profile file that fails schema or consistency checks is refused before anything is written.

**A pass does not rule out hangs in games.** The load drops were added because a curve on the RTX 3070 FE hung the driver in a game when its load dropped. When tested on the same card on 2026-12-23, that curve passed all 20 drops, and then 40 quick switches between heavy and light load. A second curve that its user reported hanging passed the drops too. So far the stage has only caught an unstable curve in the emulator. If a profile hangs in real use, stop using it whatever its tier says.

Then validate it in your own workloads. Apply the `.nvoc.csv` manually with stock NVOC, or enter the values in your tool of choice, and re-run section 2 at the profile. Import the 3DMark results with `--configuration cap-900mV`. OC Optimize never applies profiles at startup.

## 11. Reports

```powershell
oc-optimize.cmd --db $db hardware-report --out local\report
oc-optimize.cmd --db $db dashboard
```

The report contains `characterization.md`, `vf-curve.csv`/`.svg` (stock against confirmed bins and profile curves), `vram-probes.csv`, `trials.csv`, `events.csv` (watchdog and recovery) and `hardware-summary.json`.

## Stop conditions (built in)

- Core ≥ 78 °C, hotspot ≥ 93 °C, or board draw > 220 W ends the trial as *inconclusive*, with rollback.
- Missing or implausible voltage or effective clock, voltage above the 1,100 mV ceiling, a power limit different from the factory value, any change to the protection plane, a readback mismatch, or a write that reads back as stock all stop the campaign.
- A new Windows display-driver event, or a silent revert to stock after load, is a *driver reset*. The campaign continues only after a clean stock baseline.
- A workload hung past its deadline is killed and counted as *unstable*, with rollback and a clean baseline.
- If the controller stops heartbeating or dies, the watchdog process latches the emergency stop and rolls back on its own. Any watchdog trip stops the campaign; run `hardware-recover` before the next command.
