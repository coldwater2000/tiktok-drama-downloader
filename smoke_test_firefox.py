#!/usr/bin/env python3
"""
Firefox smoke test: verify WebExtension fetch hook can capture TikTok drama API.

Usage:
    python3 smoke_test_firefox.py <tiktok_drama_url> [proxy_url]

    proxy_url: e.g. http://127.0.0.1:61366 (optional, needed in regions where TikTok is blocked)

Exit code 0 = success (hook injected and captured API responses)
Exit code 1 = failure
"""
import sys
import os
import time
import json
import zipfile
import tempfile
import shutil
from pathlib import Path

def main():
    if len(sys.argv) < 2:
        print("Usage: python3 smoke_test_firefox.py <tiktok_drama_url> [proxy_url]")
        sys.exit(1)

    video_url = sys.argv[1]
    proxy = sys.argv[2] if len(sys.argv) > 2 else None
    ext_dir = Path(__file__).parent / "extension"
    if not ext_dir.exists():
        print(f"[ERROR] extension/ not found at {ext_dir}")
        sys.exit(1)

    # Pack extension into a .xpi (just a zip)
    xpi_path = Path(tempfile.mktemp(suffix=".xpi"))
    with zipfile.ZipFile(xpi_path, 'w', zipfile.ZIP_DEFLATED) as zf:
        for f in ext_dir.rglob("*"):
            if f.is_file():
                zf.write(f, f.relative_to(ext_dir))
    print(f"[*] Packed extension to {xpi_path}")

    from selenium import webdriver
    from webdriver_manager.firefox import GeckoDriverManager

    print("[*] Installing geckodriver ...")
    driver_path = GeckoDriverManager().install()

    opts = webdriver.FirefoxOptions()
    opts.add_argument("--headless")

    print("[*] Launching Firefox (headless) ...")
    driver = webdriver.Firefox(service=webdriver.firefox.service.Service(driver_path), options=opts)

    # Install WebExtension after launch (FirefoxOptions.add_extension doesn't exist in Selenium 4)
    print("[*] Installing WebExtension addon ...")
    try:
        addon_id = driver.install_addon(str(xpi_path), temporary=True)
        print(f"    Addon installed: {addon_id}")
    except Exception as e:
        print(f"    [ERROR] Addon install failed: {e}")
        sys.exit(1)

    try:
        print(f"[*] Opening: {video_url}")
        driver.set_page_load_timeout(60)
        driver.get(video_url)

        print("[*] Waiting 15s for page JS + API calls ...")
        time.sleep(15)

        bodies = driver.execute_script("return window.__captured_bodies || [];")
        api_urls = driver.execute_script("return window.__api_urls || [];")

        print(f"\n=== RESULTS ===")
        print(f"Captured bodies: {len(bodies)}")
        print(f"API URLs: {len(api_urls)}")

        if api_urls:
            for u in api_urls[:3]:
                print(f"  URL: {u[:120]}")

        if bodies:
            items = []
            for body in bodies:
                try:
                    api = json.loads(body)
                    if isinstance(api, dict) and "itemList" in api:
                        items.extend(api["itemList"])
                except json.JSONDecodeError:
                    continue
            print(f"Episodes parsed: {len(items)}")
            for it in items[:5]:
                di = it.get("dramaInfo") or {}
                print(f"  Ep{di.get('episodeNumber', '?')}: {it.get('id', '?')}")

        if bodies:
            print("\n[PASS] Firefox hook injection works!")
            sys.exit(0)
        else:
            print("\n[FAIL] No API responses captured. Firefox headless may be blocked by TikTok.")
            print("  Check: Is Firefox installed? Is the URL correct? Is TikTok login needed?")
            sys.exit(1)
    finally:
        driver.quit()
        try:
            xpi_path.unlink()
        except Exception:
            pass

if __name__ == "__main__":
    main()
