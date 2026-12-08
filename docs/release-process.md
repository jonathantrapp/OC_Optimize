# Release process

Releases are built by CI from a tag. A local build follows the same script,
so a maintainer can reproduce and compare it.

## Inputs (all pinned)

| Input | Pin |
|---|---|
| Python | 3.12 (CI: `actions/setup-python`, `python-version: '3.12'`) |
| Freezer and Qt | `packaging/requirements-build.txt`: PyInstaller 6.22.3, pyinstaller-hooks-contrib 2026.10, PySide6-Essentials 6.12.1 |
| Native tools | `scripts/build-native.ps1`: upstream NVOC commit and submodule, patch SHA-256, Rust toolchain, rustup-init SHA-256, NVRTC wheel SHA-256; recorded in `native/manifest.json` |
| GitHub Actions | pinned to commit SHAs in `.github/workflows/*.yml` |
| Release scanners | Gitleaks 8.30.1 by SHA-256; `tools/privacy_check.py` from the tagged source |

## Build

```powershell
python -m venv .venv; .venv\Scripts\Activate.ps1
python -m pip install -r packaging/requirements-build.txt
./scripts/build-native.ps1 -Out $env:TEMP\native -Work $env:TEMP\nvoc     # or reuse a verified native/ folder
./packaging/build-windows.ps1 -Native $env:TEMP\native -Out dist
```

`build-windows.ps1` freezes `packaging/oc-optimize.spec` (three programs,
one runtime), adds the native bundle, launchers, the files in
`packaging/bundle-files.txt` and `packaging/licenses/`, then writes
`dist/oc-optimize-windows-x64.zip` and `dist/SHA256SUMS`. It sets
`PYTHONHASHSEED=0` and `SOURCE_DATE_EPOCH` (the commit time).

Reproducibility status: inputs are pinned, but the build is **not yet
bit-for-bit reproducible**. PyInstaller embeds build timestamps in the
executables' PE headers and the zip keeps file modification times. Compare two
builds by file list and by the SHA-256 of `native\*` and the Python modules,
not by the zip hash.

## Verification gates (CI, `.github/workflows/ci.yml`)

1. Python tests on Windows and Linux, Python 3.11 and 3.13.
2. Native build, Rust tests and guard checks (Linux cross-build and Windows MSVC).
3. Windows bundle: GUI tests offscreen; the emulated jobs (gate, stop, GUI
   lost, thermal stop, diagnostic export) **through the frozen job host**;
   the frozen GUI rendering every page; frozen `simulate`, `hardware-report`,
   `benchmark`, `estimate`, `self-test` (real watchdog process) and `doctor`
   (manifest and interface); a guarded power-limit write must be refused.
4. Privacy workflow on every push and pull request (`privacy.yml`).
5. Release job (tags only): `sha256sum -c`, `tools/privacy_check.py --archive`
   on the bundle and source zip (it reads inside the PyInstaller archives),
   Gitleaks over the unpacked bundle, then the release is created with
   `oc-optimize-windows-x64.zip`, the source zip and `SHA256SUMS`.

## Local release checklist

1. `python -m unittest discover -s tests` passes (about 17 minutes).
2. `packaging/build-windows.ps1` from a clean checkout of the release commit.
3. Copy `dist/bundle` to a new folder with a space in its name; with a PATH
   that has no Python, run `doctor`, `self-test`, `simulate`, the GUI render
   (`"OC Optimize.exe" --render <dir> --work <dir>`) and the emulated jobs
   (`OC_OPTIMIZE_FROZEN_HOST=<bundle>\oc-optimize\oc-optimize-host.exe python -m unittest tests.test_gui.EmulatedJobTests`).
4. `python tools/privacy_check.py --archive dist/oc-optimize-windows-x64.zip`
   and `gitleaks dir <unpacked bundle> --config .gitleaks.toml --redact`.
5. Write `VERIFICATION.md` next to the zip: release commit, zip SHA-256, and
   the result of each check above with its log. Results describe that zip
   only; any rebuild needs a new record.
6. Release notes in `docs/RELEASE_NOTES_<version>.md`, README status line.
7. Tag `v<version>` and push the tag; CI publishes. Publishing needs the
   maintainer's explicit go-ahead.

## Checksums

`SHA256SUMS` uses the `sha256sum` format (`<hex>  <file>`). Verify with
`sha256sum -c SHA256SUMS` or, in PowerShell,
`(Get-FileHash <file> -Algorithm SHA256).Hash.ToLower()`.
