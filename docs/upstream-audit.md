# NVOC v0.3.1-alpha.1 source audit

Audited tag commit `4c05f97576511f59c519953c9205bf9959ffb96b` and nvapi-rs gitlink `369323ca603886db4d58a7c3fdd9c4ae8fd92eb1`.

| Upstream area | Finding and change |
| --- | --- |
| [Autoscan profile preparation](https://github.com/Skyworks-Neo/nvoc/blob/4c05f97576511f59c519953c9205bf9959ffb96b/auto-optimizer/src/oc_profile_function.rs#L1036) | Desktop preparation applies +100% voltage boost on Pascal and newer cards, writes driver maximum TDP and temperature, rewrites the PFF curve and seeds a memory offset. The patched dispatch blocks both upstream autoscan variants and the optimize wrapper before backend discovery. The replacement planner has no boost, thermal-policy or power-policy write. |
| [Scanner and Windows events](https://github.com/Skyworks-Neo/nvoc/tree/4c05f97576511f59c519953c9205bf9959ffb96b/auto-optimizer/src/oc_scanner) | Upstream pressure testing includes TDR/FECS detection and optional recovery logic. OC Optimize stops on new matching System events during supervised testing and stops on a synthetic generation change in simulation. |
| [Cleanup](https://github.com/Skyworks-Neo/nvoc/blob/4c05f97576511f59c519953c9205bf9959ffb96b/auto-optimizer/src/cleanup.rs) | Some cleanup paths change fans and don’t restore every originally modified limit. The replacement journals the intended write scope and verifies restore by readback. |
| [CLI bootstrap](https://github.com/Skyworks-Neo/nvoc/blob/4c05f97576511f59c519953c9205bf9959ffb96b/cli/src/main.rs#L35) | A stock CLI launch can remove persistent GPU overclock keys from G-Helper even when invoked for a read. The patched guarded interface bypasses that bootstrap, resolves the NVML UUID on every invocation and allowlists query functions plus exact bounded supervisor setter invocations. Stock NVOC selectors only accept numeric values. |
| [Core NVAPI/NVML](https://github.com/Skyworks-Neo/nvoc/tree/4c05f97576511f59c519953c9205bf9959ffb96b/core/src) | Reused via NVOC CLI for exact target, settings, GPC/memory V/F readback, offset writes and thermals. NVML supplies driver version, enforced power cap and live board draw. Clock writes use the P-State control already present in NVOC. Power draw and policy cap are separate quantities. |
| [CUDA stressor](https://github.com/Skyworks-Neo/nvoc/tree/4c05f97576511f59c519953c9205bf9959ffb96b/cli-stressor-cuda-rs) | The supervisor uses upstream structured detector verdicts, CPU reference validation, throughput and memory verification counters with a pinned device UUID. Graphics, games and high-coverage VRAM need independent verification. |
| [Kernel power machinery](https://github.com/Skyworks-Neo/nvoc/tree/4c05f97576511f59c519953c9205bf9959ffb96b/core/src/kmd) | The guarded interface excludes kernel commands, limit setters, firmware tools, persistence commands and thermal simulation controls. |

## Guarded interface v3 (`patches/nvoc-guarded-interface.patch`)

The patch touches `cli/src/lib.rs`, `cli/src/main.rs` and `auto-optimizer/src/main.rs`. `git apply --check` succeeds on a clean checkout of `4c05f975…` with submodules. `scripts/build-native.sh` verifies this, then runs `cargo fmt --check`, clippy with `-D warnings`, the `nvoc-cli` tests (including the guard tests), a release build with `cli-stressor-cuda-rs/vulkan`, black-box rejection checks and an `x86_64-pc-windows-gnu` cross build.

- `--oc-optimize-interface` prints `oc-optimize-nvoc/3 4c05f97576511f59c519953c9205bf9959ffb96b`. The Python adapter refuses any other marker, including v2.
- `OC_OPTIMIZE_GUARDED=read-only|supervised` is required. The exact prefix is `--nvapi --gpu GPU-… --output json --no-color <command>`. Exactly one UUID selector is allowed, and it must resolve to a unique NVML device.
- Read-only mode allows only the readers: `get-info`, `get-uuid`, `get-status`, `get-settings`, `get-public-vftable`, `get-pstate-global-freq-offset`, `get-public-gpc-rail-volt-boost`, `get-lock-status` and `get-boost-locks`. Any CSV export argument is rejected.
- Supervised mode additionally allows `set-pstate-global-freq-offset --domain core|memory --pstate P0 <int>` (core −300…+250, memory −1,000…+1,500), `set-public-vftable-point-offset <point ≤ 255> <−600…+250>`, `set-gpc-volt-lock <point>`, `reset-public-vftable-offset` and `reset-public-vftable-gpc-lock`. At execution time, point writes must target a graphics-segment point, and a lock target must be a point whose voltage is ≤ 1.1 V. Voltage-form lock targets are refused.
- Power, thermal, voltage-boost, overvolt, fan, kernel, firmware, persistence and autoscan commands are never allowed. Rejection exits with code 2 and prints `OC Optimize guarded mode rejected this command: …`.

## Runtime dependencies

The stressor loads CUDA dynamically (cudarc) and needs NVRTC at runtime. The bundle carries `nvrtc64_120_0.dll` and `nvrtc-builtins64_129.dll` from the hash-pinned `nvidia-cuda-nvrtc-cu12==12.9.86` win_amd64 wheel (SHA-256 `72972ebd…6349`), with NVIDIA's license. The CUDA driver itself comes from the installed NVIDIA display driver.

The simulator and dashboard run without the checkout, driver, Rust or CUDA.
