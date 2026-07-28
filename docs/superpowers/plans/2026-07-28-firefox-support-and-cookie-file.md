# Firefox 浏览器支持 + Chrome Cookie 文件模式 实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 TikTok 短剧下载器新增 Firefox 浏览器支持（与 Chrome 并存），并给 Chrome 增加 cookie 文件模式。

**Architecture:** 抽象 `BrowserBackend` 基类，`ChromeBackend`（现有逻辑重构搬入）+ `FirefoxBackend`（新写）各实现一份。Firefox 用 WebExtension 在 `document_start` 注入持久 fetch hook（替代 Chrome 的 CDP）。Chrome 新增 cookie 文件模式：解析 Netscape cookies.txt → `driver.add_cookie()` 注入 + yt-dlp `cookiefile` 参数。

**Tech Stack:** Python 3.10+, Selenium 4.x, webdriver-manager, yt-dlp, PyInstaller, tkinter, WebExtension (Manifest V2)

## Global Constraints

- 默认浏览器：Chrome（向后兼容，老用户无感）
- Python: 3.10+（CI 构建 3.11）
- Selenium >= 4.15.0, webdriver-manager >= 4.0.1
- PyInstaller `--add-data` 分隔符：Windows 用 `;`，macOS 用 `:`
- Firefox WebExtension: Manifest V2（Firefox 仍支持）
- `cookie_file` 和 `cookies_from_browser` 互斥
- 无新增 pip 依赖（webdriver_manager 已含 firefox 模块）
- 项目根目录：`/Users/zhichunzhang/WorkBuddy/2026-07-26-14-57-58/downloads/tiktok-drama-downloader`
- Python 解释器（开发/测试）：`/Users/zhichunzhang/.workbuddy/binaries/python/envs/default/bin/python3`

---

## File Structure

| 文件 | 改动类型 | 职责 |
|------|---------|------|
| `extension/manifest.json` | 新增 | WebExtension 清单，声明 content_scripts |
| `extension/content.js` | 新增 | 在 document_start 注入 fetch hook 到页面主上下文 |
| `downloader.py` | 重构 + 新增 | BrowserBackend ABC + ChromeBackend + FirefoxBackend + cookie 解析 + GUI 改动 |
| `tests/__init__.py` | 新增 | 测试包标记 |
| `tests/test_cookie_parser.py` | 新增 | Netscape cookies.txt 解析单元测试 |
| `smoke_test_firefox.py` | 新增 | Firefox hook 注入可行性验证脚本（手动运行） |
| `build.bat` | 改 | 加 `--add-data "extension;extension"` |
| `build_mac.sh` | 改 | 加 `--add-data "extension:extension"` |
| `.github/workflows/build.yml` | 改 | 同步加 `--add-data`（按平台区分分隔符） |
| `README.md` / `README_CN.md` | 改 | 补 Firefox + cookie 文件模式说明 |

---

### Task 1: 创建 WebExtension 文件

**Files:**
- Create: `extension/manifest.json`
- Create: `extension/content.js`

**Interfaces:**
- Produces: `extension/` 目录，被 FirefoxBackend 的 `launch()` 通过 `opts.add_extension()` 加载，也被 smoke_test_firefox.py 使用

- [ ] **Step 1: 创建 extension/manifest.json**

```json
{
  "manifest_version": 2,
  "name": "TikTok Drama Hook",
  "version": "1.0",
  "description": "Injects fetch hook to capture TikTok drama episode API responses",
  "content_scripts": [
    {
      "matches": ["*://*.tiktok.com/*"],
      "js": ["content.js"],
      "run_at": "document_start",
      "all_frames": false
    }
  ]
}
```

- [ ] **Step 2: 创建 extension/content.js**

content script 运行在隔离的 content script 上下文，不能直接 hook 页面的 `window.fetch`。必须创建 `<script>` 元素，将 hook 代码注入到**页面主上下文**执行。

hook 代码与 `downloader.py` 中 `DramaFinder._fetch_hook_script()` 的 JS 内容一致（DRY 注释：两处保持同步）。

```javascript
// content.js - WebExtension content script
// Runs at document_start. Injects fetch hook into page main context.
// Hook code mirrors DramaFinder._fetch_hook_script() in downloader.py — keep in sync.
(function() {
    var hookCode = `
        (function() {
            window.__captured_bodies = [];
            window.__api_urls = [];
            var origFetch = window.fetch;
            window.fetch = function() {
                var args = arguments;
                var url = (typeof args[0] === 'string') ? args[0] : (args[0] && args[0].url) || '';
                if (url.indexOf('/api/drama/episode/item_list/') !== -1) {
                    window.__api_urls.push(url);
                }
                var promise = origFetch.apply(this, args);
                if (url.indexOf('/api/drama/episode/item_list/') !== -1) {
                    promise.then(function(resp) {
                        return resp.clone().text();
                    }).then(function(txt) {
                        window.__captured_bodies.push(txt);
                    }).catch(function() {});
                }
                return promise;
            };
            var origOpen = XMLHttpRequest.prototype.open;
            var origSend = XMLHttpRequest.prototype.send;
            XMLHttpRequest.prototype.open = function(method, url) {
                this.__tkUrl = url;
                return origOpen.apply(this, arguments);
            };
            XMLHttpRequest.prototype.send = function() {
                if (this.__tkUrl && this.__tkUrl.indexOf('/api/drama/episode/item_list/') !== -1) {
                    this.addEventListener('load', function() {
                        if (this.responseText) {
                            window.__captured_bodies.push(this.responseText);
                            window.__api_urls.push(this.__tkUrl);
                        }
                    });
                }
                return origSend.apply(this, arguments);
            };
        })();
    `;
    var script = document.createElement('script');
    script.textContent = hookCode;
    (document.head || document.documentElement).appendChild(script);
    script.remove();
})();
```

- [ ] **Step 3: 验证 JSON 合法**

Run: `python3 -c "import json; json.load(open('extension/manifest.json')); print('OK')"`
Expected: `OK`

- [ ] **Step 4: Commit**

```bash
git add extension/manifest.json extension/content.js
git commit -m "feat: add Firefox WebExtension for fetch hook injection"
```

---

### Task 2: Firefox 冒烟测试

这是整个 Firefox 支持的命门。在全面实现前，先用最小代码验证：Firefox + WebExtension + headless 能否抓到 TikTok 短剧 API 响应。

**Files:**
- Create: `smoke_test_firefox.py`

**Interfaces:**
- Consumes: `extension/` 目录（Task 1 产出）
- Produces: 验证结果（通过/失败），决定是否继续 Task 5

**决策点：** 如果冒烟测试失败（Firefox headless 下 TikTok 反爬阻止抓取），停止 Firefox 实现，但 Task 3/4/6/7（Chrome 相关）继续。

- [ ] **Step 1: 创建 smoke_test_firefox.py**

```python
#!/usr/bin/env python3
"""
Firefox smoke test: verify WebExtension fetch hook can capture TikTok drama API.

Usage:
    python3 smoke_test_firefox.py <tiktok_drama_url>

Exit code 0 = success (captured episode API responses)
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
        print("Usage: python3 smoke_test_firefox.py <tiktok_drama_url>")
        sys.exit(1)

    video_url = sys.argv[1]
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
    opts.add_extension(str(xpi_path))

    print("[*] Launching Firefox (headless) ...")
    driver = webdriver.Firefox(service=webdriver.firefox.service.Service(driver_path), options=opts)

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
```

- [ ] **Step 2: 安装 Firefox（如本机未安装）**

Run: `ls /Applications/Firefox.app/Contents/MacOS/firefox 2>/dev/null && echo "Firefox installed" || echo "Firefox NOT found"`
Expected: 如果未安装，用 `brew install --cask firefox` 安装

- [ ] **Step 3: 运行冒烟测试**

