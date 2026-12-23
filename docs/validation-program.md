# Validation program for other NVIDIA GPUs

OC Optimize writes to exactly one validated board today (an RTX 3070 FE on
driver 617.42). This document defines how evidence from other cards is
collected, what each stage may and may not do, and what must exist before
optimization is enabled for a new target. It does not relax any existing
gate: a new target goes through all of them, in addition to the steps here.

## Principles

1. **Read-only first, always.** Most of what decides whether a card can be
   supported is visible without writing anything.
2. **One exact identity per target.** A target is a chip, board (PCI device
   and subsystem IDs), memory vendor and type, memory size and driver
   version. A similar card is a different target.
3. **Writes need a person at the machine.** Every write stage is supervised,
   bounded by an explicit authorization, journaled, watched by the
   independent watchdog and rolled back to verified stock.
4. **Evidence, not settings, unlocks writes.** Enabling a target is a code
   change (`devices.TARGETS`) reviewed against the evidence below, plus a
   passing integration gate on the tester's own card.
5. **Simulated and emulated results never count** toward a target.

## Stage R: read-only characterization (any tester, unsupervised)

Run on a stock card with no other tuning tool active (Afterburner curve
reset, no profile applied at startup).

| Check | How | Pass criteria |
|---|---|---|
| Identity and classification | `oc-optimize diagnostic-export --gpu <UUID>` | Identity fields readable; level `read-only` with reasons listed |
| Native interface on this driver | `oc-optimize doctor` | `interface_ok: true`, manifest verified |
| Graphics V/F table shape | export `vf_curve` | Non-decreasing default curve; table span plausible (300–1,300 mV; the validated RTX 3070 FE reports 450–1,237.5 mV) with at least 8 points at or below the 1,100 mV lock ceiling; bin step matches the architecture table |
| Stock offsets and boost | export `offsets` | P0 core and memory offsets 0, voltage boost 0 % |
| Idle telemetry completeness | export `telemetry` (10+ samples) | Core temperature, power draw, enforced limit, voltage and *effective* graphics clock all present and plausible; hotspot noted if present |
| Power limit | export `telemetry.power_limit_w` | Matches the board's factory limit |

Evidence to submit: the diagnostic export JSON (sanitized; see the
[tester guide](tester-guide.md)) and the doctor JSON's `native` block.
Several exports from different drivers or days are welcome; the `gpu.ref`
pseudonym groups them without revealing the UUID.

**Exit:** a board identity is recorded as a *candidate* when every check
passes on at least two exports from different boots.

`oc-optimize compat-report <export> [<export> ...] [--json out.json]` applies
these checks, grouped into six capability domains (V/F topology, NVAPI
controls, memory domains, effective-clock telemetry, sensors, board
constraints), groups exports by exact identity (pseudonym, chip, PCI IDs,
memory, VBIOS, driver) and reports `candidate_ready` with its blockers.
Different boots are told apart by the export's `system.boot_ref`. Emulated
exports are assessed but never counted, and the report's `writes_enabled` is
always `false`: it informs the maintainers' decision and changes nothing in
the app.

## Stage S1: supervised idle probes (maintainer or trained tester)

Purpose: measure how this driver normalizes the V/F table, the way
`tests/fixtures/ga104-vf-normalization.json` did for GA104/617.42.

- Only small negative offsets and single-point offsets at idle, each read
  back and reset; no load, no voltage lock above the stock peak.
- Needs a code path that does not exist for read-only cards today: a
  maintainer builds a **probe build** in which the candidate identity is
  added to `TARGETS` with a `semantics` key of `unmeasured` and an envelope
  no wider than the validated target's. That build is never released.
- The tester is at the machine for the whole run.

Evidence: the probe journal (`hardware_trial` records, labelled
`HARDWARE_MEASURED`) and a fixture that the `vfcurve` model, or a new
per-target model, reproduces **exactly** for every readback.

## Stage S2: supervised stock load measurements

- Load drift of the default plane at zero deltas under each workload
  (`LOAD_DRIFT_MHZ` analogue).
- Effective/target clock ratio when stable (`STRETCH_RATIO` analogue).
- Power-limit behavior: reason bits and the draw fraction at the limit
  (`POWER_LIMITED_FRACTION` analogue).
- P-state behavior of each workload: which run in P0 and which in P2
  (CUDA force-P2), so P0 memory offsets are tested where they apply.
- Memory-domain V/F table rows used by other tools (the Afterburner path).

Evidence: `hardware-stock-test` and `hardware-check` journals and a written
summary of each measured constant with its spread.

## Stage S3: integration gate

With the measured constants and a per-target envelope (power, core and
hotspot stop, voltage ceiling at or below the native guard), the
integration gate must pass on the candidate card. The gate is bound to that
card's UUID, driver, binaries and app version, as for the validated target.

## Enabling optimization for a target

All of the following must exist and be reviewed:

1. Stage R exports from at least two boots, all checks passing.
2. A V/F normalization fixture and a model that fits it exactly, with tests.
3. Measured load drift, stretch ratio, power-limit behavior, P-state
   behavior and memory-domain table use, each with its spread.
4. A `ValidatedTarget` entry: exact identity, `semantics` key, envelope,
   measured driver. Tests pinning identity and semantics.
5. A passing integration gate on the tester's card with that build.
6. Emulator support for any behavior that differs from GA104, so the
   failure paths are tested without hardware.

Only then is the target released as `validated`. Its first release notes say
which cards produced the evidence and what was not tested. Other cards of
that identity still need their own gate before any write.

## What is never done

- Promoting a card because it is "similar" (same chip, same family).
- A user setting, environment variable or config file that makes a card
  writable.
- Raising a voltage, power or temperature limit in Python above the native
  guard, or above what the target's measurements support.
- Counting simulated or emulated runs as evidence for a target.
