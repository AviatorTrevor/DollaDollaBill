@echo off
setlocal

rem Build the CUDA DLL for DollaDollaBill GPU acceleration.
rem Requires: CUDA Toolkit 12.x+ and Visual Studio (C++ build tools).
rem Both are found automatically - they don't need to be on PATH.
rem
rem Exit codes: 0 = built, 1 = compile failed, 2 = CUDA or Visual Studio not installed.
rem The top-level build.bat calls this automatically when kernel.cu or a .cuh file changes.

cd /d "%~dp0"

rem ---- Find nvcc: PATH, then CUDA_PATH, then the newest toolkit in Program Files.
set "NVCC="
for /f "delims=" %%p in ('where nvcc 2^>nul') do if not defined NVCC set "NVCC=%%p"
if not defined NVCC if defined CUDA_PATH if exist "%CUDA_PATH%\bin\nvcc.exe" set "NVCC=%CUDA_PATH%\bin\nvcc.exe"
if not defined NVCC for /f "delims=" %%d in ('dir /b /ad /o:n "%ProgramFiles%\NVIDIA GPU Computing Toolkit\CUDA\v*" 2^>nul') do if exist "%ProgramFiles%\NVIDIA GPU Computing Toolkit\CUDA\%%d\bin\nvcc.exe" set "NVCC=%ProgramFiles%\NVIDIA GPU Computing Toolkit\CUDA\%%d\bin\nvcc.exe"
if not defined NVCC (
    echo ERROR: nvcc not found. Install the CUDA Toolkit from https://developer.nvidia.com/cuda-downloads
    exit /b 2
)

rem ---- Make sure the MSVC compiler (cl.exe) is available; load it from Visual Studio if not.
rem      VS 2022 is preferred because it's a host compiler nvcc officially supports.
set "NVCC_EXTRA="
where cl >nul 2>nul
if not errorlevel 1 goto :have_cl

set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if not exist "%VSWHERE%" goto :no_cl
set "VSDIR="
set "VSTMP=%TEMP%\dolladollabill_vswhere.txt"
"%VSWHERE%" -products * -version "[17.0,18.0)" -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath > "%VSTMP%" 2>nul
set /p VSDIR=<"%VSTMP%"
if not defined VSDIR (
    "%VSWHERE%" -products * -latest -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath > "%VSTMP%" 2>nul
    set /p VSDIR=<"%VSTMP%"
    set "NVCC_EXTRA=-allow-unsupported-compiler"
)
del /q "%VSTMP%" >nul 2>nul
if not defined VSDIR goto :no_cl
if not exist "%VSDIR%\VC\Auxiliary\Build\vcvars64.bat" goto :no_cl
echo Loading Visual C++ compiler from %VSDIR%
call "%VSDIR%\VC\Auxiliary\Build\vcvars64.bat" >nul 2>nul
cd /d "%~dp0"
where cl >nul 2>nul
if errorlevel 1 goto :no_cl

:have_cl
echo Building dolladollabill_gpu.dll ...
echo Using: %NVCC%
rem sm_120 = Blackwell / RTX 5070 Ti (compute 12.0)
"%NVCC%" -shared -O3 ^
    -arch=sm_120 ^
    --compiler-options "/O2 /MD" ^
    %NVCC_EXTRA% ^
    -o dolladollabill_gpu.dll ^
    kernel.cu

if errorlevel 1 (
    echo.
    echo Build failed. Check errors above.
    exit /b 1
)

echo.
echo Build successful: dolladollabill_gpu.dll
exit /b 0

:no_cl
echo ERROR: Visual C++ compiler not found. Install Visual Studio 2022 with "Desktop development with C++".
exit /b 2