需要一个已知的 TikTok 短剧链接。如果当前没有，用测试链接：
```bash
cd /Users/zhichunzhang/WorkBuddy/2026-07-26-14-57-58/downloads/tiktok-drama-downloader
/Users/zhichunzhang/.workbuddy/binaries/python/envs/default/bin/pip install webdriver-manager selenium --quiet 2>/dev/null
/Users/zhichunzhang/.workbuddy/binaries/python/envs/default/bin/python3 smoke_test_firefox.py "https://www.tiktok.com/@drama.example/video/1234567890"
```

Expected: 看到详细输出，确认是否 `[PASS]` 或 `[FAIL]`

- [ ] **Step 4: 记录结果并 Commit**

```bash
git add smoke_test_firefox.py
git commit -m "test: add Firefox smoke test for WebExtension hook injection"
```

**决策点：**
- 如果 PASS → 继续 Task 5（FirefoxBackend）
- 如果 FAIL → 跳过 Task 5，在代码中保留 `FirefoxBackend` 桩（抛 NotImplementedError），继续 Task 3+

---

### Task 3: Netscape cookies.txt 解析器（TDD）

纯函数，无浏览器依赖，TDD 先行。

**Files:**
- Modify: `downloader.py`（在 Helpers 区块新增函数）
- Create: `tests/__init__.py`
- Create: `tests/test_cookie_parser.py`

**Interfaces:**
- Produces: `parse_netscape_cookies(text: str) -> list[dict]`，返回 Selenium `add_cookie` 兼容的 cookie dict 列表。被 Task 4 的 ChromeBackend 和 Task 6 的 EpisodeDownloader 使用。

- [ ] **Step 1: 创建测试包**

创建 `tests/__init__.py`（空文件）和 `tests/test_cookie_parser.py`：

```python
"""Tests for Netscape cookies.txt parser."""
import sys
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))


def test_parse_basic_cookie():
    from downloader import parse_netscape_cookies
    text = "\t".join([".tiktok.com", "TRUE", "/", "TRUE", "1735689600", "sessionid", "abc123"])
    cookies = parse_netscape_cookies(text)
    assert len(cookies) == 1
    c = cookies[0]
    assert c["name"] == "sessionid"
    assert c["value"] == "abc123"
    assert c["domain"] == ".tiktok.com"
    assert c["path"] == "/"
    assert c["secure"] is True


def test_parse_multiple_cookies():
    from downloader import parse_netscape_cookies
    lines = [
        "# Netscape HTTP Cookie File",
        "# This is a generated file",
        "",
        "\t".join([".tiktok.com", "TRUE", "/", "TRUE", "1735689600", "sessionid", "abc123"]),
        "\t".join([".tiktok.com", "TRUE", "/", "FALSE", "1735689600", "sid_guard", "def456"]),
        "\t".join([".tiktok.com", "TRUE", "/", "TRUE", "1735689600", "msToken", "ghi789"]),
    ]
    text = "\n".join(lines)
    cookies = parse_netscape_cookies(text)
    assert len(cookies) == 3
    assert cookies[0]["name"] == "sessionid"
    assert cookies[1]["name"] == "sid_guard"
    assert cookies[1]["secure"] is False
    assert cookies[2]["name"] == "msToken"


def test_skip_comments_and_blank_lines():
    from downloader import parse_netscape_cookies
    text = "# comment line\n\n# another comment\n"
    cookies = parse_netscape_cookies(text)
    assert len(cookies) == 0


def test_parse_empty_string():
    from downloader import parse_netscape_cookies
    assert parse_netscape_cookies("") == []


def test_non_secure_cookie():
    from downloader import parse_netscape_cookies
    text = "\t".join([".tiktok.com", "TRUE", "/", "FALSE", "0", "tt_cs", "token123"])
    cookies = parse_netscape_cookies(text)
    assert len(cookies) == 1
    assert cookies[0]["secure"] is False
    assert cookies[0]["name"] == "tt_cs"
    assert cookies[0]["value"] == "token123"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd /Users/zhichunzhang/WorkBuddy/2026-07-26-14-57-58/downloads/tiktok-drama-downloader && /Users/zhichunzhang/.workbuddy/binaries/python/envs/default/bin/python3 -m pytest tests/test_cookie_parser.py -v`
Expected: FAIL with `ImportError: cannot import name 'parse_netscape_cookies'`

- [ ] **Step 3: 实现 parse_netscape_cookies 函数**

在 `downloader.py` 的 Helpers 区块（`parse_episode_range` 函数之后）新增：

```python
def parse_netscape_cookies(text: str) -> list[dict]:
    """Parse Netscape cookies.txt format into Selenium add_cookie dicts.

    Format: tab-separated fields per line:
      domain  include_subdomain  path  secure  expiry  name  value

    Lines starting with # are comments. Blank lines are skipped.
    """
    cookies: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain, _include_sub, path, secure, _expiry, name, value = parts[:7]
        cookies.append({
            "name": name,
            "value": value,
            "domain": domain,
            "path": path,
            "secure": secure.upper() == "TRUE",
        })
    return cookies
```

- [ ] **Step 4: 运行测试确认通过**

Run: `cd /Users/zhichunzhang/WorkBuddy/2026-07-26-14-57-58/downloads/tiktok-drama-downloader && /Users/zhichunzhang/.workbuddy/binaries/python/envs/default/bin/python3 -m pytest tests/test_cookie_parser.py -v`
Expected: 5 passed

- [ ] **Step 5: Commit**

```bash
git add downloader.py tests/__init__.py tests/test_cookie_parser.py
git commit -m "feat: add Netscape cookies.txt parser with tests"
```

---

### Task 4: BrowserBackend 抽象基类 + ChromeBackend 重构

将现有 Chrome 逻辑重构到 `BrowserBackend` ABC + `ChromeBackend`，`DramaFinder` 改为通过 backend 操作。Chrome 行为必须不变。ChromeBackend 从一开始就支持 `cookie_file` 参数。

**Files:**
- Modify: `downloader.py`（大规模重构）

**Interfaces:**
- Consumes: `parse_netscape_cookies()` from Task 3
- Produces: `BrowserBackend` ABC, `ChromeBackend`, `_fetch_hook_script()` 模块级函数
- 后续 Task 5 的 `FirefoxBackend` 继承 `BrowserBackend`
- 后续 Task 6 的 `EpisodeDownloader` 使用 `ChromeBackend` 的 cookie 模式

- [ ] **Step 1: 新增 extension 路径解析辅助函数**

在 `downloader.py` 的 Helpers 区块（`parse_netscape_cookies` 之后）新增：

```python
def find_extension_dir() -> Optional[Path]:
    """Find the Firefox WebExtension directory (works in dev and PyInstaller modes)."""
    if getattr(sys, 'frozen', False):
        # PyInstaller bundle
        base = Path(sys._MEIPASS)
    else:
        # Dev mode
        base = Path(__file__).parent
    ext_dir = base / "extension"
    return ext_dir if ext_dir.exists() else None
```

- [ ] **Step 2: 将 _fetch_hook_script 提升为模块级函数**

当前 `DramaFinder._fetch_hook_script()` 是 `@staticmethod`。提升为模块级函数 `fetch_hook_script()`，`ChromeBackend` 和 `DramaFinder._impl()` 都可以调用。

在 Helpers 区块新增（从 `DramaFinder` 类中搬出，删除原 `@staticmethod` 方法）：

