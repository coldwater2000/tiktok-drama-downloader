@echo off
REM ============================================================================
REM  TikTok Drama Downloader - Windows one-click build script
REM  Produces a single file dist\TikTokDramaDownloader.exe (~120MB)
REM
REM  Requirements on the build machine:
REM    - Python 3.10+  (https://python.org)
REM    - Chrome browser (https://google.com/chrome)  (your users need it too)
REM    - ffmpeg in PATH  (https://www.gyan.dev/ffmpeg/builds/)  (your users need it too)
REM
REM  Usage:
REM    1. Install Python (make sure "Add Python to PATH" is checked)
REM    2. Double-click this file
REM
REM  Result:
REM    dist\TikTokDramaDownloader.exe  - double-click to run
REM ============================================================================

setlocal enabledelayedexpansion

echo.
echo === TikTok Drama Downloader - Windows build ===
echo.

REM Sanity check: Python
where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python not found. Install Python 3.10+ from https://python.org first.
    pause
    exit /b 1
)

REM Sanity check: Chrome  (only warn; users without Chrome cannot use the exe anyway)
if not exist "%LOCALAPPDATA%\Google\Chrome\User Data" (
    echo [WARN] Chrome not detected in standard location.
    echo         End users will need Chrome to use the app.
)

REM Upgrade pip
echo [*] Upgrading pip ...
python -m pip install --upgrade pip --quiet

REM Install deps
echo [*] Installing dependencies ...
python -m pip install -r requirements.txt --quiet
if errorlevel 1 (
    echo [ERROR] pip install failed.
    pause
    exit /b 1
)

REM Install PyInstaller (the bundler)
echo [*] Installing PyInstaller ...
python -m pip install pyinstaller --quiet
if errorlevel 1 (
    echo [ERROR] PyInstaller install failed.
    pause
    exit /b 1
)

REM Clean previous artifacts
if exist build rmdir /s /q build
if exist dist  rmdir /s /q dist

REM Build one-file, windowed (no console)
echo [*] Building EXE (this can take a few minutes) ...
python -m PyInstaller ^
    --noconfirm ^
    --onefile ^
    --windowed ^
    --name "TikTokDramaDownloader" ^
    --collect-all yt_dlp ^
    --collect-all selenium ^
    --collect-all webdriver_manager ^
    --add-data "extension;extension" ^
    downloader.py

if errorlevel 1 (
    echo [ERROR] PyInstaller build failed.
    pause
    exit /b 1
)

echo.
echo === BUILD COMPLETE ===
echo.
echo   Output:  dist\TikTokDramaDownloader.exe
echo.
echo   To run: double-click the .exe
echo           ^(make sure Chrome is installed and you are logged into TikTok in Chrome^)
echo.
echo   Press any key to exit.
pause >nul
endlocal
