<#
.SYNOPSIS
Builds the patched NVOC tools for OC Optimize on Windows x64 and assembles a
self-contained bundle (no CUDA toolkit needed on the target machine).

.DESCRIPTION
1. Installs the pinned Rust toolchain through rustup when it is missing
   (rustup-init 1.29.3 is downloaded from static.rust-lang.org if absent and
   checked against a pinned SHA-256).
2. Clones NVOC v0.3.1-alpha.1, verifies the exact commit and nvapi-rs gitlink.
3. Verifies and applies patches/nvoc-guarded-interface.patch.
4. Runs the guard unit tests, then builds nvoc-cli and cli-stressor-cuda-rs
   (CUDA 12 dynamic loading + Vulkan graphics stressor) with --locked.
5. Downloads NVIDIA's redistributable NVRTC wheel (pinned SHA-256) and copies
   the runtime DLLs and license next to the stressor.
6. Writes manifest.json with SHA-256 for every file.

The Visual Studio C++ Build Tools (MSVC linker + Windows SDK) are required for
the MSVC target. End users should use scripts/install.ps1, which installs a
prebuilt bundle instead.
#>
[CmdletBinding()]
param(
    [string]$Out = (Join-Path $PSScriptRoot '..\dist\oc-optimize-native'),
    [string]$Work = (Join-Path $PSScriptRoot '..\build\nvoc'),
    [switch]$SkipTests
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$Tag = 'v0.3.1-alpha.1'
$Commit = '4c05f97576511f59c519953c9205bf9959ffb96b'
$NvapiGitlink = '369323ca603886db4d58a7c3fdd9c4ae8fd92eb1'
$Toolchain = '1.95.0'
$Interface = "oc-optimize-nvoc/3 $Commit"
$NvrtcWheel = 'https://files.pythonhosted.org/packages/py3/n/nvidia-cuda-nvrtc-cu12/nvidia_cuda_nvrtc_cu12-12.9.86-py3-none-win_amd64.whl'
$NvrtcSha256 = '72972ebdcf504d69462d3bcd67e7b81edd25d0fb85a2c46d3ea3517666636349'
$Project = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Patch = Join-Path $Project 'patches\nvoc-guarded-interface.patch'

function Invoke-Checked([string]$File, [string[]]$Arguments) {
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$File $($Arguments -join ' ') failed with exit code $LASTEXITCODE" }
}

if (-not [Environment]::Is64BitOperatingSystem) { throw 'Windows x64 is required' }
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw 'Git for Windows is required (winget install Git.Git)' }

# Rust: install rustup on demand, then the pinned toolchain.
if (-not (Get-Command rustup -ErrorAction SilentlyContinue)) {
    # Versioned rustup-init with a pinned SHA-256 (published beside it as rustup-init.exe.sha256).
    $init = Join-Path $env:TEMP 'rustup-init.exe'
    Invoke-WebRequest -UseBasicParsing 'https://static.rust-lang.org/rustup/archive/1.29.3/x86_64-pc-windows-msvc/rustup-init.exe' -OutFile $init
    if ((Get-FileHash $init -Algorithm SHA256).Hash.ToLowerInvariant() -ne '38027d51d69a5d05493627a0634dbea52d6cd793c8f072d2373d3f4163eec7db') {
        Remove-Item -Force $init
        throw 'rustup-init.exe hash mismatch'
    }
    Invoke-Checked $init @('-y', '--profile', 'minimal', '--default-toolchain', 'none')
    $env:PATH = "$env:USERPROFILE\.cargo\bin;$env:PATH"
}
Invoke-Checked rustup @('toolchain', 'install', $Toolchain, '--profile', 'minimal', '-c', 'rustfmt', '-c', 'clippy')

