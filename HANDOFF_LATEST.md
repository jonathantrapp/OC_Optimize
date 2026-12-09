# OC Optimize — latest handoff (alpha.7 work, Claude takeover)

> **Superseded.** Historical notes; the current status is in [HANDOFF_PROJECT_STATUS.md](HANDOFF_PROJECT_STATUS.md).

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

7. Memory: OC Optimize's P0 memory delta write also fills memory-domain VF table rows 130 (P2) and 131 (P0). MSI Afterburner writes only those rows (P0 pstate delta stays 0); Afterburner +100 = +100 NVAPI MHz (1:1, `D:\OC-work\out\ab100-*.json`). Stock and rollback now require an empty memory table.
8. CUDA Force P2 (NVIDIA profile default) caps any non-exempt CUDA process at P2 (6801 MHz), even with concurrent Vulkan. The stressor exe is exempt; Vulkan programs run P0.

## Physical results so far
- Gate (Stage A): passed, `local\gate-alpha7b.json`. Stock loaded peak 1075 mV; memory clock_ratio 0.999.
- vf-1 (Stage B): 700/825/950/1075 mV all confirmed at +60 (the authorized max). `local\vf-alpha7-1.json`.
- VRAM scan 2 rejected +50 as "throughput_regression" (0.31x): the stressor vram work rate is a randomized proxy (±5 % between identical runs, ~3x between 20 s and 60 s runs). Fixed: regression checks use memtest_vulkan bandwidth (`oc_optimize/memtest.py`, `--memtest-vulkan PATH`). Stock P0: 360 written + 382 checked GB/s; 30 s intervals repeat within 0.3 %. Without memtest the scan is integrity-only and says so.
- memtest_vulkan's worker survives its parent: it runs in a job object (kill-on-close), stops with CTRL_BREAK, and the watchdog kills the process tree.

## Next action
Suite → build (`D:\OC-Alpha7-build\build.ps1`) → install → VRAM scan with `--memtest-vulkan %USERPROFILE%\Downloads\memtest_vulkan-v0.5.0.exe --memory-max-mhz 1200` → detailed V/F (Stage D) → profiles → validation → release.

