# Architecture, units and data formats

## Modules

| Module | Role |
|---|---|
| `nvoc.py` | Adapter for the patched `nvoc-cli` (interface `oc-optimize-nvoc/3`): exact invocation prefix, JSON envelope parsing, `Authorization` bounds, V/F table parsing, telemetry, readback. It refuses an unauthorized write before starting a process. |
| `safety.py` | The envelope (220 W, 78/93 °C stop, 70/85 °C start, 1,100 mV ceiling), `telemetry_fault`, and the failure taxonomy (below). |
| `hardware.py` | `HardwareSession`: identity, stock verification, cool-down, journaled writes, readback, workloads with live telemetry, operating-point verification, rollback, clean-baseline checks, `recover()`. |
| `hwwatchdog.py` | Independent watchdog **process** with its own NVOC connection and SQLite handle. Heartbeat, deadline, telemetry and limit checks. Rolls back and journals on its own. |
| `gate.py` | Integration test and its binding (UUID, driver, binary SHA-256, 30-day expiry). |
| `vf.py` | Driver-bin selection, per-bin `Bracket`, confirmation, conservative interpolation. |
| `vram.py` | Memory bracketing, regression detection, heat soak, unit calibration. |
| `profiles.py` | Flattened, margin-reduced profile curves, tiers, validation plan, NVOC CSV export. |
| `workloads.py` | CUDA, VRAM, Vulkan and mixed command lines and verdict validation. |
| `campaigns.py` | CLI handlers and the session lifecycle. |
| `budget.py` | Trial and runtime estimate, using the real `Bracket`. |
| `benchmark.py` | Search-strategy comparison on synthetic silicon. |
| `hwreport.py`, `dashboard.py`, `static/` | Hardware reports and the read-only dashboard. |
| `native.py` | Locating the bundle, manifest verification, `doctor`. |
| `engine.py`, `sim.py`, `search.py`, `report.py`, `store.py` | The original simulator, GP search and reports (kept; labelled `SIMULATED`). |

## Failure taxonomy

| Class | Examples | Outcome | Campaign |
|---|---|---|---|
| `CandidateFailure` (unstable) | detector or validation errors, a Vulkan device error, clock stretching without a limiter, a hung workload | `rejected` | rollback, then a clean stock baseline (stock rate ≥ 97 % of the reference), then continue |
| `DriverReset` | a new Windows display-driver event, a silent revert to stock after load, telemetry loss during a logged reset | `rejected` | same as unstable |
| `Inconclusive` / `LimitStop` | locked point not reached, voltage above a profile cap, thermal or power stop | `inconclusive` | rollback, continue (the bin ends `unreachable`) |
| `ControlFailure` | invalid telemetry, a power limit not at factory, a protection-plane change, readback mismatch, an acknowledged write that didn't apply, NVOC timeout or error | `aborted` | rollback, **stop** |
| Unverified rollback | stock can't be verified after rollback | `pending` | **stop**; only `hardware-recover` clears it |

`telemetry_fault` requires core temperature, power draw, enforced power limit, voltage and the *effective* graphics clock. Each must be finite, non-boolean and plausible (voltage 400–1,100 mV or the configured ceiling, clock 0–3,000 MHz). A missing or out-of-range reading counts as invalid telemetry, a `ControlFailure`, never a limit.

## Journal

SQLite in WAL mode (`synchronous=FULL`), one controller per database (OS file lock). Tables:
- `hardware_trial`: one JSON record per trial. It holds the knobs, `attempted` (written before each write), samples, results, operating-point summaries, readback, rollback verification, and baseline-after checks. States: `pending` → `completed | rejected | inconclusive | aborted | recovered`.
- `hardware_gate`: integration-test records.
- `hardware_result`: saved `vf`, `vram`, `memory-units` and `profile-validation` payloads.
- `hardware_event`: watchdog, controller and recovery events.

## Units

- **Voltage:** NVAPI reports µV. OC Optimize uses mV, and every bin is a real driver point.
- **Core clocks:** the V/F table and offsets are in NVAPI kHz, shown as MHz. Point offsets are bounded to −600…+250 MHz by the native guard. The authorization of the current campaign narrows that further. The −600 floor exists so that profile curves can lower points above the stock loaded peak, which the card never reaches at factory voltage boost, to flatten the curve.
- **Memory:** OC Optimize writes the **NVAPI P0 memory delta in MHz** (native guard −1,000…+1,500). The gate measures how far the effective memory clock moves per NVAPI MHz (`clock_ratio`). Other tools may display a multiple of this delta, for example a data-rate rather than a clock figure. OC Optimize **does not assume** any such multiple. `hardware-memory-units` measures your Afterburner-to-NVAPI ratio read-only.
- **P-states:** CUDA compute on GeForce runs in P2, where P0 memory offsets don't apply. The VRAM workload therefore includes a light Vulkan load to hold P0, and the gate checks this.

## Workloads

| Name | Command | Pass criteria |
|---|---|---|
| `cuda` | stressor compute kernels with CPU-reference validation | verdict `pass`, validations > 0, zero detector errors, the requested duration |
| `vram` | memcpy/memset/transpose/elementwise, `--verify-slab` at 60 %, resident re-check every 1 s, plus 640×360 Vulkan | as above, plus P0 and the expected memory clock; the work rate is the elements produced per second |
| `vulkan` | `--vulkan-only` graphics | exit 0, frames rendered, no engine error (no pixel verification) |
| `mixed` | CUDA plus Vulkan | both |
| `idle@N` | no load | settings survive, telemetry valid (load transitions) |

## Search on hardware

`Bracket(low, high, step, hint)` expands geometrically on passes, descends on early failures and bisects to one 15 MHz step. An inconclusive probe ends the bin. `budget.estimate` simulates the same bracket to predict probe counts. `benchmark.py` measures this method against random search, a grid and the GP on synthetic silicon. The GP remains the simulator's joint-stage optimizer.

## Profiles

`build_curve` takes, for each point, the confirmed offset minus the margin (default 30 MHz). Points between tested bins use the smaller neighbour offset. Points outside the tested span keep stock. The curve is made non-decreasing and is flat above the cap voltage. A cap is skipped (`skipped_caps`) when it would need more than the guarded range. JSON holds the points, roles, measured confirmation power, tier and validation history. `.nvoc.csv` holds µV, kHz, delta kHz and default kHz for manual use with stock NVOC.

## Native bundle

`manifest.json` holds the interface, upstream tag and commit, the nvapi gitlink, the toolchain, the patch SHA-256, the NVRTC wheel SHA-256, the stressor features and the SHA-256 of each file. `install.ps1` and `doctor` verify all of them.
