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
5. Every candidate carries `provenance.json` (schema `oc-optimize-provenance/1`:
   version, full source commit, zip name, SHA-256 and size), written by
   `build-windows.ps1` and checked by `tools/release_provenance.py verify`.
   The CI artifact (`oc-optimize-windows-x64`: zip, `SHA256SUMS`,
   `provenance.json`) is kept 30 days.
6. On Windows with PySide6 installed, a skipped GUI or frozen-job-host test
   fails the job: skipped is not passed. (The plain Python jobs have no
   PySide6 and report those tests as skipped; that is expected there.)

Tags and releases **do not** start a build. Nothing in CI uploads to a
release, and no workflow uses `--clobber`
(`tests/test_release_provenance.py` enforces this).

## Candidate lifecycle

| Stage | What happens | Where |
|---|---|---|
| Build | `ci.yml` (push, pull request or manual run) builds the zip and writes `SHA256SUMS` and `provenance.json` | CI artifact of that run |
| Verify | The checks below on **that** zip; `VERIFICATION.md` records run id, commit and SHA-256 | Maintainer |
| Approve | The maintainer decides to publish that exact SHA-256 | Maintainer |
| Publish | `release.yml`, started by hand with version, run id, SHA-256 and commit: downloads the artifact of that run, checks bytes, provenance and commit, refuses a version that already has a release or tag (with or without `v`), runs the privacy gates, and creates a **draft** pre-release `v<version>` | GitHub Actions, then github.com |
| Release | The maintainer reviews the draft and publishes it | github.com |

A published version is never rebuilt or replaced. A fix means a new version.
0.2.0-alpha.1 predates this process: it was published from the locally
verified zip under the tag `0.2.0-alpha.1` (no `v`), so that the old
tag-triggered job could not rebuild it.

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
7. Start **Publish release** (`release.yml`) with the version, the
   Verification run id, the approved SHA-256 and the commit; review the
   draft; publish it. Publishing needs the maintainer's explicit go-ahead.
   For a locally built candidate, `python tools/release_provenance.py verify
   dist --commit <sha> --version <v> --sha256 <hex>` before anything else.

## Checksums

`SHA256SUMS` uses the `sha256sum` format (`<hex>  <file>`). Verify with
`sha256sum -c SHA256SUMS` or, in PowerShell,
`(Get-FileHash <file> -Algorithm SHA256).Hash.ToLower()`.
