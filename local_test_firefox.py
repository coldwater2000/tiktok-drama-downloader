"""
Local end-to-end test for the Firefox WebExtension hook.

Serves a fake "TikTok" page on localhost that makes BOTH fetch and XHR
calls to the episode API URL, then launches Firefox + the extension and
reads back the capture state via __getCaptureState().

This validates the ENTIRE hook mechanism WITHOUT needing real TikTok
access: hook install, fetch interception, XHR interception, and the
Xray-safe JSON readback.
"""
import http.server
import json
import threading
import time
import zipfile
import tempfile
from pathlib import Path

from selenium import webdriver
from selenium.webdriver.firefox.service import Service
from selenium.webdriver.firefox.options import Options
from webdriver_manager.firefox import GeckoDriverManager

PORT = 8731
BASE = f"http://127.0.0.1:{PORT}"

# Fake episode API response (must contain "itemList" per downloader.py)
EPISODE_JSON = json.dumps({
    "itemList": [
        {"id": "7001", "desc": "Episode 1", "dramaInfo": {}},
        {"id": "7002", "desc": "Episode 2", "dramaInfo": {}},
    ],
    "cursor": "2",
    "hasMore": False,
})

PAGE_HTML = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>fake tiktok</title></head>
<body>
<h1>Fake TikTok Video Page (static, no auto network)</h1>
</body></html>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/api/drama/episode/item_list/"):
            body = EPISODE_JSON.encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/recommend/feed/":
            self._json('{"feed":[]}')
        elif self.path == "/api/user/info/":
            self._json('{"user":{}}')
        else:
            body = PAGE_HTML.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def _json(self, s):
        body = s.encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def pack_extension(ext_dir: Path) -> Path:
    xpi = Path(tempfile.mktemp(suffix=".xpi"))
    with zipfile.ZipFile(xpi, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in ext_dir.rglob("*"):
            if f.is_file():
                zf.write(f, f.relative_to(ext_dir))
    return xpi


def main():
    # Start local server (ThreadingHTTPServer avoids single-thread deadlock
    # with browser keep-alive connections)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    print(f"[*] local server on {BASE}")

    ext_dir = Path(__file__).parent / "localtest_ext"
    xpi = pack_extension(ext_dir)

    opts = Options()
    opts.add_argument("--headless")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-gpu")
    opts.add_argument("--disable-dev-shm-usage")  # fix crashes in containers
    opts.set_preference("network.proxy.type", 0)  # no proxy -> direct localhost
    opts.set_preference("dom.webdriver.enabled", False)
    opts.page_load_strategy = "eager"  # return after DOMContentLoaded
    service = Service(GeckoDriverManager().install())

    driver = None
    try:
        print("[*] launching Firefox (headless) ...")
        driver = webdriver.Firefox(service=service, options=opts)
        print("[OK] Firefox launched")

        print("[*] installing extension ...")
        addon_id = driver.install_addon(str(xpi), temporary=True)
        print(f"[OK] extension installed: {addon_id}")

        print(f"[*] navigating to {BASE}/ ...")
        driver.set_page_load_timeout(60)
        driver.get(f"{BASE}/")
        print("[OK] navigated")
        print(f"[*] session alive? current_url={driver.current_url}")

        # Manually trigger fetch + XHR to the episode API from the page context.
        # (Auto-firing network calls on page load crash headless Firefox in this
        #  sandbox, so we trigger them explicitly and check between calls.)
        abs_api_url = f"{BASE}/api/drama/episode/item_list/?aweme_id=7662356671586997268&cursor=0"
        abs_other_api = f"{BASE}/api/recommend/feed/"

        print("[*] triggering fetch to episode API (absolute URL) ...")
        driver.execute_script(
            f"fetch('{abs_api_url}')"
            ".then(function(r){{return r.text();}}).then(function(){{}}).catch(function(){{}});"
        )
        time.sleep(2)
        print(f"[*] after fetch, session alive? {driver.current_url is not None}")

        print("[*] triggering XHR to episode API (absolute URL) ...")
        driver.execute_script(
            f"var x=new XMLHttpRequest();"
            f"x.open('GET','{abs_api_url}');"
            f"x.send();"
        )
        time.sleep(2)

        print("[*] triggering fetch to non-episode API (should NOT match) ...")
        driver.execute_script(
            f"fetch('{abs_other_api}')"
            ".then(function(r){{return r.text();}}).then(function(){{}}).catch(function(){{}});"
        )
        time.sleep(2)

        print("[*] reading __getCaptureState() ...")
        diag_json = driver.execute_script(
            "return (typeof window.__getCaptureState === 'function') "
            "? window.__getCaptureState() : '{}';"
        )
        diag = json.loads(diag_json) if diag_json else {}
        print("=== DIAGNOSTIC ===")
        print(json.dumps(diag, indent=2))
        print("===================")

        bodies = diag.get("bodies", [])
        print(f"[RESULT] fetches={diag.get('fetches')} matches={diag.get('matches')} "
              f"api_urls={len(diag.get('api_urls', []))} bodies={len(bodies)}")

        if bodies:
            print(f"[OK] captured {len(bodies)} body(ies); first body itemList count="
                  f"{len(json.loads(bodies[0]).get('itemList', []))}")
        else:
            print("[FAIL] no bodies captured")

    except Exception as e:
        print(f"[ERROR] {type(e).__name__}: {e}")
    finally:
        if driver:
            try:
                driver.quit()
            except Exception:
                pass
        srv.shutdown()
        try:
            xpi.unlink()
        except Exception:
            pass


if __name__ == "__main__":
    main()
