<#
.SYNOPSIS
  Builds the portable Windows x64 distribution of OC Optimize.

.DESCRIPTION
  Freezes the desktop app, its job host and the command line with
  packaging/oc-optimize.spec, adds the native NVOC bundle, documentation and
  license notices, then writes a zip and SHA256SUMS.

    bundle/
      OC Optimize.cmd            starts the desktop app
      oc-optimize.cmd            command line (sets OC_OPTIMIZE_NATIVE)
      oc-optimize/               OC Optimize.exe, oc-optimize-host.exe, oc-optimize.exe, _internal/
      native/                    nvoc-cli.exe, cli-stressor-cuda-rs.exe, NVRTC, manifest.json, licenses
      licenses/                  third-party notices and license texts
      docs/, scripts/, LICENSE, NOTICE, README.md, START_HERE.md

  Run from a clean checkout (git archive or git clone of the release commit)
  with Python 3.12 and packaging/requirements-build.txt installed.

.PARAMETER Native
  Folder with the native bundle (scripts/build-native.ps1 -Out ...), or a
  previous release zip whose native/ folder is reused (the NVOC interface is
  verified by the bundle's own doctor smoke test).

.PARAMETER Out
  Output folder; it receives bundle/, oc-optimize-windows-x64.zip and SHA256SUMS.
#>
param(
    [Parameter(Mandatory)] [string] $Native,
    [string] $Out = 'dist',
    [string] $Work = (Join-Path ([IO.Path]::GetTempPath()) 'oc-optimize-pyinstaller'),
    # Source commit recorded in provenance.json (default: HEAD of this checkout).
    [string] $Commit = ''
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$Out = [IO.Path]::GetFullPath($Out, (Get-Location).Path)
$bundle = Join-Path $Out 'bundle'
if (Test-Path $bundle) { Remove-Item -Recurse -Force $bundle }
New-Item -ItemType Directory -Force $bundle | Out-Null

# Reproducibility: fixed hash seed; timestamps in the zip come from the files.
$env:PYTHONHASHSEED = '0'
# Reproducible timestamps: the caller's SOURCE_DATE_EPOCH, else the commit time.
# A git-archive export has no history; never pass PyInstaller an empty value.
if (-not $env:SOURCE_DATE_EPOCH) {
    $epoch = git -C $root log -1 --format=%ct 2>$null
    if ($LASTEXITCODE -eq 0 -and $epoch) { $env:SOURCE_DATE_EPOCH = $epoch } else { Remove-Item Env:SOURCE_DATE_EPOCH -ErrorAction SilentlyContinue }
}

Push-Location $root
try {
    python -m PyInstaller --noconfirm --clean --distpath $bundle --workpath $Work packaging/oc-optimize.spec
    if ($LASTEXITCODE) { throw 'PyInstaller failed' }
} finally { Pop-Location }

# Native NVOC tools
$nativeOut = Join-Path $bundle 'native'
if ((Get-Item $Native).PSIsContainer) {
    Copy-Item -Recurse $Native $nativeOut
} else {
    $tmp = Join-Path $Work 'native-zip'
    if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
    Expand-Archive $Native $tmp
    Copy-Item -Recurse (Join-Path $tmp 'native') $nativeOut
}
foreach ($f in 'nvoc-cli.exe', 'cli-stressor-cuda-rs.exe', 'manifest.json') {
    if (-not (Test-Path (Join-Path $nativeOut $f))) { throw "Native bundle is missing $f" }
}

# Launchers, documentation, licenses
Copy-Item (Join-Path $root 'packaging/oc-optimize.cmd') $bundle
Copy-Item (Join-Path $root 'packaging/OC Optimize.cmd') $bundle
Get-Content (Join-Path $root 'packaging/bundle-files.txt') | Where-Object { $_.Trim() -and -not $_.StartsWith('#') } | ForEach-Object {
    $target = Join-Path $bundle $_.Trim()
    New-Item -ItemType Directory -Force (Split-Path $target) | Out-Null
    Copy-Item (Join-Path $root $_.Trim()) $target
}
Copy-Item -Recurse (Join-Path $root 'packaging/licenses') (Join-Path $bundle 'licenses')

# Archive and checksums
$zip = Join-Path $Out 'oc-optimize-windows-x64.zip'
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path (Join-Path $bundle '*') -DestinationPath $zip
$sums = Get-ChildItem $zip | ForEach-Object {
    "$((Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant())  $($_.Name)"
}
# sha256sum format with LF endings: `sha256sum -c` reads a CR as part of the file name.
[IO.File]::WriteAllText((Join-Path $Out 'SHA256SUMS'), (($sums -join "`n") + "`n"), [Text.Encoding]::ASCII)
$sums

# Provenance: the commit, version and zip hash this candidate was built from.
# Verification and publication check the same bytes against this record.
if (-not $Commit) {
    $Commit = git -C $root rev-parse HEAD 2>$null
    if ($LASTEXITCODE -ne 0) { $Commit = '' }
}
if ($Commit) {
    python (Join-Path $root 'tools/release_provenance.py') make $Out --commit $Commit --source $root | Out-Null
    if ($LASTEXITCODE) { throw 'Could not write provenance.json' }
    python (Join-Path $root 'tools/release_provenance.py') verify $Out --commit $Commit
    if ($LASTEXITCODE) { throw 'Candidate provenance does not verify' }
} else {
    Write-Warning 'No source commit known (pass -Commit): provenance.json not written; this build cannot be released.'
}
Get-ChildItem -Recurse -File $bundle | Measure-Object Length -Sum | ForEach-Object {
    'bundle: {0} files, {1:N1} MB' -f $_.Count, ($_.Sum / 1MB)
}
