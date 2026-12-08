# DollaDollaBill - prerequisite check, run by build.bat before anything else.
#
# Shows one dialog summarizing anything that's missing and how to get it.
#   Exit 0 = OK to build (nothing missing, or only optional items and the user chose to continue)
#   Exit 1 = stop (a required tool is missing, or the user chose not to continue)
#
# -NoDialogs prints the summary to the console only: required items still stop the build,
# optional items don't.

param([switch]$NoDialogs)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$required = New-Object System.Collections.ArrayList
$optional = New-Object System.Collections.ArrayList

function Add-Item($list, $name, $why, $fix, $url) {
    [void]$list.Add([pscustomobject]@{ Name = $name; Why = $why; Fix = $fix; Url = $url })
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
    Add-Item $required 'Python 3' 'Needed to build the app.' `
        'Install it, and tick "Add python.exe to PATH" in the installer.' `
        'https://www.python.org/downloads/'
}

# ---------------------------------------------------------------- Visual Studio C++ tools
# Needed by Rust (to link the core DLL) and by CUDA (nvcc's host compiler).
$vcOk = Test-Exe 'cl'
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
if (-not $vcOk -and (Test-Path $vswhere)) {
    $vs = & $vswhere -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    $vcOk = [bool]$vs
}

# ---------------------------------------------------------------- Rust
$cargoOk = Test-Exe 'cargo'
$coreDll = Test-Path 'core\target\release\dolladollabill_core.dll'
$rustFix = 'Run rustup-init.exe from the link and accept the defaults.'
if (-not $cargoOk -and -not $coreDll) {
    Add-Item $required 'Rust' 'Needed to build the fast mining engine (core DLL).' $rustFix 'https://rustup.rs/'
} elseif (-not $cargoOk) {
    Add-Item $optional 'Rust' 'Not found, so the existing core DLL will be reused and any changes to core\src will NOT be included.' $rustFix 'https://rustup.rs/'
}

$vcFix = 'Install "Build Tools for Visual Studio 2022" and select the "Desktop development with C++" workload.'
$vcUrl = 'https://visualstudio.microsoft.com/downloads/'
if ($cargoOk -and -not $vcOk) {
    Add-Item $required 'Visual Studio C++ build tools' 'Rust needs them to build the core DLL.' $vcFix $vcUrl
}

# ---------------------------------------------------------------- CUDA (only matters when the GPU DLL needs rebuilding)
$gpuDll = Get-Item 'gpu\dolladollabill_gpu.dll' -ErrorAction SilentlyContinue
$gpuSrc = (Get-ChildItem 'gpu\kernel.cu', 'gpu\*.cuh' | Sort-Object LastWriteTime)[-1].LastWriteTime
$gpuRebuild = (-not $gpuDll) -or ($gpuSrc -gt $gpuDll.LastWriteTime)

if ($gpuRebuild) {
    $nvccOk = Test-Exe 'nvcc'
    if (-not $nvccOk -and $env:CUDA_PATH) { $nvccOk = Test-Path (Join-Path $env:CUDA_PATH 'bin\nvcc.exe') }
    if (-not $nvccOk) { $nvccOk = [bool](Get-ChildItem "$env:ProgramFiles\NVIDIA GPU Computing Toolkit\CUDA\v*\bin\nvcc.exe" -ErrorAction SilentlyContinue) }

    if ($gpuDll) { $gpuImpact = 'The CUDA source changed, but the existing GPU DLL will be reused, so your GPU changes will NOT be included.' }
    else         { $gpuImpact = 'There is no GPU DLL, so the app will run without GPU acceleration.' }

    if (-not $nvccOk) {
        Add-Item $optional 'NVIDIA CUDA Toolkit' $gpuImpact 'Install it, then run build.bat again.' 'https://developer.nvidia.com/cuda-downloads'
    } elseif (-not $vcOk -and -not $cargoOk) {
        # (when cargo is present, the C++ tools are already listed as required above)
        Add-Item $optional 'Visual Studio C++ build tools' "CUDA needs them. $gpuImpact" $vcFix $vcUrl
    }
}

# ---------------------------------------------------------------- Git
if (-not (Test-Exe 'git')) {
    Add-Item $optional 'Git' 'Without it, the build cannot record its version, so the app''s update check will be disabled.' `
        'Install it with the default options.' 'https://git-scm.com/download/win'
}

# ---------------------------------------------------------------- Inno Setup (build.bat installs it via winget if missing)
$innoOk = (Test-Exe 'ISCC') -or
          (Test-Path "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") -or
          (Test-Path "$env:ProgramFiles\Inno Setup 6\ISCC.exe") -or
          (Test-Path "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe")
if (-not $innoOk -and -not (Test-Exe 'winget')) {
    Add-Item $required 'Inno Setup 6' 'Needed to create the installer (it could not be installed automatically because winget is missing).' `
        'Install it with the default options.' 'https://jrsoftware.org/isdl.php'
}

# ---------------------------------------------------------------- Report
if ($required.Count -eq 0 -and $optional.Count -eq 0) {
    Write-Host '  All prerequisites found.'
    exit 0
}

function Format-Items($items) {
    $nl = [Environment]::NewLine
    ($items | ForEach-Object { "* $($_.Name)$nl    $($_.Why)$nl    $($_.Fix)$nl    $($_.Url)" }) -join "$nl$nl"
}

$nl = [Environment]::NewLine
$body = ''
if ($required.Count -gt 0) { $body += "REQUIRED - the build can't run without these:$nl$nl" + (Format-Items $required) + "$nl$nl" }
if ($optional.Count -gt 0) { $body += "OPTIONAL - the build will still work, but:$nl$nl" + (Format-Items $optional) + "$nl$nl" }
$after = 'After installing, double-click build.bat again. (If something still isn''t detected, sign out of Windows and back in so it picks up the new PATH.)'

Write-Host ''
Write-Host $body
if ($NoDialogs) {
    if ($required.Count -gt 0) { exit 1 } else { exit 0 }
}

Add-Type -AssemblyName System.Windows.Forms
$owner = New-Object System.Windows.Forms.Form -Property @{ TopMost = $true }

if ($required.Count -gt 0) {
    $text = "DollaDollaBill can't be built yet - some tools are missing.$nl$nl$body$after$nl$nl" + 'Open the download pages now?'
    $answer = [System.Windows.Forms.MessageBox]::Show($owner, $text, 'DollaDollaBill - Missing prerequisites', 'YesNo', 'Error')
    if ($answer -eq 'Yes') { ($required + $optional) | ForEach-Object { Start-Process $_.Url } }
    exit 1
}

$text = "Some optional tools are missing.$nl$nl$body" + 'Continue building anyway?' + "$nl$nl(Choose No to stop and open the download pages.)"
$answer = [System.Windows.Forms.MessageBox]::Show($owner, $text, 'DollaDollaBill - Optional tools missing', 'YesNo', 'Warning')
if ($answer -eq 'Yes') { exit 0 }
$optional | ForEach-Object { Start-Process $_.Url }
exit 1
