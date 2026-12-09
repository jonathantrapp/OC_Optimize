# Installing OC Optimize on Windows

Requirements: Windows 10 or 11 x64. For anything beyond simulation, an
NVIDIA GPU and driver (see [hardware-compatibility.md](hardware-compatibility.md)).
No Python, Qt, Rust, Visual Studio or CUDA toolkit is needed.

## Option A: portable (unzip and run)

1. Download `oc-optimize-windows-x64.zip` and `SHA256SUMS` from the release.
2. Verify the download in PowerShell; the hash must match the zip's line in
   `SHA256SUMS`:

   ```powershell
   (Get-FileHash .\oc-optimize-windows-x64.zip -Algorithm SHA256).Hash.ToLower()
   ```

3. Unzip anywhere you can write to (the app keeps its hardware journal and
   profiles in `local\` beside itself; GUI settings and the simulated
   session's data go to `%LOCALAPPDATA%\OC_Optimize\gui`).
4. Start the desktop app with `OC Optimize.cmd`, or run
   `oc-optimize\OC Optimize.exe` directly. The command line is
   `oc-optimize.cmd`.

The app starts in a **simulated session**: no GPU is touched. To watch a real
card read-only, start it with the card's UUID:

```powershell
& '.\oc-optimize\OC Optimize.exe' --gpu (nvidia-smi --query-gpu=uuid --format=csv,noheader).Trim()
```

## Option B: per-user installer

`scripts\install.ps1` (also inside the zip) verifies the archive hash, every
native file against the bundle manifest and the patched NVOC interface, then
copies the bundle to `%LOCALAPPDATA%\Programs\OC_Optimize` and adds an
**OC Optimize** Start Menu shortcut. It needs no administrator rights, adds
nothing to startup and touches no GPU setting.

Installing and read-only use need no administrator rights. Supervised hardware
writes do: NVAPI refuses clock writes from a process that is not elevated, so
OC Optimize refuses those commands before any workload unless the terminal or GUI
was started with **Run as administrator** (see [troubleshooting](troubleshooting.md)).

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -Archive .\oc-optimize-windows-x64.zip -Sha256 <hash>
# or straight from a GitHub release:
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -Version v0.2.0-alpha.1
```

Options: `-Destination <folder>`, `-AddToPath` (adds the folder to your user
PATH), `-NoShortcut`, `-ShortcutFolder <folder>` (default: Start Menu
Programs). Re-running it upgrades in place and keeps `local\`. It records what
it installed in `oc-optimize-install.json`.

To uninstall, close OC Optimize and run

```powershell
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Programs\OC_Optimize\scripts\uninstall.ps1"
```

It removes exactly the recorded files, the shortcut (if it still points into
the installation) and the PATH entry, and keeps `local\` (journal, profiles,
evidence). Add `-RemoveData` to delete the whole folder. It refuses a folder
without the install record and an installation that is still running.
Installs made before 0.2.0-alpha.1 have no record: delete the folder and the
shortcut by hand.
GUI settings live in `%LOCALAPPDATA%\OC_Optimize\gui`; locks and the
emergency-stop latch in `%LOCALAPPDATA%\OC_Optimize\locks`.

## What is in the bundle

| Path | Contents |
|---|---|
| `oc-optimize\OC Optimize.exe` | Desktop app (windowed) |
| `oc-optimize\oc-optimize-host.exe` | Job host the desktop app starts, hidden, for backend commands |
| `oc-optimize\oc-optimize.exe` | Command-line backend (`oc-optimize.cmd` sets the native folder) |
| `oc-optimize\_internal\` | Shared Python 3.12 runtime, Qt 6 / PySide6 and the backend |
| `native\` | Patched `nvoc-cli.exe`, CUDA+Vulkan stressor, NVRTC runtime, `manifest.json` |
| `licenses\` | Third-party notices and license texts |
| `docs\`, `scripts\install.ps1`, `README.md`, `START_HERE.md`, `LICENSE`, `NOTICE` | Documentation and installer |

## Checking an installation

```powershell
.\oc-optimize.cmd doctor        # native manifest and interface, read-only
.\oc-optimize.cmd self-test     # watchdog process and emergency-stop latch, no GPU
```

Both are also on the desktop app's **Diagnostics** page.

## Windows SmartScreen

The executables are not code-signed. Windows may show "Windows protected
your PC" the first time; check the SHA-256 first, then use **More info → Run
anyway**. Code signing is a known gap of this alpha.

## Building from source

See [release-process.md](release-process.md).