```python
def fetch_hook_script() -> str:
    """JavaScript that hooks fetch + XHR to capture episode list API responses."""
    return r"""
    (function() {
        window.__captured_bodies = [];
        window.__api_urls = [];
        const origFetch = window.fetch;
        window.fetch = function(...args) {
            const url = (typeof args[0] === 'string') ? args[0] : (args[0] && args[0].url) || '';
            if (url.includes('/api/drama/episode/item_list/')) {
                window.__api_urls.push(url);
            }
            const promise = origFetch.apply(this, args);
            if (url.includes('/api/drama/episode/item_list/')) {
                promise.then(async (resp) => {
                    try {
                        const txt = await resp.clone().text();
                        window.__captured_bodies.push(txt);
                    } catch (e) {}
                }).catch(() => {});
            }
            return promise;
        };
        const origOpen = XMLHttpRequest.prototype.open;
        const origSend = XMLHttpRequest.prototype.send;
        XMLHttpRequest.prototype.open = function(method, url) {
            this.__tkUrl = url;
            return origOpen.apply(this, arguments);
        };
        XMLHttpRequest.prototype.send = function(...args) {
            if (this.__tkUrl && this.__tkUrl.includes('/api/drama/episode/item_list/')) {
                this.addEventListener('load', () => {
                    if (this.responseText) {
                        window.__captured_bodies.push(this.responseText);
                        window.__api_urls.push(this.__tkUrl);
                    }
                });
            }
            return origSend.apply(this, args);
        };
    })();
    """
```

- [ ] **Step 3: 新增 BrowserBackend ABC**

在 Helpers 区块之后、`DramaFinder` 之前新增：

```python
# ---------------------------------------------------------------------------
# Browser backend abstraction
# ---------------------------------------------------------------------------

class BrowserBackend:
    """Abstract base class for browser-specific operations."""

    def __init__(self, log: Callable[[str], None], proxy: Optional[str] = None,
                 headless: bool = True, cookie_file: Optional[str] = None):
        self.log = log
        self.proxy = proxy
        self.headless = headless
        self.cookie_file = cookie_file

    def launch(self):
        """Start the browser and return a webdriver instance. Cookies injected if cookie_file set."""
        raise NotImplementedError

    def inject_hook(self, driver) -> bool:
        """Inject the fetch hook. Returns True if persistent (survives navigation)."""
        raise NotImplementedError

    def get_browser_name(self) -> str:
        """Human-readable browser name for logging."""
        raise NotImplementedError
```

- [ ] **Step 4: 新增 ChromeBackend（现有逻辑重构搬入）**

紧跟 `BrowserBackend` 之后新增：

```python
class ChromeBackend(BrowserBackend):
    """Chrome browser backend — refactored from existing logic."""

    CHROME_USER_DATA_DIRS = {
        "win32": Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Google/Chrome/User Data",
        "darwin": Path.home() / "Library/Application Support/Google/Chrome",
        "linux": Path.home() / ".config/google-chrome",
    }
    DEDICATED_DIR = Path.home() / ".tiktok-drama-downloader" / "chrome-data"

    def get_browser_name(self) -> str:
        return "Chrome"

    @classmethod
    def _get_user_data_dir(cls) -> Optional[Path]:
        return cls.CHROME_USER_DATA_DIRS.get(sys.platform)

    @classmethod
    def is_running(cls) -> bool:
        try:
            if is_macos():
                r = subprocess.run(["pgrep", "-x", "Google Chrome"],
                                   capture_output=True, timeout=5)
                return r.returncode == 0
            elif is_windows():
                r = subprocess.run(
                    ["tasklist", "/FI", "IMAGENAME eq chrome.exe", "/NH"],
                    capture_output=True, text=True, timeout=5)
                return "chrome.exe" in r.stdout.lower()
            else:
                r = subprocess.run(["pgrep", "-x", "chrome", "-o"],
                                   capture_output=True, timeout=5)
                return r.returncode == 0
        except Exception:
            return False

    @classmethod
    def _copy_cookies_to_dedicated(cls, dedicated_dir: Path) -> bool:
        user_dir = cls._get_user_data_dir()
        if not user_dir or not user_dir.exists():
            return False

        copied = False
        local_state_src = user_dir / "Local State"
        if local_state_src.exists():
            try:
                shutil.copy2(local_state_src, dedicated_dir / "Local State")
            except Exception:
                pass

        candidate_profiles = ["Default", "Profile 1", "Profile 2", "Profile 3"]
        cookie_rel_paths = ["Network/Cookies", "Cookies"]

        for profile_name in candidate_profiles:
            profile_dir = user_dir / profile_name
            if not profile_dir.exists():
                continue
            for rel in cookie_rel_paths:
                cookie_src = profile_dir / rel
                if not cookie_src.exists():
                    continue
                cookie_dst = dedicated_dir / profile_name / rel
                cookie_dst.parent.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.copy2(cookie_src, cookie_dst)
                    for suffix in ("-wal", "-shm", "-journal"):
                        sidecar = cookie_src.with_name(cookie_src.name + suffix)
                        if sidecar.exists():
                            shutil.copy2(
                                sidecar,
                                cookie_dst.with_name(cookie_dst.name + suffix),
                            )
                    copied = True
                    break
                except Exception:
                    continue
            if copied:
                break
        return copied

    def _resolve_profile(self) -> tuple[Optional[Path], bool, bool]:
        """Returns (path, is_user_profile, cookies_copied)."""
        if self.cookie_file:
            # Cookie file mode: always use dedicated profile (no SQLite copy needed)
            self.DEDICATED_DIR.mkdir(parents=True, exist_ok=True)
            return self.DEDICATED_DIR, False, False

        user_dir = self._get_user_data_dir()
        if user_dir and user_dir.exists() and not self.is_running():
            return user_dir, True, False
        self.DEDICATED_DIR.mkdir(parents=True, exist_ok=True)
        cookies_copied = self._copy_cookies_to_dedicated(self.DEDICATED_DIR)
        return self.DEDICATED_DIR, False, cookies_copied

    def _build_options(self, user_data_dir: Optional[Path]):
        from selenium.webdriver.chrome.options import Options
        opts = Options()
        if self.headless:
            opts.add_argument("--headless=new")
        opts.add_argument("--disable-blink-features=AutomationControlled")
        opts.add_argument("--no-sandbox")
        opts.add_argument("--disable-setuid-sandbox")
        opts.add_argument("--disable-dev-shm-usage")
        opts.add_argument("--disable-gpu")
        opts.add_argument("--no-first-run")
        opts.add_argument("--no-default-browser-check")
        opts.add_argument("--disable-extensions")
        opts.add_argument("--disable-popup-blocking")
        opts.add_argument("--remote-debugging-port=0")
        opts.add_argument(
            "user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )
        if user_data_dir:
            opts.add_argument(f"--user-data-dir={user_data_dir}")
        if self.proxy:
            opts.add_argument(f"--proxy-server={self.proxy}")
        return opts

    def _get_driver_path(self):
        from webdriver_manager.chrome import ChromeDriverManager
        return ChromeDriverManager().install()

    def launch(self):
        from selenium import webdriver
        from selenium.webdriver.chrome.service import Service
        from selenium.common.exceptions import SessionNotCreatedException

        self.log("[*] Launching Chrome ...")

        user_data_dir, is_user_profile, cookies_copied = self._resolve_profile()
        if user_data_dir:
            if not is_user_profile:
                self.log(f"    Chrome is running — using dedicated profile: {user_data_dir}")
                if cookies_copied:
                    self.log("    [OK] Cookies copied from Chrome (TikTok login available)")
                else:
                    self.log("    [WARN] No TikTok login in dedicated profile.")
                    self.log("           If episodes fail to load, close Chrome and retry.")
            else:
                self.log(f"    Using Chrome profile: {user_data_dir}")
        else:
            self.log("    [WARN] No Chrome profile found; please log in to TikTok first")

        self.log("    Preparing ChromeDriver ...")
        driver_path = self._get_driver_path()

        opts = self._build_options(user_data_dir)
        service = Service(driver_path)

        try:
            driver = webdriver.Chrome(service=service, options=opts)
        except SessionNotCreatedException:
            if is_user_profile:
                self.log("    Switching to dedicated profile (Chrome may be locking the profile)")
                user_data_dir = self.DEDICATED_DIR
                user_data_dir.mkdir(parents=True, exist_ok=True)
                if not self.cookie_file:
                    self._copy_cookies_to_dedicated(user_data_dir)
                opts = self._build_options(user_data_dir)
                driver = webdriver.Chrome(service=service, options=opts)
            else:
                raise

        # Cookie file mode: inject cookies from file
        if self.cookie_file:
            self._inject_cookie_file(driver)

        return driver

    def _inject_cookie_file(self, driver):
        """Parse Netscape cookies.txt and inject via driver.add_cookie()."""
        try:
            with open(self.cookie_file, "r", encoding="utf-8") as f:
                text = f.read()
        except Exception as e:
            self.log(f"    [WARN] Failed to read cookie file: {e}")
            return

        cookies = parse_netscape_cookies(text)
        if not cookies:
            self.log(f"    [WARN] No cookies parsed from {self.cookie_file}")
            return

        # Must be on a page before add_cookie works
        driver.get("https://www.tiktok.com/")
        time.sleep(2)

        injected = 0
        for cookie in cookies:
            try:
                driver.add_cookie(cookie)
                injected += 1
            except Exception:
                continue
        self.log(f"    [OK] Injected {injected}/{len(cookies)} cookies from file")

    def inject_hook(self, driver) -> bool:
        """Inject fetch hook via CDP. Returns True if persistent."""
        hook_script = fetch_hook_script()
        try:
            driver.execute_cdp_cmd('Page.addScriptToEvaluateOnNewDocument', {
                'source': hook_script
            })
            return True
        except Exception as e:
            self.log(f"    [WARN] CDP hook failed, will use fallback: {e}")
            return False
```

