@echo off
setlocal

rem Build the CUDA DLL for DollaDollaBill GPU acceleration
rem Requires: CUDA Toolkit 12.x+ and Visual Studio 2022

where nvcc >nul 2>nul
if errorlevel 1 (
    echo ERROR: nvcc not found. Install CUDA Toolkit and ensure it's in your PATH.
    echo Download from: https://developer.nvidia.com/cuda-downloads
    exit /b 1
)

echo Building dolladollabill_gpu.dll ...
rem sm_120 = Blackwell / RTX 5070 Ti (compute 12.0)
nvcc -shared -O3 ^
    -arch=sm_120 ^
    --compiler-options "/O2 /MD" ^
    -o dolladollabill_gpu.dll ^
    kernel.cu

if errorlevel 1 (
    echo.
    echo Build failed. Check errors above.
    exit /b 1
)

echo.
echo Build successful: dolladollabill_gpu.dll
echo.
dir dolladollabill_gpu.dll