# Pinned upstream source.
if (Test-Path $Work) { Remove-Item -Recurse -Force $Work }
New-Item -ItemType Directory -Force (Split-Path $Work) | Out-Null
Invoke-Checked git @('clone', '-c', 'core.autocrlf=false', '--branch', $Tag, '--recurse-submodules', 'https://github.com/Skyworks-Neo/nvoc.git', $Work)
Push-Location $Work
try {
    if ((git rev-parse HEAD).Trim() -ne $Commit) { throw 'Unexpected upstream revision' }
    $gitlink = (git ls-tree HEAD nvapi-rs).Split()[2]
    if ($gitlink -ne $NvapiGitlink) { throw "Unexpected nvapi-rs gitlink $gitlink" }
    Invoke-Checked git @('apply', '--check', $Patch)
    Invoke-Checked git @('apply', $Patch)
    if (-not $SkipTests) {
        Invoke-Checked cargo @("+$Toolchain", 'fmt', '--all', '--', '--check')
        Invoke-Checked cargo @("+$Toolchain", 'test', '--locked', '-p', 'nvoc-cli', '--lib')
    }
    Invoke-Checked cargo @("+$Toolchain", 'build', '--locked', '--release', '-p', 'nvoc-cli', '-p', 'cli-stressor-cuda-rs', '--features', 'cli-stressor-cuda-rs/vulkan')
    $marker = (& .\target\release\nvoc-cli.exe --oc-optimize-interface).Trim()
    if ($marker -ne $Interface) { throw "Interface marker mismatch: $marker" }
    $patchHash = (Get-FileHash $Patch -Algorithm SHA256).Hash.ToLowerInvariant()
} finally {
    Pop-Location
}

# Bundle.
if (Test-Path $Out) { Remove-Item -Recurse -Force $Out }
New-Item -ItemType Directory -Force $Out | Out-Null
Copy-Item (Join-Path $Work 'target\release\nvoc-cli.exe') $Out
Copy-Item (Join-Path $Work 'target\release\cli-stressor-cuda-rs.exe') $Out
Copy-Item (Join-Path $Work 'LICENSE') (Join-Path $Out 'NVOC-LICENSE.txt')
Copy-Item (Join-Path $Work 'NOTICE') (Join-Path $Out 'NVOC-NOTICE.txt')

$wheel = Join-Path $env:TEMP 'nvrtc.whl'
Invoke-WebRequest -UseBasicParsing $NvrtcWheel -OutFile $wheel
if ((Get-FileHash $wheel -Algorithm SHA256).Hash.ToLowerInvariant() -ne $NvrtcSha256) { throw 'NVRTC wheel hash mismatch' }
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [IO.Compression.ZipFile]::OpenRead($wheel)
try {
    foreach ($entry in $zip.Entries) {
        $name = $null
        switch -Regex ($entry.FullName) {
            '^nvidia/cuda_nvrtc/bin/(nvrtc64_120_0\.dll|nvrtc-builtins64_129\.dll)$' { $name = $Matches[1] }
            'dist-info/licenses/License\.txt$' { $name = 'NVIDIA-CUDA-NVRTC-LICENSE.txt' }
        }
        if ($name) { [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, (Join-Path $Out $name), $true) }
    }
} finally {
    $zip.Dispose()
}
foreach ($required in 'nvrtc64_120_0.dll', 'nvrtc-builtins64_129.dll', 'NVIDIA-CUDA-NVRTC-LICENSE.txt') {
    if (-not (Test-Path (Join-Path $Out $required))) { throw "NVRTC bundle is missing $required" }
}

$files = [ordered]@{}
Get-ChildItem $Out -File | Sort-Object Name | ForEach-Object {
    $files[$_.Name] = (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
}
$manifest = [ordered]@{
    schema = 1
    interface = $Interface
    upstream_tag = $Tag
    upstream_commit = $Commit
    nvapi_gitlink = $NvapiGitlink
    rust_toolchain = $Toolchain
    patch_sha256 = $patchHash
    nvrtc_wheel_sha256 = $NvrtcSha256
    stressor_features = @('cuda12', 'vulkan')
    files = $files
}
$manifest | ConvertTo-Json -Depth 4 | Set-Content -Encoding utf8 (Join-Path $Out 'manifest.json')
Write-Host "Native bundle written to $((Resolve-Path $Out).Path)"