- [ ] **Step 5: 重构 DramaFinder 类**

将 `DramaFinder` 改为通过 `self.backend` 操作。关键改动：

1. `__init__` 接受 `backend: BrowserBackend`
2. `find_drama` 用 `self.backend.launch()` 启动浏览器
3. `_impl` 用 `self.backend.inject_hook(driver)` 注入 hook
4. 删除原有的 `_build_chrome_options`、`_fetch_hook_script`（已提升为模块级）
5. 模块级函数 `is_chrome_running`、`copy_chrome_cookies_to_dedicated`、`resolve_chrome_user_data_dir`、`get_chrome_user_data_dir` 保留为兼容别名（指向 ChromeBackend 的方法）

新 `DramaFinder` 类（替换原 `DramaFinder` 整个类）：

```python
class DramaFinder:
    """Find TikTok drama info via Selenium-driven browser."""

    def __init__(self, log: Callable[[str], None], backend: BrowserBackend):
        self.log = log
        self.backend = backend

    def find_drama(self, video_url: str) -> DramaInfo:
        self.log(f"[*] Launching {self.backend.get_browser_name()} ...")

        last_err = None
        for attempt in range(3):
            try:
                driver = self.backend.launch()
                try:
                    return self._impl(driver, video_url)
                finally:
                    try:
                        driver.quit()
                    except Exception:
                        pass
            except Exception as e:
                last_err = e
                self.log(f"    [Retry {attempt+1}/3] {str(e)[:80]}")
                time.sleep(2)

        raise RuntimeError(
            f"Failed to launch {self.backend.get_browser_name()} after 3 attempts.\n"
            f"Last error: {last_err}\n\n"
            f"Try these fixes:\n"
            f"  1. Close all browser windows and retry\n"
            f"  2. Make sure the browser is installed\n"
            f"  3. Check your proxy settings"
        )

    def _impl(self, driver, video_url: str) -> DramaInfo:
        # Inject fetch hook via backend (CDP for Chrome, no-op for Firefox)
        self.log("[*] Injecting fetch hook ...")
        persistent = self.backend.inject_hook(driver)

        self.log(f"[*] Opening video page: {video_url}")
        driver.set_page_load_timeout(60)
        driver.set_script_timeout(30)
        driver.get(video_url)
        self.log("    Waiting for JS ...")
        time.sleep(12)

        # Fallback: inject via execute_script + refresh if hook not persistent
        if not persistent:
            self.log("    [FALLBACK] Injecting hook via execute_script + refresh ...")
            try:
                driver.execute_script(fetch_hook_script())
                driver.refresh()
                time.sleep(10)
            except Exception as e:
                self.log(f"    [WARN] Fallback inject failed: {e}")

        # 1) Extract dramaID from embedded JSON
        html = driver.page_source
        data = self._extract_universal_data(html)
        drama = self._parse_drama_info(data, video_url)
        if not drama:
            raise RuntimeError(
                "Failed to extract dramaID. Make sure the URL is correct and "
                "you are logged into TikTok."
            )

        self.log(f"[OK] Drama detected: {drama.name}")
        self.log(f"    dramaID: {drama.drama_id}  author: @{drama.author}")
        self.log(f"    Total episodes: {drama.total_episodes}")

        # 2) Collect captured API responses
        bodies = driver.execute_script("return window.__captured_bodies || [];")
        api_urls = driver.execute_script("return window.__api_urls || [];")
        items: list[dict] = []
        for body in bodies:
            try:
                api = json.loads(body)
                if isinstance(api, dict) and "itemList" in api:
                    items.extend(api["itemList"])
            except json.JSONDecodeError:
                continue

        # 3) Paginate: fetch remaining episodes if drama has more than captured
        if api_urls and drama.total_episodes > 0:
            items = self._fetch_remaining_episodes(
                driver, api_urls[0], items, drama.total_episodes
            )

        # Dedupe by id
        seen: set[str] = set()
        unique: list[dict] = []
        for it in items:
            vid = str(it.get("id") or it.get("aweme_id") or "")
            if vid and vid not in seen:
                seen.add(vid)
                unique.append(it)

        self.log(f"    Captured {len(unique)} episodes")
        for it in unique:
            di = it.get("dramaInfo") or {}
            drama.episodes.append(EpisodeInfo(
                video_id=str(it.get("id")),
                episode_number=int(di.get("episodeNumber") or 0) or (len(drama.episodes) + 1),
                duration=int(it.get("video", {}).get("duration") or it.get("duration") or 0),
                title=(it.get("desc") or "")[:100],
            ))

        drama.episodes.sort(key=lambda e: e.episode_number)
        if not drama.episodes:
            raise RuntimeError("No episodes captured. Check login state and network.")
        return drama

    def _fetch_remaining_episodes(self, driver, api_url: str,
                                  items: list, total: int) -> list:
        """Fetch remaining episodes via API cursor pagination."""
        from urllib.parse import urlparse, parse_qs, urlencode

        parsed = urlparse(api_url)
        params = {k: v[0] if isinstance(v, list) else v
                  for k, v in parse_qs(parsed.query).items()}

        last_cursor = len(items)
        has_more = True
        try:
            bodies = driver.execute_script("return window.__captured_bodies || [];")
            if bodies:
                last_body = json.loads(bodies[-1])
                cursor_val = last_body.get("cursor")
                last_cursor = int(cursor_val) if cursor_val is not None else len(items)
                has_more = last_body.get("hasMore", False)
        except Exception:
            pass

        page = 1
        while has_more and len(items) < total and page < 20:
            params['cursor'] = str(last_cursor)
            new_query = urlencode(params)
            new_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}?{new_query}"

            page += 1
            self.log(f"    Fetching page {page} (cursor={last_cursor}) ...")

            try:
                result = driver.execute_async_script("""
                    var callback = arguments[arguments.length - 1];
                    var url = arguments[0];
                    fetch(url, {credentials: 'include'})
                        .then(function(r) { return r.text(); })
                        .then(function(text) { callback(text); })
                        .catch(function(e) { callback(''); });
                """, new_url)
            except Exception as e:
                self.log(f"    [WARN] Page {page} fetch failed: {e}")
                break

            if not result:
                break

            try:
                data = json.loads(result)
                new_items = data.get("itemList", [])
                if not new_items:
                    break
                items.extend(new_items)
                new_cursor = data.get("cursor")
                last_cursor = int(new_cursor) if new_cursor is not None else (last_cursor + len(new_items))
                has_more = data.get("hasMore", False)
                self.log(f"    Page {page}: +{len(new_items)} episodes "
                         f"({len(items)}/{total})")
                if not has_more:
                    break
            except json.JSONDecodeError:
                break

            time.sleep(1)

        return items

    @staticmethod
    def _extract_universal_data(html: str) -> dict:
        m = re.search(
            r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>',
            html, re.S,
        )
        if not m:
            m = re.search(r'<script id="SIGI_STATE"[^>]*>(.*?)</script>', html, re.S)
        if not m:
            return {}
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            return {}

    def _parse_drama_info(self, data: dict, video_url: str) -> Optional[DramaInfo]:
        def walk(obj) -> Optional[dict]:
            if isinstance(obj, dict):
                if "dramaInfo" in obj:
                    di = obj["dramaInfo"]
                    if isinstance(di, dict) and "dramaID" in di:
                        return di
                for v in obj.values():
                    r = walk(v)
                    if r:
                        return r
            elif isinstance(obj, list):
                for v in obj:
                    r = walk(v)
                    if r:
                        return r
            return None

        di = walk(data)
        if not di:
            return None

        m = re.search(r"@([^/]+)/video/", video_url)
        author = m.group(1) if m else ""

        try:
            total = int(di.get("numVideos") or 0)
        except (ValueError, TypeError):
            total = 0

        return DramaInfo(
            drama_id=str(di.get("dramaID")),
            name=di.get("dramaName") or "TikTok Drama",
            author=author,
            description=di.get("description", ""),
            total_episodes=total,
        )
```

