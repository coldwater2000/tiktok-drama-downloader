#!/usr/bin/env python3
"""
TikTok Drama Page Diagnostic Script (v1)

Launches Firefox with the WebExtension, navigates to a TikTok drama video page,
and dumps ALL diagnostic data for offline analysis.

Usage:
    python3 diag_tiktok_page.py [tiktok_video_url]

If no URL provided, uses a default test URL.

Output files (in ./diag_output/):
    diag_summary.txt    - Human-readable summary
    page_source.html    - Full page HTML
    universal_data.json - __UNIVERSAL_DATA_FOR_REHYDRATION__ JSON
    all_scripts.json    - All <script> tag contents
    capture_state.json  - Content script __getCaptureState() output
    performance.json    - Performance.getEntries() output
    network_dump.json   - All intercepted URLs + resource timings
"""

import json
import os
import re
import sys
import time
from pathlib import Path

from selenium import webdriver
from selenium.webdriver.firefox.service import Service
from selenium.webdriver.firefox.options import Options
from webdriver_manager.firefox import GeckoDriverManager

# --- Config ---
PROJECT_DIR = Path(__file__).parent
EXT_DIR = PROJECT_DIR / "extension"
OUTPUT_DIR = PROJECT_DIR / "diag_output"
DEDICATED_PROFILE = Path.home() / ".tiktok-drama-downloader" / "firefox-data"

DEFAULT_URL = "https://www.tiktok.com/@shapeofdesirexdrama/video/7662356694177025301"


def find_firefox_binary():
    candidates = ["/Applications/Firefox.app/Contents/MacOS/firefox"]
    for c in candidates:
        if Path(c).exists():
            return c
    return None


def find_firefox_profile():
    import configparser
    base = Path.home() / "Library" / "Application Support" / "Firefox"
    ini_path = base / "profiles.ini"
    if not ini_path.exists():
        return None
    config = configparser.ConfigParser()
    config.read(ini_path)
    for section in config.sections():
        if section.startswith("Install"):
            default = config.get(section, "Default", fallback="")
            if default:
                p = base / default
                if p.exists():
                    return p
    for section in config.sections():
        if section.startswith("Profile"):
            path_str = config.get(section, "Path", fallback="")
            is_rel = config.getboolean(section, "IsRelative", fallback=True)
            if path_str:
                p = (base / path_str) if is_rel else Path(path_str)
                if p.exists() and (p / "cookies.sqlite").exists():
                    return p
    return None


def is_firefox_running():
    import subprocess
    try:
        r = subprocess.run(["pgrep", "-x", "firefox"], capture_output=True, timeout=5)
        return r.returncode == 0
    except Exception:
        return False


