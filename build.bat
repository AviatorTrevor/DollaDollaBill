@echo off
rem ==========================================================================
rem  DollaDollaBill - one-click build.
rem  Double-click this file. It does everything, in order:
rem    records the git version, installs Python dependencies, builds the Rust
rem    core, rebuilds the GPU DLL if the CUDA source changed, builds the app,
rem    installs Inno Setup if needed, compiles the installer and launches it.
rem  Nothing needs to be run before this. If a required tool (Python, Rust,
rem  Visual Studio C++, ...) is missing, a dialog says what to install.
rem
rem  Options:
rem    --no-launch    build the installer but don't run it
rem    --no-dialogs   report problems in the console only (no pop-ups)
rem ==========================================================================
setlocal
cd /d "%~dp0"
title DollaDollaBill - Build Installer

set "LAUNCH=1"
set "DIALOGS=1"
for %%a in (%*) do (
    if /i "%%~a"=="--no-launch" set "LAUNCH=0"
    if /i "%%~a"=="--no-dialogs" set "DIALOGS=0"
)

echo ============================================
echo   DollaDollaBill - Build Installer
echo ============================================
echo.

rem ---------------------------------------------------------------- Prerequisites
echo [0/7] Checking prerequisites...
set "PREFLIGHT_ARGS="
if "%DIALOGS%"=="0" set "PREFLIGHT_ARGS=-NoDialogs"
powershell -NoProfile -ExecutionPolicy Bypass -File "installer\check_prereqs.ps1" %PREFLIGHT_ARGS%
if errorlevel 1 (
    set "MSG=Missing prerequisites - see the list above."
    set "SKIP_FAIL_DIALOG=1"
    goto :fail
)
echo.

rem ---------------------------------------------------------------- Version
rem Recorded first, so files this script regenerates (e.g. the GPU DLL)
rem don't make the build look like it has uncommitted changes.
echo [1/7] Recording build version...
set BUILD_COMMIT=
set BUILD_DIRTY=False
for /f %%i in ('git rev-parse HEAD 2^>nul') do set BUILD_COMMIT=%%i
for /f %%i in ('git status --porcelain -uno 2^>nul') do set BUILD_DIRTY=True
if "%BUILD_COMMIT%"=="" (
    echo   WARNING: git commit not found - the update check will be disabled in this build.
    > src\_build_info.py echo BUILD_COMMIT = None
) else (
    > src\_build_info.py echo BUILD_COMMIT = "%BUILD_COMMIT%"
    echo   Commit: %BUILD_COMMIT%   Uncommitted changes: %BUILD_DIRTY%
)
>> src\_build_info.py echo BUILD_DIRTY = %BUILD_DIRTY%

echo.
echo [2/7] Installing Python dependencies...
python -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 (
    set "MSG=Failed to install Python dependencies."
    goto :fail
)

rem ---------------------------------------------------------------- Rust core
echo.
echo [3/7] Building Rust core...
where cargo >nul 2>nul
if errorlevel 1 (
    echo   cargo not found - skipping. Using the existing core DLL if there is one.
) else (
    pushd core
    cargo build --release
    if errorlevel 1 (
        popd
        set "MSG=Rust core build failed."
        goto :fail
    )
    popd
)

rem ---------------------------------------------------------------- GPU DLL
echo.
echo [4/7] Checking GPU DLL...
rem Rebuild only when kernel.cu or a .cuh header is newer than the DLL (or the DLL is missing).
powershell -NoProfile -Command "$d = Get-Item 'gpu\dolladollabill_gpu.dll' -ErrorAction SilentlyContinue; $s = (Get-ChildItem 'gpu\kernel.cu','gpu\*.cuh' | Sort-Object LastWriteTime)[-1].LastWriteTime; if (-not $d -or $s -gt $d.LastWriteTime) { exit 1 } else { exit 0 }"
if not errorlevel 1 (
    echo   GPU DLL is up to date.
    goto :gpu_done
)
echo   CUDA source changed - rebuilding the GPU DLL...
call gpu\build.bat
set "GPU_RESULT=%errorlevel%"
cd /d "%~dp0"
if "%GPU_RESULT%"=="0" goto :gpu_done
if "%GPU_RESULT%"=="2" (
    echo   WARNING: CUDA toolchain unavailable - continuing with the existing GPU DLL, if any.
    goto :gpu_done
)
set "MSG=GPU DLL build failed. See the errors above."
goto :fail
:gpu_done

