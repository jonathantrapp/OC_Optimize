# OC Optimize: project history and status

One document for the whole project: what it is, what happened when, what works, what's
open. Updated 2026-12-08. The detailed working logs it summarizes are listed in section 9.

This file is a working note: like the other `HANDOFF_*.md` files it's left out of release zips.

---

## 1. What it is

OC Optimize finds and tests a safe overclock for an NVIDIA GPU's voltage/frequency curve and
memory clock, under supervision. It's built on a guarded build of NVOC (NVAPI tooling).

- **Target card:** RTX 3070 Founders Edition (GA104, Samsung 8 GB GDDR6), driver 617.42, Windows 11.
- **Writes** happen only on that exact board, only supervised, and only after the integration gate
  (a safety self-test) has passed on that card, driver and app version.
- **Every other NVIDIA GPU is read-only:** monitoring, curve view, history, diagnostics.
- **Safety chain:** the controller verifies every write. An independent watchdog process rolls back
  to stock if the controller dies or a limit trips. A journal (SQLite) records every trial, and an
  emergency-stop latch blocks further writes until a verified recovery.
- **Limits:** board power 220 W, core 78 °C, hotspot 93 °C by default (the CLI allows up to 80 °C core
  and 95 °C hotspot).

Two front ends share the same backend:
- **CLI:** `oc-optimize.cmd`.
- **Desktop app (0.2):** PySide6. The GUI never writes to the GPU itself; it starts backend commands.

## 2. Timeline

| Date | Version | What happened |
|---|---|---|
| Dec 5 | 0.1.0-alpha.1 → alpha.4 | First optimizer, supervised validation, per-voltage V/F and VRAM characterization, independent watchdog, Windows build. Alpha.2–4 fixed findings from independent testing. |
| Dec 5 | alpha.5, alpha.6 | Rollback checks kept failing at stock: the driver moves curve points under load even with every offset at zero. Alpha.5 verifies stock against a live readback; alpha.6 picks underclocks the driver can actually represent. Stock workload runs measured on the card. All published on GitHub (latest public tag: v0.1.0-alpha.6). |
| Dec 6 | alpha.7 work | Measured and modelled how the GA104 driver normalizes the curve (non-decreasing, at most 60 MHz between neighbouring points, one shared delta table for core and point offsets). Memory offsets now verified through the same table Afterburner uses. VRAM regressions judged on memtest_vulkan bandwidth instead of a noisy proxy. **First physical gate passed.** V/F scan found +150 MHz to be the intermittent edge from 875 to 1062 mV (two BSODs at +150 confirm it). |
| Dec 7 | alpha.7 wrap-up | Profiles built and benchmarked (section 4). perf-m30 found **unstable** in games; **perf-1050mV-m45** became the daily profile in Afterburner Profile 3. alpha.7 artifacts built locally, not published. |
| Dec 7 | 0.2 GUI | Desktop app on branch `dev/0.2`: 8 pages, Guided and Advanced optimization, simulator. Design critique went from 23/40 to 33/40 after a redesign pass. |
| Dec 7 | privacy | Audit found a personal email in commit metadata and a home-folder path. With your approval, the history was rewritten and a pre-commit privacy check (`tools/privacy_check.py`) plus a CI job and release gate were added. |
| Dec 7–8 night | 0.2.0-alpha.1 RC | Portable build that needs no Python; installer and uninstaller. Fixed: a Stop could abandon a rollback and latch the e-stop; a command that ended latched still exited 0; GUI memory leak (~10 MB/hour); SHA256SUMS line endings. A short GPU-ID fragment in a design note was found and removed (second rewrite of unpublished history, approved). |
| Dec 8 morning | RC#5, RC#6 | First physical attempts of 0.2 failed for reasons the software didn't check: not run as administrator, and CUDA "Force P2 State" was on. RC#6 refuses both up front and explains how to fix them. |
| Dec 8 midday | physical validation | See section 5: gate passed with the fan at 100 %, stop and rollback tests passed, GUI gate passed. |

## 3. Current state of the code

- **Active branch:** `dev/0.2`, at 84736bd (last change 2026-12-08). All local; nothing after the
  privacy rewrite has been pushed.
- **Other branches:**
  - `followup/rc-fixes`: the RC#6 source (32b667f).
  - `followup/onboarding`: one commit, 7952465 (plain-language safety section, failed-check explanation).
  - `research/optimizer-eval`: offline optimizer study.
  - `release/alpha.5`, `release/alpha.6`, `release/alpha.7`: release branches.
  - `backup/dev-0.2-before-rewrite`: private; **never push it**.
