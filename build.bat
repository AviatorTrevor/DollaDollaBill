@echo off
echo Building DollaDollaBill...
echo.

pip install -r requirements.txt
if errorlevel 1 (
    echo Failed to install dependencies.
    pause
    exit /b 1
)

echo.
echo Recording build version...
set BUILD_COMMIT=
set BUILD_DIRTY=False
for /f %%i in ('git rev-parse HEAD 2^>nul') do set BUILD_COMMIT=%%i
for /f %%i in ('git status --porcelain -uno 2^>nul') do set BUILD_DIRTY=True
if "%BUILD_COMMIT%"=="" (
    echo WARNING: git commit not found - the update check will be disabled in this build.
    > src\_build_info.py echo BUILD_COMMIT = None
) else (
    > src\_build_info.py echo BUILD_COMMIT = "%BUILD_COMMIT%"
    echo Commit: %BUILD_COMMIT%   Uncommitted changes: %BUILD_DIRTY%
)
>> src\_build_info.py echo BUILD_DIRTY = %BUILD_DIRTY%

echo.
echo Running PyInstaller...
pyinstaller --noconfirm --onedir --windowed ^
    --name DollaDollaBill ^
    --hidden-import pystray._win32 ^
    --hidden-import src._build_info ^
    main.py

echo.
if exist "dist\DollaDollaBill\DollaDollaBill.exe" (
    echo Build successful! Output: dist\DollaDollaBill\
    echo.
    echo To create an installer, install Inno Setup and compile installer\setup.iss
) else (
    echo Build may have failed. Check output above for errors.
)
pause
