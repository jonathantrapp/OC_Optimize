<#
.SYNOPSIS
Removes an OC Optimize installation made by install.ps1.

.DESCRIPTION
Reads oc-optimize-install.json, which install.ps1 writes into the destination,
and removes exactly what it recorded: the installed files, the shortcut (only
if it still points into this installation) and the user PATH entry. Folders
left empty are removed. Your journals, profiles and evidence stay unless you
pass -RemoveData, which deletes the whole destination folder.

It refuses to run on a folder without that record, while any program from the
installation is running, or (with -RemoveData) on a drive root or profile
folder. No GPU setting is touched; nothing needs administrator rights.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Programs\OC_Optimize\scripts\uninstall.ps1"
.EXAMPLE
powershell -ExecutionPolicy Bypass -File uninstall.ps1 -Destination D:\Tools\OC_Optimize -RemoveData
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$Destination = (Split-Path -Parent $PSScriptRoot),
    [switch]$RemoveData
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$Destination = (Resolve-Path -LiteralPath $Destination).Path.TrimEnd([char]92)
$recordPath = Join-Path $Destination 'oc-optimize-install.json'
if (-not (Test-Path -LiteralPath $recordPath)) {
    throw "No OC Optimize install record in $Destination (oc-optimize-install.json). Nothing was removed."
}
$record = Get-Content -LiteralPath $recordPath -Raw | ConvertFrom-Json
if ($record.product -ne 'OC Optimize') { throw "$recordPath is not an OC Optimize install record" }

# Never remove a running installation: a supervised job must finish its rollback first.
$running = @(Get-Process -ErrorAction SilentlyContinue | Where-Object {
    try { $_.Path -and $_.Path.StartsWith($Destination + [char]92, [StringComparison]::OrdinalIgnoreCase) } catch { $false }
})
if ($running) {
    throw "Close OC Optimize first; running from this folder: $(($running | ForEach-Object { $_.ProcessName }) -join ', ')"
}

if ($record.shortcut -and (Test-Path -LiteralPath $record.shortcut)) {
    $shell = New-Object -ComObject WScript.Shell
    $target = $shell.CreateShortcut($record.shortcut).TargetPath
    if ($target -and $target.StartsWith($Destination + [char]92, [StringComparison]::OrdinalIgnoreCase)) {
        if ($PSCmdlet.ShouldProcess($record.shortcut, 'Remove shortcut')) { Remove-Item -LiteralPath $record.shortcut }
    } else {
        Write-Warning "Kept shortcut $($record.shortcut): it points elsewhere ($target)"
    }
}

if ($record.path) {
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    $kept = @(($userPath -split ';') | Where-Object { $_ -and $_.TrimEnd([char]92) -ine $Destination })
    if ($PSCmdlet.ShouldProcess('user PATH', "Remove $Destination")) {
        [Environment]::SetEnvironmentVariable('Path', ($kept -join ';'), 'User')
    }
}

if ($RemoveData) {
    $forbidden = @([Environment]::GetFolderPath('UserProfile'), $env:LOCALAPPDATA, $env:APPDATA,
                   [IO.Path]::GetPathRoot($Destination).TrimEnd([char]92)) | Where-Object { $_ }
    if ($forbidden | Where-Object { $_.TrimEnd([char]92) -ieq $Destination }) {
        throw "Refusing to delete $Destination"
    }
    if ($PSCmdlet.ShouldProcess($Destination, 'Delete folder and all data')) {
        Remove-Item -LiteralPath $Destination -Recurse -Force
    }
    Write-Host "Removed $Destination and its data"
    return
}

foreach ($relative in $record.files) {
    if ([IO.Path]::IsPathRooted($relative) -or $relative -match '(^|[\\/])\.\.([\\/]|$)') {
        Write-Warning "Skipped unexpected record entry: $relative"
        continue
    }
    $path = Join-Path $Destination $relative
    if ((Test-Path -LiteralPath $path) -and $PSCmdlet.ShouldProcess($path, 'Remove')) {
        Remove-Item -LiteralPath $path -Force
    }
}
# Remove folders the installer created that are now empty (deepest first).
Get-ChildItem -LiteralPath $Destination -Recurse -Directory | Sort-Object { $_.FullName.Length } -Descending |
    Where-Object { -not (Get-ChildItem -LiteralPath $_.FullName -Force) } |
    ForEach-Object { if ($PSCmdlet.ShouldProcess($_.FullName, 'Remove empty folder')) { Remove-Item -LiteralPath $_.FullName } }
Remove-Item -LiteralPath $recordPath
$left = @(Get-ChildItem -LiteralPath $Destination -Force)
if ($left) {
    Write-Host "Removed OC Optimize. Kept your data in $Destination ($($left.Count) item(s)); delete it yourself or rerun with -RemoveData."
} else {
    Remove-Item -LiteralPath $Destination
    Write-Host "Removed OC Optimize from $Destination"
}