- [ ] **Step 6: 将模块级 Chrome 函数改为 ChromeBackend 别名**

替换原有的 `is_chrome_running`、`copy_chrome_cookies_to_dedicated`、`resolve_chrome_user_data_dir`、`get_chrome_user_data_dir` 函数为兼容别名（在 `ChromeBackend` 类定义之后）：

```python
# Backward-compatible module-level aliases (delegate to ChromeBackend)
def is_chrome_running() -> bool:
    return ChromeBackend.is_running()

def copy_chrome_cookies_to_dedicated(dedicated_dir: Path) -> bool:
    return ChromeBackend._copy_cookies_to_dedicated(dedicated_dir)

def resolve_chrome_user_data_dir() -> tuple[Optional[Path], bool, bool]:
    # Note: this legacy function doesn't have cookie_file context;
    # for cookie_file mode use ChromeBackend._resolve_profile() directly
    user_dir = ChromeBackend._get_user_data_dir()
    if user_dir and user_dir.exists() and not ChromeBackend.is_running():
        return user_dir, True, False
    ChromeBackend.DEDICATED_DIR.mkdir(parents=True, exist_ok=True)
    cookies_copied = ChromeBackend._copy_cookies_to_dedicated(ChromeBackend.DEDICATED_DIR)
    return ChromeBackend.DEDICATED_DIR, False, cookies_copied

def get_chrome_user_data_dir() -> Optional[Path]:
    return ChromeBackend._get_user_data_dir()
```

同时删除原有的 `CHROME_USER_DATA_DIRS`、`DEDICATED_CHROME_DIR` 全局变量（已移入 ChromeBackend 类属性）。

- [ ] **Step 7: 更新 DownloaderApp._work() 创建 backend**

在 `_work` 方法中，将 `DramaFinder` 的构造改为传 backend：

```python
def _work(self, url: str, proxy: Optional[str]):
    try:
        self._log("=" * 60)
        self._log(f"[TARGET] {url}")

        # Create backend (ChromeBackend for now; Firefox added in Task 5/7)
        browser = self.var_browser.get()
        cookie_source = self.var_cookie_source.get()
        cookie_file = None
        cookies_from_browser = "chrome"

        if browser == "Chrome" and cookie_source == "file":
            cookie_file = self.var_cookie_file.get().strip() or None
            cookies_from_browser = None

        if browser == "Chrome":
            backend = ChromeBackend(
                self._log, proxy=proxy, headless=True, cookie_file=cookie_file)
        else:
            # FirefoxBackend added in Task 5
            backend = ChromeBackend(
                self._log, proxy=proxy, headless=True, cookie_file=cookie_file)

        finder = DramaFinder(self._log, backend=backend)
        drama = finder.find_drama(url)
        self._log(f"[INFO] {drama.name} - {drama.total_episodes} episodes total, {len(drama.episodes)} captured")

        ep_nums = parse_episode_range(self.var_episodes.get(), drama.total_episodes or 1000)
        if not ep_nums:
            self._log("[FAIL] Invalid episode range")
            return
        self._log(f"[INFO] Requested: {ep_nums}")

        selected = drama.get_episodes(ep_nums)
        missing = sorted(set(ep_nums) - {e.episode_number for e in selected})
        if missing:
            self._log(f"    [WARN] Not in drama: {missing}")
        if not selected:
            self._log("[FAIL] Nothing to download")
            return

        output_root = Path(self.var_output.get())
        drama_dir = output_root / sanitize_filename(drama.name)
        drama_dir.mkdir(parents=True, exist_ok=True)
        self._log(f"[INFO] Output: {drama_dir}")

        dl = EpisodeDownloader(self._log, proxy=proxy,
                               cookies_from_browser=cookies_from_browser,
                               cookie_file=cookie_file)
        ok_count, fail_count = 0, 0
        for ep in selected:
            result = dl.download_episode(ep, drama_dir, drama.author)
            if result:
                ok_count += 1
                size_mb = result.stat().st_size // 1024 // 1024
                self._log(f"  [OK] Ep{ep.episode_number}: {result.name} ({size_mb}MB)")
            else:
                fail_count += 1

        self._log("=" * 60)
        self._log(f"[DONE] Success: {ok_count}, Failed: {fail_count}")
        self._log(f"[PATH] {drama_dir}")
    except Exception as e:
        self._log(f"[ERROR] {e}")
        import traceback
        self._log(traceback.format_exc())
    finally:
        self.is_running = False
        try:
            self.root.after(0, self._done)
        except Exception:
            pass
```

注意：此时 `self.var_browser`、`self.var_cookie_source`、`self.var_cookie_file` 尚未在 GUI 中创建。在 Task 7 会加。为避免当前代码报错，先在 `__init__` 中添加临时变量（Task 7 会完善）：

在 `DownloaderApp.__init__` 中（`self.var_output` 之后）临时添加：
```python
self.var_browser = tk.StringVar(value="Chrome")
self.var_cookie_source = tk.StringVar(value="auto")
self.var_cookie_file = tk.StringVar(value="")
```

- [ ] **Step 8: 验证代码可导入**

Run: `cd /Users/zhichunzhang/WorkBuddy/2026-07-26-14-57-58/downloads/tiktok-drama-downloader && /Users/zhichunzhang/.workbuddy/binaries/python/envs/default/bin/python3 -c "import downloader; print('import OK')"`
Expected: `import OK`（无 ImportError）

- [ ] **Step 9: 运行已有测试确认未破坏**

Run: `cd /Users/zhichunzhang/WorkBuddy/2026-07-26-14-57-58/downloads/tiktok-drama-downloader && /Users/zhichunzhang/.workbuddy/binaries/python/envs/default/bin/python3 -m pytest tests/ -v`
Expected: 5 passed（cookie parser 测试仍通过）

- [ ] **Step 10: Commit**

```bash
git add downloader.py
git commit -m "refactor: extract BrowserBackend ABC + ChromeBackend from DramaFinder"
```

---

### Task 5: FirefoxBackend 实现

**前提条件：** Task 2 冒烟测试通过。如果未通过，用桩实现代替。

**Files:**
- Modify: `downloader.py`（新增 FirefoxBackend 类）

**Interfaces:**
- Consumes: `BrowserBackend` from Task 4, `find_extension_dir()` from Task 4
- Produces: `FirefoxBackend(BrowserBackend)`

