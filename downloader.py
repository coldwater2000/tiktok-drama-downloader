"""
TikTok Drama Downloader - fill in drama URL and episode numbers, auto-download to a folder named after the drama.

Workflow:
1. Selenium launches Chrome and intercepts /api/drama/episode/item_list/ API
2. yt-dlp downloads the chosen episodes
3. Two-step audio merge to fix TikTok hevc silent-video bug
"""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

# ---------------------------------------------------------------------------
# Globals
# ---------------------------------------------------------------------------

APP_NAME = "TikTok Drama Downloader"
APP_VERSION = "1.0.0"

DEFAULT_PROXY = "http://127.0.0.1:7890"  # ClashX default; set to "" to disable

# Extra PATH entries to search for ffmpeg / yt-dlp
EXTRA_PATHS = {
    "win32": [str(Path.home() / "scoop/shims"), r"C:\ffmpeg\bin", r"C:\Program Files\ffmpeg\bin"],
    "darwin": ["/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / "miniconda3/bin")],
    "linux": ["/usr/local/bin", "/usr/bin"],
}

TIKTOK_DRAMA_API = "https://www.tiktok.com/api/drama/episode/item_list/"


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass
class EpisodeInfo:
    video_id: str
    episode_number: int
    duration: int = 0
    title: str = ""


@dataclass
class DramaInfo:
    drama_id: str
    name: str
    author: str = ""  # TikTok username (without @)
    description: str = ""
    total_episodes: int = 0
    episodes: list[EpisodeInfo] = field(default_factory=list)

    def get_episodes(self, episode_numbers: list[int]) -> list[EpisodeInfo]:
        nums = set(episode_numbers)
        return [ep for ep in self.episodes if ep.episode_number in nums]

    def video_url(self, video_id: str) -> str:
        return f"https://www.tiktok.com/@{self.author}/video/{video_id}"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def is_windows() -> bool:
    return sys.platform.startswith("win")


def is_macos() -> bool:
    return sys.platform == "darwin"


def find_executable(name: str) -> Optional[str]:
    path = shutil.which(name)
    if path:
        return path
    if is_windows():
        candidates = [
            Path("C:/Program Files") / name / f"{name}.exe",
            Path("C:/Program Files (x86)") / name / f"{name}.exe",
        ]
        for c in candidates:
            if c.exists():
                return str(c)
    return None


def parse_episode_range(text: str, max_episodes: int = 1000) -> list[int]:
    """
    Parse episode expressions:
      "1-5"        -> [1, 2, 3, 4, 5]
      "1,3,5"      -> [1, 3, 5]
      "1-3,5,7-9"  -> [1, 2, 3, 5, 7, 8, 9]
      "all"        -> all (1..max_episodes)
    """
    text = text.strip().lower()
    if text in ("all", "*"):
        return list(range(1, max_episodes + 1))

    episodes: set[int] = set()
    for part in text.split(","):
        part = part.strip()
        if "-" in part:
            try:
                start_s, end_s = part.split("-", 1)
                start, end = int(start_s), int(end_s)
                if start > end:
                    start, end = end, start
                episodes.update(range(start, end + 1))
            except ValueError:
                continue
        elif part.isdigit():
            episodes.add(int(part))
    return sorted(episodes)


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


def sanitize_filename(name: str) -> str:
    forbidden = '<>:"/\\|?*'
    for ch in forbidden:
        name = name.replace(ch, "_")
    name = name.strip(". ")
    return (name or "untitled")[:200]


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


# ---------------------------------------------------------------------------
# Firefox helpers
# ---------------------------------------------------------------------------

def find_firefox_profile() -> Optional[Path]:
    """Find the user's default Firefox profile by scanning profiles.ini.

    Priority:
    1. [Install*] section's Default= path (Firefox 67+ per-install default)
    2. [Profile*] section with Default=1
    3. First [Profile*] section
    Then verify the chosen profile has cookies.sqlite; if not, scan all
    profiles for one that does.
    """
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

    def resolve_profile(path_str: str, is_relative: bool) -> Path:
        return (base / path_str) if is_relative else Path(path_str)

    # Collect all Profile sections
    all_profiles: list[Path] = []
    for section in config.sections():
        if section.startswith("Profile"):
            path_str = config.get(section, "Path", fallback="")
            is_relative = config.getboolean(section, "IsRelative", fallback=True)
            if path_str:
                all_profiles.append(resolve_profile(path_str, is_relative))

    candidates: list[Path] = []

    # Priority 1: [Install*] section's Default (Firefox 67+)
    for section in config.sections():
        if section.startswith("Install"):
            default_path = config.get(section, "Default", fallback="")
            if default_path:
                # Default is relative to base (e.g. "Profiles/kz1li60b.default-release")
                p = base / default_path
                if p.exists():
                    candidates.append(p)

    # Priority 2: [Profile*] with Default=1
    for section in config.sections():
        if section.startswith("Profile"):
            if config.get(section, "Default", fallback="") == "1":
                path_str = config.get(section, "Path", fallback="")
                is_relative = config.getboolean(section, "IsRelative", fallback=True)
                if path_str:
                    p = resolve_profile(path_str, is_relative)
                    if p not in candidates:
                        candidates.append(p)

    # Priority 3: all other Profile sections (in order)
    for p in all_profiles:
        if p not in candidates:
            candidates.append(p)

    if not candidates:
        return None

    # Verify: prefer a profile that actually has cookies.sqlite
    for p in candidates:
        if (p / "cookies.sqlite").exists():
            return p

    # Fallback: return first candidate even without cookies.sqlite
    return candidates[0]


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
    """Copy cookies.sqlite from user's Firefox profile to dedicated profile.

    Uses shutil.copy2 for reliable copying while Firefox is running.
    Also copies cookies.sqlite-wal (WAL journal) if present to ensure
    all recent cookies are included.
    """
    src_profile = find_firefox_profile()
    if not src_profile or not src_profile.exists():
        return False

    cookies_src = src_profile / "cookies.sqlite"
    if not cookies_src.exists():
        return False

    cookies_dst = dedicated_dir / "cookies.sqlite"
    cookies_dst.parent.mkdir(parents=True, exist_ok=True)

    # Copy cookies.sqlite (and WAL journal if present) via direct file copy.
    # shutil.copy2 is faster and avoids SQLite locking issues when Firefox
    # is running. The WAL file ensures cookies written but not yet
    # checkpointed are included.
    try:
        shutil.copy2(cookies_src, cookies_dst)

        # Copy WAL journal if it exists
        wal_src = src_profile / "cookies.sqlite-wal"
        if wal_src.exists():
            shutil.copy2(wal_src, dedicated_dir / "cookies.sqlite-wal")

        return True
    except Exception:
        return False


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

        # Firefox running -> use dedicated profile + copy cookies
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
                self.log(f"    Firefox is running -- using dedicated profile: {profile_dir}")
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


# ---------------------------------------------------------------------------
# Drama discovery (Selenium + JS fetch hook)
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Episode downloader (yt-dlp + ffmpeg)
# ---------------------------------------------------------------------------

class EpisodeDownloader:
    """Download single episodes with the hevc-silent fix."""

    def __init__(self, log: Callable[[str], None], proxy: Optional[str] = None,
                 cookies_from_browser: Optional[str] = "chrome",
                 cookie_file: Optional[str] = None):
        self.log = log
        self.proxy = proxy
        self.cookies_from_browser = cookies_from_browser
        self.cookie_file = cookie_file
        self._yt = None

    @property
    def yt(self):
        if self._yt is None:
            import yt_dlp
            self._yt = yt_dlp
        return self._yt

    def download_episode(self, episode: EpisodeInfo, output_dir: Path,
                         author: str = "") -> Optional[Path]:
        if not author:
            self.log("    [WARN] No author; downloads may fail")
            return None

        url = f"https://www.tiktok.com/@{author}/video/{episode.video_id}"
        output_dir.mkdir(parents=True, exist_ok=True)
        tmpdir = output_dir / ".tmp"
        tmpdir.mkdir(exist_ok=True)

        try:
            self.log(f"    [DOWN] Ep{episode.episode_number} (id={episode.video_id}, {episode.duration}s)")

            formats = self._list_formats(url)
            if not formats:
                self.log("    [FAIL] No formats; skipping")
                return None

            # Filter out watermarked/invalid
            valid = [f for f in formats
                     if f.get("height") and f["height"] > 0
                     and "watermark" not in (f.get("format_note") or "").lower()
                     and f.get("vcodec") not in ("none", None, "")]
            if not valid:
                self.log("    [FAIL] No usable formats")
                return None

            valid.sort(key=lambda f: f["height"], reverse=True)
            best = valid[0]
            self.log(f"    Best: {best['height']}p {best.get('vcodec','?')} ({best['format_id']})")

            video_tmp = tmpdir / f"{episode.video_id}_video.mp4"
            if not self._download_one(url, best["format_id"], video_tmp):
                self.log("    [FAIL] Video download failed")
                return None

            if self._has_audio(video_tmp):
                self.log("    [OK] Native audio present")
                return self._finalize(video_tmp, episode, output_dir)

            # No audio -> extract audio from h264
            self.log("    [WARN] No audio; extracting from h264 variant ...")
            h264_fmts = [f for f in valid if "h264" in str(f.get("vcodec", ""))]
            if not h264_fmts:
                self.log("    [FAIL] No h264 variant to source audio")
                return None

            h264_best = max(h264_fmts, key=lambda f: f["height"])
            audio_src = tmpdir / f"{episode.video_id}_audsrc.mp4"
            if not self._download_one(url, h264_best["format_id"], audio_src):
                self.log("    [FAIL] Audio source download failed")
                return None

            merged_tmp = tmpdir / f"{episode.video_id}_merged.mp4"
            if not self._merge_audio(video_tmp, audio_src, merged_tmp):
                self.log("    [FAIL] ffmpeg merge failed")
                return None

            if not self._has_audio(merged_tmp):
                self.log("    [FAIL] Merged file still has no audio")
                return None

            self.log(f"    [OK] Merged: {best['height']}p + aac")
            return self._finalize(merged_tmp, episode, output_dir)

        except Exception as e:
            self.log(f"    [ERROR] {e}")
            return None
        finally:
            for f in tmpdir.glob(f"{episode.video_id}_*"):
                try:
                    f.unlink()
                except Exception:
                    pass
            try:
                if tmpdir.exists() and not any(tmpdir.iterdir()):
                    tmpdir.rmdir()
            except Exception:
                pass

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

    @staticmethod
    def _has_audio(video: Path) -> bool:
        ffprobe = find_executable("ffprobe")
        if not ffprobe:
            return True  # assume audio; user will notice silence
        try:
            r = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "stream=codec_type",
                 "-of", "compact=p=0:nk=0", str(video)],
                capture_output=True, text=True, timeout=30,
            )
            return "audio" in r.stdout
        except Exception:
            return False

    @staticmethod
    def _merge_audio(video: Path, audio_src: Path, output: Path) -> bool:
        ffmpeg = find_executable("ffmpeg")
        if not ffmpeg:
            return False
        cmd = [
            ffmpeg, "-y",
            "-i", str(video),
            "-i", str(audio_src),
            "-c", "copy",
            "-map", "0:v:0",
            "-map", "1:a:0",
            "-shortest",
            str(output),
        ]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            return r.returncode == 0 and output.exists() and output.stat().st_size > 0
        except Exception:
            return False

    @staticmethod
    def _finalize(tmp: Path, episode: EpisodeInfo, output_dir: Path) -> Path:
        title = sanitize_filename(episode.title or "Episode")
        final_name = f"Ep{episode.episode_number} {title} [{episode.video_id}].mp4"
        final_path = output_dir / final_name
        shutil.move(str(tmp), str(final_path))
        return final_path


