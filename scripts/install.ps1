<#
.SYNOPSIS
Installs a prebuilt OC Optimize bundle for Windows x64. No Python, Rust,
Visual Studio or CUDA toolkit installation is needed.

.DESCRIPTION
Downloads oc-optimize-windows-x64.zip and SHA256SUMS from a GitHub release of
this repository (or uses a local -Archive, for example a CI artifact), checks
the archive hash, checks every file against the bundle manifest and verifies
the patched NVOC interface marker. It adds an "OC Optimize" Start Menu
shortcut for the desktop app (skip with -NoShortcut). Nothing is registered to
run at startup, nothing needs administrator rights and no GPU setting is
touched.

To uninstall, delete the destination folder (it also holds your journals and
profiles under local\) and the Start Menu shortcut.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File install.ps1 -Version v0.4.0
.EXAMPLE
powershell -ExecutionPolicy Bypass -File install.ps1 -Archive .\oc-optimize-windows-x64.zip -Sha256 <hash>
#>
[CmdletBinding(DefaultParameterSetName = 'Release')]
param(
    [Parameter(ParameterSetName = 'Release', Mandatory = $true)][string]$Version,
    [Parameter(ParameterSetName = 'Release')][string]$Repository = 'jonathantrapp/OC_Optimize',
    [Parameter(ParameterSetName = 'Archive', Mandatory = $true)][string]$Archive,
    [Parameter(ParameterSetName = 'Archive', Mandatory = $true)][string]$Sha256,
    [string]$Destination = (Join-Path $env:LOCALAPPDATA 'Programs\OC_Optimize'),
    [switch]$AddToPath,
    [switch]$NoShortcut
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$Name = 'oc-optimize-windows-x64.zip'
$Interface = 'oc-optimize-nvoc/3 4c05f97576511f59c519953c9205bf9959ffb96b'

if (-not [Environment]::Is64BitOperatingSystem) { throw 'Windows x64 is required' }
$temp = Join-Path ([IO.Path]::GetTempPath()) ('oc-optimize-' + [guid]::NewGuid())
New-Item -ItemType Directory $temp | Out-Null
try {
    if ($PSCmdlet.ParameterSetName -eq 'Release') {
        $base = "https://github.com/$Repository/releases/download/$Version"
        $zip = Join-Path $temp $Name
        Invoke-WebRequest -UseBasicParsing "$base/$Name" -OutFile $zip
        $sums = (Invoke-WebRequest -UseBasicParsing "$base/SHA256SUMS").Content
        $line = ($sums -split "`n") | Where-Object { $_ -match "^([0-9a-f]{64})\s+\*?$([regex]::Escape($Name))\s*$" } | Select-Object -First 1
        if (-not $line -or $line -notmatch '^([0-9a-f]{64})') { throw "SHA256SUMS has no entry for $Name" }
        $expected = $Matches[1]
    } else {
        $zip = (Resolve-Path $Archive).Path
        $expected = $Sha256.ToLowerInvariant()
    }
    $actual = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $expected) { throw "Archive hash mismatch: expected $expected, got $actual" }

    $staging = Join-Path $temp 'bundle'
    Expand-Archive $zip $staging
    $native = Join-Path $staging 'native'
    $manifest = Get-Content (Join-Path $native 'manifest.json') -Raw | ConvertFrom-Json
    if ($manifest.interface -ne $Interface) { throw "Unexpected bundle interface $($manifest.interface)" }
    foreach ($entry in $manifest.files.PSObject.Properties) {
        $path = Join-Path $native $entry.Name
        if ((Get-FileHash $path -Algorithm SHA256).Hash.ToLowerInvariant() -ne $entry.Value) {
            throw "Bundle file failed verification: $($entry.Name)"
        }
    }
    $marker = (& (Join-Path $native 'nvoc-cli.exe') --oc-optimize-interface).Trim()
    if ($marker -ne $Interface) { throw "nvoc-cli.exe reported $marker" }

    if (Test-Path $Destination) {
        # Keep user data (databases, evidence) that lives beside the program.
        foreach ($folder in 'native', 'oc-optimize') {
            $old = Join-Path $Destination $folder
            if (Test-Path $old) { Remove-Item -Recurse -Force $old }
        }
    } else {
        New-Item -ItemType Directory -Force $Destination | Out-Null
    }
    Copy-Item -Recurse -Force (Join-Path $staging '*') $Destination
    if ($AddToPath) {
        $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
        if (($userPath -split ';') -notcontains $Destination) {
            [Environment]::SetEnvironmentVariable('Path', ($userPath.TrimEnd(';') + ';' + $Destination), 'User')
        }
    }
    if (-not $NoShortcut) {
        $app = Join-Path $Destination 'oc-optimize\OC Optimize.exe'
        if (Test-Path $app) {
            $programs = [Environment]::GetFolderPath('Programs')
            $shell = New-Object -ComObject WScript.Shell
            $link = $shell.CreateShortcut((Join-Path $programs 'OC Optimize.lnk'))
            $link.TargetPath = $app
            $link.WorkingDirectory = $Destination
            $link.Description = 'OC Optimize: NVIDIA GPU telemetry and supervised tuning'
            $link.Save()
            Write-Host "Start Menu shortcut: OC Optimize"
        }
    }
    Write-Host "Installed to $Destination"
    Write-Host "Desktop app: `"$Destination\oc-optimize\OC Optimize.exe`""
    Write-Host "Check the install: `"$Destination\oc-optimize.cmd`" doctor"
} finally {
    Remove-Item -Recurse -Force $temp -ErrorAction SilentlyContinue
}