def pack_extension(ext_dir: Path) -> Path:
    import zipfile, tempfile
    xpi = Path(tempfile.mktemp(suffix=".xpi"))
    with zipfile.ZipFile(xpi, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in ext_dir.rglob("*"):
            if f.is_file():
                zf.write(f, f.relative_to(ext_dir))
    return xpi


def main():
    url = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_URL
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    print("=" * 60)
    print("TikTok Drama Page Diagnostic")
    print("=" * 60)
    print(f"Target URL: {url}")
    print(f"Output dir: {OUTPUT_DIR}")

    # --- Resolve Firefox profile ---
    binary = find_firefox_binary()
    if not binary:
        print("[ERROR] Firefox not found!")
        sys.exit(1)
    print(f"Firefox binary: {binary}")

    is_fx_running = is_firefox_running()
    print(f"Firefox running: {is_fx_running}")

    if is_fx_running:
        import shutil
        profile_dir = DEDICATED_PROFILE
        src_profile = find_firefox_profile()
        if src_profile:
            profile_dir.mkdir(parents=True, exist_ok=True)
            cookies_src = src_profile / "cookies.sqlite"
            if cookies_src.exists():
                shutil.copy2(cookies_src, profile_dir / "cookies.sqlite")
                wal = src_profile / "cookies.sqlite-wal"
                if wal.exists():
                    shutil.copy2(wal, profile_dir / "cookies.sqlite-wal")
                print(f"Cookies copied from Firefox profile: {src_profile}")
    else:
        profile_dir = find_firefox_profile()
        print(f"Using Firefox profile: {profile_dir}")

    # --- Launch Firefox ---
    print("\n[*] Launching Firefox ...")
    xpi = pack_extension(EXT_DIR)
    opts = Options()
    opts.binary_location = binary
    if profile_dir:
        opts.add_argument("-profile")
        opts.add_argument(str(profile_dir))
    # opts.add_argument("--headless")  # NOT headless — we want real page load

    service = Service(GeckoDriverManager().install())
    driver = webdriver.Firefox(service=service, options=opts)
    print("[OK] Firefox launched")

    try:
        # Install extension
        addon_id = driver.install_addon(str(xpi), temporary=True)
        print(f"[OK] Extension installed: {addon_id}")

        # Navigate to TikTok
        print(f"\n[*] Navigating to TikTok ...")
        driver.set_page_load_timeout(60)
        driver.set_script_timeout(30)
        driver.get(url)
        print("[OK] Page loaded")

        # Wait for JS to execute
        print("[*] Waiting 15s for page JS ...")
        time.sleep(15)

        # --- Collect diagnostics ---
        print("\n[*] Collecting diagnostics ...")

        # 1. Page source
        html = driver.page_source
        (OUTPUT_DIR / "page_source.html").write_text(html, encoding="utf-8")
        print(f"    page_source.html: {len(html)} bytes")

        # 2. __UNIVERSAL_DATA_FOR_REHYDRATION__
        m = re.search(
            r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>',
            html, re.S,
        )
        if m:
            try:
                uni_data = json.loads(m.group(1))
                (OUTPUT_DIR / "universal_data.json").write_text(
                    json.dumps(uni_data, indent=2, ensure_ascii=False), encoding="utf-8"
                )
                print(f"    universal_data.json: OK")
            except json.JSONDecodeError as e:
                print(f"    universal_data.json: JSON error: {e}")

        # 3. SIGI_STATE
        m2 = re.search(r'<script id="SIGI_STATE"[^>]*>(.*?)</script>', html, re.S)
        if m2:
            (OUTPUT_DIR / "sigi_state.json").write_text(m2.group(1), encoding="utf-8")
            print(f"    sigi_state.json: {len(m2.group(1))} bytes")

        # 4. All script tags
        scripts = []
        for i, sm in enumerate(re.finditer(
            r'<script[^>]*?(?:id|type)=["\']([^"\']*)["\'][^>]*>(.*?)</script>',
            html, re.S,
        )):
            sid, content = sm.groups()
            scripts.append({
                "id_or_type": sid,
                "length": len(content),
                "preview": content[:500],
            })
        (OUTPUT_DIR / "all_scripts.json").write_text(
            json.dumps(scripts, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        print(f"    all_scripts.json: {len(scripts)} script tags")

        # 5. Capture state (content script)
        try:
            cs_json = driver.execute_script(
                "return (typeof window.__getCaptureState === 'function') "
                "? window.__getCaptureState() : '{}';"
            )
            cs = json.loads(cs_json) if cs_json else {}
            (OUTPUT_DIR / "capture_state.json").write_text(
                json.dumps(cs, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            print(f"    capture_state.json: "
                  f"fetches={cs.get('fetches')} xhrs={cs.get('xhrs')} "
                  f"matches={cs.get('matches')} bodies={len(cs.get('bodies', []))}")
        except Exception as e:
            print(f"    capture_state.json: ERROR {e}")

        # 6. Performance entries
        try:
            perf_json = driver.execute_script("""
                var entries = performance.getEntriesByType('resource');
                var result = [];
                for (var i = 0; i < entries.length; i++) {
                    var e = entries[i];
                    result.push({
                        name: e.name.substring(0, 200),
                        type: e.initiatorType,
                        duration: Math.round(e.duration),
                        size: e.transferSize || 0
                    });
                }
                return JSON.stringify({count: entries.length, resources: result});
            """)
            perf = json.loads(perf_json) if perf_json else {}
            (OUTPUT_DIR / "performance.json").write_text(
                json.dumps(perf, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            print(f"    performance.json: {perf.get('count', 0)} resources")

            # Show API URLs from performance
            print("\n--- Performance API URLs ---")
            for r in perf.get("resources", []):
                name = r.get("name", "")
                if "/api/" in name or "drama" in name.lower():
                    print(f"  [{r.get('type')}] {name} ({r.get('duration')}ms, {r.get('size')}B)")
        except Exception as e:
            print(f"    performance.json: ERROR {e}")

        # 7. Try to find drama info in page
        try:
            diag_data = json.loads(
                (OUTPUT_DIR / "universal_data.json").read_text(encoding="utf-8")
            ) if (OUTPUT_DIR / "universal_data.json").exists() else {}
        except Exception:
            diag_data = {}

        def walk_for_drama(obj, depth=0):
            if depth > 20:
                return None
            if isinstance(obj, dict):
                if "dramaInfo" in obj:
                    di = obj["dramaInfo"]
                    if isinstance(di, dict) and "dramaID" in di:
                        return di
                if "dramaID" in obj and "dramaName" in obj:
                    return obj
                for v in obj.values():
                    r = walk_for_drama(v, depth + 1)
                    if r:
                        return r
            elif isinstance(obj, list):
                for v in obj:
                    r = walk_for_drama(v, depth + 1)
                    if r:
                        return r
            return None

        drama_info = walk_for_drama(diag_data)
        if drama_info:
            print(f"\n--- Drama Info ---")
            print(f"  dramaID: {drama_info.get('dramaID')}")
            print(f"  dramaName: {drama_info.get('dramaName')}")
            print(f"  numVideos: {drama_info.get('numVideos')}")
            print(f"  description: {drama_info.get('description', '')[:100]}")

        # 8. Search page JSON for episode data
        def find_episodes_in_json(obj, depth=0):
            if depth > 15:
                return []
            results = []
            if isinstance(obj, dict):
                for key in ("itemList", "seriesList", "episodeList", "videoList", "videos"):
                    il = obj.get(key)
                    if isinstance(il, list) and il:
                        sample = il[:min(len(il), 5)]
                        if any(
                            isinstance(it, dict) and (
                                it.get("dramaInfo") or
                                it.get("episodeNumber") is not None or
                                it.get("dramaId") is not None
                            ) for it in sample
                        ):
                            results.extend(il)
                            return results
                for v in obj.values():
                    results.extend(find_episodes_in_json(v, depth + 1))
            elif isinstance(obj, list):
                for v in obj:
                    results.extend(find_episodes_in_json(v, depth + 1))
            return results

        episodes = find_episodes_in_json(diag_data)
        print(f"\n--- Episode Search ---")
        print(f"  Episodes found in page JSON: {len(episodes)}")
        if episodes:
            for ep in episodes[:5]:
                di = ep.get("dramaInfo", {}) if isinstance(ep, dict) else {}
                print(f"  - id={ep.get('id')} ep={di.get('episodeNumber')} "
                      f"title={str(ep.get('desc', ''))[:40]}")

        # 9. Search HTML for video links
        author_match = re.search(r"@([^/]+)/video/", url)
        author = author_match.group(1) if author_match else None
        if author:
            video_links = set(re.findall(
                rf'/{re.escape(author)}/video/(\d+)', html
            ))
            print(f"\n--- Video Links from @{author} ---")
            print(f"  Found {len(video_links)} unique video IDs on page")
            for vid in sorted(video_links)[:10]:
                print(f"  - {vid}")

        # --- Summary ---
        print("\n" + "=" * 60)
        print("Diagnostic Complete!")
        print(f"Output: {OUTPUT_DIR}")
        print("Files:")
        for f in sorted(OUTPUT_DIR.iterdir()):
            print(f"  {f.name} ({f.stat().st_size} bytes)")
        print("=" * 60)

    finally:
        driver.quit()
        try:
            xpi.unlink()
        except Exception:
            pass


if __name__ == "__main__":
    main()
