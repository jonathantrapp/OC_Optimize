# Hardware compatibility (0.2.0-alpha.2)

OC Optimize does **not** support NVIDIA GPUs in general. One exact board is
a validated target. Every other recognised NVIDIA GPU is read-only. This page
says, for each kind of card, what the app will do and what evidence exists.

Three kinds of evidence appear below. They are not interchangeable:

| Evidence | Meaning | Label in the app and journal |
|---|---|---|
| **Physically validated** | Run on a real card of that exact identity, under supervision, with results journaled | `HARDWARE_MEASURED` |
| **Read-only** | The app classifies the card and may read it (identity, V/F table, telemetry). Nothing is written. Read-only support on a real card of that kind has not necessarily been run | `HARDWARE_READBACK` for exports |
| **Simulated / emulated** | Exercised only against the built-in simulator or the test-only NVOC emulator. Says nothing about real silicon | `SIMULATED`, `EMULATED` |

## Matrix

| GPU | Level in the app | Writes possible? | Physical evidence | Simulated / emulated coverage |
|---|---|---|---|---|
| RTX 3070 Founders Edition: GA104, PCI 10DE:2484, subsystem 10DE:146B, Samsung GDDR6 8 GB, driver **617.42** | `validated` | Yes: supervised only, after the integration gate passes on that card, driver and binary set | **Yes, one card.** 0.2.0-alpha.1: integration gate, Stop and GUI checks (2026-12-08). 0.1.0-alpha.7: integration gate, per-voltage V/F scan, VRAM scan, profile validation, game holds. See [RELEASE_NOTES_alpha7.md](RELEASE_NOTES_alpha7.md) | Full: every hardware command runs against the emulator in the test suite, with fault injection |
| Same RTX 3070 FE on another driver | `read-only` unless the operator passes `--driver <version>`; the gate then re-checks the V/F semantics | Only after `--driver` and a passing gate | None on other drivers | Classification tests |
| Other GA104 boards (partner RTX 3070, 3060 Ti, 3070 Ti) | `read-only` | No | None | `rtx3070-partner` simulation preset; emulated gate refusal (partner 3070, 3070 Ti) |
| Other Ampere (GA102, GA106, GA107) | `read-only` | No | None | `rtx3080-fe` simulation preset; emulated gate refusal (GA102) |
| Ada Lovelace (AD10x) | `read-only` | No | None | `rtx4070` simulation preset; emulated gate refusal (AD104) |
| Turing, Blackwell | `read-only` (recognised architectures) | No | None | Classification tests; emulated gate refusal (TU104, GB202) |
| Pascal, Volta | `read-only` (recognised architectures) | No | None | None beyond the architecture table |
| Unknown NVIDIA chip, unreadable identity, non-NVIDIA device | `unsupported` | No | — | Classification tests |

"Read-only" means: live telemetry, the V/F curve view, history, reports,
diagnostics and the [sanitized diagnostic export](tester-guide.md). The
Optimize, Stability and Recover actions are disabled with the reason shown.

"Emulated gate refusal" (`tests/test_compat_campaign.py`): the test-only NVOC
emulator presents a synthetic identity from
`tests/fixtures/synthetic-gpu-identities.json` (ten cards across RTX 20, 30,
40 and 50) and the supervised integration gate must refuse it before its
first write. These fixtures are not measurements and not authorization; the
test fails if any of them could write.

## What 0.2.0-alpha.2 itself was tested on

The set of supported cards is unchanged. On 2026-12-23, development code from
this release cycle passed the integration gate on the reference RTX 3070 FE,
and two curves ran through the new load drops there
([release notes](RELEASE_NOTES_0.2.0-alpha.2.md#physical-evidence)). Physical
checks of the release build itself, if any, are in its `VERIFICATION.md`.
Re-run the integration gate before any write: a gate is bound to the app
version.

## What 0.2.0-alpha.1 was tested on

- The desktop app, its job host and the CLI were tested as a frozen Windows
  x64 bundle from an isolated folder, against the simulator and the emulator.
- **Physical validation, 2026-12-08** (published build `32b667f`, one RTX 3070 FE,
  driver 617.42): the integration gate passed (CLI, hotspot stop 95 °C, GPU fan at 100 %), ordinary
  Stop and rollback tests passed, and the desktop app ran a safety check with a
  Stop and a full run. The deliberate controller-kill test was **not** run on this
  build. Earlier attempts that day stopped on CUDA Force P2, the hotspot stop at
  stock, and missing administrator rights ([troubleshooting](troubleshooting.md));
  see the [release notes](RELEASE_NOTES_0.2.0-alpha.1.md#physical-validation-2026-12-08).
  The V/F and VRAM scan evidence comes from 0.1.0-alpha.7. Since then the backend gained the
  capability model (`oc_optimize/devices.py`): the validated-target check now
  goes through `classify`, with the same identity fields. The safety envelope,
  gate, watchdog and arbitration are unchanged. Stop handling changed: a stop
  no longer terminates a running NVOC command and no longer abandons a
  rollback (see the release notes). Ordinary stops were tested on the card;
  a stop that kills the controller process is tested against the emulator only.

## How a card becomes validated

Never by a setting. It takes measurements on that card, a code change and a
passing gate. The procedure, and the evidence each step needs, is in
[validation-program.md](validation-program.md). The per-assumption audit of
what is RTX 3070 FE-specific is in [hardware-support.md](hardware-support.md).