- **GitHub (`origin/main`):** still at alpha.4 code (e81d347) plus the alpha.5/6 releases and tags.
- **Tests:** 266 passed at the RC#4 commit, and the RC#6 verification ran 287. One emulator test failed
  once without a traceback and has passed every run since (49 reproduction attempts).
- **Builds** (local only, not signed, not published):

  | Build | Source | Status |
  |---|---|---|
  | RC#4 | 79c93c8 | Superseded |
  | RC#5 | b588003 | Superseded |
  | RC#6 | 32b667f | Used for today's physical validation. `D:\OC-work\release\rc6\`, record in `VERIFICATION.md` |

## 4. Your RTX 3070: what's known

**Daily profile: perf-1050mV-m45**, in MSI Afterburner Profile 3:
- +1000 MHz memory, 220 W (100 %), nothing applied at Windows startup.
- The driver readback matched it on all 127 curve points.
- Profile 5 (your own undervolt) is the fallback.

**Stability evidence**

| Profile | Result |
|---|---|
| perf-m45 | 60 min Deadlock, no driver resets: average 2014 MHz, 76 % of the time at or above 2 GHz, 83 °C hotspot. About +4.6 % clock over stock in the same match. |
| perf-m30 | **Unstable.** Driver resets in TOTK, also with stock memory, so the core curve is the cause. Don't use. |
| hybrid (m30 low, m45 top) | Unstable (driver reset after about 1 min). |
| Stock core + 1000 memory | 20 min clean. The +1000 memory offset isn't the problem. |
| +150 MHz at 875–1062 mV | Edge of stability (two BSODs). |

**Performance**

| Test | Stock | Profile 5 | m45 | m30 |
|---|---|---|---|---|
| Steel Nomad, Dec 7 morning | 3136 | +6.3 % | — | 3356, +7.0 % |
| Steel Nomad, afternoon session | ~3100 | 3279 | 3291 | — |
| Forza Horizon 6 (1440p High, DLSS Balanced) | 85 fps (run flagged inaccurate) | — | not yet compared | 100 fps |

- Steel Nomad scores are only comparable within one session; afternoon runs were about 1.5 % lower.
- In the afternoon session m45 and Profile 5 were within noise; both about 6 % over stock.
- Steel Nomad is power-limited at 220 W, so the card runs at only about 890–910 mV there.
- On perf-m30, Forza was CPU-limited (only about 25 % of the time GPU-bound).
- **Forza trap:** Forza turns DLSS 5 back on at every launch, and then it runs at ~17 fps. Press Del to turn it off.

**240 W:**
- It gives about +1.7 % in Steel Nomad.
- The PCIe slot already exceeds its 5.5 A spec at 220 W (up to ~6.0 A). At 240 W it reached ~6.6 A.
- Kept at 220 W.

**Cooling:**
- The card reaches 92–95 °C hotspot at **stock** under the stress tool's Vulkan load. The core-to-hotspot
  gap is about 23 °C under that load, versus 13–15 °C in games.
- The gap was the same on Dec 5 and Dec 8, so there's no sign it's getting worse. Without a baseline from
  when the card was new, the logs can't say whether paste or pads are worn.
- **Run supervised tests with the GPU fan at 100 %.**
- Full analysis: `D:\OC-work\validation\GPU_HEALTH_ASSESSMENT_2026-12-08.md`.

## 5. Physical validation of 0.2.0-alpha.1 (RC#6), 2026-12-08

