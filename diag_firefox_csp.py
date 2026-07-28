#!/usr/bin/env python3
"""Diagnostic: verify CSP blocks inline <script> (the mechanism behind
content.js <script> textContent injection failing on TikTok).

Part A (no extension): serve a page with an inline <script> + an external
<script src>. With strict CSP (script-src 'self'), the inline script must NOT
run while the external one does. Confirms CSP blocks inline scripts.

Part B (extension via profile dir): a content script injects a <script>
element with textContent (mirrors real extension/content.js). Check whether
the hook lands in the page main context under CSP vs no CSP.

No TikTok access needed — fully local.
"""
import http.server
import socketserver
import threading
import zipfile
import tempfile
import json
import time
import os
import shutil

PORT = 8765
GECKODRIVER = "/Users/zhichunzhang/.wdm/drivers/geckodriver/mac-arm64/v0.37.1/geckodriver"
FIREFOX_BIN = "/Applications/Firefox.app/Contents/MacOS/firefox"

# Page with inline script (sets __inline_ran) + external script (sets __ext_ran)
PAGE = (
    b"<!DOCTYPE html><html><head><meta charset='utf-8'><title>d</title></head>"
    b"<body><h1>diag</h1>"
    b"<script>window.__inline_ran = true;</script>"
    b"<script src='/ext.js'></script>"
    b"</body></html>"
)
EXT_JS = b"window.__ext_ran = true;\n"


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body, csp=False, ctype="text/html"):
        self.send_response(200)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        if csp:
            self.send_header(
                "Content-Security-Policy", "script-src 'self'; object-src 'none'"
            )
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/withcsp":
            self._send(PAGE, csp=True)
        elif p == "/nocsp":
            self._send(PAGE, csp=False)
        elif p == "/ext.js":
            self._send(EXT_JS, csp=False, ctype="application/javascript")
        else:
            self._send(b"ok")


CONTENT_JS = """(function() {
    var hookCode = `
        (function() {
            window.__hook_active = true;
            window.__captured_bodies = [];
            var origFetch = window.fetch;
            window.fetch = function() {
                var args = arguments;
                var url = (typeof args[0] === 'string') ? args[0] : (args[0] && args[0].url) || '';
                if (url.indexOf('/api/drama/episode/item_list/') !== -1) {
                    window.__captured_bodies.push(url);
                }
                return origFetch.apply(this, args);
            };
        })();
    `;
    var script = document.createElement('script');
    script.textContent = hookCode;
    (document.head || document.documentElement).appendChild(script);
    script.remove();
})();
"""


def make_xpi(path):
    manifest = {
        "manifest_version": 2,
        "name": "Diag Hook",
        "version": "1.0",
        "browser_specific_settings": {"gecko": {"id": "diag-hook@example.com"}},
        "content_scripts": [
            {
                "matches": ["http://localhost:*/*", "http://127.0.0.1:*/*"],
                "js": ["content.js"],
                "run_at": "document_start",
                "all_frames": False,
            }
        ],
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest))
        z.writestr("content.js", CONTENT_JS)


def main():
    httpd = socketserver.TCPServer(("127.0.0.1", PORT), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    print(f"[*] server http://127.0.0.1:{PORT}")

    from selenium import webdriver
    from selenium.webdriver.firefox.options import Options
    from selenium.webdriver.firefox.service import Service

    # ---- Part A: CSP blocks inline <script> (no extension) ----
    print("\n=== Part A: inline <script> vs CSP (no extension) ===")
    opts = Options()
    opts.binary_location = FIREFOX_BIN
    opts.add_argument("--headless")
    # capture console for CSP errors
    opts.set_preference("devtools.console.stdout.content", True)
    driver = webdriver.Firefox(service=Service(GECKODRIVER), options=opts)
    try:
        driver.set_page_load_timeout(60)
        driver.set_script_timeout(30)
        time.sleep(3)  # let headless Firefox fully initialize
        for label, path in [("NO_CSP", "/nocsp"), ("WITH_CSP", "/withcsp")]:
            url = f"http://127.0.0.1:{PORT}{path}"
            try:
                driver.get(url)
                time.sleep(1.5)
                res = driver.execute_script(
                    "return JSON.stringify({"
                    "inlineRan: typeof window.__inline_ran !== 'undefined',"
                    "extRan: typeof window.__ext_ran !== 'undefined'"
                    "});"
                )
                print(f"--- {label} ---\n   {res}")
            except Exception as e:
                print(f"--- {label} ---\n   ERR {type(e).__name__}: {str(e)[:160]}")
    finally:
        try:
            driver.quit()
        except Exception:
            pass

    # ---- Part B: content-script <script> textContent injection vs CSP ----
    print("\n=== Part B: content-script <script> injection vs CSP ===")
    profile_dir = tempfile.mkdtemp(prefix="ffprof_")
    ext_dir = os.path.join(profile_dir, "extensions")
    os.makedirs(ext_dir, exist_ok=True)
    xpi = os.path.join(ext_dir, "diag-hook@example.com.xpi")
    make_xpi(xpi)
    opts2 = Options()
    opts2.binary_location = FIREFOX_BIN
    opts2.add_argument("--headless")
    opts2.add_argument("-profile")
    opts2.add_argument(profile_dir)
    # allow unsigned extension load from profile dir
    opts2.set_preference("xpinstall.signatures.required", False)
    opts2.set_preference("extensions.experiments.enabled", True)
    driver2 = webdriver.Firefox(service=Service(GECKODRIVER), options=opts2)
    try:
        driver2.set_page_load_timeout(60)
        driver2.set_script_timeout(30)
        time.sleep(3)  # let extension auto-load on startup
        for label, path in [("NO_CSP", "/nocsp"), ("WITH_CSP", "/withcsp")]:
            url = f"http://127.0.0.1:{PORT}{path}"
            try:
                driver2.get(url)
                time.sleep(1.5)
                res = driver2.execute_script(
                    "return JSON.stringify({"
                    "hookActive: typeof window.__hook_active !== 'undefined',"
                    "captured: (window.__captured_bodies||[]).length,"
                    "fetchNative: window.fetch.toString().indexOf('[native code]') !== -1,"
                    "fetchLen: window.fetch.toString().length"
                    "});"
                )
                print(f"--- {label} ---\n   {res}")
            except Exception as e:
                print(f"--- {label} ---\n   ERR {type(e).__name__}: {str(e)[:160]}")
    finally:
        try:
            driver2.quit()
        except Exception:
            pass
        shutil.rmtree(profile_dir, ignore_errors=True)

    httpd.shutdown()


if __name__ == "__main__":
    main()
