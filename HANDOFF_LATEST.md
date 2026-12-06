# OC Optimize — latest handoff (alpha.7 work, Claude takeover)

## State
- Branch `release/alpha.7` (from `release/alpha.6`, 0b5351f), version 0.1.0-alpha.7. Native bundle unchanged (interface `oc-optimize-nvoc/3 4c05f97`, hashes as alpha.6).
- Backup of DB + diagnostics before any change: `D:\OC-takeover-evidence\claude-takeover-20261206T045353Z` (integrity ok).
- Elevated job runner: `D:\OC-work\runner.ps1` executes `D:\OC-work\jobs\*.ps1`, output in `D:\OC-work\out`. Stop: create `D:\OC-work\jobs\STOP`.

## Measured driver semantics (GA104, 617.42; probes `D:\OC-work\out\probe1.json`, `probe2.json`, fixture `tests/fixtures/ga104-vf-normalization.json`)
1. Configured curve = smallest curve ≥ default+delta that is non-decreasing and rises ≤ 60 MHz per adjacent point. Fits all 142 idle readbacks (36 experiments, 450–1237 mV) exactly.
2. A raised point lifts every higher point below it, and if it rises more than 60 MHz above its lower neighbor, lifts that neighbor too. A lowered point is lifted to its lower neighbor (and by the step limit to its upper neighbor − 60).
3. Global P0 core offset and point offsets share ONE delta table: core write fills all 127 rows (overwrites points); point write sets its row absolutely. Combined core+point requests are not representable → refused (`TrialSpec`).
4. Default plane drifts −45/+90 MHz under load at zero deltas; it stays non-decreasing.
5. Voltage lock does not change the reported curve. Under lock, NVAPI reason bit 8 (API-triggered) is always set: not a power limit.
6. Locked effective clock is 0.988–0.999 of driver target when stable.

## Fixes (alpha.7)
- `vfcurve.py`: model, plane checks, supporting underclocks for negative locked-point offsets.
- `verify_curve_rows`: exact model check (legit flattening accepted; unexplained changes rejected); topology; default monotonic.
- `verify_applied`: exact programmed-delta plane, configured plane via model, Unrepresentable (inconclusive) if the locked point is normalized away.
- `operating_point`: limit = reason bits 1/2/16 or draw ≥95% of limit; stretching = effective/target < 0.975; live configured range (temperature drift) used for frequency checks.
- Profiles: ≤60 MHz step enforced; validation no longer requires defaults equal to build time.
- Emulator reproduces the measured behavior.

## Next action
Full suite → local frozen build (`D:\OC-Alpha7-build\build.ps1`) → install (keep alpha.6 backup) → physical gate → vf-1 scan.
