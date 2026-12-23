# OC Optimize 0.1.0-alpha.7 — release notes

Pre-release. Supervised hardware use only. Target: RTX 3070 Founders Edition (GA104, Samsung GDDR6), NVIDIA driver 617.42, Windows 11 x64. The native bundle (`nvoc-cli`, stressor, NVRTC runtime) is unchanged from alpha.6: interface `oc-optimize-nvoc/3 4c05f97`, same SHA-256 manifest.

This is the first version that has run on the physical target card. Everything below the "Measured" heading was observed on one RTX 3070 FE and is labelled `HARDWARE_MEASURED` in the journal. It is evidence for that card on that driver, not a promise for any other card.

## Changes since alpha.6

### V/F curve model (measured driver semantics)
- `vfcurve.py` models how driver 617.42 normalizes the GA104 graphics V/F table. It fits all 142 idle readbacks from 36 attended probes exactly. The configured curve is the smallest non-decreasing curve at or above default+delta that rises at most 60 MHz between adjacent points.
- The P0 core offset and the per-point offsets share one delta table. A core write fills all 127 rows, and a point write sets its own row. Combined core+point requests can't be represented, so `TrialSpec` refuses them.
- `verify_curve_rows` checks readback exactly against the model. It accepts legitimate flattening and rejects any change the model can't explain.
- `verify_applied` returns `Unrepresentable` (inconclusive) when the driver normalizes the locked point away.
- Profiles enforce the 60 MHz step limit. Validation no longer requires the default curve to equal the build-time default.

### Load behaviour
- Default-plane drift under load (measured −45 to +90 MHz at zero deltas) is followed within a +90 MHz bound (`LOAD_DRIFT_MHZ`).
- Operating-point checks:
  - A limit counts when NVAPI reason bits 1, 2 or 16 are set, or when draw is at or above 95 % of the enforced limit. Bit 8, set by our own voltage lock, isn't treated as a limit.
  - Stretching means effective/target < 0.975. The measured stable range is 0.988–0.999.
  - Averaged clocks are compared with the curve over their own averaging window.
- Curve-derived clocks in the thermal sensor limits follow the trial offset.

### Memory
- The memory-domain V/F table, which is MSI Afterburner's memory offset path (rows 130 for P2 and 131 for P0), is verified at stock and after rollback. An Afterburner memory offset of +100 equals +100 NVAPI MHz (1:1, measured).
- VRAM throughput regressions are judged on memtest_vulkan bandwidth (`--memtest-vulkan PATH`) instead of the stressor's randomized work-rate proxy. That proxy varied ±5 % between identical runs and about 3x between 20 s and 60 s runs.
  - Without memtest_vulkan, the scan runs integrity checks only and says so.
  - memtest references and screens run under a core voltage lock.
  - Segments longer than memtest_vulkan's standard test are refused.
  - memtest_vulkan runs in a kill-on-close job object.

### Failure handling
- Health check after a failed candidate: a deterministic GEMM reference (`cuda-check`) replaces the randomized `cuda` kernel mix, whose TFLOPS swung 0.107–0.259 at stock.
- Driver resets (System event 153 / 4101 / 13 / 14) are checked every 5 s during idle and hold segments, not only after them. A reset stops the segment at once as `DriverReset`.

## Measured on the RTX 3070 FE (driver 617.42)

| Item | Result |
|---|---|
| Integration gate | Passed. Stock loaded peak 1075 mV; memory clock ratio 0.999 |
| Per-point edge | +150 MHz is intermittent across 875–1062.5 mV (two 0x116 TDR/BSODs at 937.5 and 1000 mV) |
| Memory | memtest bandwidth peaks at +1000 MHz (503.3 GB/s vs 500.5 at +1100); +1000 passed a 20 min game hold with a stock core |
| perf-1050mV-m30 | **Not stable**: game TDRs in TOTK within 1–11 min, also with stock memory. Superseded |
| **perf-1050mV-m45** | **Daily candidate**: about 30 min TOTK, 60 min Deadlock (average 2014 MHz, 76 % of time ≥ 2 GHz, 203 W, 69/83 °C), five Steel Nomad passes. No resets |
| Steel Nomad, 220 W, same session | m45 3291, user undervolt (Afterburner Profile 5) 3279, stock about 3100 |
| Deadlock, same match | m45 is about +4.6 % core clock over stock at the same ~201 W |

The instability signature is the same in every crash: load drops (about 205 → 85 W), the clock jumps to the curve top (2085–2100 MHz at 1044–1062 mV), then the driver hangs. Compute stressors at locked voltages did not reproduce it. Only game load transitions did. The m30→m45 margin change (15 MHz more at the top bins) removed it.

## Known limitations
- Only the exact target identity (PCI 10DE:2484, subsystem 10DE:146B, Samsung GDDR6, 8 GB, driver 617.42) is accepted for writes. Every other GPU is refused. The next development branch adds read-only support for other cards first.
- Board-power checks are per 0.5 s sample. A single 220.07 W sample on a 220 W limit stops a hold. A rolling-average check is proposed but not yet approved.
- Game stability is not something the built-in validation plan can prove. Game holds (`D:\OC-work\exp\hold.py`, outside the product) remain the deciding evidence.
- The release has no GUI. The read-only web dashboard (`dashboard`) is unchanged.

## Verification
- Unit, emulator and fault-injection suite: `python -m unittest discover -s tests` (no GPU needed).
- Frozen bundle: `oc-optimize.cmd doctor` verifies the native manifest and interface; `oc-optimize.cmd self-test` drills the watchdog and the emergency-stop latch without a GPU.
- Release assets: `oc-optimize-windows-x64.zip`, `oc-optimize-v0.1.0-alpha.7-source.zip`, `SHA256SUMS` (`sha256sum -c SHA256SUMS`).
