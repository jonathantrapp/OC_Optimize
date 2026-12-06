# Alpha.6 supervised integration

Be at the PC for the entire test. Open **PowerShell as Administrator**. Use the installed copy. Set your usual cooling in VANTA, reset tuning offsets in other tools and keep the stressor's application-specific CUDA Force P2 State setting off.

```powershell
Set-Location "$env:LOCALAPPDATA\Programs\OC_Optimize"
$gpu = (nvidia-smi --query-gpu=uuid --format=csv,noheader).Trim()
$db = (Resolve-Path '.\local\windows.sqlite3').Path
.\oc-optimize.cmd --version
if ($LASTEXITCODE -ne 0) { throw 'Version check failed' }
```

Confirm the version is **0.1.0-alpha.6**. Then run once:

```powershell
.\oc-optimize.cmd --db $db hardware-integration-test --supervised --gpu $gpu --out local\gate-alpha6.json
$gateExit = $LASTEXITCODE
.\oc-optimize.cmd --db $db hardware-report --out local\report-alpha6
if ($gateExit -ne 0) { throw 'Integration stopped. Read the failed stage and hardware report.' }
```

Proceed to characterization only after **Integration test PASSED**. If the application reports an unverified rollback or emergency stop, stop workloads and use the same window and database:

```powershell
.\oc-optimize.cmd --db $db hardware-recover --supervised --gpu $gpu --out local\recover-alpha6.json
if ($LASTEXITCODE -ne 0) { throw 'Read the recovery message before continuing' }
.\oc-optimize.cmd --db $db hardware-check --gpu $gpu --samples 3 --out local\stock-after-alpha6.json
```
