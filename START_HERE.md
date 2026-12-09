# 0.2.0-alpha.1: start here

**Just looking?** Start `OC Optimize.cmd`. The desktop app opens in a simulated session and touches no GPU. To watch your card read-only, see [docs/install.md](docs/install.md). Writes are possible only on the validated RTX 3070 FE ([compatibility](docs/hardware-compatibility.md)).

## Supervised integration (validated RTX 3070 FE only)

The integration gate is bound to the app version: a gate passed with an earlier version does not count. The desktop app runs the same gate from **Optimize**; the commands below are the CLI equivalent.

Be at the PC for the entire test. Open **PowerShell as Administrator**. Use the installed copy. Set your usual cooling in VANTA, reset tuning offsets in other tools and keep the stressor's application-specific CUDA Force P2 State setting off.

```powershell
Set-Location "$env:LOCALAPPDATA\Programs\OC_Optimize"
$gpu = (nvidia-smi --query-gpu=uuid --format=csv,noheader).Trim()
$db = (Resolve-Path '.\local\windows.sqlite3').Path
.\oc-optimize.cmd --version
if ($LASTEXITCODE -ne 0) { throw 'Version check failed' }
```

Confirm the version is **0.2.0-alpha.1**. Then run once:

```powershell
.\oc-optimize.cmd --db $db hardware-integration-test --supervised --gpu $gpu --out local\gate-0.2a1.json
$gateExit = $LASTEXITCODE
.\oc-optimize.cmd --db $db hardware-report --out local\report-0.2a1
if ($gateExit -ne 0) { throw 'Integration stopped. Read the failed stage and hardware report.' }
```

Proceed to characterization only after **Integration test PASSED**. If the application reports an unverified rollback or emergency stop, stop workloads and use the same window and database:

```powershell
.\oc-optimize.cmd --db $db hardware-recover --supervised --gpu $gpu --out local\recover-0.2a1.json
if ($LASTEXITCODE -ne 0) { throw 'Read the recovery message before continuing' }
.\oc-optimize.cmd --db $db hardware-check --gpu $gpu --samples 3 --out local\stock-after-0.2a1.json
```
