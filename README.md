# TikTok Drama Downloader

[中文说明](README_CN.md)

GUI app for Windows / macOS / Linux. Paste a TikTok short-drama URL + episode numbers, get a folder full of MP4s named after the drama.

## Features

- Auto-detects the whole drama from any single episode URL
- Choose selected episodes (`1-5`, `1,3,5`, `1-3,7,9-12`) or download the full drama
- Each episode saved into a folder named after the drama
- Two-step audio merge to fix TikTok's hevc-silent-video bug
- **Browser support**: Firefox (default) or Chrome — choose in the GUI
- **Cookie file mode** (Chrome): use a Netscape cookies.txt file instead of auto-extracting from the browser
- Headless browser interception (TikTok's drama episode-list API requires browser-generated X-Bogus signatures)
- Cross-platform: Windows (.exe) and macOS (.app) builds via GitHub Actions

## Requirements (on the user's machine)

| Need | Why | Windows | macOS |
|------|-----|---------|-------|
| Google Chrome **or** Firefox | Login session + API signatures | https://google.com/chrome or https://mozilla.org/firefox | same |
| ffmpeg / ffprobe | Audio merging | https://www.gyan.dev/ffmpeg/builds/ (add `bin\` to PATH) | `brew install ffmpeg` |
| Internet | Downloading | - | - |

Chinese users also need a proxy at `127.0.0.1:7890` (ClashX default). Others can leave the proxy field blank.

## Quick start

### Option A: Run from source (any OS)

```bash
git clone https://github.com/coldwater2000/tiktok-drama-downloader.git
cd tiktok-drama-downloader
python -m pip install -r requirements.txt
python downloader.py
```

### Option B: Build a standalone app locally

**Windows** — double-click `build.bat`:
- Produces `dist\TikTokDramaDownloader.exe` (~120MB single file)

**macOS** — run `build_mac.sh`:
```bash
chmod +x build_mac.sh
./build_mac.sh
```
- Produces `dist/TikTokDramaDownloader.app` + `dist/TikTokDramaDownloader-macos.zip`

### Option C: Auto-build via GitHub Actions (no local build needed)

A workflow is included at `.github/workflows/build.yml`. Push to GitHub and **both Windows and macOS builds happen automatically in the cloud**.

**Triggers:**

| Trigger | What happens |
|---------|-------------|
| Push to `main` | Builds all three targets → uploads as downloadable **artifacts** (30-day retention) |
| Push a tag like `v1.0.0` | Builds all → creates a **draft GitHub Release** with all binaries attached |
| Manual: Actions tab → "Run workflow" | Same as push to main |

**Downloading builds:**

1. Go to **Actions** tab → click the latest run → scroll to **Artifacts**:
   - `TikTokDramaDownloader-windows` — Windows .exe
   - `TikTokDramaDownloader-macos-arm` — macOS Apple Silicon (M1/M2/M3/M4)
   - `TikTokDramaDownloader-macos-intel` — macOS Intel (x86_64)

   For releases: go to **Releases** → the draft has all files → publish to make them public.

**Releasing a new version:**

```bash
git tag v1.1.0
git push origin v1.1.0
```

GitHub Actions builds all three targets and creates a draft release. Review and publish.

## Build size note

PyInstaller `--onefile` bundles Python + all imports into a single file that extracts to a temp folder on launch (~3s delay). Expect 100-150MB (Windows) / 80-120MB (macOS). Drop `--onefile` for a faster-launch but multi-file build.

## Usage walk-through

### Browser selection

1. **Firefox** (default): Uses your Firefox's TikTok login session automatically. Requires Firefox installed.
   - Cookie file mode is not yet supported for Firefox.

2. **Chrome**: Uses your Chrome's TikTok login session automatically.
   - **Auto-extract**: Reads cookies from your Chrome profile (default, recommended)
   - **Cookie file**: Provide a `cookies.txt` (Netscape format) file — yt-dlp and Selenium both use it

### Steps

1. Open Chrome or Firefox, log in to TikTok (session is shared with the app).
2. Run `TikTokDramaDownloader.exe` (Windows) or `TikTokDramaDownloader.app` (macOS).
3. Firefox and full-drama downloads are selected by default; change them in the GUI if needed.
4. Enter only the drama ID, or paste a full short-drama URL:
   ```
   xxxxxxxxxxxxxxxxxxxxxxxx
   ```
   The app also accepts:
   ```
   https://www.tiktok.com/shortdrama/episode/xxxxxxxxxxxxxxxxxxxxxxxx/1
   ```
4. Choose **Selected episodes** or **Full drama**. For selected episodes, examples:
   - `1-5` — first through fifth
   - `1,3,5` — first, third, fifth
   - `1-3,7,9-12` — mixed ranges and singles
5. Leave the proxy as `http://127.0.0.1:7890` if you're in China. Set blank elsewhere.
6. Pick an output folder.
7. Click **Download**. A folder named after the drama appears, with one MP4 per episode.

## How it works

```
GUI -> Selenium launches Chrome (uses your Chrome profile: TikTok session)
     -> visits the drama URL
     -> reads dramaInfo embedded JSON to get dramaID and drama name
     -> reloads the page; a fetch/XHR hook captures /api/drama/episode/item_list/ response
     -> parses all episode IDs + durations

then for each requested episode:
     yt-dlp -J (gets format list JSON)
     pick highest-resolution non-watermarked format
     download video
     ffprobe -> no audio? also download best h264 variant, ffmpeg merge audio track

final MP4 -> <output>/<drama name>/<episode number>.mp4
```

## Headless Chrome requirement

The app launches Chrome with `--headless=new`. This still reuses your Chrome profile (cookies, login). Before first run, **close all Chrome windows** so the Selenium-launched Chrome doesn't conflict on the profile lock.

If headless gives you trouble (some TikTok variants block headless), edit `downloader.py` line `headless: bool = True` to `False` to run with a visible Chrome.

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| "无法从页面提取 dramaID" | Log in to TikTok in Chrome (session is needed), then retry |
| "No episodes captured" | Some TikTok variants block headless. Set `headless=False` in code |
| Firefox shows `proxyConnectFailure` | Clear the Proxy field to disable a saved Firefox proxy, or start the proxy service and verify its port |
| All downloads fail with auth errors | Chrome cookies stale — log in again and close all Chrome windows |
| `ffmpeg` / `ffprobe` not found | Install ffmpeg (Windows: add to PATH / macOS: `brew install ffmpeg`) |
| Firefox launch fails with a GitHub API rate-limit error | Retry after GitHub's rate-limit reset, or install `geckodriver` and add it to `PATH`. Cached Firefox drivers are reused for up to a year when the Firefox version is unchanged. |
| `.exe` / `.app` launch is slow | Normal — `--onefile` extracts to temp folder each launch. Drop `--onefile` for instant launch |
| ChromeDriver download fails on first launch | The app needs internet on first run. After that it's cached. Alternatively, run as Python script |
| macOS: "TikTokDramaDownloader.app is damaged" | This is Gatekeeper quarantine. Run: `xattr -cr /path/to/TikTokDramaDownloader.app` |
| macOS: "unidentified developer" warning | Right-click the .app → **Open** → **Open anyway**. Or `xattr -cr` as above |

## File layout

```
tiktok-drama-downloader/
+-- downloader.py          Main GUI script (cross-platform)
+-- requirements.txt       Python dependencies
+-- extension/             Firefox WebExtension (manifest.json + content.js)
+-- tests/                 Unit tests (cookie parser)
+-- build.bat              Windows .exe builder (PyInstaller)
+-- build_mac.sh           macOS .app builder (PyInstaller)
+-- .github/workflows/
|   +-- build.yml          GitHub Actions: auto-build Windows + macOS (Intel & ARM)
+-- README.md              This file
```

## Legal note

Only download content you have the right to download. TikTok short dramas are copyrighted; respect the creators.
