# DollaDollaBill - prerequisite check, run by build.bat before anything else.
#
# Every tool below is required. If any are missing, one dialog lists them all with
# what to do, offers to open the download pages, and the build stops.
#   Exit 0 = everything found
#   Exit 1 = something is missing
#
# -NoDialogs prints the list to the console only.

param([switch]$NoDialogs)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$missing = New-Object System.Collections.ArrayList

function Add-Missing($name, $why, $fix, $url) {
    [void]$missing.Add([pscustomobject]@{ Name = $name; Why = $why; Fix = $fix; Url = $url })
}

function Test-Exe($name) {
    return [bool](Get-Command $name -ErrorAction SilentlyContinue)
}

# ---------------------------------------------------------------- Python 3 + pip
# Note: Windows ships a fake "python" that just opens the Microsoft Store, so run it to be sure.
$pythonOk = $false
if (Test-Exe 'python') {
    try {
        $v = & python --version 2>&1
        if ($LASTEXITCODE -eq 0 -and "$v" -match 'Python 3\.') {
            & python -m pip --version *> $null
            $pythonOk = ($LASTEXITCODE -eq 0)
        }
    } catch { }
}
if (-not $pythonOk) {
    Add-Missing 'Python 3' 'Builds and packages the app.' `
        'Install it, and tick "Add python.exe to PATH" in the installer.' `
        'https://www.python.org/downloads/'
}

# ---------------------------------------------------------------- Visual Studio C++ tools
$vcOk = Test-Exe 'cl'
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
if (-not $vcOk -and (Test-Path $vswhere)) {
    $vs = & $vswhere -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    $vcOk = [bool]$vs
}
if (-not $vcOk) {
    Add-Missing 'Visual Studio C++ build tools' 'Rust and CUDA both need them to compile the engine DLLs.' `
        'Install "Build Tools for Visual Studio 2022" and select the "Desktop development with C++" workload.' `
        'https://visualstudio.microsoft.com/downloads/'
}

# ---------------------------------------------------------------- Rust
if (-not (Test-Exe 'cargo')) {
    Add-Missing 'Rust' 'Builds the fast CPU mining engine (core DLL).' `
        'Run rustup-init.exe from the link and accept the defaults.' 'https://rustup.rs/'
}

# ---------------------------------------------------------------- CUDA
$nvccOk = Test-Exe 'nvcc'
if (-not $nvccOk -and $env:CUDA_PATH) { $nvccOk = Test-Path (Join-Path $env:CUDA_PATH 'bin\nvcc.exe') }
if (-not $nvccOk) { $nvccOk = [bool](Get-ChildItem "$env:ProgramFiles\NVIDIA GPU Computing Toolkit\CUDA\v*\bin\nvcc.exe" -ErrorAction SilentlyContinue) }
if (-not $nvccOk) {
    Add-Missing 'NVIDIA CUDA Toolkit' 'Builds the GPU mining engine (GPU DLL).' `
        'Install it with the default options.' 'https://developer.nvidia.com/cuda-downloads'
}

# ---------------------------------------------------------------- Git (and a real git clone)
if (-not (Test-Exe 'git')) {
    Add-Missing 'Git' 'Records which version is being built, for the app''s update check.' `
        'Install it with the default options.' 'https://git-scm.com/download/win'
} else {
    & git rev-parse HEAD *> $null
    if ($LASTEXITCODE -ne 0) {
        Add-Missing 'A git clone of DollaDollaBill' "This folder isn't a git repository (e.g. it was downloaded as a ZIP), so the build can't record its version." `
            'Clone the repository with git and run build.bat from the clone.' 'https://github.com/AviatorTrevor/DollaDollaBill'
    }
}

# ---------------------------------------------------------------- Inno Setup (build.bat installs it via winget if missing)
$innoOk = (Test-Exe 'ISCC') -or
          (Test-Path "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") -or
          (Test-Path "$env:ProgramFiles\Inno Setup 6\ISCC.exe") -or
          (Test-Path "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe")
if (-not $innoOk -and -not (Test-Exe 'winget')) {
    Add-Missing 'Inno Setup 6' 'Creates the installer. (It is normally installed automatically, but winget is missing.)' `
        'Install it with the default options.' 'https://jrsoftware.org/isdl.php'
}

# ---------------------------------------------------------------- Report
if ($missing.Count -eq 0) {
    Write-Host '  All prerequisites found.'
    exit 0
}

$nl = [Environment]::NewLine
$list = ($missing | ForEach-Object { "* $($_.Name)$nl    $($_.Why)$nl    $($_.Fix)$nl    $($_.Url)" }) -join "$nl$nl"
$after = 'After installing, double-click build.bat again. (If something still isn''t detected, sign out of Windows and back in so it picks up the new PATH.)'

Write-Host ''
Write-Host "Missing prerequisites:$nl$nl$list$nl"
if ($NoDialogs) { exit 1 }

Add-Type -AssemblyName System.Windows.Forms
$owner = New-Object System.Windows.Forms.Form -Property @{ TopMost = $true }
$text = "DollaDollaBill can't be built yet. Please install:$nl$nl$list$nl$nl$after$nl$nl" + 'Open the download pages now?'
$answer = [System.Windows.Forms.MessageBox]::Show($owner, $text, 'DollaDollaBill - Missing prerequisites', 'YesNo', 'Error')
if ($answer -eq 'Yes') { $missing | ForEach-Object { Start-Process $_.Url } }
exit 1
