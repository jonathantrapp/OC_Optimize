# Architecture and data formats

## Simulation and search

- The simulator uses a deterministic 15-bin stock V/F model from 700–1,050 mV. Relative core/headroom behavior, VRAM errors, thermal derating and throughput fallbacks are synthetic. Memory readout uses 1,750 MHz base and one fourth of the modeled offset for display. Neither the grid nor that unit mapping may be translated directly to driver writes.
- Each voltage bin first gets a reference run. At passing bins the core-only stage expands offsets geometrically and bisects the observed failure bracket in 15 MHz bins. The memory-only stage uses the reference voltage and 100 MHz steps with zero core offset. These sparse probes characterize an observed boundary and can miss nonmonotonic islands.
- The joint stage only proposes points within the independently passing brackets. It fits a Gaussian process to scaled performance, performance per watt and stability proxies. The acquisition function rotates objective weights, adds posterior uncertainty and penalizes predicted failures. It is deterministic for a fixed simulator seed and version and has no Optuna runtime dependency.
- Each screen covers compute, memory, graphics and mixed scenarios at 22 °C and 30 °C ambient. The score checks compare the same scenario at the same voltage plus nearby lower independent offsets. Global objectives normalize per scenario against the modeled reference. The stability proxy combines minimum observed thermal margin with score dispersion. It is neither a calibrated failure probability nor a guarantee.
- Extended confirmation repeats all scenarios three times with longer sequences and ranks only passing trials. The report includes a Pareto frontier and selects performance, efficiency, headroom and balanced profile roles. When domains are restricted or results tie, multiple roles can select the same setting.

## Watchdog and journal

SQLite runs in WAL mode with full durability for the controller. Experiments, trial attempts, samples, state transitions and imported records are separate. The controller commits a pending trial with its restore target before a setting write. The isolated simulator process has per-request deadlines. The controller restores and verifies its baseline before committing the outcome. Recovery retains samples and marks a pending attempt aborted after verifying baseline restoration. The deterministic planner reconstructs search state from completed trials. An OS file lock prevents concurrent controllers using one database. Keep the database and its WAL together during backup or export with SQLite's backup API.

Synthetic fault injection supports `compute`, `memory`, `thermal`, `write`, `hang` and `reset`. A bad sample stops the workload. Driver resets, unreadable telemetry, readback mismatches and watchdog failures pause the experiment. Use the original experiment ID to resume after clearing the injected fault.

## Windows path

The native integration reuses NVOC's CLI, NVAPI control/readback, NVML board power and CUDA workload and verification logic. Explicitly supervised hardware commands use verified stock P0 state as the restore target. The trial writes bounded offsets only and snapshots the attempted domains before submission. A matched stock workload, detector verdict, Windows event cursor and live telemetry produce hardware evidence. `hardware-recover` is a zero-offset recovery path using the same SQLite journal. A forcibly terminated parent cannot sample telemetry or perform rollback, so recovery is explicit. The stressor has a bounded own duration, but a wedged driver may require an operator restart.

Running `hardware-check` reports the full public driver curve and telemetry in a separate JSON file. The hardware campaign performs adaptive joint selection only over the narrow supervised offset grid. It reports the driver curve and actual CUDA measurements, with no voltage-forced characterization. Windows device contract testing in this repository is mock-based.

## Evidence and dashboard

- `experiment.json` includes configuration, attempts, scenario metrics and selected samples.
- `telemetry.json` retains all samples indexed by trial ID.
- `voltage-frequency.csv` includes each modeled bin, with unobserved bins and configuration exclusions explicit.
- `characterization.md` summarizes independent boundaries and practical profile tradeoffs.
- `profiles.json` contains confirmed simulation profiles and provenance.
- Benchmarks imported from CSV are displayed separately. Hardware test records are stored in their own SQLite tables and exported as local JSON.

The dashboard reads a consistent SQLite snapshot over a local HTTP endpoint, refreshes automatically and lets you select a thermal trace by trial. It uses no external assets and has no mutation endpoint. Do not expose a dashboard database containing private historical records on an untrusted network.