## Update 2026-12-07 (overnight, no GPU writes)
- Commits on release/alpha.7 (not pushed): 452a597 memtest lock, fd0fb9b bounded load drift, 727c055 sensor-limit curve shift, 3005d6b `cuda-check` health reference (stock-throughput discrepancy: `cuda` random kernel mix made TFLOPS swing 0.107–0.259). 181 tests pass.
- V/F result: +150 is the intermittent edge for 875–1062.5 mV (0x116 BSOD at 937.5 and 1000 mV confirm). 1075 mV +135 stretched to 96.7 %. Journal: `D:\OC-work\exp\journal.json`.
- Profiles (read-only build, `D:\OC-work\exp\buildprofiles.py`, memory via `OC_MEM_MHZ`): `local\profiles-alpha7\` perf-1050mV-m30 (2085 target, primary), -m45 (2070), balanced-1012mV-m30 (2055), efficiency-975mV-m30 (2025). Each has `.deltas.json` for `D:\OC-work\exp\abprofile.py` (dry-run OK on a copy of the AB cfg).
- Memory: memtest bandwidth plateaus at +1000 (503.3 GB/s) vs +1100 (500.5); pending longer A/B.
- Power research: keep 220 W; 240 W only if game holds show power limiting, with HWiNFO slot/12V logging. Details in `D:\OC-work\MORNING_REPORT.md`.
- Morning jobs staged in `D:\OC-work\morning\` (40 recover, 41 mem A/B + soak, 42 rebuild+validate perf-m30→m45, 43 benchmark holds via `D:\OC-work\exp\hold.py`, 44 Afterburner Profile 3). Run only supervised.
- Deferred supervised work: offsets above +150, fine 6.25 mV sweep, 240 W with HWiNFO, gaming-temperature (≥70 °C) behavior.

## Update 2026-12-07 evening (alpha.7 wrap-up, no GPU writes)
- Daily profile: **perf-1050mV-m45** in MSI Afterburner Profile 3 (verified 0/127 curve mismatches, +1000 mem, 220 W, empty [Startup]). Profile 5 (user undervolt) is the fallback. perf-m30 is **unstable** (game TDRs, also with stock memory). Details: `D:\OC-work\RESULTS_2026-12-07.md`, `docs/RELEASE_NOTES_alpha7.md`.
- Commits on release/alpha.7 (not pushed): add057a (driver-reset check during idle/hold), 03b3cf3 (release notes, README status). 186 tests pass (`python -m unittest discover -s tests`, ~10.5 min).
- Local release artifacts: `D:\OC-Alpha7-build\release\` (`oc-optimize-windows-x64.zip`, `oc-optimize-v0.1.0-alpha.7-source.zip`, `SHA256SUMS`, `RELEASE_NOTES.md`, `COMMIT`), built by `D:\OC-Alpha7-build\release.ps1` from a clean `git archive` of HEAD; frozen doctor and self-test passed. Not published: pushing the branch, tagging and the PR wait for the user's go-ahead (CI's release job publishes tags).
- Pending user decision: rolling 1–2 s average for the board-power stop (a single 220.07 W sample stopped a hold). Not implemented.
- Supervised work still open: memory sweep (+500…+1100), 850–925 mV fine sweep, Forza m45 vs Profile 5 (same session, DLSS 5 off), BeamNG. Plan: `D:\OC-work\TONIGHT_PLAN.md`.
- Next version work happens on branch `dev/0.2` (multi-GPU capability model, PySide6 GUI `oc_optimize_gui`, `DESIGN.md`).

## Update 2026-12-07 night (dev/0.2 GUI pass, no GPU writes, nothing pushed)
- Branch `dev/0.2`, local commits only. Publishing is frozen until the privacy audit's remediation is approved.
- GUI (`oc_optimize_gui`), on top of f8c5242 / bea81d1 (10-size ICO; IDs after the history rewrite):
  - Guided Optimize: step rows with number + text tag + outlined current row; titles say "Test candidate stability" (evidence, not a guarantee). The job console is a collapsible "Run status" column (elapsed, estimated remaining, current backend line); failures open it. Guided and Advanced share one controller, one console and the same `step_buttons` gating.
  - Profiles: ranked standing (unstable/revoked never read as daily), full names, wrapped evidence, detail grouped into Profile file / Hardware (source GPU) / Stability evidence.
  - Benchmarks: GPU / power-limit / session scope; clock metric labelled as clock; legend, row tooltips, axis-from-zero toggle, Save PNG.
  - All charts: legends, fit/zero toggle, PNG export with provenance footer.
  - Light theme redone (paper scheme; `title_bar` and `control` tokens). Plain-language errors (`show_error`, `explain`), teaching empty states, Diagnostics checks at natural width.
- Backend test fix: `tests/test_emulator.py` VRAM scan `_time_scale` .01 → .03. At .01 a 40 s screen lasted 0.4 s, about 4 telemetry samples at 0.5 s, so the trailing P8 sample put P0 coverage at 75 % (< 80 %). It failed deterministically, also in isolation. The backend is unchanged.
- Verification: 213 tests pass (783 s). Render matrix `D:\OC-work\gui-after2\matrix`, before/after `D:\OC-work\gui-after2\compare`, critique `docs/design/critique-2026-12-07-after.md` (33/40, was 23/40).
- Open GUI items: chart trace toggling; unit-less Sheet rows align differently; Benchmarks caveat is long; the VALID seal uses a text check.
- CPU/RAM (offscreen, simulated 3070, real 2 Hz poller, 60 s per scenario after a 10 s warm-up; excludes window composition): idle Diagnostics 0.31 % of one core / 88.7 MB, idle Profiles 0.16 % / 91.4 MB, Monitor live 2.58 % / 91.6 MB, Stability live chart 1.41 % / 92.6 MB, minimized 0.03 % / 92.8 MB. Budget (DESIGN.md §11): idle < 1 %, < 150 MB.

## Update 2026-12-07 late (v0.2.0-alpha.1 preparation, no GPU writes, nothing pushed)
- Privacy remediation done earlier the same day (history rewrite, repo settings, Actions runs deleted). Fix commits from 0bf0f93 onward are **not pushed**: the gh token lacks the `workflow` scope (`gh auth refresh -h github.com -s workflow`). `refs/pull/1/head` still holds old commits (GitHub Support request drafted outside the repo).
- Commits: fadb788 memtest test scale, d95b5b7 GUI-lost stop + close wait, 561b31c frozen support + job-host fixes (stdin Win32 handle → WinError 6 on final rollback in the frozen build; UTF-8 output; early interrupt), eac0e21 portable build (spec, build-windows.ps1, licenses, 0.2.0-alpha.1), 0f9e16c CI uses the build script and tests the frozen host, de199c9 `diagnostic-export` + installer shortcut. Then docs (compatibility matrix, install, release process, validation program, tester guide, release notes, screenshots).
- Build: `packaging/build-windows.ps1 -Native <native dir or alpha.6 zip> -Out <dir>`. Local build used the verified alpha.6 native bundle (interface unchanged): `D:\OC-work\build\release\` (bundle, zip, SHA256SUMS). Isolated test copy: `D:\OC-work\isolated\OC Optimize\`.
- Frozen emulated jobs: `OC_OPTIMIZE_FROZEN_HOST=<bundle>\oc-optimize\oc-optimize-host.exe python -m unittest tests.test_gui.EmulatedJobTests` (uses time scale .1 when frozen: each frozen tool start is ~0.2 s).
- Not done / needs the user: physical-GPU check of this build (read-only `--gpu` and the gate), CI run (needs the push), publishing the release, code signing.

## Update 2026-12-08 overnight (0.2.0-alpha.1 RC, no GPU writes, nothing pushed)
- Branch `dev/0.2`, local commits 810297e … 79c93c8 (list and reasons: `D:\OC-work\overnight\MORNING_REPORT.md` §3). Highlights: a Stop no longer kills a running NVOC command and a Stop during rollback finishes the rollback (810297e); a command that ends with the e-stop latched exits with an error (71b21bd); GUI memory-meter ctypes leak, ~10 MB/hour (6420da8); SHA256SUMS written with LF (adf1fba); `privacy_check` flags shortened GPU UUIDs (60a3d37); installer record + `scripts/uninstall.ps1` (96d6d9f); compatibility + fault campaign tests (be4b736).
- Tests: 266 pass at 79c93c8 (921 s, no skips, no ResourceWarnings). One unexplained intermittent ERROR in `test_emulator.CampaignTests.test_supervised_single_trial_runs_with_the_watchdog_process` (once, no traceback; passed every rerun since).
- Release candidate (local only): `D:\OC-work\release\rc\` from 79c93c8, zip SHA-256 `007f8e7e…5040`; record `rc\VERIFICATION.md`; re-run all checks with `bash D:/OC-work/release/verify-rc.sh <commit>`. Stop harness for the frozen host: `D:\OC-work\overnight\stop_harness.py --mode stop|eof|overheat`.
- Physical validation (owner present, underclocks only): `D:\OC-work\overnight\PHYSICAL_VALIDATION_RTX3070.md`. Tag/publish only after it passes.
- Privacy: on 2026-12-08 the owner authorized a rewrite of the unpublished dev/0.2 and research/optimizer-eval commits after 11ffaad to drop an 8-hex-digit GPU UUID prefix from a design note (authors, dates, messages and tip trees unchanged; old→new commit map kept privately). It remains only in the private branch `backup/dev-0.2-before-rewrite` and a private bundle outside the repository; never push either. Still needed: `gh auth refresh -s workflow`; the GitHub Support request for `refs/pull/1/head`.
- Research (synthetic only, branch `research/optimizer-eval`, worktree `D:\OC-work\wt-research`): at matched risk the shipped optimizer is best; no change to it is supported. `research/optimizer_eval/RESULTS.md`.
- Follow-ups: per-point outcome (e.g. thermally inconclusive) in campaign CLI output; a hung stressor costs two grace periods; friendlier corrupted-journal message.
