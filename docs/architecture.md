# Architecture, units and data formats

## Modules

| Module | Role |
|---|---|
| `nvoc.py` | Adapter for the patched `nvoc-cli` (interface `oc-optimize-nvoc/3`): exact invocation prefix, JSON envelope parsing, `Authorization` bounds, V/F table parsing, telemetry, readback. It refuses an unauthorized write before starting a process. |
| `safety.py` | The envelope (220 W, 78/93 °C stop, 70/85 °C start, 1,100 mV ceiling), `telemetry_fault`, and the failure taxonomy (below). |
| `hardware.py` | `HardwareSession`: identity, stock verification, cool-down, journaled writes, readback, workloads with live telemetry, operating-point verification, rollback, clean-baseline checks, `recover()`. |
| `arbiter.py` | Per-GPU interprocess arbitration: one controller per GPU across databases (session lock), a write lock around every native write, and the persisted emergency-stop latch. |
| `hwwatchdog.py` | Independent watchdog **process** with its own NVOC connection and SQLite handle. Heartbeat, deadline, telemetry and limit checks. Latches the e-stop, then rolls back and verifies under the write lock, and journals on its own. |
| `selftest.py` | GPU-free `self-test` of the watchdog process, latch and journal (also run in the frozen bundle in CI). |
| `gate.py` | Integration test and its binding (UUID, driver, binary SHA-256, app version, safety envelope, evidence mode, 30-day expiry). The newest gate with the current binding must have passed. |
| `vf.py` | Driver-bin selection, per-bin `Bracket`, confirmation, conservative interpolation. |
| `vram.py` | Memory bracketing, regression detection, heat soak, unit calibration. |
| `profiles.py` | Flattened, margin-reduced profile curves, tiers, validation plan, NVOC CSV export. |
| `workloads.py` | CUDA, VRAM, Vulkan and mixed command lines and verdict validation. |
| `campaigns.py` | CLI handlers and the session lifecycle. |
| `budget.py` | Trial and runtime estimate, using the real `Bracket`. |
| `benchmark.py` | Search-strategy comparison on synthetic silicon. |
| `hwreport.py`, `dashboard.py`, `static/` | Hardware reports and the read-only dashboard. |
| `native.py` | Locating the bundle, manifest verification, `doctor`. |
| `devices.py` | Capability model: classifies a GPU as `validated`, `read-only` or `unsupported`; only `validated` may write. |
| `diagnostics.py` | Sanitized read-only `diagnostic-export` for the [validation program](validation-program.md). |
| `engine.py`, `sim.py`, `search.py`, `report.py`, `store.py` | The original simulator, GP search and reports (kept; labelled `SIMULATED`). |

## Desktop app (`oc_optimize_gui`, 0.2)

The PySide6 app never performs a hardware operation itself.

| Piece | Role |
|---|---|
| `session.py` | One device (simulated, or a physical GPU read-only), its capability, the job runner and the safety state shown in the device bar |
| `services/telemetry.py` | Read-only poller on a `QThread` at 2 Hz into a ring buffer; charts and readouts subscribe to it |
| `services/commands.py` | Builds a `JobSpec` for each backend command (gate, scans, validation, trial, recover, doctor, self-test, diagnostic export, report) with its bounds and time estimate |
| `services/jobs.py` | `JobRunner`: refuses write commands on a GPU that is not `validated` before any dialog, starts one job at a time in a child **job host**, streams its output, and stops it with a `stop` line |
| `jobhost.py` | Runs the unmodified backend command (gate, authorization, arbitration, watchdog, journal, rollback). A `stop` line, or end of file on its stdin (the GUI exited or crashed), raises `KeyboardInterrupt` in the backend's main thread: the backend's own interrupt path restores and verifies stock. If the host itself is killed, the independent watchdog process rolls back |
| `pages/` | Monitor, History, Benchmarks, Optimize (guided and advanced), Curve, Profiles, Stability, Diagnostics |

Closing the window while a job runs asks first, sends the stop request and
waits up to 120 s for the backend to finish its rollback.

### Stop requests in the backend

A stop arrives as `KeyboardInterrupt` at an arbitrary point. The rules that
make it safe wherever it lands:

