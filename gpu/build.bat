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
rem sm_89 cubin for Ada Lovelace (RTX 40xx), compute_89 PTX for JIT on newer GPUs (Blackwell RTX 50xx)
nvcc -shared -O3 ^
    -gencode arch=compute_89,code=sm_89 ^
    -gencode arch=compute_89,code=compute_89 ^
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
