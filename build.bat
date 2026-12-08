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
echo Running PyInstaller...
pyinstaller --noconfirm --onedir --windowed ^
    --name DollaDollaBill ^
    --hidden-import pystray._win32 ^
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
