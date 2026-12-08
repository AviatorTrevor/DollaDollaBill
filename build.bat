@echo off
rem ==========================================================================
rem  DollaDollaBill - one-click build.
rem  Double-click this file. It installs dependencies, builds the Rust core,
rem  builds the app, installs Inno Setup if needed, compiles the installer and
rem  then launches it.
rem
rem  Optional: build.bat --no-launch   (build the installer but don't run it)
rem ==========================================================================
setlocal
cd /d "%~dp0"
title DollaDollaBill - Build Installer

set "LAUNCH=1"
if /i "%~1"=="--no-launch" set "LAUNCH=0"

echo ============================================
echo   DollaDollaBill - Build Installer
echo ============================================
echo.

rem ---------------------------------------------------------------- Python
where python >nul 2>nul
if errorlevel 1 (
    set "MSG=Python was not found. Install it from https://www.python.org/downloads/ and tick 'Add to PATH'."
    goto :fail
)

echo [1/6] Installing Python dependencies...
python -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 (
    set "MSG=Failed to install Python dependencies."
    goto :fail
)

rem ---------------------------------------------------------------- Rust core
echo.
echo [2/6] Building Rust core...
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
    echo   WARNING: no GPU DLL - GPU acceleration will be unavailable. Run gpu\build.bat to build it.
)

rem ---------------------------------------------------------------- Version
echo.
echo [3/6] Recording build version...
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

rem ---------------------------------------------------------------- PyInstaller
echo.
echo [4/6] Building the app with PyInstaller...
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
echo [5/6] Locating Inno Setup...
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
echo [6/6] Compiling the installer...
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
pause
exit /b 1