# ---------------------------------------------------------------------------
# GUI (tkinter)
# ---------------------------------------------------------------------------

class DownloaderApp:
    def __init__(self):
        import tkinter as tk
        from tkinter import ttk, filedialog, messagebox, scrolledtext

        self.tk = tk
        self.ttk = ttk
        self.filedialog = filedialog
        self.messagebox = messagebox
        self.scrolledtext = scrolledtext

        self.root = tk.Tk()
        self.root.title(f"{APP_NAME} v{APP_VERSION}")
        self.root.geometry("720x580")
        self.root.minsize(600, 500)

        self.log_queue: queue.Queue[str] = queue.Queue()
        self.worker: Optional[threading.Thread] = None
        self.is_running = False

        self.var_url = tk.StringVar()
        self.var_episodes = tk.StringVar(value="1-5")
        self.var_proxy = tk.StringVar(value=DEFAULT_PROXY)
        self.var_output = tk.StringVar(value=str(self._default_output_dir()))

        # Temporary GUI variables (full UI added in Task 7)
        self.var_browser = tk.StringVar(value="Chrome")
        self.var_cookie_source = tk.StringVar(value="auto")
        self.var_cookie_file = tk.StringVar(value="")

        self._build_ui()

    @staticmethod
    def _default_output_dir() -> Path:
        if is_windows():
            base = Path(os.environ.get("USERPROFILE", str(Path.home())))
        else:
            base = Path.home()
        return base / "Downloads" / "TikTokDramas"

    def _build_ui(self):
        tk, ttk = self.tk, self.ttk

        main = ttk.Frame(self.root, padding=12)
        main.pack(fill="both", expand=True)

        ttk.Label(main, text=f"[*] {APP_NAME}", font=("Helvetica", 16, "bold")).pack(anchor="w")
        ttk.Label(
            main,
            text="Paste a TikTok drama URL and episode numbers. Auto-saves to a folder named after the drama.",
            foreground="gray",
        ).pack(anchor="w", pady=(0, 12))

        form = ttk.Frame(main)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)

        ttk.Label(form, text="Drama URL (any episode):").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(form, textvariable=self.var_url).grid(row=0, column=1, sticky="ew", pady=4, padx=(8, 0))

        ttk.Label(form, text="Episodes (e.g. 1-5 or 1,3,5):").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(form, textvariable=self.var_episodes).grid(row=1, column=1, sticky="ew", pady=4, padx=(8, 0))

        ttk.Label(form, text="Proxy (empty to disable):").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(form, textvariable=self.var_proxy).grid(row=2, column=1, sticky="ew", pady=4, padx=(8, 0))

        ttk.Label(form, text="Output folder:").grid(row=3, column=0, sticky="w", pady=4)
        out_frame = ttk.Frame(form)
        out_frame.grid(row=3, column=1, sticky="ew", pady=4, padx=(8, 0))
        out_frame.columnconfigure(0, weight=1)
        ttk.Entry(out_frame, textvariable=self.var_output).grid(row=0, column=0, sticky="ew")
        ttk.Button(out_frame, text="Browse...", command=self._browse_output).grid(row=0, column=1, padx=(4, 0))

        # Browser selection (row=4)
        ttk.Label(form, text="Browser:").grid(row=4, column=0, sticky="w", pady=4)
        browser_frame = ttk.Frame(form)
        browser_frame.grid(row=4, column=1, sticky="w", pady=4, padx=(8, 0))
        ttk.Radiobutton(browser_frame, text="Chrome", variable=self.var_browser,
                        value="Chrome", command=self._on_browser_change).pack(side="left")
        ttk.Radiobutton(browser_frame, text="Firefox", variable=self.var_browser,
                        value="Firefox", command=self._on_browser_change).pack(side="left", padx=(8, 0))

        # Cookie source (row=5) -- Chrome only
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

        btn_frame = ttk.Frame(main)
        btn_frame.pack(fill="x", pady=10)
        self.btn_start = ttk.Button(btn_frame, text="[START] Download", command=self._start)
        self.btn_start.pack(side="left")
        ttk.Button(btn_frame, text="Clear log", command=self._clear_log).pack(side="left", padx=(8, 0))
        self.status = ttk.Label(btn_frame, text="Ready")
        self.status.pack(side="right")

        self.progress = ttk.Progressbar(main, mode="indeterminate")
        self.progress.pack(fill="x", pady=(0, 8))

        log_frame = ttk.LabelFrame(main, text="Log")
        log_frame.pack(fill="both", expand=True)
        self.log_text = self.scrolledtext.ScrolledText(log_frame, height=15, state="disabled",
                                                        wrap="word", font=("Consolas", 9))
        self.log_text.pack(fill="both", expand=True, padx=4, pady=4)

    def _browse_output(self):
        d = self.filedialog.askdirectory(initialdir=self.var_output.get())
        if d:
            self.var_output.set(d)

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

    def _log(self, msg: str):
        self.log_queue.put(msg)
        try:
            self.root.after(50, self._drain)
        except Exception:
            pass

    def _drain(self):
        try:
            while True:
                msg = self.log_queue.get_nowait()
                self.log_text.configure(state="normal")
                self.log_text.insert("end", msg + "\n")
                self.log_text.see("end")
                self.log_text.configure(state="disabled")
        except queue.Empty:
            pass

    def _clear_log(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _start(self):
        if self.is_running:
            self.messagebox.showwarning("Busy", "Already running")
            return
        url = self.var_url.get().strip()
        if not url or "tiktok.com" not in url:
            self.messagebox.showerror("Error", "Please paste a valid TikTok URL")
            return
        proxy = self.var_proxy.get().strip() or None
        self.is_running = True
        self.btn_start.configure(state="disabled")
        self.status.configure(text="Working ...")
        self.progress.start()
        self.worker = threading.Thread(target=self._work, args=(url, proxy), daemon=True)
        self.worker.start()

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
            elif browser == "Firefox":
                backend = FirefoxBackend(
                    self._log, proxy=proxy, headless=True)
            else:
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

    def _done(self):
        self.btn_start.configure(state="normal")
        self.status.configure(text="Done")
        self.progress.stop()

    def run(self):
        self.root.mainloop()


# ---------------------------------------------------------------------------
# Entry
# ---------------------------------------------------------------------------

def main():
    app = DownloaderApp()
    app.run()


if __name__ == "__main__":
    main()