set "EXTRA_BINARIES="
if exist "core\target\release\dolladollabill_core.dll" (
    set EXTRA_BINARIES=--add-binary "core\target\release\dolladollabill_core.dll;."
    echo   Rust core: bundled
) else (
    echo   WARNING: no Rust core DLL - the app will use the slower pure-Python engine.
)
if exist "gpu\dolladollabill_gpu.dll" (
    call set EXTRA_BINARIES=%%EXTRA_BINARIES%% --add-binary "gpu\dolladollabill_gpu.dll;."
    echo   GPU DLL:   bundled
) else (
    echo   WARNING: no GPU DLL - GPU acceleration will be unavailable. Install the CUDA Toolkit and run this again.
)

rem ---------------------------------------------------------------- PyInstaller
echo.
echo [5/7] Building the app with PyInstaller...
python -m PyInstaller --noconfirm --clean --onedir --windowed ^
    --name DollaDollaBill ^
    --hidden-import pystray._win32 ^
    --hidden-import src._build_info ^
    %EXTRA_BINARIES% ^
    main.py
if not exist "dist\DollaDollaBill\DollaDollaBill.exe" (
    set "MSG=PyInstaller build failed. If DollaDollaBill is running from the dist folder, close it and try again."
    goto :fail
)

rem ---------------------------------------------------------------- Inno Setup
echo.
echo [6/7] Locating Inno Setup...
call :find_iscc
if not defined ISCC (
    echo   Inno Setup not found - installing it with winget...
    winget install --id JRSoftware.InnoSetup -e --silent --accept-package-agreements --accept-source-agreements
    call :find_iscc
)
if not defined ISCC (
    set "MSG=Could not find or install Inno Setup. Install it from https://jrsoftware.org/isdl.php and run this again."
    goto :fail
)
echo   Using: %ISCC%

echo.
echo [7/7] Compiling the installer...
if exist "installer\Output\DollaDollaBill_Setup.exe" del /q "installer\Output\DollaDollaBill_Setup.exe"
"%ISCC%" /Q "installer\setup.iss"
if not exist "installer\Output\DollaDollaBill_Setup.exe" (
    set "MSG=Inno Setup failed to compile the installer."
    goto :fail
)

echo.
echo ============================================
echo   Done! Installer: installer\Output\DollaDollaBill_Setup.exe
echo ============================================
if "%LAUNCH%"=="1" (
    echo   Launching the installer...
    start "" "installer\Output\DollaDollaBill_Setup.exe"
    timeout /t 5 >nul
)
exit /b 0


:find_iscc
set "ISCC="
for /f "delims=" %%p in ('where ISCC.exe 2^>nul') do if not defined ISCC set "ISCC=%%p"
if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
exit /b 0


:fail
echo.
echo ============================================
echo   BUILD FAILED
echo   %MSG%
echo ============================================
if "%DIALOGS%"=="1" if not "%SKIP_FAIL_DIALOG%"=="1" powershell -NoProfile -Command "Add-Type -AssemblyName System.Windows.Forms; $o = New-Object System.Windows.Forms.Form -Property @{TopMost=$true}; $n = [Environment]::NewLine; [void][System.Windows.Forms.MessageBox]::Show($o, $env:MSG + $n + $n + 'The build window has the full details.', 'DollaDollaBill - Build failed', 'OK', 'Error')"
pause
exit /b 1