- **Native commands are never killed by a stop.** `Nvoc._run` keeps waiting
  for a running NVOC command (bounded by the 8 s command timeout, after which
  it is killed as before) and raises the stop afterwards. Killing NVOC could
  interrupt a driver write.
- **A rollback in progress is finished.** A stop inside
  `HardwareSession.rollback` or `final_rollback` restarts the rollback,
  verifies stock and only then propagates. The trial is journaled in its
  terminal state and the watchdog disarmed before the stop leaves
  `trial()`. A second stop during the same rollback latches the emergency
  stop (stock is then unverified).
- **The job host forwards only the first stop**, so pressing Stop again in the
  GUI cannot turn a clean stop into a latch.
- A gate interrupted in any way (stop, kill) has already revoked the previous
  pass: its journal row is written, unpassed, before the first trial.

`tests/test_stop_points.py` places a stop at each of these points against the
emulator.

A **simulated session** (the default) pairs a simulated telemetry device with
the test-only NVOC emulator (`oc_optimize/emulator`): jobs run the real
backend against the emulator, journal to their own database and lock folder,
and every record is labelled `EMULATED`. They can never reach a physical GPU.

### Frozen Windows bundle

`packaging/oc-optimize.spec` builds three programs over one shared runtime in
`oc-optimize\`: `OC Optimize.exe` (windowed), `oc-optimize-host.exe`
(console) and `oc-optimize.exe` (CLI). The GUI starts the console host with
`CREATE_NO_WINDOW`, so the host owns a hidden console that NVOC, the
stressor, memtest_vulkan and the watchdog share (no flashing windows, and
memtest_vulkan's Ctrl+Break stop works). The GUI's own read-only NVOC calls
use `CREATE_NO_WINDOW`. The emulator's tools run through the host
(`--emulator-tool`) because a frozen app has no Python interpreter. The app
finds `native\` and `local\` beside its `oc-optimize\` folder.

## Failure taxonomy

| Class | Examples | Outcome | Campaign |
|---|---|---|---|
| `CandidateFailure` (unstable) | detector or validation errors, a Vulkan device error, clock stretching without a limiter, a hung workload | `rejected` | rollback, then a clean stock baseline (stock rate ≥ 97 % of the reference), then continue |
| `DriverReset` | a new Windows display-driver event, a silent revert to stock after load, telemetry loss during a logged reset | `rejected` | same as unstable |
| `Inconclusive` / `LimitStop` | locked point not reached, voltage above a profile cap, thermal or power stop | `inconclusive` | rollback, continue (the bin ends `unreachable`) |
| `ControlFailure` | invalid telemetry, a power limit not at factory, a protection-plane change, readback mismatch, an acknowledged write that didn't apply, NVOC timeout or error | `aborted` | rollback, **stop** |
| Unverified rollback | stock can't be verified after rollback | `pending` | **stop**; only `hardware-recover` clears it |

`telemetry_fault` requires core temperature, power draw, enforced power limit, voltage and the *effective* graphics clock. Each must be finite, non-boolean and plausible (voltage 400–1,100 mV or the configured ceiling, clock 0–3,000 MHz). A missing or out-of-range reading counts as invalid telemetry, a `ControlFailure`, never a limit.

NVAPI exposes P0 offsets and the graphics V/F table through separate reads. The table can include the P0 core offset in every row. The controller checks the P0 core and memory values separately, then requires every V/F delta and configured frequency to match the stock curve plus the requested point offset and, on a coupled readback, the global core offset. All rows must use the same convention throughout the trial. Stock verification still requires zero P0 and point offsets.

## Emergency stop and write arbitration

Lock files live in `OC_OPTIMIZE_LOCK_DIR`, else `%LOCALAPPDATA%\OC_Optimize\locks`, else `~/.local/state/oc-optimize/locks`:
- `<uuid>.session.lock`: held by the single controller of a GPU for a whole command, whatever database it uses.
- `<uuid>.write.lock`: held around every native write by any process, and by the watchdog for its whole rollback and readback.
- `<uuid>.estop`: the latch. While it exists every experimental write (non-zero offset, voltage lock) is refused in every process. Writes back to stock are always allowed.

On a trip the watchdog **sets the latch first**, terminates the stressor, waits for the write lock (an in-flight native call finishes, bounded by the 8 s command timeout), then rolls back and verifies while holding it. Every writer **checks the latch after taking the write lock**, so any experimental write either completed before the rollback (and is undone by it) or is refused. This does not depend on polling. The controller also heartbeats and checks the watchdog before and after each write and between readbacks, checks again right after starting each stressor (killing it if latched), latches if the watchdog process has died, and verifies stock (restoring if needed) at the end of every supervised command. A tripped watchdog stays tripped. Any trip, including a thermal or power trip, stops the campaign. Only `hardware-recover` (after verified stock) clears the latch; the integration test's watchdog drill clears its own latch after verifying stock and that a write was refused.

## Journal

SQLite in WAL mode (`synchronous=FULL`), one controller per database (OS file lock). Tables:
- `hardware_trial`: one JSON record per trial. It holds the knobs, `attempted` (written before each write), samples, results, operating-point summaries, readback, rollback verification, and baseline-after checks. States: `pending` → `completed | rejected | inconclusive | aborted | recovered`.
- `hardware_gate`: integration-test records.
- `hardware_result`: saved `vf`, `vram`, `memory-units` and `profile-validation` payloads, each with `provenance` (GPU, driver, evidence mode, calibration, campaign). Lookups (for example the VRAM offset used in V/F profiles) only use results whose provenance matches.
- `hardware_campaign`: the immutable configuration of each campaign and its SHA-256 (an UPDATE trigger aborts). `--resume` requires an identical configuration; replayed trials must come from the same GPU and configuration hash, with matching settings, workloads, durations and authorization.
- Every record carries `mode`: `HARDWARE_MEASURED`, or `EMULATED` when produced by the test emulator. Reports and the dashboard show it.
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
| `light` | one CUDA memory kernel plus 640×360 Vulkan with few layers | both; low power, so the card runs at the top of the curve (measured on the RTX 3070: 1912–1930 MHz of a 1935 MHz cap at about 117 W) |
| `mixed` | CUDA plus Vulkan | both |
| `idle@N` | no load | settings survive, telemetry valid (load transitions) |

## Search on hardware

`Bracket(low, high, step, hint)` rejects a grid with no value inside the bounds, then expands geometrically on passes, descends on early failures and bisects to one 15 MHz step. An inconclusive probe ends the bin. `budget.estimate` simulates the same bracket to predict probe counts. `benchmark.py` measures this method against random search, a grid and the GP on synthetic silicon. The GP remains the simulator's joint-stage optimizer.

## Profiles

`interpolate` labels every point `measured` (its bin confirmed), `interpolated` (both nearest tested bins confirmed: the smaller offset), `tested-unconfirmed` (failed, inconclusive, unreachable or budget-limited: stock or lower) or `untested` (stock). It never interpolates across a tested bin that did not confirm. `build_curve` gives each point an upper bound from its own evidence (offset minus the margin, 0–300 MHz, default 30) and takes the suffix minimum, so lower points are lowered to keep the curve non-decreasing and flat above the cap; no point is ever raised above its bound (`lowered` marks the ones that were reduced). A cap that would need an offset outside the guarded range is skipped (`skipped_caps`); nothing assumes higher-voltage points are unreachable. `check_profile` validates schema, bounds, curve consistency, provenance and validation history before a profile is used. Daily-candidate needs a full-length pass (≥ 60 s per workload, ≥ 10 min soak) in which the light load reached the top of the curve (`curve_top_reached`); any later non-pass revokes it (`revoked`). JSON holds the points, roles, measured confirmation power, tier and validation history. `.nvoc.csv` holds µV, kHz, delta kHz and default kHz for manual use with stock NVOC.

## Native bundle

`manifest.json` must list at least `nvoc-cli` and the stressor, each with a 64-hex SHA-256, and every listed file must verify. It holds the interface, upstream tag and commit, the nvapi gitlink, the toolchain, the patch SHA-256, the NVRTC wheel SHA-256, the stressor features and the SHA-256 of each file. `install.ps1` and `doctor` verify all of them.