- [ ] **Step 1: 新增 Firefox 辅助函数**

在 `BrowserBackend` 类之后、`ChromeBackend` 之前新增：

```python
def find_firefox_profile() -> Optional[Path]:
    """Find the user's default Firefox profile by scanning profiles.ini."""
    import configparser
    if is_windows():
        base = Path(os.environ.get("APPDATA", "")) / "Mozilla" / "Firefox"
    elif is_macos():
        base = Path.home() / "Library" / "Application Support" / "Firefox"
    else:
        base = Path.home() / ".mozilla" / "firefox"

    ini_path = base / "profiles.ini"
    if not ini_path.exists():
        return None

    config = configparser.ConfigParser()
    config.read(ini_path)

    # First pass: find Default=1 profile
    for section in config.sections():
        if section.startswith("Profile"):
            if config.get(section, "Default", fallback="") == "1":
                path_str = config.get(section, "Path", fallback="")
                is_relative = config.getboolean(section, "IsRelative", fallback=True)
                return (base / path_str) if is_relative else Path(path_str)

    # Second pass: use first Profile section
    for section in config.sections():
        if section.startswith("Profile"):
            path_str = config.get(section, "Path", fallback="")
            is_relative = config.getboolean(section, "IsRelative", fallback=True)
            return (base / path_str) if is_relative else Path(path_str)

    return None


def find_firefox_binary() -> Optional[str]:
    """Find the Firefox binary path."""
    if is_windows():
        candidates = [
            r"C:\Program Files\Mozilla Firefox\firefox.exe",
            r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe",
        ]
    elif is_macos():
        candidates = ["/Applications/Firefox.app/Contents/MacOS/firefox"]
    else:
        candidates = ["/usr/bin/firefox", "/usr/lib/firefox/firefox", "/snap/bin/firefox"]
    for c in candidates:
        if Path(c).exists():
            return c
    return None


def is_firefox_running() -> bool:
    """Check if Firefox is currently running."""
    try:
        if is_macos():
            r = subprocess.run(["pgrep", "-x", "firefox"], capture_output=True, timeout=5)
            return r.returncode == 0
        elif is_windows():
            r = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq firefox.exe", "/NH"],
                capture_output=True, text=True, timeout=5)
            return "firefox.exe" in r.stdout.lower()
        else:
            r = subprocess.run(["pgrep", "-x", "firefox"], capture_output=True, timeout=5)
            return r.returncode == 0
    except Exception:
        return False


def copy_firefox_cookies(dedicated_dir: Path) -> bool:
    """Copy cookies.sqlite from user's Firefox profile to dedicated profile."""
    src_profile = find_firefox_profile()
    if not src_profile or not src_profile.exists():
        return False

    cookies_src = src_profile / "cookies.sqlite"
    if not cookies_src.exists():
        return False

    cookies_dst = dedicated_dir / "cookies.sqlite"
    cookies_dst.parent.mkdir(parents=True, exist_ok=True)

    # Try sqlite3 backup API first (handles WAL mode, can read while Firefox runs)
    try:
        import sqlite3
        src = sqlite3.connect(str(cookies_src))
        dst = sqlite3.connect(str(cookies_dst))
        src.backup(dst)
        src.close()
        dst.close()
        return True
    except Exception:
        pass

    # Fallback: direct file copy (may fail if locked)
    try:
        shutil.copy2(cookies_src, cookies_dst)
        return True
    except Exception:
        return False
```

- [ ] **Step 2: 新增 FirefoxBackend 类**

在 `ChromeBackend` 之后新增：

```python
class FirefoxBackend(BrowserBackend):
    """Firefox browser backend using WebExtension for hook injection."""

    DEDICATED_DIR = Path.home() / ".tiktok-drama-downloader" / "firefox-data"

    def get_browser_name(self) -> str:
        return "Firefox"

    def _resolve_profile(self) -> tuple[Optional[Path], bool, bool]:
        """Returns (path, is_user_profile, cookies_copied)."""
        # Firefox doesn't support cookie_file mode in this version
        if not is_firefox_running():
            src_profile = find_firefox_profile()
            if src_profile and src_profile.exists():
                return src_profile, True, False

        # Firefox running → use dedicated profile + copy cookies
        self.DEDICATED_DIR.mkdir(parents=True, exist_ok=True)
        cookies_copied = copy_firefox_cookies(self.DEDICATED_DIR)
        return self.DEDICATED_DIR, False, cookies_copied

    def _build_options(self, profile_dir: Optional[Path]):
        from selenium.webdriver.firefox.options import Options
        opts = Options()
        if self.headless:
            opts.add_argument("--headless")
        if profile_dir:
            opts.add_argument("-profile")
            opts.add_argument(str(profile_dir))
        if self.proxy:
            opts.set_preference("network.proxy.type", 1)
            # Parse proxy URL
            if "://" in self.proxy:
                from urllib.parse import urlparse
                p = urlparse(self.proxy)
                opts.set_preference("network.proxy.http", p.hostname or "")
                opts.set_preference("network.proxy.http_port", p.port or 0)
                opts.set_preference("network.proxy.ssl", p.hostname or "")
                opts.set_preference("network.proxy.ssl_port", p.port or 0)

        # NOTE: WebExtension is loaded via driver.install_addon() in launch(),
        # NOT via opts.add_extension() (which doesn't exist in Selenium 4).
        return opts

    @staticmethod
    def _pack_extension(ext_dir: Path) -> Optional[Path]:
        """Pack extension directory into a temporary .xpi file."""
        import zipfile
        import tempfile
        xpi_path = Path(tempfile.mktemp(suffix=".xpi"))
        try:
            with zipfile.ZipFile(xpi_path, 'w', zipfile.ZIP_DEFLATED) as zf:
                for f in ext_dir.rglob("*"):
                    if f.is_file():
                        zf.write(f, f.relative_to(ext_dir))
            return xpi_path
        except Exception:
            return None

    def _get_driver_path(self):
        from webdriver_manager.firefox import GeckoDriverManager
        return GeckoDriverManager().install()

    def launch(self):
        from selenium import webdriver
        from selenium.webdriver.firefox.service import Service

        self.log("[*] Launching Firefox ...")

        # Check Firefox is installed
        binary = find_firefox_binary()
        if not binary:
            raise RuntimeError(
                "Firefox not found. Please install Firefox or use Chrome instead.\n"
                "  Download: https://www.mozilla.org/firefox/"
            )

        profile_dir, is_user_profile, cookies_copied = self._resolve_profile()
        if profile_dir:
            if not is_user_profile:
                self.log(f"    Firefox is running — using dedicated profile: {profile_dir}")
                if cookies_copied:
                    self.log("    [OK] Cookies copied from Firefox (TikTok login available)")
                else:
                    self.log("    [WARN] No TikTok login in dedicated profile.")
                    self.log("           If episodes fail to load, close Firefox and retry.")
            else:
                self.log(f"    Using Firefox profile: {profile_dir}")

        self.log("    Preparing geckodriver ...")
        driver_path = self._get_driver_path()

        opts = self._build_options(profile_dir)
        service = Service(driver_path)

        driver = webdriver.Firefox(service=service, options=opts)

        # Install WebExtension after launch (Selenium 4: use install_addon, not add_extension)
        ext_dir = find_extension_dir()
        if ext_dir:
            xpi_path = self._pack_extension(ext_dir)
            if xpi_path:
                try:
                    addon_id = driver.install_addon(str(xpi_path), temporary=True)
                    self.log(f"    WebExtension installed: {addon_id}")
                except Exception as e:
                    self.log(f"    [WARN] WebExtension install failed: {e}")
                finally:
                    try:
                        xpi_path.unlink()
                    except Exception:
                        pass

        return driver

    def inject_hook(self, driver) -> bool:
        """No-op: WebExtension loaded at browser startup via install_addon().
        The content script runs at document_start, hooking fetch before any page script.
        Returns True (persistent across navigation)."""
        return True
```

