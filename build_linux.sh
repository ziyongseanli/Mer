#!/usr/bin/env bash
# Build script for Linux/macOS (produces a native binary, NOT a .exe)
set -e

echo "================================================"
echo "  MP4 Merger - Linux/macOS Build Script"
echo "================================================"
echo

# Check Python
python3 --version >/dev/null 2>&1 || { echo "ERROR: python3 not found."; exit 1; }

# Install dependencies
echo "[1/3] Installing Python dependencies..."
pip3 install --upgrade pyinstaller PyQt6 --quiet
echo "       Done."
echo

# Build
echo "[2/3] Building MP4Merger binary..."
pyinstaller \
    --onefile \
    --windowed \
    --name "MP4Merger" \
    --hidden-import PyQt6.sip \
    main.py
echo

# Result
echo "[3/3] Checking result..."
if [ -f "dist/MP4Merger" ]; then
    echo
    echo "  ============================================="
    echo "   SUCCESS!  dist/MP4Merger is ready."
    echo "  ============================================="
    echo
    echo "  NOTE: FFmpeg must be installed on the target machine."
    echo "  Linux:  sudo apt install ffmpeg"
    echo "  macOS:  brew install ffmpeg"
    echo
else
    echo "  ERROR: Build failed - binary not created."
    exit 1
fi