The owner was at the PC and confirmed each write. The only writes were underclocks (−30 MHz, plus the
gate's own small underclocks and voltage lock); nothing raised clocks, voltage or power.

| Step | Result |
|---|---|
| Read-only check | Stock, no latch |
| Gate, fan automatic | Stopped: hotspot reached the 95 °C limit in the stock Vulkan reference. The watchdog verified stock; recovery cleared the latch |
| Gate, fan at 100 % | **Passed** (hotspot peak 92.2 °C, 219 W) |
| Stop during a workload | Passed: exit 130, trial rolled back, check OK |
| Stop in the rollback window (3 tries) | All three: exit 130, rollback verified, check OK. Whether a stop landed inside the rollback itself isn't confirmed from the logs summarized here |
| GUI: safety check with a Stop, then a full run | Gate passed in the app's own journal. A stop during the final rollback finished the rollback as designed |
| Final state | Stock, P8 idle, no latch, 0 pending trials. The after-GUI check reported "not OK" only because the app was still open |
| Optional: kill the controller mid-trial | Not run |

So the 0.2 build has now passed its gate and stop tests on the reference card. The release notes and
README still say "no passing physical run yet" and need updating.

## 6. What's not done

**Needs you:**
1. Decide whether to publish 0.2.0-alpha.1 (push the branches, tag, release). Nothing is pushed yet.
2. Run this once so CI workflow changes can be pushed:
   ```powershell
   gh auth refresh -h github.com -s workflow
   ```
3. Send the drafted GitHub Support request to purge the old commits GitHub keeps under
   `refs/pull/1/head` (only GitHub Support can remove them).
4. Optional supervised GPU work, fan at 100 %:
   - the kill-controller test;
   - a memory sweep (+500 to +1100);
   - a fine voltage sweep at 850–925 mV, where power-limited games actually run;
   - Forza m45 vs Profile 5 in the same session with DLSS 5 off;
   - BeamNG.
5. Cooling: better case airflow, or a repaste/pads, is your call. Without it, the stock stress
   references sit right at the hotspot limit.
6. Code signing (Windows shows a SmartScreen warning).

**Software follow-ups:**
- Update the release notes and README with section 5's results.
- Merge `followup/rc-fixes` and `followup/onboarding` into `dev/0.2`.
- Campaign CLI output: show a per-point outcome (for example "thermally inconclusive").
- A hung stress tool costs two grace periods.
- Friendlier message for a corrupted journal.
- GUI: no setting for the temperature stops, so GUI jobs use 78 °C / 93 °C.
- GUI: charts can't hide individual traces.
- GUI: small layout nits (see the design critique).
- Install and try Gitleaks locally (`winget install Gitleaks.Gitleaks`); CI already runs it.
- Rolling 1–2 s average for the board-power stop (a single 220.07 W sample stopped a hold). Not decided.

**Known limits** (by design or not yet possible):
- Other GPUs are read-only, and that read-only support has been tested only on simulated boards.
- Writes need the app run as administrator.
- CUDA "Force P2 State" must be Off. OC Optimize detects it but doesn't change it.

## 7. Driver behaviour learned (GA104, driver 617.42)

1. The driver turns requested offsets into the smallest curve that never decreases and rises at most
   60 MHz between neighbouring points. A raised point can lift its neighbours.
2. Core offset and per-point offsets share one table, so the app refuses requests that combine them.
3. At zero offsets the stock curve still drifts −45/+90 MHz under load. Rollback checks allow for this.
4. Memory offsets: OC Optimize and Afterburner write the same rows, and +100 in Afterburner equals
   +100 MHz in NVAPI.
5. CUDA "Force P2 State" (NVIDIA's default) caps CUDA programs at P2. It must be off for the gate and the
   VRAM scan.
6. Locked effective clock is 98.8–99.9 % of the driver target when stable; below 97.5 % counts as
   clock stretching.

## 8. Rules the work has followed

- No GPU writes unless you're at the PC and have handed over the window. Overnight runs are stock and
  read-only.
- Never bypass the gate, watchdog, journal or rollback. Never weaken a check to make a test pass.
- Never publish (push, tag, release) without your approval. Never push the backup branch.
- Keep personal details (email, home-folder paths, GPU serial or UUID) out of the repository.
  `tools/privacy_check.py` runs on every commit.

## 9. Where the details are

| Topic | File |
|---|---|
| Running log (alpha.7 → RC) | `HANDOFF_LATEST.md` |
| Alpha.5 rollback investigation | `HANDOFF_DEC05.md` |
| How to install and run | `START_HERE.md`, `docs/install.md`, `docs/tester-guide.md`, `docs/troubleshooting.md` |
| Release contents and limits | `docs/RELEASE_NOTES_0.2.0-alpha.1.md`, `docs/RELEASE_NOTES_alpha7.md` |
| Supported hardware | `docs/hardware-compatibility.md`, `docs/hardware-support.md` |
| Architecture and design | `docs/architecture.md`, `DESIGN.md`, `docs/design/` |
| Privacy checks and releasing | `docs/privacy-checks.md`, `docs/release-process.md` |
| Card results, benchmarks | `D:\OC-work\RESULTS_2026-12-07.md`, `D:\OC-work\MORNING_REPORT.md` |
| Overnight RC report | `D:\OC-work\overnight\MORNING_REPORT.md` |
| Physical validation plan and evidence | `D:\OC-work\overnight\PHYSICAL_VALIDATION_RTX3070.md`, `D:\OC-work\validation\` |
| GPU cooling analysis | `D:\OC-work\validation\GPU_HEALTH_ASSESSMENT_2026-12-08.md` |
| Optimizer research | branch `research/optimizer-eval`, `research/optimizer_eval/RESULTS.md` |