- [ ] **Step 3: 更新 _work() 中的 backend 选择逻辑**

在 `DownloaderApp._work()` 中（Task 4 Step 7 已有框架），替换 Firefox 分支：

```python
if browser == "Chrome":
    backend = ChromeBackend(
        self._log, proxy=proxy, headless=True, cookie_file=cookie_file)
elif browser == "Firefox":
    backend = FirefoxBackend(
        self._log, proxy=proxy, headless=True)
else:
    backend = ChromeBackend(
        self._log, proxy=proxy, headless=True, cookie_file=cookie_file)
```

- [ ] **Step 4: 验证代码可导入**

Run: `cd /Users/zhichunzhang/WorkBuddy/2026-07-26-14-57-58/downloads/tiktok-drama-downloader && /Users/zhichunzhang/.workbuddy/binaries/python/envs/default/bin/python3 -c "import downloader; print('FirefoxBackend' in dir(downloader)); print('import OK')"`
Expected: `True` then `import OK`

- [ ] **Step 5: Commit**

```bash
git add downloader.py
git commit -m "feat: add FirefoxBackend with WebExtension hook injection"
```

---

### Task 6: EpisodeDownloader 支持 cookie_file 模式

**Files:**
- Modify: `downloader.py`（EpisodeDownloader 类）

**Interfaces:**
- Consumes: `cookie_file` 参数从 GUI 传入
- Produces: yt-dlp 使用 `cookiefile` 代替 `cookiesfrombrowser`

- [ ] **Step 1: 修改 EpisodeDownloader.__init__**

将 `EpisodeDownloader.__init__` 签名改为：

```python
def __init__(self, log: Callable[[str], None], proxy: Optional[str] = None,
             cookies_from_browser: Optional[str] = "chrome",
             cookie_file: Optional[str] = None):
    self.log = log
    self.proxy = proxy
    self.cookies_from_browser = cookies_from_browser
    self.cookie_file = cookie_file
    self._yt = None
```

- [ ] **Step 2: 修改 _list_formats 方法**

在 `_list_formats` 中替换 cookie 逻辑：

```python
def _list_formats(self, url: str) -> list[dict]:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "proxy": self.proxy,
        "extract_flat": False,
    }
    if self.cookie_file:
        opts["cookiefile"] = self.cookie_file
    elif self.cookies_from_browser:
        opts["cookiesfrombrowser"] = (self.cookies_from_browser,)
    try:
        with self.yt.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            return list(info.get("formats") or []) if info else []
    except Exception as e:
        self.log(f"    [WARN] format-list error: {e}")
        return []
```

- [ ] **Step 3: 修改 _download_one 方法**

在 `_download_one` 中替换 cookie 逻辑：

```python
def _download_one(self, url: str, fmt_id: str, output: Path) -> bool:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "proxy": self.proxy,
        "format": fmt_id,
        "outtmpl": str(output),
        "noprogress": True,
        "no_part": True,
    }
    if self.cookie_file:
        opts["cookiefile"] = self.cookie_file
    elif self.cookies_from_browser:
        opts["cookiesfrombrowser"] = (self.cookies_from_browser,)
    try:
        with self.yt.YoutubeDL(opts) as ydl:
            ydl.download([url])
        return output.exists() and output.stat().st_size > 0
    except Exception as e:
        self.log(f"    [WARN] download error: {e}")
        return False
```

- [ ] **Step 4: 验证导入和测试**

Run: `cd /Users/zhichunzhang/WorkBuddy/2026-07-26-14-57-58/downloads/tiktok-drama-downloader && /Users/zhichunzhang/.workbuddy/binaries/python/envs/default/bin/python3 -c "import downloader; d = downloader.EpisodeDownloader(print, cookie_file='test.txt'); print('cookie_file:', d.cookie_file, 'from_browser:', d.cookies_from_browser)" && /Users/zhichunzhang/.workbuddy/binaries/python/envs/default/bin/python3 -m pytest tests/ -v`
Expected: `cookie_file: test.txt from_browser: None` then 5 passed

- [ ] **Step 5: Commit**

```bash
git add downloader.py
git commit -m "feat: add cookie_file mode to EpisodeDownloader (yt-dlp cookiefile)"
```

---

### Task 7: GUI 改动

**Files:**
- Modify: `downloader.py`（DownloaderApp._build_ui）

- [ ] **Step 1: 在 _build_ui 中新增浏览器选择和 cookie 来源控件**

在 `_build_ui` 方法中，`Output folder` 行之后（row=3 之后），新增 row=4（浏览器选择）和 row=5（cookie 来源）：

```python
        # Browser selection (row=4)
        ttk.Label(form, text="Browser:").grid(row=4, column=0, sticky="w", pady=4)
        browser_frame = ttk.Frame(form)
        browser_frame.grid(row=4, column=1, sticky="w", pady=4, padx=(8, 0))
        ttk.Radiobutton(browser_frame, text="Chrome", variable=self.var_browser,
                        value="Chrome", command=self._on_browser_change).pack(side="left")
        ttk.Radiobutton(browser_frame, text="Firefox", variable=self.var_browser,
                        value="Firefox", command=self._on_browser_change).pack(side="left", padx=(8, 0))

        # Cookie source (row=5) — Chrome only
        ttk.Label(form, text="Cookie source:").grid(row=5, column=0, sticky="w", pady=4)
        cookie_frame = ttk.Frame(form)
        cookie_frame.grid(row=5, column=1, sticky="ew", pady=4, padx=(8, 0))
        cookie_frame.columnconfigure(0, weight=1)
        self.cookie_inner = ttk.Frame(cookie_frame)
        self.cookie_inner.grid(row=0, column=0, sticky="w")
        ttk.Radiobutton(self.cookie_inner, text="Auto-extract from browser",
                        variable=self.var_cookie_source, value="auto").pack(side="left")
        ttk.Radiobutton(self.cookie_inner, text="Use cookie file",
                        variable=self.var_cookie_source, value="file",
                        command=self._on_cookie_source_change).pack(side="left", padx=(8, 0))
        self.cookie_file_btn = ttk.Button(cookie_frame, text="Browse...",
                                          command=self._browse_cookie_file, state="disabled")
        self.cookie_file_btn.grid(row=0, column=1, padx=(4, 0))
        self.cookie_file_label = ttk.Label(cookie_frame, textvariable=self.var_cookie_file,
                                           foreground="gray")
        self.cookie_file_label.grid(row=0, column=2, padx=(4, 0), sticky="w")
```

同时需要调整后续行的 row 号：原 row=4 的 `btn_frame` 改为在 form 之外的 pack，不受影响。但 `Episodes` 和 `Proxy` 等行需要重新编号。实际操作：将原 row 3（Output folder）后面的所有元素 row 不变，新增 row 4 和 5，原来 pack 的元素不受 row 影响。

**注意：** `_build_ui` 中 `btn_frame`、`progress`、`log_frame` 都用 `pack`（不在 `form` 的 grid 里），所以新增 form 的 row 4/5 不影响它们。只需确保 `form` 的 row 编号连续。

- [ ] **Step 2: 新增事件处理方法**

在 `DownloaderApp` 类中新增：

```python
    def _on_browser_change(self):
        """Show/hide cookie source controls based on browser selection."""
        if self.var_browser.get() == "Chrome":
            self.cookie_inner.grid()
            self.cookie_file_btn.grid()
            self.cookie_file_label.grid()
        else:
            # Firefox: hide cookie source controls
            self.cookie_inner.grid_remove()
            self.cookie_file_btn.grid_remove()
            self.cookie_file_label.grid_remove()

    def _on_cookie_source_change(self):
        """Enable/disable cookie file browse button."""
        if self.var_cookie_source.get() == "file":
            self.cookie_file_btn.configure(state="normal")
        else:
            self.cookie_file_btn.configure(state="disabled")
            self.var_cookie_file.set("")

    def _browse_cookie_file(self):
        path = self.filedialog.askopenfilename(
            title="Select cookies.txt file",
            filetypes=[("Cookie files", "*.txt"), ("All files", "*.*")],
        )
        if path:
            self.var_cookie_file.set(path)
```

