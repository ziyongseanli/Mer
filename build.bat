@echo off
setlocal EnableDelayedExpansion

echo ================================================
echo   MP4 Merger - Windows Build Script
echo ================================================
echo.

REM ---- Check Python -------------------------------------------------------
python --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python not found.
    echo Please install Python 3.10+ from https://www.python.org/downloads/
    echo Make sure to check "Add Python to PATH" during installation.
    pause & exit /b 1
)

REM ---- Install / upgrade dependencies -------------------------------------
echo [1/3] Installing Python dependencies...
pip install --upgrade pyinstaller PyQt6 >nul 2>&1
if errorlevel 1 (
    echo WARNING: pip install reported errors - trying to continue anyway...
)
echo        Done.
echo.

REM ---- Build --------------------------------------------------------------
echo [2/3] Building MP4Merger.exe (this may take 1-2 minutes)...
echo.

pyinstaller ^
    --onefile ^
    --windowed ^
    --name "MP4Merger" ^
    --hidden-import PyQt6.sip ^
    main.py

echo.

REM ---- Result -------------------------------------------------------------
echo [3/3] Checking result...
if exist "dist\MP4Merger.exe" (
    echo.
    echo  =========================================
    echo   SUCCESS!  dist\MP4Merger.exe is ready.
    echo  =========================================
    echo.
    echo  NOTE: FFmpeg must be installed separately on the target machine.
    echo  Download: https://www.gyan.dev/ffmpeg/builds/
    echo  Extract to C:\ffmpeg\ and add C:\ffmpeg\bin to PATH.
    echo.
) else (
    echo.
    echo  ERROR: Build failed - MP4Merger.exe not created.
    echo  Review the PyInstaller output above for details.
    echo.
)

pause
