# Hardware support and RTX 3070-specific assumptions (audit, dev/0.2)

OC Optimize was built and validated on one card: an RTX 3070 Founders Edition (GA104, Samsung GDDR6, 8 GB) on driver 617.42. This audit lists every place the backend assumes that card. It also records how 0.2 moves toward other NVIDIA architectures without weakening a single safety check.

## Support levels (`oc_optimize/devices.py`)

| Level | Meaning | What works |
|---|---|---|
| `validated` | Exact board identity whose driver V/F normalization was **measured and modelled** and whose envelope was characterized | Everything, after the integration gate passes; supervised writes only |
| `read-only` | A recognized NVIDIA GPU (Pascal to Blackwell): other boards, chips, memory vendors or drivers | Monitoring, V/F curve viewing, history, diagnostics, reports |
| `unsupported` | Unreadable identity, unknown architecture, or a non-NVIDIA vendor | Diagnostics only |

`Capability.writes_allowed` is true only at `validated`. `hardware.verify_target` refuses every other GPU before any session starts, and the GUI hides write-capable controls behind the reason text. Adding a target is a code change: a `ValidatedTarget` entry plus the measurements and tests below. It is never a setting.

## Assumptions found

| Location | Assumption | Status in 0.2 | What another target needs |
|---|---|---|---|
| `hardware.verify_target` | name "RTX 3070", GA104, Samsung GDDR6, 8 GB, PCI 10DE:2484 / 10DE:146B | Moved into `devices.TARGETS` (`RTX_3070_FE`); verify_target uses `classify` | Its own `ValidatedTarget` |
| `hardware.EXPECTED_DRIVER = "617.42"` | V/F semantics measured on 617.42 | Unchanged default. A different driver is read-only unless the operator passes `--driver`; the gate then re-checks | Re-run the idle normalization probes (`tests/fixtures/ga104-vf-normalization.json` method) on that driver |
| `vfcurve.MAX_STEP_MHZ = 60` | Driver lifts a point more than 60 MHz below its upper neighbor | GA104/617.42 fact | Measure per architecture/driver; store with the target (`semantics`) |
| `vfcurve` shared delta table | P0 core offset and point offsets share one table; core write fills all 127 rows | GA104/617.42 fact | Probe: core write, then point read-back |
| `nvoc.CORE_STEP_MHZ = 15` | V/F bin granularity | Same on Turing to Blackwell (public table); Pascal differs (`Architecture.core_step_mhz`) | Read from the architecture entry before allowing a target |
| `hardware.LOAD_DRIFT_MHZ = 90` | Default plane drifts −45/+90 MHz under load | GA104 measurement | Measure at zero deltas under the stock workloads |
| `hardware.STRETCH_RATIO = .975` | Effective/target 0.988–0.999 when stable | GA104 measurement | Measure at locked voltages |
| `hardware.POWER_LIMITED_FRACTION = .95` | Reason bits stayed 0 at 218 W of 220 W | GA104/FE measurement | Measure on that board |
| `campaigns.stock_test` | `factory_limit_w != 220` → refuse | **Still 3070 FE-specific.** Correct for the only validated target | Compare with `ValidatedTarget.factory_board_w` once a second target exists |
| `safety.FACTORY_BOARD_W = 220`, `Envelope.board_w ≤ 220` | Board power ceiling | Envelope ceiling stays 220 W for the validated target. `Capability.envelope` reports the card's own enforced limit for read-only display | Per-target envelope (power, core, hotspot, voltage ceiling) |
| `safety.MAX_VOLTAGE_MV = 1100`, `nvoc.NATIVE_MAX_LOCK_MV` | Guarded interface refuses locks above 1,100 mV | Unchanged (a native guard) | Per-target ceiling ≤ the native guard; never raised in Python alone |
| `safety.MIN_PLAUSIBLE_MV = 400` | Ampere core never reads lower | Holds for Turing to Blackwell | Re-check for any new family |
| Memory domain rows 130/131 | Afterburner's memory offset path, P2/P0 | GA104/617.42 fact | Probe the memory-domain table |
| CUDA force-P2 (6801 MHz P2 vs 7001 MHz P0) | GeForce compute runs in P2; VRAM workload adds Vulkan to hold P0 | GeForce-wide behavior, clocks are GA104 | The gate measures P0 memory per card already |
| `memtest` bandwidth baseline, `vram` heat-soak timing | GA104 numbers in comments only | Not used as thresholds | — |
| `benchmark.BOARD_W = 220`, `sim.py` | Synthetic GA104-like silicon | Simulation only, labelled SIMULATED | — |

## Path to a second validated target

1. The card runs read-only: identity, stock V/F table, telemetry (`hardware-check`), and the GUI's monitor and curve views.
2. Supervised, idle-only normalization probes with small negative offsets, following the alpha.7 GA104 method. The result is a fixture plus a model check in `vfcurve` (or a per-target model).
3. Load-drift, stretch and power-limit measurements at stock.
4. A `ValidatedTarget` entry with the envelope and `semantics` key, plus tests that pin identity and semantics.
5. The integration gate on that card. Only then do supervised scans unlock, bound to UUID, driver and binaries as today.

Nothing in this path auto-promotes a card. A similar chip, the same board on another driver, or a user setting never makes a card writable.