- [ ] **Step 3: 确保 _work() 正确读取 GUI 变量**

Task 4 Step 7 的 `_work()` 已经读取 `self.var_browser`、`self.var_cookie_source`、`self.var_cookie_file`。确认这些变量在 `__init__` 中已创建（Task 4 Step 7 已添加临时版本）。现在它们在 GUI 中有了真正的控件。

- [ ] **Step 4: 验证 GUI 可启动（无头环境跳过，检查代码无语法错误）**

Run: `cd /Users/zhichunzhang/WorkBuddy/2026-07-26-14-57-58/downloads/tiktok-drama-downloader && /Users/zhichunzhang/.workbuddy/binaries/python/envs/default/bin/python3 -c "import downloader; print('GUI code OK')"`
Expected: `GUI code OK`

- [ ] **Step 5: Commit**

```bash
git add downloader.py
git commit -m "feat: add browser selector + cookie source controls to GUI"
```

---

### Task 8: 构建配置更新

**Files:**
- Modify: `build.bat`
- Modify: `build_mac.sh`
- Modify: `.github/workflows/build.yml`

- [ ] **Step 1: 更新 build.bat（Windows）**

在 `build.bat` 的 PyInstaller 命令中，在 `--collect-all webdriver_manager ^` 之后加一行：

```
    --add-data "extension;extension" ^
```

完整命令变为：
```bat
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
```

- [ ] **Step 2: 更新 build_mac.sh（macOS）**

在 `build_mac.sh` 的 PyInstaller 命令中，在 `--collect-all webdriver_manager \` 之后加一行：

```bash
    --add-data "extension:extension" \
```

完整命令变为：
```bash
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
```

- [ ] **Step 3: 更新 .github/workflows/build.yml（Windows + macOS）**

在 build.yml 的两个 PyInstaller 命令中加 `--add-data`。

Windows Build EXE 步骤（pwsh）：
```yaml
      - name: Build EXE (Windows)
        if: runner.os == 'Windows'
        shell: pwsh
        run: |
          pyinstaller `
            --noconfirm `
            --onefile `
            --windowed `
            --name "TikTokDramaDownloader" `
            --collect-all yt_dlp `
            --collect-all selenium `
            --collect-all webdriver_manager `
            --add-data "extension;extension" `
            downloader.py
```

macOS Build .app 步骤：
```yaml
      - name: Build .app (macOS)
        if: runner.os == 'macOS'
        run: |
          if [ "${{ steps.arch.outputs.arch }}" = "arm64" ]; then
            APP_NAME="TikTokDramaDownloader-macos-arm"
          else
            APP_NAME="TikTokDramaDownloader-macos-intel"
          fi

          pyinstaller \
            --noconfirm \
            --onefile \
            --windowed \
            --name "TikTokDramaDownloader" \
            --collect-all yt_dlp \
            --collect-all selenium \
            --collect-all webdriver_manager \
            --add-data "extension:extension" \
            downloader.py
```

- [ ] **Step 4: Commit**

```bash
git add build.bat build_mac.sh .github/workflows/build.yml
git commit -m "build: add --add-data extension to PyInstaller for all platforms"
```

---

### Task 9: README 更新

**Files:**
- Modify: `README.md`
- Modify: `README_CN.md`

- [ ] **Step 1: 更新 README.md（英文版）**

在 Features 部分新增 Firefox 支持：
```markdown
- **Browser support**: Chrome (default) or Firefox — choose in the GUI
- **Cookie file mode** (Chrome): use a Netscape cookies.txt file instead of auto-extracting from the browser
```

在 Usage 部分补充：
```markdown
### Browser selection

1. **Chrome** (default): Uses your Chrome's TikTok login session automatically.
   - **Auto-extract**: Reads cookies from your Chrome profile (default, recommended)
   - **Cookie file**: Provide a `cookies.txt` (Netscape format) file — yt-dlp and Selenium both use it

2. **Firefox**: Uses your Firefox's TikTok login session. Requires Firefox installed.
   - Cookie file mode not yet supported for Firefox.
```

- [ ] **Step 2: 更新 README_CN.md（中文版）**

在功能部分新增：
```markdown
- **浏览器支持**：Chrome（默认）或 Firefox — 在界面中选择
- **Cookie 文件模式**（Chrome）：使用 Netscape 格式的 cookies.txt 文件，代替自动从浏览器提取
```

在使用说明部分补充：
```markdown
### 浏览器选择

1. **Chrome**（默认）：自动使用你 Chrome 的 TikTok 登录态
   - **自动提取**：从 Chrome profile 读取 cookies（默认，推荐）
   - **使用 cookie 文件**：提供一个 `cookies.txt`（Netscape 格式）文件 — yt-dlp 和 Selenium 都使用它

2. **Firefox**：使用你 Firefox 的 TikTok 登录态。需要已安装 Firefox。
   - Firefox 暂不支持 cookie 文件模式。
```

- [ ] **Step 3: Commit**

```bash
git add README.md README_CN.md
git commit -m "docs: add Firefox + cookie file mode to README"
```

- [ ] **Step 4: 推送所有 commit**

```bash
git push origin main
```

---

## Self-Review

### 1. Spec coverage

| Spec 章节 | 实现任务 |
|-----------|---------|
| §3 BrowserBackend 适配层 | Task 4 |
| §4 WebExtension 注入 | Task 1 + Task 5 |
| §5 Cookies & Profile (Firefox) | Task 5 |
| §6 构建打包 | Task 8 |
| §7 GUI 改动 | Task 7 |
| §8 涉及文件表 | 全部任务覆盖 |
| §9.1 冒烟测试 | Task 2 |
| §9.2 风险矩阵 | Task 2（冒烟测试化解"Firefox headless 反爬"风险） |
| §10 Chrome Cookie 来源选项 | Task 3（解析器）+ Task 4（ChromeBackend 注入）+ Task 6（yt-dlp）+ Task 7（GUI） |
| §10.2 Selenium cookie 注入 | Task 4 Step 4 (`_inject_cookie_file`) |
| §10.3 Netscape 解析 | Task 3 |
| §10.4 Downloader 类改动 | Task 6 |
| §10.5 GUI 改动 | Task 7 |
| §10.6 Firefox 不做 cookie 文件 | Task 5（FirefoxBackend 不接受 cookie_file） |
| §11 非目标 | 全部遵守（无 Linux 打包、无 Edge/Safari、无浏览器自动检测） |

### 2. Placeholder scan

- 无 TBD/TODO/implement later
- 所有代码块包含完整可执行代码
- 无"Similar to Task N"引用

### 3. Type consistency

- `BrowserBackend.launch()` → returns webdriver instance — ChromeBackend 和 FirefoxBackend 一致
- `BrowserBackend.inject_hook(driver)` → returns bool — 两个实现一致
- `BrowserBackend.get_browser_name()` → returns str — 两个实现一致
- `parse_netscape_cookies(text: str) -> list[dict]` — Task 3 定义，Task 4 ChromeBackend._inject_cookie_file 调用，签名一致
- `find_extension_dir() -> Optional[Path]` — Task 4 Step 1 定义，Task 5 FirefoxBackend._build_options 调用，签名一致
- `fetch_hook_script() -> str` — Task 4 Step 2 定义为模块级函数，Task 4 Step 5 DramaFinder._impl 调用，签名一致
- `self.var_browser` / `self.var_cookie_source` / `self.var_cookie_file` — Task 4 Step 7 在 __init__ 创建，Task 7 在 _build_ui 绑定控件
