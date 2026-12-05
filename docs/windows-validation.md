# Supervised Windows validation

The first session validates the hardware identity, the NVOC readback contract, stock driver stability and rollback. Use Windows 11 x64 and Python 3.11 or newer. This workflow is scoped to the RTX 3070 Founders Edition, Samsung GDDR6 and driver 617.42. Save work, disable automatic profile application in any tuning software, reset the card to its defaults and close other tuning utilities before testing. Keep the display and terminal under direct supervision.

## Build the native tools

Install Git, Rust with the Windows MSVC target, the Visual Studio C++ Build Tools and the Windows SDK. The CUDA stressor uses the CUDA 12.9 API surface. Install the NVIDIA CUDA 12.9 runtime/toolkit components required by the upstream Windows stressor, including NVRTC if requested by its loader. CUDA setup and DLLs still need validation on the target machine. [NVOC stressor build instructions](https://github.com/Skyworks-Neo/nvoc/tree/v0.3.1-alpha.1/cli-stressor-cuda-rs)

From PowerShell in the OC_Optimize checkout, build the pinned source in a sibling directory.

```powershell
$project = (Get-Location).Path
git clone -c core.autocrlf=false --branch v0.3.1-alpha.1 --recurse-submodules https://github.com/Skyworks-Neo/nvoc.git ..\nvoc-guarded
Set-Location ..\nvoc-guarded
git rev-parse HEAD
git apply --check (Join-Path $project 'patches\nvoc-guarded-interface.patch')
git apply (Join-Path $project 'patches\nvoc-guarded-interface.patch')
cargo +1.95.0 build --locked --release -p nvoc-cli -p cli-stressor-cuda-rs
$nvoc = (Resolve-Path '.\target\release\nvoc-cli.exe').Path
$cuda = (Resolve-Path '.\target\release\cli-stressor-cuda-rs.exe').Path
& $nvoc --oc-optimize-interface
Set-Location $project
```

The commit must be `4c05f97576511f59c519953c9205bf9959ffb96b`. The executable interface marker is `oc-optimize-nvoc/2` followed by that commit. Use the exact binaries you built from the reviewed checkout. The patch disables the upstream auto-optimizer entry points that use the unbounded scanner. OC Optimize calls the patched CLI directly for reads and bounded P0 writes.

## Capture and validate stock behavior

Read the card UUID with `nvidia-smi -L`, copy the full `GPU-…` identifier, and keep all evidence in a local directory.

```powershell
$gpu = 'GPU-<replace-with-your-exact-uuid>'
python -m oc_optimize hardware-check --nvoc $nvoc --gpu $gpu --samples 10 --out local/baseline-readback.json
python -m oc_optimize --db local/windows.sqlite3 hardware-trial --supervised --nvoc $nvoc --stressor $cuda --gpu $gpu --seconds 30 --offset-mhz 0 --out local/stock-cuda.json
```

Inspect the baseline JSON for the expected UUID, driver, Samsung memory, enforced power at or below 220 W, zero voltage boost, default offsets and populated GPC V/F table. The curve includes all points exposed by the public NVAPI interface. Missing driver segments and unavailable hotspot readings remain visible in the evidence. A missing required read, failed CUDA detector self-test, CUDA workload error or new Windows display-driver event ends the validation.

Before any automatic clock trial, run GTA V Enhanced at stock in the same reproducible settings long enough to cover the previously observed reset window. Monitor board draw, core and hotspot temperatures under the same limits. Record the outcome and check Windows Reliability Monitor for a recent `LiveKernelEvent 141` and the System event log for display-driver resets. A stock reset must be investigated before tuning. Repeat Steel Nomad DX12 at stock with the same warmed run protocol, and run a separate 30-minute or longer heat-soaked VRAM integrity test with a verified memory tester. Record ambient temperature, case/fan setup, API, benchmark version, driver, board draw, core/hotspot peaks and errors. Earlier short memory passes and the older benchmark runs are historical context.

## Try independent offsets under supervision

Proceed after stock validation for this machine. Stay at the machine during each trial. Use an elevated PowerShell window if the NVAPI clock write needs it. The trial writes one P0 domain, reads back both domains, runs the same CUDA workload against a matched stock control, then verifies rollback. Clock values are NVAPI clock-domain MHz. Afterburner display values may use different units.

```powershell
python -m oc_optimize --db local/windows.sqlite3 hardware-trial --supervised --nvoc $nvoc --stressor $cuda --gpu $gpu --domain core --offset-mhz 15 --seconds 30 --out local/core15.json
python -m oc_optimize --db local/windows.sqlite3 hardware-trial --supervised --nvoc $nvoc --stressor $cuda --gpu $gpu --domain memory --offset-mhz 100 --seconds 30 --out local/memory100.json
```

The bounded campaign is available after these independent smoke tests. It runs core-only and memory-only candidates before joint proposals, then repeats chosen candidates at double duration with matched stock controls. Start with one joint candidate. The campaign stops on the first adverse hardware trial and leaves individual records in SQLite. Its exported profiles are candidates for independent testing, with no application mechanism.

```powershell
python -m oc_optimize --db local/windows.sqlite3 hardware-scan --supervised --nvoc $nvoc --stressor $cuda --gpu $gpu --seconds 30 --joint-trials 1 --out local/campaign.json
```

The hardware trial starts below 70 °C core and 85 °C hotspot when exposed. It stops at 78 °C core, 93 °C hotspot, a power sample over 220 W, a new display driver fault, failed knob readback, failed CUDA verification or a throughput regression greater than 3% against the matched stock workload. NVML board cap checks are sampled and software-based. The physical factory policy remains the hardware enforcement layer. Short transients, unlogged resets and workload-specific errors may escape sampling.

## Recovery and final validation

1. On artifacts, a driver reset or a guard failure, stop the workload and check whether stock offsets were verified. If the application was forcibly terminated, wait for any bounded CUDA stressor process to exit before recovery.
2. If rollback is unverified, use the same database and UUID to recover the durable P0 write journal. Recovery verifies identity and zeros the attempted offsets before checking both domains and the guard settings.

   ```powershell
   python -m oc_optimize --db local/windows.sqlite3 hardware-recover --supervised --nvoc $nvoc --gpu $gpu --out local/recovery.json
   ```

3. If readback is still unavailable, exit other tuning tools, restore their defaults and reboot if necessary. Keep startup tuning disabled. Capture a new stock readback before continuing. Never modify Windows TDR settings or intentionally provoke a system crash.
4. Verify retained candidate settings independently under repeatable warmed Steel Nomad DX12 runs, varying graphics workloads and a long memory integrity test. Re-test the game that previously reset at the same settings. Compare like-for-like runs, score dispersion, per-workload power and temperatures. Mark results as provisional if any scenario is missing.

The hardware campaign covers a deliberately narrow offset grid and the NVOC CUDA mixed workload. It does not put real voltage bins under forced load or claim statistical stability. Hitting a tested ceiling never authorizes settings above that ceiling.
