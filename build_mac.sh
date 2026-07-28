#!/bin/bash
# ============================================================================
#  TikTok Drama Downloader - macOS local build script
#  Produces dist/TikTokDramaDownloader.app + dist/TikTokDramaDownloader-macos.zip
#
#  Requirements on the build machine:
#    - Python 3.10+  (python3)
#    - Chrome browser
#    - ffmpeg in PATH  (brew install ffmpeg)
#
#  Usage:
#    chmod +x build_mac.sh
#    ./build_mac.sh
#
#  Result:
#    dist/TikTokDramaDownloader.app   - double-click to run
#    dist/TikTokDramaDownloader-macos.zip  - for distribution
# ============================================================================

set -e

echo ""
echo "=== TikTok Drama Downloader - macOS build ==="
echo ""

# Sanity check: Python
if ! command -v python3 &> /dev/null; then
    echo "[ERROR] Python 3 not found. Install from https://python.org or use brew install python"
    exit 1
fi

# Sanity check: Chrome
if [ ! -d "$HOME/Library/Application Support/Google/Chrome" ]; then
    echo "[WARN] Chrome not detected. End users will need Chrome."
fi

# Upgrade pip
echo "[*] Upgrading pip ..."
python3 -m pip install --upgrade pip --quiet

# Install deps
echo "[*] Installing dependencies ..."
python3 -m pip install -r requirements.txt --quiet

# Install PyInstaller
echo "[*] Installing PyInstaller ..."
python3 -m pip install pyinstaller --quiet

# Clean previous artifacts
rm -rf build dist

# Build one-file, windowed (no terminal window)
echo "[*] Building .app (this can take a few minutes) ..."
python3 -m PyInstaller \
    --noconfirm \
    --onefile \
    --windowed \
    --name "TikTokDramaDownloader" \
    --collect-all yt_dlp \
    --collect-all selenium \
    --collect-all webdriver_manager \
    --add-data "extension:extension" \
    downloader.py

# Verify
if [ ! -d "dist/TikTokDramaDownloader.app" ]; then
    echo "[ERROR] Build failed: dist/TikTokDramaDownloader.app not found"
    exit 1
fi

# Create zip for distribution
echo "[*] Creating distribution zip ..."
cd dist && zip -r -y TikTokDramaDownloader-macos.zip TikTokDramaDownloader.app && cd ..

size=$(du -h dist/TikTokDramaDownloader-macos.zip | cut -f1)

echo ""
echo "=== BUILD COMPLETE ==="
echo ""
echo "  Output:  dist/TikTokDramaDownloader.app"
echo "           dist/TikTokDramaDownloader-macos.zip ($size)"
echo ""
echo "  To run:  double-click the .app"
echo "           (make sure Chrome is installed and you are logged into TikTok in Chrome)"
echo ""
echo "  Note:    If macOS blocks the app (unidentified developer), run:"
echo "           xattr -cr dist/TikTokDramaDownloader.app"
echo ""
