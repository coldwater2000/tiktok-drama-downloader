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
APP_VERSION = "1.2.0"

DEFAULT_PROXY = ""

# Extra PATH entries to search for ffmpeg / yt-dlp
EXTRA_PATHS = {
    "win32": [str(Path.home() / "scoop/shims"), r"C:\ffmpeg\bin", r"C:\Program Files\ffmpeg\bin"],
    "darwin": ["/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / "miniconda3/bin")],
    "linux": ["/usr/local/bin", "/usr/bin"],
}

TIKTOK_DRAMA_API = "https://www.tiktok.com/api/drama/episode/item_list/"
TIKTOK_SHORT_DRAMA_URL_PREFIX = "https://www.tiktok.com/shortdrama/episode/"


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass
class EpisodeInfo:
    video_id: str
    episode_number: int
    duration: int = 0
    title: str = ""
    download_addr: str = ""  # direct CDN video URL from API (fallback for 203009)


@dataclass
class DramaInfo:
    drama_id: str
    name: str
    author: str = ""  # TikTok username (without @)
    description: str = ""
    total_episodes: int = 0
    thumbnail_url: str = ""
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


def _tool_cache_dir() -> Path:
    """Persistent cache for downloaded tools (ffmpeg, etc.)."""
    d = Path.home() / ".tiktok-drama-downloader" / "bin"
    d.mkdir(parents=True, exist_ok=True)
    return d


def find_executable(name: str) -> Optional[str]:
    # 1. PATH
    path = shutil.which(name)
    if path:
        return path
    # 2. Application cache directory (auto-downloaded tools)
    cache = _tool_cache_dir() / (f"{name}.exe" if is_windows() else name)
    if cache.exists():
        return str(cache)
    # 3. Windows common install paths
    if is_windows():
        for c in [
            Path("C:/Program Files") / name / f"{name}.exe",
            Path("C:/Program Files (x86)") / name / f"{name}.exe",
        ]:
            if c.exists():
                return str(c)
    return None


def _download_ffmpeg() -> Optional[str]:
    """Download a static ffmpeg binary to the tool cache directory.

    Called automatically when ffmpeg is needed but not found on PATH.
    Downloads once, cached permanently at ~/.tiktok-drama-downloader/bin/.
    Returns the path on success, None on failure.
    """
    import platform
    import urllib.request
    import zipfile
    import io
    import tempfile
    import stat

    cache_dir = _tool_cache_dir()
    exe_name = "ffmpeg.exe" if is_windows() else "ffmpeg"
    dest = cache_dir / exe_name

    # Already downloaded → skip
    if dest.exists():
        return str(dest)

    # Platform-specific download URL
    if is_macos():
        # evermeet.cx: standalone static ffmpeg (~20 MB zip, ~50 MB extracted)
        url = "https://evermeet.cx/ffmpeg/ffmpeg-7.1.1.zip"
        find_in_zip = lambda name: name == "ffmpeg"
    elif is_windows():
        # gyan.dev essentials build (~30 MB zip, ffmpeg.exe only)
        url = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
        find_in_zip = lambda name: name.lower().endswith("/ffmpeg.exe")
    else:
        # Linux: assume the user has ffmpeg from the package manager
        return None

    print(f"[ffmpeg] Downloading static binary (one-time, ~20 MB) ...")
    print(f"[ffmpeg] URL: {url}")

    try:
        req = urllib.request.Request(url)
        req.add_header("User-Agent",
                       "Mozilla/5.0 (compatible; TikTokDramaDownloader)")
        with urllib.request.urlopen(req, timeout=180) as resp:
            data = resp.read()

        if len(data) < 100_000:
            print(f"[ffmpeg] ERROR: download too small ({len(data)} bytes)")
            return None

        print(f"[ffmpeg] Downloaded {len(data)//1024//1024} MB, extracting ...")

        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = zf.namelist()
            member = next((n for n in names if find_in_zip(n)), None)
            if not member:
                print(f"[ffmpeg] ERROR: ffmpeg binary not found in archive "
                      f"(files: {', '.join(names[:5])}...)")
                return None

            # Extract to a temp file first, then atomically move
            fd, tmp_path = tempfile.mkstemp()
            try:
                with os.fdopen(fd, "wb") as tmpf:
                    tmpf.write(zf.read(member))
                shutil.move(tmp_path, str(dest))
            finally:
                try:
                    Path(tmp_path).unlink(missing_ok=True)
                except Exception:
                    pass

        # Make executable
        dest.chmod(dest.stat().st_mode | stat.S_IEXEC)

        size_mb = dest.stat().st_size // 1024 // 1024
        print(f"[ffmpeg] Ready: {dest} ({size_mb} MB)")
        return str(dest)

    except Exception as e:
        print(f"[ffmpeg] Download failed: {e}")
        # Clean up partial download
        try:
            dest.unlink(missing_ok=True)
        except Exception:
            pass
        return None


def extract_drama_id(value: str) -> Optional[str]:
    """Extract the short-drama ID from an ID or a TikTok episode URL."""
    value = value.strip()
    if not value:
        return None

    match = re.search(
        r"(?:/|^)shortdrama/episode/([^/?#]+)/[^/?#]*(?:[/?#]|$)",
        value,
    )
    if match:
        return match.group(1)

    if re.fullmatch(r"[A-Za-z0-9_-]+", value):
        return value
    return None


def normalize_drama_input(value: str) -> Optional[str]:
    """Convert a drama ID or short-drama URL into a playable episode URL."""
    value = value.strip()
    drama_id = extract_drama_id(value)
    if not drama_id:
        return value if "tiktok.com" in value else None
    if re.fullmatch(r"[A-Za-z0-9_-]+", value):
        return f"{TIKTOK_SHORT_DRAMA_URL_PREFIX}{drama_id}/1"
    if "/shortdrama/episode/" in value:
        return value
    return value


def write_drama_info(output_dir: Path, drama: DramaInfo) -> Path:
    total = drama.total_episodes or len(drama.episodes)
    summary = drama.description.strip() or "-"
    info_path = output_dir / "info.txt"
    info_path.write_text(
        f"Title: {drama.name}\n"
        f"Summary: {summary}\n"
        f"Episode count: {total or '-'}\n",
        encoding="utf-8",
    )
    return info_path


def download_drama_thumbnail(url: str, output: Path) -> bool:
    if not url:
        return False
    try:
        import io
        import urllib.request
        from PIL import Image

        request = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            data = response.read()
        image = Image.open(io.BytesIO(data)).convert("RGB")
        image.thumbnail((220, 140), Image.Resampling.LANCZOS)
        image.save(output, format="JPEG", quality=90)
        return output.exists() and output.stat().st_size > 0
    except Exception:
        return False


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


def requested_episode_numbers(
    drama: DramaInfo, mode: str, episode_expression: str
) -> list[int]:
    if mode == "full":
        return sorted({episode.episode_number for episode in drama.episodes})
    if mode == "episodes":
        return parse_episode_range(
            episode_expression, drama.total_episodes or 1000
        )
    raise ValueError(f"Unknown episode download mode: {mode}")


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
    """JavaScript that hooks fetch + XHR to capture episode list API responses.

    v5: Content-based detection — captures ALL /api/ responses and checks
    for episode data (itemList with dramaInfo/episodeNumber), not just
    URL pattern matching. This handles API endpoint changes gracefully.
    """
    return r"""
    (function() {
        window.__captured_bodies = [];
        window.__api_urls = [];
        window.__all_urls = [];
        window.__fetch_count = 0;
        window.__match_count = 0;

        function shouldCapture(url) {
            if (!url) return false;
            var l = url.toLowerCase();
            return l.indexOf('drama') !== -1 || l.indexOf('episode') !== -1 ||
                   l.indexOf('item_list') !== -1 || l.indexOf('series') !== -1;
        }

        function isEpisodeData(text) {
            if (!text || text.length < 10) return false;
            if (text.indexOf('itemList') === -1 && text.indexOf('aweme_list') === -1)
                return false;
            try {
                var p = JSON.parse(text);
                if (!p || typeof p !== 'object') return false;
                var items = p.itemList || p.aweme_list || p.item_list;
                if (!Array.isArray(items) || items.length === 0) return false;
                for (var i = 0; i < Math.min(items.length, 5); i++) {
                    var it = items[i];
                    if (!it || typeof it !== 'object') continue;
                    if (it.dramaInfo || it.episodeNumber !== undefined ||
                        it.seriesId !== undefined || it.dramaId !== undefined)
                        return true;
                }
                return false;
            } catch(e) { return false; }
        }

        function tryStore(text, url) {
            if (!text) return false;
            if (isEpisodeData(text)) {
                window.__captured_bodies.push(text);
                if (window.__api_urls.indexOf(url) === -1)
                    window.__api_urls.push(url);
                window.__match_count++;
                return true;
            }
            if (shouldCapture(url) && text.indexOf('itemList') !== -1) {
                try {
                    var p = JSON.parse(text);
                    if (p && Array.isArray(p.itemList) && p.itemList.length > 0) {
                        window.__captured_bodies.push(text);
                        if (window.__api_urls.indexOf(url) === -1)
                            window.__api_urls.push(url);
                        window.__match_count++;
                        return true;
                    }
                } catch(e) {}
            }
            return false;
        }

        const origFetch = window.fetch;
        window.fetch = function(...args) {
            const url = (typeof args[0] === 'string') ? args[0] : (args[0] && args[0].url) || '';
            window.__fetch_count++;
            if (window.__all_urls.length < 50) window.__all_urls.push(url);

            const promise = origFetch.apply(this, args);
            if (url.indexOf('/api/') !== -1 || shouldCapture(url)) {
                promise.then(async (resp) => {
                    try {
                        const txt = await resp.clone().text();
                        tryStore(txt, url);
                    } catch (e) {}
                }).catch(() => {});
            }
            return promise;
        };

        const origOpen = XMLHttpRequest.prototype.open;
        const origSend = XMLHttpRequest.prototype.send;
        XMLHttpRequest.prototype.open = function(method, url) {
            this.__tkUrl = url;
            if (window.__all_urls.length < 50 && typeof url === 'string')
                window.__all_urls.push(url);
            return origOpen.apply(this, arguments);
        };
        XMLHttpRequest.prototype.send = function(...args) {
            var u = this.__tkUrl || '';
            if (u && (u.indexOf('/api/') !== -1 || shouldCapture(u))) {
                this.addEventListener('load', () => {
                    if (this.responseText) {
                        tryStore(this.responseText, u);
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
        else:
            # Override proxy settings persisted in a reused Firefox profile.
            opts.set_preference("network.proxy.type", 0)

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
        installed_driver = shutil.which("geckodriver")
        if installed_driver:
            return installed_driver

        from webdriver_manager.core.driver_cache import DriverCacheManager
        from webdriver_manager.firefox import GeckoDriverManager
        # webdriver-manager otherwise expires cached drivers after one day and
        # queries the GitHub Releases API again, even when the browser is unchanged.
        cache = DriverCacheManager(valid_range=365)
        return GeckoDriverManager(cache_manager=cache).install()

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

        # Cookie file mode: inject cookies from file
        if self.cookie_file:
            self._inject_cookie_file(driver)

        return driver

    def inject_hook(self, driver) -> bool:
        """No-op: WebExtension loaded at browser startup via install_addon().
        The content script runs at document_start, hooking fetch before any page script.
        Returns True (persistent across navigation)."""
        return True

    def _inject_cookie_file(self, driver):
        """Inject cookies from a Netscape-format cookie file into the Firefox
        session via driver.add_cookie().

        First navigates to tiktok.com so the cookie domain matches, then adds
        each parsed cookie. Used when the user provides their own cookie file
        rather than relying on profile extraction.
        """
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
        self._cookie_file: Optional[Path] = None

    @property
    def cookie_file(self) -> Optional[Path]:
        """Path to Netscape-format cookie file exported from browser session.

        Returns None if cookies were not exported (e.g. find_drama() hasn't
        been called or failed before cookies were captured).
        """
        return self._cookie_file

    def _export_cookies(self, driver) -> Optional[Path]:
        """Export cookies from the Selenium driver session to a Netscape-format
        temp file for use by yt-dlp ``cookiefile``.

        This is the MOST RELIABLE way to share auth state — the cookies are
        from the exact same browser session that was used to discover episodes,
        zero chance of profile mismatch.
        """
        try:
            selenium_cookies = driver.get_cookies()
            if not selenium_cookies:
                self.log("    [cookies] No cookies in browser session")
                return None

            lines = ["# Netscape HTTP Cookie File",
                     "# Generated by TikTok Drama Downloader",
                     "# ",
                     ""]
            for c in selenium_cookies:
                domain = c.get("domain", "")
                # Netscape subdomain flag: TRUE when domain starts with '.'
                subdomain_flag = "TRUE" if domain.startswith(".") else "FALSE"
                path = c.get("path", "/")
                secure_flag = "TRUE" if c.get("secure") else "FALSE"
                # expiry: Selenium gives seconds since epoch; 0 = session cookie
                expiry = str(int(c.get("expiry", 0) or 0))
                name = c.get("name", "")
                value = c.get("value", "")
                # Skip cookies with empty name/value
                if not name and not value:
                    continue
                lines.append(
                    f"{domain}\t{subdomain_flag}\t{path}\t{secure_flag}\t"
                    f"{expiry}\t{name}\t{value}"
                )

            if len(lines) <= 4:  # only header lines
                self.log("    [cookies] No valid cookies to export")
                return None

            import tempfile
            fd, path = tempfile.mkstemp(suffix=".txt", prefix="tiktok_cookies_")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")

            self._cookie_file = Path(path)
            tiktok_count = sum(1 for c in selenium_cookies
                               if "tiktok" in (c.get("domain") or "").lower())
            self.log(f"    [cookies] Exported {len(selenium_cookies)} cookies "
                     f"({tiktok_count} TikTok) to session file")
            return self._cookie_file
        except Exception as e:
            self.log(f"    [cookies] Export failed: {e}")
            return None

    def find_drama(self, video_url: str) -> DramaInfo:
        self.log(f"[*] Launching {self.backend.get_browser_name()} ...")

        last_err = None
        attempts = 0
        for attempt in range(3):
            attempts = attempt + 1
            try:
                driver = self.backend.launch()
                try:
                    drama = self._impl(driver, video_url)
                    # Export cookies BEFORE driver.quit() — this is the
                    # only window where we can read the active session.
                    if not self._cookie_file:
                        self._export_cookies(driver)
                    return drama
                finally:
                    try:
                        driver.quit()
                    except Exception:
                        pass
            except Exception as e:
                last_err = e
                if "API rate limit exceeded" in str(e):
                    self.log("    [ERROR] GitHub API rate limit reached; stopping retries.")
                    break
                if "proxyConnectFailure" in str(e):
                    self.log("    [ERROR] Firefox could not connect to the configured proxy; stopping retries.")
                    break
                if "Failed to extract dramaID" in str(e):
                    self.log("    [ERROR] Drama metadata was not present in the page; stopping retries.")
                    break
                self.log(f"    [Retry {attempt+1}/3] {str(e)[:80]}")
                time.sleep(2)

        if "API rate limit exceeded" in str(last_err):
            fixes = (
                "GitHub has rate-limited geckodriver downloads. Retry after the reset, "
                "or install geckodriver and add it to PATH."
            )
        elif "proxyConnectFailure" in str(last_err):
            fixes = (
                "Firefox could not connect to the configured proxy. Clear the Proxy field "
                "to connect directly, or check that the proxy service and port are running."
            )
        elif "Failed to extract dramaID" in str(last_err):
            fixes = (
                "The page loaded but TikTok drama metadata was not found. Open this URL in "
                "Firefox and confirm it shows the episode page while logged in. If it does, "
                "the page's embedded data format may have changed."
            )
        else:
            fixes = (
                "Try these fixes:\n"
                "  1. Close all browser windows and retry\n"
                "  2. Make sure the browser is installed\n"
                "  3. Check your proxy settings"
            )
        raise RuntimeError(
            f"Failed to launch {self.backend.get_browser_name()} after {attempts} attempts.\n"
            f"Last error: {last_err}\n\n"
            f"{fixes}"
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

        # 1.5) Dump performance.getEntries() — shows ALL network activity
        # regardless of whether our hook intercepted it.
        self.log("    [net] Dumping network activity (performance.getEntries)...")
        try:
            net_json = driver.execute_script("""
                var entries = performance.getEntriesByType('resource');
                var result = [];
                for (var i = 0; i < Math.min(entries.length, 60); i++) {
                    var e = entries[i];
                    result.push(e.name.substring(0, 150));
                }
                return JSON.stringify({count: entries.length, urls: result});
            """)
            net = json.loads(net_json) if net_json else {}
            self.log(f"    [net] total resources: {net.get('count', 0)}")
            for u in net.get("urls", []):
                self.log(f"    [net] {u}")
        except Exception as e:
            self.log(f"    [net] probe failed: {e}")

        # 2) Collect captured API responses
        # Firefox: content script stores data in closure variables and
        # exposes them via __getCaptureState() returning a JSON string.
        # Chrome: data on page window, no Xray issues.
        if self.backend.get_browser_name() == "Firefox":
            try:
                diag_json = driver.execute_script(
                    "return (typeof window.__getCaptureState === 'function') "
                    "? window.__getCaptureState() : '{}';"
                )
                diag = json.loads(diag_json) if diag_json else {}
                self.log(
                    f"    [diag] ran={diag.get('ran')} err={diag.get('err')!r} "
                    f"fetches={diag.get('fetches')} xhrs={diag.get('xhrs')} "
                    f"matches={diag.get('matches')} "
                    f"api_urls={len(diag.get('api_urls', []))} "
                    f"bodies={len(diag.get('bodies', []))}"
                )
                all_urls = diag.get("all_urls", [])
                self.log(f"    [diag] intercepted URLs ({len(all_urls)}):")
                for u in all_urls:
                    self.log(f"    [url] {u}")
                bodies = diag.get("bodies", [])
                api_urls = diag.get("api_urls", [])
            except Exception as e:
                self.log(f"    [diag] probe failed: {e}")
                bodies = []
                api_urls = []
        else:
            bodies = driver.execute_script("return window.__captured_bodies || [];")
            api_urls = driver.execute_script("return window.__api_urls || [];")
            # Chrome diagnostics
            try:
                fetch_count = driver.execute_script("return window.__fetch_count || 0;")
                match_count = driver.execute_script("return window.__match_count || 0;")
                all_urls = driver.execute_script("return window.__all_urls || [];")
                self.log(
                    f"    [diag] fetches={fetch_count} matches={match_count} "
                    f"bodies={len(bodies)}"
                )
                self.log(f"    [diag] intercepted URLs ({len(all_urls)}):")
                for u in all_urls[:50]:
                    self.log(f"    [url] {u}")
            except Exception:
                pass

        items: list[dict] = []
        for body in bodies:
            try:
                api = json.loads(body)
                if isinstance(api, dict):
                    if not drama:
                        drama = self._parse_drama_info(api, video_url)
                    il = api.get("itemList") or api.get("aweme_list") or []
                    if isinstance(il, list):
                        items.extend(il)
            except json.JSONDecodeError:
                continue

        if not drama:
            self.log(
                f"    [diag] Page title: {driver.title!r}; "
                f"loaded URL: {driver.current_url}"
            )
            self.log(
                f"    [diag] Page source: {len(html)} characters; "
                f"universal-data marker: "
                f"{'__UNIVERSAL_DATA_FOR_REHYDRATION__' in html}"
            )
            response_shapes = []
            for body in bodies[:5]:
                try:
                    response = json.loads(body)
                except json.JSONDecodeError:
                    continue
                if isinstance(response, dict):
                    shape = f"root={','.join(sorted(response.keys())[:12])}"
                    response_items = response.get("itemList") or response.get("aweme_list")
                    if isinstance(response_items, list) and response_items:
                        first = response_items[0]
                        if isinstance(first, dict):
                            shape += f"; first_item={','.join(sorted(first.keys())[:12])}"
                    response_shapes.append(shape)
            self.log(f"    [diag] Captured API response shapes: {response_shapes}")
            raise RuntimeError(
                "Failed to extract dramaID from the page or captured API responses."
            )

        self.log(f"[OK] Drama detected: {drama.name}")
        self.log(f"    dramaID: {drama.drama_id}  author: @{drama.author}")
        self.log(f"    Total episodes: {drama.total_episodes}")

        # 3) FALLBACK A: Extract episodes from page's embedded JSON
        # TikTok may include the first page of episodes in the page's
        # __UNIVERSAL_DATA_FOR_REHYDRATION__ script tag.
        if not items:
            self.log("    [FALLBACK A] Trying page JSON episode extraction ...")
            page_items = self._extract_episodes_from_page_json(data)
            if page_items:
                self.log(f"    [OK] Found {len(page_items)} episodes in page JSON")
                items.extend(page_items)

        # 4) FALLBACK B: Direct API fetch from page context
        # If the hook didn't capture anything AND page JSON has no episodes,
        # construct the API URL from dramaID and fetch directly.
        if not items:
            self.log("    [FALLBACK B] Trying direct API fetch ...")
            direct_items, direct_urls = self._fetch_episodes_directly(
                driver, drama.drama_id
            )
            if direct_items:
                self.log(f"    [OK] Direct API returned {len(direct_items)} episodes")
                items.extend(direct_items)
                if not api_urls and direct_urls:
                    api_urls = direct_urls

        # 5) FALLBACK C: Fetch the drama detail page and extract episode IDs
        # TikTok may have a drama landing page (e.g. /music/ or /drama/)
        # that lists all episode video links in the HTML.
        if not items:
            self.log("    [FALLBACK C] Trying drama detail page extraction ...")
            detail_items = self._fetch_drama_detail_page(driver, drama, video_url)
            if detail_items:
                self.log(f"    [OK] Detail page returned {len(detail_items)} episodes")
                items.extend(detail_items)

        # 6) Paginate: fetch remaining episodes if drama has more than captured
        if api_urls and drama.total_episodes > 0:
            items = self._fetch_remaining_episodes(
                driver, api_urls[0], items, drama.total_episodes, bodies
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
            vid_obj = it.get("video") or {}
            if not drama.author:
                author_data = (
                    it.get("author")
                    or it.get("authorInfo")
                    or it.get("author_info")
                    or {}
                )
                if isinstance(author_data, str):
                    drama.author = author_data
                elif isinstance(author_data, dict):
                    drama.author = str(
                        author_data.get("uniqueId")
                        or author_data.get("unique_id")
                        or author_data.get("username")
                        or ""
                    )
            drama.episodes.append(EpisodeInfo(
                video_id=str(it.get("id")),
                episode_number=int(di.get("episodeNumber") or 0) or (len(drama.episodes) + 1),
                duration=int(vid_obj.get("duration") or it.get("duration") or 0),
                title=(it.get("desc") or "")[:100],
                download_addr=vid_obj.get("downloadAddr") or "",
            ))

        drama.episodes.sort(key=lambda e: e.episode_number)
        if not drama.episodes:
            raise RuntimeError(
                "No episodes captured. Check login state and network.\n"
                "Possible causes:\n"
                "  1. Not logged into TikTok\n"
                "  2. TikTok API endpoint changed\n"
                "  3. Network/proxy issue\n"
                "Check the [url] log lines to see what URLs were intercepted."
            )
        return drama

    @staticmethod
    def _extract_episodes_from_page_json(data: dict) -> list[dict]:
        """Walk the page's embedded JSON looking for episode-like items.

        Searches for:
        - itemList / seriesList / episodeList arrays with dramaInfo items
        - videoList / aweme_list arrays with episode metadata
        - Any array of objects that have dramaInfo.episodeNumber
        - Drama detail objects with embedded video lists
        """
        results: list[dict] = []

        # Episode-indicator keys that suggest an item is an episode
        _EPISODE_KEYS = frozenset({
            "dramaInfo", "episodeNumber", "seriesId", "dramaId",
            "episode_number", "episode_index",
        })

        def _has_episode_indicator(item: dict) -> bool:
            """Check if a single item looks like episode data."""
            if not isinstance(item, dict):
                return False
            if item.get("dramaInfo"):
                return True
            if item.get("episodeNumber") is not None:
                return True
            if item.get("seriesId") is not None:
                return True
            if item.get("dramaId") is not None:
                return True
            if item.get("episode_number") is not None:
                return True
            if item.get("episode_index") is not None:
                return True
            # Nested video.dramaId
            video = item.get("video")
            if isinstance(video, dict) and video.get("dramaId"):
                return True
            # Nested aweme.dramaInfo
            aweme = item.get("aweme")
            if isinstance(aweme, dict) and aweme.get("dramaInfo"):
                return True
            return False

        def walk(obj, depth=0):
            if depth > 15:  # safety limit
                return
            if isinstance(obj, dict):
                # Check known list keys that might contain episodes
                for list_key in ("itemList", "seriesList", "episodeList",
                                 "videoList", "videos", "list", "items",
                                 "aweme_list", "awemeList", "dramaVideos"):
                    il = obj.get(list_key)
                    if isinstance(il, list) and il:
                        # Check first few items for episode indicators
                        sample = il[:min(len(il), 5)]
                        if any(_has_episode_indicator(it) for it in sample if isinstance(it, dict)):
                            results.extend(it for it in il if isinstance(it, dict))
                            return  # Don't recurse deeper into this subtree

                # Also check if this dict IS a drama detail with embedded episodes
                # e.g. { dramaInfo: {...}, episodes: [...] }
                for v in obj.values():
                    walk(v, depth + 1)
            elif isinstance(obj, list):
                # Check if the list itself contains episode-like items
                if len(obj) > 0 and len(obj) <= 200:  # reasonable episode count
                    sample = obj[:min(len(obj), 5)]
                    if all(isinstance(it, dict) for it in sample) and \
                       any(_has_episode_indicator(it) for it in sample):
                        results.extend(it for it in obj if isinstance(it, dict))
                        return
                for v in obj:
                    walk(v, depth + 1)

        walk(data)
        return results

    def _fetch_episodes_directly(self, driver, drama_id: str
                                 ) -> tuple[list[dict], list[str]]:
        """Fetch episode list directly by constructing the API URL from dramaID.

        Tries multiple possible URL patterns since TikTok may have changed
        the endpoint. Uses driver.execute_async_script to make the fetch
        from within the page context (same-origin, includes cookies).
        """
        # Try multiple URL patterns + parameter combinations
        base_urls = [
            # Original known pattern
            "https://www.tiktok.com/api/drama/episode/item_list/",
            # Alternative paths
            "https://www.tiktok.com/api/drama/series/episode_list/",
            "https://www.tiktok.com/api/drama/episode/list/",
            "https://www.tiktok.com/api/drama/video/list/",
            "https://www.tiktok.com/api/drama/item/list/",
            # Without 'drama' prefix
            "https://www.tiktok.com/api/episode/item_list/",
            # Possible 'playlet' endpoint (TikTok's internal name for short drama)
            "https://www.tiktok.com/api/playlet/drama/episode/list/",
        ]

        # Parameter sets to try
        param_sets = [
            {"aid": "1988", "dramaID": drama_id, "cursor": "0", "count": "30"},
            {"aid": "1988", "dramaID": drama_id, "cursor": "0", "count": "48"},
            {"aid": "1988", "seriesId": drama_id, "cursor": "0", "count": "30"},
            {"aid": "1233", "dramaID": drama_id, "cursor": "0", "count": "30"},
        ]

        items: list[dict] = []
        matched_url = None

        for base_url in base_urls:
            for params in param_sets:
                from urllib.parse import urlencode
                url = f"{base_url}?{urlencode(params)}"

                # Skip mismatched param/base combos (e.g., seriesId with drama/ path)
                if "seriesId" in params and "series" not in base_url:
                    continue
                if "series" in base_url and "seriesId" not in params:
                    continue

                try:
                    self.log(f"    [direct] Trying: {url[:90]}...")
                    result = driver.execute_async_script("""
                        var callback = arguments[arguments.length - 1];
                        var url = arguments[0];
                        fetch(url, {credentials: 'include'})
                            .then(function(r) {
                                if (!r.ok) { return '{"error": "http_' + r.status + '"}'; }
                                return r.text();
                            })
                            .then(function(text) { callback(text); })
                            .catch(function(e) { callback('{"error": "' + String(e) + '"}'); });
                    """, url)

                    if not result or len(result) < 10:
                        continue

                    try:
                        data = json.loads(result)
                    except json.JSONDecodeError:
                        self.log(f"    [direct] Not JSON (len={len(result)}, "
                                 f"preview={result[:80]})")
                        continue

                    if not isinstance(data, dict):
                        continue

                    err = data.get("error") or data.get("status_msg")
                    status_code = data.get("statusCode") or data.get("status_code")
                    if err:
                        self.log(f"    [direct] Error: {str(err)[:60]}")
                        continue
                    if status_code and status_code != 0:
                        self.log(f"    [direct] Status code: {status_code}")
                        continue

                    # Check for episode data — multiple possible formats
                    il = (data.get("itemList") or data.get("aweme_list") or
                          data.get("item_list") or data.get("list") or
                          data.get("videos") or data.get("episodes") or [])
                    if isinstance(il, list) and il:
                        # Verify items have episode-like structure
                        has_episode = any(
                            isinstance(it, dict) and (
                                it.get("dramaInfo") or
                                it.get("episodeNumber") is not None or
                                it.get("dramaId") is not None or
                                (isinstance(it.get("video"), dict) and
                                 it["video"].get("dramaId"))
                            )
                            for it in il[:5]
                        )
                        if has_episode:
                            items.extend(il)
                            matched_url = url
                            self.log(f"    [direct] SUCCESS! Got {len(il)} episodes")
                            break
                        else:
                            self.log(f"    [direct] Got {len(il)} items but no episode data")
                            # If we got items with IDs, save them anyway as a
                            # last resort (they might still be the episodes)
                            if all(isinstance(it, dict) and it.get("id") for it in il[:3]):
                                self.log(f"    [direct] Items have IDs; using as fallback")
                                items.extend(il)
                                matched_url = url
                                break
                    else:
                        # Maybe the response has a different structure
                        resp_keys = list(data.keys())[:5]
                        self.log(f"    [direct] No itemList; keys={resp_keys}")

                except Exception as e:
                    self.log(f"    [direct] Fetch failed: {str(e)[:60]}")
                    continue

            if items:
                break

        api_urls = [matched_url] if matched_url else []
        return items, api_urls

    def _fetch_drama_detail_page(self, driver, drama: DramaInfo,
                                  video_url: str) -> list[dict]:
        """FALLBACK C: Extract episode IDs from the page by searching ALL
        script/data elements and scraping video links.

        This handles cases where TikTok embeds episode data in non-standard
        locations that _extract_universal_data doesn't catch.
        """
        try:
            html = driver.page_source

            # Strategy 1: Search ALL <script> tags for JSON with episode data
            all_scripts = re.findall(
                r'<script[^>]*?>(.*?)</script>', html, re.S
            )
            for script_content in all_scripts:
                # Try to find JSON objects with itemList
                for m in re.finditer(
                    r'\{[^{}]*?"itemList"\s*:\s*\[.*?\][^{}]*?\}',
                    script_content, re.S,
                ):
                    try:
                        data = json.loads(m.group(0))
                        il = data.get("itemList", [])
                        if isinstance(il, list) and il:
                            # Check first item
                            sample = il[0] if il else {}
                            if isinstance(sample, dict):
                                if sample.get("dramaInfo") or sample.get("id"):
                                    self.log(f"    [FALLBACK C] Found {len(il)} items in script tag")
                                    return list(il)
                    except (json.JSONDecodeError, RecursionError):
                        continue

            # Strategy 2: Search for video links matching the drama author
            author = drama.author
            if author:
                # Find all video links by this author on the page
                video_ids = set()
                for m in re.finditer(
                    rf'@?{re.escape(author)}/video/(\d+)', html
                ):
                    video_ids.add(m.group(1))

                if video_ids:
                    self.log(
                        f"    [FALLBACK C] Found {len(video_ids)} video IDs "
                        f"from author @{author}"
                    )
                    # Create minimal episode items from video IDs
                    return [
                        {"id": vid, "dramaInfo": {"episodeNumber": i + 1}}
                        for i, vid in enumerate(sorted(video_ids))
                    ]

            # Strategy 3: Search for any JSON embedded in JS variables
            # Look for `window.__XXX__ = {...}` assignments
            for m in re.finditer(
                r'(?:window\.|self\.)?__(\w+)__\s*=\s*({.*?});\s*\n',
                html, re.S,
            ):
                try:
                    data = json.loads(m.group(2))
                    page_items = self._extract_episodes_from_page_json(data)
                    if page_items:
                        self.log(
                            f"    [FALLBACK C] Found {len(page_items)} episodes "
                            f"in __{m.group(1)}__"
                        )
                        return page_items
                except (json.JSONDecodeError, RecursionError):
                    continue

            # Strategy 4: Search for base64-encoded or URL-encoded JSON
            for m in re.finditer(
                r'(?:data|state|props|config)\s*[:=]\s*["\']([^"\']{100,})["\']',
                html,
            ):
                encoded = m.group(1)
                # Try URL-decode -> JSON
                from urllib.parse import unquote
                try:
                    decoded = unquote(encoded)
                    if decoded.startswith("{") and decoded.endswith("}"):
                        data = json.loads(decoded)
                        page_items = self._extract_episodes_from_page_json(data)
                        if page_items:
                            self.log(
                                f"    [FALLBACK C] Found {len(page_items)} episodes "
                                f"in encoded data"
                            )
                            return page_items
                except Exception:
                    continue

        except Exception as e:
            self.log(f"    [FALLBACK C] Error: {str(e)[:60]}")

        return []

    def _fetch_remaining_episodes(self, driver, api_url: str,
                                  items: list, total: int,
                                  captured_bodies: list = None) -> list:
        """Fetch remaining episodes via API cursor pagination."""
        from urllib.parse import urlparse, parse_qs, urlencode

        parsed = urlparse(api_url)
        params = {k: v[0] if isinstance(v, list) else v
                  for k, v in parse_qs(parsed.query).items()}

        last_cursor = len(items)
        has_more = True
        try:
            # Use captured_bodies if provided (avoids Xray issues in Firefox);
            # fall back to Chrome's window variable only if not provided
            if captured_bodies is not None:
                bodies = captured_bodies
            else:
                bodies = driver.execute_script(
                    "return window.__captured_bodies || [];"
                )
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
        """Extract embedded JSON data from TikTok page HTML.

        Tries multiple script tag patterns, including common JS variable
        assignments like `window.__INITIAL_STATE__ = {...}` and
        `self.__pace_f.push([..., {...}])`.
        """
        candidates = []

        def add_candidate(raw: str) -> None:
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                return
            if isinstance(data, dict) and data:
                candidates.append(data)

        def has_drama_info(obj) -> bool:
            if isinstance(obj, dict):
                info = obj.get("dramaInfo")
                if isinstance(info, dict) and info.get("dramaID") is not None:
                    return True
                return any(has_drama_info(value) for value in obj.values())
            if isinstance(obj, list):
                return any(has_drama_info(value) for value in obj)
            return False

        # Pattern 1: __UNIVERSAL_DATA_FOR_REHYDRATION__ (most common)
        for m in re.finditer(
            r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>',
            html, re.S,
        ):
            add_candidate(m.group(1))

        # Pattern 2: SIGI_STATE
        for m in re.finditer(r'<script id="SIGI_STATE"[^>]*>(.*?)</script>', html, re.S):
            add_candidate(m.group(1))

        # Pattern 3: Any script with type="application/json"
        for m in re.finditer(
            r'<script[^>]*type="application/json"[^>]*>(.*?)</script>', html, re.S
        ):
            add_candidate(m.group(1))

        # Pattern 4: window.__INITIAL_STATE__ = {...};
        for m in re.finditer(r'window\.__INITIAL_STATE__\s*=\s*({.*?});', html, re.S):
            add_candidate(m.group(1))

        # Pattern 5: self.__pace_f.push([..., {...}]) — TikTok's SSR data
        for m in re.finditer(
            r'self\.__pace_f\s*\.\s*push\s*\(\s*\[.*?(\{[^]]*?\})\s*\]\s*\)',
            html, re.S,
        ):
            add_candidate(m.group(1))

        for candidate in candidates:
            if has_drama_info(candidate):
                return candidate

        return {"embedded_data": candidates} if candidates else {}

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
            total = int(di.get("numVideos") or di.get("totalEpisodes") or di.get("episodeCount") or 0)
        except (ValueError, TypeError):
            total = 0

        description = (
            di.get("description")
            or di.get("dramaDesc")
            or di.get("desc")
            or ""
        )

        def extract_thumbnail(obj) -> str:
            if isinstance(obj, list):
                for value in obj:
                    found = extract_thumbnail(value)
                    if found:
                        return found
                return ""
            if isinstance(obj, dict):
                for key in ("coverUrl", "coverURL", "thumbnailUrl", "posterUrl", "cover"):
                    value = obj.get(key)
                    if isinstance(value, str) and value.strip():
                        return value
                    if isinstance(value, dict):
                        for nested_key in ("url", "urlList", "origin", "src"):
                            nested = value.get(nested_key)
                            if isinstance(nested, list) and nested:
                                return str(nested[0])
                            if isinstance(nested, str) and nested.strip():
                                return nested
                for value in obj.values():
                    if isinstance(value, (dict, list)):
                        found = extract_thumbnail(value)
                        if found:
                            return found
            return ""

        thumbnail_url = extract_thumbnail(di)

        return DramaInfo(
            drama_id=str(di.get("dramaID")),
            name=di.get("dramaName") or "TikTok Drama",
            author=author,
            description=str(description),
            total_episodes=total,
            thumbnail_url=thumbnail_url,
        )


# ---------------------------------------------------------------------------
# Episode downloader (yt-dlp + ffmpeg)
# ---------------------------------------------------------------------------

class EpisodeDownloader:
    """Download single episodes with the hevc-silent fix."""

    def __init__(self, log: Callable[[str], None], proxy: Optional[str] = None,
                 cookies_from_browser: Optional[str] = "chrome",
                 cookie_file: Optional[str] = None,
                 cancel_event: Optional[threading.Event] = None,
                 progress_callback: Optional[Callable[[float], None]] = None):
        self.log = log
        self.proxy = proxy
        self.cookies_from_browser = cookies_from_browser
        self.cookie_file = cookie_file
        self.cancel_event = cancel_event
        self.progress_callback = progress_callback
        self._yt = None

    @property
    def yt(self):
        if self._yt is None:
            import yt_dlp
            self._yt = yt_dlp
        return self._yt

    def download_episode(self, episode: EpisodeInfo, output_dir: Path,
                         author: str = "") -> Optional[Path]:
        if self.cancel_event and self.cancel_event.is_set():
            return None
        url = f"https://www.tiktok.com/@{author}/video/{episode.video_id}" if author else ""
        if not url and not episode.download_addr:
            self.log("    [FAIL] No TikTok author or direct video URL is available")
            return None

        if not url:
            self.log("    [WARN] No author; skipping yt-dlp and using the direct CDN URL")
        output_dir.mkdir(parents=True, exist_ok=True)
        tmpdir = output_dir / ".tmp"
        tmpdir.mkdir(exist_ok=True)

        try:
            self.log(f"    [DOWN] Ep{episode.episode_number} (id={episode.video_id}, {episode.duration}s)")

            # Retry loop: TikTok sometimes rate-limits individual video access
            # (status code 203009). Back off and retry a few times.
            formats = []
            if url:
                for dl_attempt in range(3):
                    formats = self._list_formats(url)
                    if formats:
                        break
                    if dl_attempt < 2:
                        wait = (dl_attempt + 1) * 4
                        self.log(f"    [RETRY] format-list failed, waiting {wait}s...")
                        time.sleep(wait)
            if not formats:
                # ── FALLBACK: Direct CDN download ──
                # CDN downloadAddr videos are h264+AAC (verified); audio is
                # always included. Only warn if ffprobe explicitly says no audio.
                if episode.download_addr:
                    if url:
                        self.log("    [FALLBACK] yt-dlp blocked, trying direct CDN URL...")
                    video_tmp = tmpdir / f"{episode.video_id}_direct.mp4"
                    if self._download_direct(episode.download_addr, video_tmp):
                        probe = self._probe_audio(video_tmp)
                        if probe is False:
                            self.log("    [WARN] Direct download has no audio")
                        else:
                            self.log("    [OK] Direct download"
                                     + (" with audio" if probe else ""))
                        return self._finalize(video_tmp, episode, output_dir)
                    else:
                        self.log("    [FAIL] Direct download also failed")
                self.log("    [FAIL] No formats after retries; skipping")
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
            best_vcodec = str(best.get("vcodec", "")).lower()
            best_acodec = str(best.get("acodec", "")).lower()
            self.log(f"    Best: {best['height']}p {best.get('vcodec','?')} "
                     f"acodec={best_acodec} ({best['format_id']})")

            video_tmp = tmpdir / f"{episode.video_id}_video.mp4"
            downloaded = False
            for dl_attempt in range(3):
                if self._download_one(url, best["format_id"], video_tmp):
                    downloaded = True
                    break
                if dl_attempt < 2:
                    wait = (dl_attempt + 1) * 5
                    self.log(f"    [RETRY] download failed, waiting {wait}s...")
                    time.sleep(wait)
            if not downloaded:
                self.log("    [FAIL] Video download failed after retries")
                return None

            # ── Audio detection ─────────────────────────────────────────
            # Strategy (all platforms, no external dependencies):
            #   1. acodec="none" in format metadata → DEFINITELY no audio → merge
            #   2. hevc/h265 → probe file (pure Python MP4 parser, no ffprobe)
            #      - no audio track found → merge from h264
            #      - audio track confirmed → keep as-is (native)
            #      - probe failed (corrupt file) → merge as precaution
            #   3. non-hevc → probe file, trust metadata if probe fails

            is_hevc = "hevc" in best_vcodec or "h265" in best_vcodec

            if best_acodec == "none":
                # Format metadata confirms NO audio track → merge from h264
                needs_merge = True
                self.log("    [INFO] hevc has no audio track (acodec=none); "
                         "extracting from h264 ...")
            elif is_hevc:
                # Hevc format — audio track may be missing even if metadata
                # says "aac" (TikTok serves hevc video-only on some formats).
                # Pure Python MP4 parser detects actual container contents.
                probe = self._probe_audio(video_tmp)
                if probe is None:
                    # Probe failed (corrupt/truncated file) → merge as precaution
                    needs_merge = True
                    self.log("    [INFO] hevc format (cannot probe file); "
                             "proactively merging audio from h264 ...")
                elif probe:
                    self.log("    [OK] Native audio present")
                    return self._finalize(video_tmp, episode, output_dir)
                else:
                    # Probe says no audio track in container → merge
                    needs_merge = True
                    self.log("    [WARN] hevc has no audio track; "
                             "extracting from h264 variant ...")
            else:
                # Non-hevc format with acodec != "none" → likely OK
                probe = self._probe_audio(video_tmp)
                if probe is None:
                    self.log("    [OK] Native audio present (trusting metadata)")
                    return self._finalize(video_tmp, episode, output_dir)
                elif probe:
                    self.log("    [OK] Native audio present")
                    return self._finalize(video_tmp, episode, output_dir)
                else:
                    needs_merge = True
                    self.log("    [WARN] No audio track detected; trying h264 ...")

            # ── Audio merge: download h264 variant, extract audio ──────
            if "hevc" in best_vcodec or "h265" in best_vcodec or best_acodec == "none":
                h264_fmts = [f for f in valid if "h264" in str(f.get("vcodec", ""))]
                if not h264_fmts:
                    # No h264 variant available. If format had no audio at all,
                    # this is a hard failure. Otherwise keep the silent video.
                    if best_acodec == "none":
                        self.log("    [FAIL] No h264 variant to source audio")
                        return None
                    self.log("    [WARN] No h264 variant; keeping silent video")
                    return self._finalize(video_tmp, episode, output_dir)

                h264_best = max(h264_fmts, key=lambda f: f["height"])
                audio_src = tmpdir / f"{episode.video_id}_audsrc.mp4"
                if not self._download_one(url, h264_best["format_id"], audio_src):
                    self.log("    [FAIL] Audio source download failed")
                    if best_acodec == "none":
                        return None
                    self.log("    [WARN] Keeping silent video")
                    return self._finalize(video_tmp, episode, output_dir)

                merged_tmp = tmpdir / f"{episode.video_id}_merged.mp4"
                if not self._merge_audio(video_tmp, audio_src, merged_tmp):
                    self.log("    [FAIL] ffmpeg merge failed")
                    if best_acodec == "none":
                        return None
                    self.log("    [WARN] Keeping original (merge failed)")
                    return self._finalize(video_tmp, episode, output_dir)

                # Verify merged file has audio. _probe_audio returns None
                # when ffprobe is unavailable — in that case, trust the
                # merge (h264 variant always has audio).
                probe = self._probe_audio(merged_tmp)
                if probe is False:
                    self.log("    [FAIL] Merged file still has no audio")
                    if best_acodec == "none":
                        return None
                    self.log("    [WARN] Keeping original")
                    return self._finalize(video_tmp, episode, output_dir)
                elif probe is None:
                    # Probe unavailable → trust the merge (h264 always has audio)
                    self.log(f"    [OK] Merged: {best['height']}p + aac (merge assumed OK)")
                else:
                    self.log(f"    [OK] Merged: {best['height']}p + aac")
                return self._finalize(merged_tmp, episode, output_dir)
            else:
                # Non-hevc format without audio → just keep what we have
                self.log("    [WARN] No audio in non-hevc format; keeping as-is")
                return self._finalize(video_tmp, episode, output_dir)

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
        def cancelled_hook(_):
            if self.cancel_event and self.cancel_event.is_set():
                raise RuntimeError("Download cancelled")

        opts = {
            "quiet": True,
            "no_warnings": True,
            "proxy": self.proxy,
            "extract_flat": False,
            "progress_hooks": [cancelled_hook],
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
        def cancelled_hook(_):
            if self.cancel_event and self.cancel_event.is_set():
                raise RuntimeError("Download cancelled")

        def progress_hook(data):
            if self.progress_callback and data.get("status") == "downloading":
                total = data.get("total_bytes") or data.get("total_bytes_estimate")
                downloaded = data.get("downloaded_bytes")
                if total and downloaded is not None:
                    self.progress_callback(min(1.0, downloaded / total))

        opts = {
            "quiet": True,
            "no_warnings": True,
            "proxy": self.proxy,
            "format": fmt_id,
            "outtmpl": str(output),
            "noprogress": True,
            "no_part": True,
            "progress_hooks": [cancelled_hook, progress_hook],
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
    def _probe_audio_python(video: Path) -> Optional[bool]:
        """Pure-Python MP4 audio track detection via QuickTime box parsing.

        Scans the MP4 container's moov→trak→mdia→hdlr hierarchy looking
        for a track with handler_type 'soun' (audio). No external
        dependencies — works identically on all platforms.

        Returns True if an audio track is found, False if the file is
        valid MP4 but has no audio track, or None if the file cannot
        be parsed (corrupt / non-MP4 / truncated).
        """
        import mmap
        import struct

        try:
            with open(video, "rb") as f:
                # Don't probe files smaller than a minimal MP4 header
                f.seek(0, 2)
                if f.tell() < 32:
                    return None
                with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                    return EpisodeDownloader._scan_mp4_for_audio(mm)
        except (OSError, ValueError):
            return None

    @staticmethod
    def _scan_mp4_for_audio(mm) -> Optional[bool]:
        """Walk MP4 box hierarchy looking for audio handler. Returns
        True/False/None (same semantics as _probe_audio)."""
        import struct

        def u32(off):
            return struct.unpack(">I", mm[off:off + 4])[0]

        def u64(off):
            return struct.unpack(">Q", mm[off:off + 8])[0]

        def tag(off):
            return mm[off:off + 4]

        file_size = len(mm)

        # --- locate "moov" box (can be anywhere in the file) ---
        pos = 0
        moov_start = moov_end = None
        while pos + 8 <= file_size:
            size = u32(pos)
            box_type = tag(pos + 4)
            if size == 1:
                if pos + 16 > file_size:
                    break
                size = u64(pos + 8)
                header = 16
            else:
                header = 8
            if size < header or pos + size > file_size:
                break
            if box_type == b"moov":
                moov_start = pos + header
                moov_end = pos + size
                break
            pos += size

        if moov_start is None:
            return None  # no moov → not a valid MP4, or fragmented (moof)

        # --- walk moov children recursively looking for hdlr box ---
        def _walk(start, end, depth=0):
            """Recurse into box children. Returns True if audio found, None
            if unknown, False if no audio in this subtree."""
            off = start
            while off + 8 <= end:
                size = u32(off)
                bt = tag(off + 4)
                if size == 1:
                    if off + 16 > end:
                        break
                    size = u64(off + 8)
                    hdr = 16
                else:
                    hdr = 8
                if size < hdr or off + size > end:
                    break

                if bt == b"hdlr" and off + hdr + 12 <= end:
                    # hdlr box:
                    #   version(1) + flags(3) = 4 bytes
                    #   component_type(4)     = 'mhlr' etc.
                    #   component_subtype(4)  = 'soun'/'vide'/'subt'
                    subtype = tag(off + hdr + 8)
                    if subtype == b"soun":
                        return True

                # Recurse into container boxes
                child_start = off + hdr
                if child_start < off + size:
                    result = _walk(child_start, off + size, depth + 1)
                    if result is True:
                        return True

                off += size
            return None

        result = _walk(moov_start, moov_end)
        return False if result is None else True

    @staticmethod
    def _probe_audio(video: Path) -> Optional[bool]:
        """Check if a video file contains an audio stream.

        Uses pure-Python MP4 parser first (no dependencies). Falls back
        to ffprobe if available, then returns None if neither works.

        Returns True if audio confirmed, False if no audio, or None if
        the check could not be performed (caller should use format
        metadata / proactive merge).
        """
        # Priority 1: Pure Python MP4 parser (zero dependencies)
        result = EpisodeDownloader._probe_audio_python(video)
        if result is not None:
            return result

        # Priority 2: ffprobe if available on the system
        ffprobe = find_executable("ffprobe")
        if ffprobe:
            try:
                r = subprocess.run(
                    [ffprobe, "-v", "error", "-show_entries",
                     "stream=codec_type", "-of", "compact=p=0:nk=0",
                     str(video)],
                    capture_output=True, text=True, timeout=30,
                )
                return "audio" in r.stdout
            except Exception:
                pass

        # Priority 3: Cannot determine
        return None

    @staticmethod
    def _merge_audio(video: Path, audio_src: Path, output: Path) -> bool:
        ffmpeg = find_executable("ffmpeg")
        if not ffmpeg:
            ffmpeg = _download_ffmpeg()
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

    def _download_direct(self, url: str, output: Path) -> bool:
        """Fallback: download video directly from CDN URL using urllib + cookies.

        Used when yt-dlp's TikTok extractor returns 203009 (video page blocked)
        but the CDN downloadAddr from the episode API is still accessible.

        Returns True if the file was downloaded successfully.
        """
        import http.cookiejar
        import urllib.request

        cj = http.cookiejar.MozillaCookieJar()
        cookie_source = "none"

        try:
            if self.cookie_file:
                cj.load(self.cookie_file)
                cookie_source = f"file: {Path(self.cookie_file).name}"
            elif self.cookies_from_browser:
                # Browser auto-detect: yt-dlp reads cookies natively, but
                # urllib can't. Use yt-dlp to dump cookies to a temp file.
                import tempfile
                tmp_cj = Path(tempfile.mktemp(suffix=".txt"))
                try:
                    cmd = [
                        sys.executable, "-m", "yt_dlp",
                        "--cookies-from-browser", self.cookies_from_browser,
                        "--cookies", str(tmp_cj),
                        "--quiet", "--no-warnings",
                        "https://www.tiktok.com/"
                    ]
                    subprocess.run(cmd, capture_output=True, timeout=30)
                    if tmp_cj.exists() and tmp_cj.stat().st_size > 100:
                        cj.load(str(tmp_cj))
                        cookie_source = f"browser: {self.cookies_from_browser}"
                except Exception as e:
                    self.log(f"    [DRCT] Browser cookie export failed: {e}")
        except Exception as e:
            self.log(f"    [DRCT] Cookie load failed: {e}")
            return False

        cookie_count = sum(1 for _ in cj)
        if cookie_count == 0:
            self.log("    [DRCT] No cookies available for direct download")
            return False

        proxy_handler = None
        if self.proxy:
            proxy_handler = urllib.request.ProxyHandler(
                {"http": self.proxy, "https": self.proxy}
            )

        handlers = [urllib.request.HTTPCookieProcessor(cj)]
        if proxy_handler:
            handlers.insert(0, proxy_handler)
        opener = urllib.request.build_opener(*handlers)

        try:
            self.log(f"    [DRCT] Downloading from CDN ({cookie_source}, {cookie_count} cookies)...")
            req = urllib.request.Request(url)
            req.add_header("Referer", "https://www.tiktok.com/")
            req.add_header(
                "User-Agent",
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            )

            with opener.open(req, timeout=120) as resp:
                if resp.status != 200:
                    self.log(f"    [DRCT] HTTP {resp.status}")
                    return False
                total = resp.getheader("Content-Length")
                total_s = f" ({int(total)//1024//1024}MB)" if total else ""
                total_bytes = int(total) if total and total.isdigit() else 0
                self.log(f"    [DRCT] Connected, downloading{total_s}...")

                with open(str(output), "wb") as f:
                    downloaded = 0
                    while True:
                        if self.cancel_event and self.cancel_event.is_set():
                            return False
                        chunk = resp.read(1024 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        downloaded += len(chunk)
                        if total_bytes and self.progress_callback:
                            self.progress_callback(
                                min(1.0, downloaded / total_bytes)
                            )

                self.log(f"    [DRCT] Downloaded {downloaded//1024//1024}MB")
            return output.exists() and output.stat().st_size > 0
        except Exception as e:
            self.log(f"    [DRCT] Download failed: {e}")
            return False

    @staticmethod
    def _finalize(tmp: Path, episode: EpisodeInfo, output_dir: Path) -> Path:
        final_name = f"{episode.episode_number}.mp4"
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
        self.cancel_event = threading.Event()
        self._thumbnail_image = None

        self.var_url = tk.StringVar()
        self.var_episodes = tk.StringVar(value="1-5")
        self.var_download_mode = tk.StringVar(value="full")
        self.var_proxy = tk.StringVar(value=DEFAULT_PROXY)
        self.var_output = tk.StringVar(value=str(self._default_output_dir()))

        # Temporary GUI variables (full UI added in Task 7)
        self.var_browser = tk.StringVar(value="Firefox")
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
            text="Enter a drama ID or paste a drama URL. Files are saved automatically in a folder named after the drama.",
            foreground="gray",
        ).pack(anchor="w", pady=(0, 12))

        self.drama_preview = ttk.LabelFrame(main, text="Drama preview")
        self.drama_preview.pack(fill="x", pady=(0, 10))

        preview_content = ttk.Frame(self.drama_preview)
        preview_content.pack(fill="x", padx=8, pady=8)

        self.thumbnail_label = tk.Label(
            preview_content,
            text="No thumbnail",
            width=22,
            height=8,
            relief="groove",
            foreground="#777777",
        )
        self.thumbnail_label.pack(side="left", padx=(0, 10))

        preview_info = tk.Frame(preview_content, height=140)
        preview_info.pack(side="left", fill="both", expand=True)
        preview_info.pack_propagate(False)
        self.preview_title = ttk.Label(
            preview_info,
            text="Title: -",
            font=("Helvetica", 11, "bold"),
        )
        self.preview_title.pack(anchor="w")
        self.preview_summary = tk.Label(
            preview_info,
            text="Summary: -",
            justify="left",
            anchor="nw",
            wraplength=500,
            height=4,
            foreground="#555555",
        )
        self.preview_summary.pack(fill="x", pady=(4, 2))
        self.preview_episode_count = ttk.Label(
            preview_info,
            text="Episode count: -",
        )
        self.preview_episode_count.pack(anchor="w")
        self.preview_see_more = ttk.Button(
            preview_info,
            text="See more",
            command=self._show_full_summary,
            state="disabled",
        )
        self.preview_see_more.pack(anchor="w", pady=(2, 0))

        form = ttk.Frame(main)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)

        ttk.Label(form, text="Drama ID:").grid(row=0, column=0, sticky="w", pady=4)
        url_frame = ttk.Frame(form)
        url_frame.grid(row=0, column=1, sticky="ew", pady=4, padx=(8, 0))
        url_frame.columnconfigure(0, weight=1)
        ttk.Entry(url_frame, textvariable=self.var_url).grid(row=0, column=0, sticky="ew")

        preview_frame = ttk.Frame(url_frame)
        preview_frame.grid(row=1, column=0, sticky="w", pady=(2, 0))
        self.preview_prefix = tk.Label(
            preview_frame,
            text="https://www.tiktok.com/shortdrama/episode/",
            foreground="#666666",
        )
        self.preview_prefix.pack(side="left")
        self.preview_id = tk.Label(
            preview_frame,
            text="xxxxxxxxxxxxxxxxxxxxxxxx",
            foreground="#d93025",
            font=("Helvetica", 9, "bold"),
        )
        self.preview_id.pack(side="left")
        self.preview_suffix = tk.Label(
            preview_frame,
            text="/1",
            foreground="#666666",
        )
        self.preview_suffix.pack(side="left")
        self.var_url.trace_add("write", lambda *_: self._update_drama_preview())

        ttk.Label(form, text="Download:").grid(row=1, column=0, sticky="w", pady=4)
        download_frame = ttk.Frame(form)
        download_frame.grid(row=1, column=1, sticky="w", pady=4, padx=(8, 0))
        ttk.Radiobutton(
            download_frame, text="Selected episodes",
            variable=self.var_download_mode, value="episodes",
            command=self._on_download_mode_change,
        ).pack(side="left")
        ttk.Radiobutton(
            download_frame, text="Full drama",
            variable=self.var_download_mode, value="full",
            command=self._on_download_mode_change,
        ).pack(side="left", padx=(8, 0))

        ttk.Label(form, text="Episode numbers (e.g. 1-5 or 1,3,5):").grid(
            row=2, column=0, sticky="w", pady=4
        )
        self.episodes_entry = ttk.Entry(form, textvariable=self.var_episodes)
        self.episodes_entry.grid(row=2, column=1, sticky="ew", pady=4, padx=(8, 0))

        ttk.Label(form, text="Proxy (empty to disable):").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Entry(form, textvariable=self.var_proxy).grid(row=3, column=1, sticky="ew", pady=4, padx=(8, 0))

        ttk.Label(form, text="Output folder:").grid(row=4, column=0, sticky="w", pady=4)
        out_frame = ttk.Frame(form)
        out_frame.grid(row=4, column=1, sticky="ew", pady=4, padx=(8, 0))
        out_frame.columnconfigure(0, weight=1)
        ttk.Entry(out_frame, textvariable=self.var_output).grid(row=0, column=0, sticky="ew")
        ttk.Button(out_frame, text="Browse...", command=self._browse_output).grid(row=0, column=1, padx=(4, 0))

        # Browser selection (row=5)
        ttk.Label(form, text="Browser:").grid(row=5, column=0, sticky="w", pady=4)
        browser_frame = ttk.Frame(form)
        browser_frame.grid(row=5, column=1, sticky="w", pady=4, padx=(8, 0))
        ttk.Radiobutton(browser_frame, text="Chrome", variable=self.var_browser,
                        value="Chrome", command=self._on_browser_change).pack(side="left")
        ttk.Radiobutton(browser_frame, text="Firefox", variable=self.var_browser,
                        value="Firefox", command=self._on_browser_change).pack(side="left", padx=(8, 0))

        # Cookie source (row=6) -- Chrome only
        ttk.Label(form, text="Cookie source:").grid(row=6, column=0, sticky="w", pady=4)
        cookie_frame = ttk.Frame(form)
        cookie_frame.grid(row=6, column=1, sticky="ew", pady=4, padx=(8, 0))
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
        self._on_download_mode_change()

        btn_frame = ttk.Frame(main)
        btn_frame.pack(fill="x", pady=10)
        self.btn_start = ttk.Button(btn_frame, text="[START] Download", command=self._start)
        self.btn_start.pack(side="left")
        self.btn_cancel = ttk.Button(
            btn_frame,
            text="[X] Cancel",
            command=self._cancel,
            state="disabled",
        )
        self.btn_cancel.pack(side="left", padx=(8, 0))
        ttk.Button(btn_frame, text="Clear log", command=self._clear_log).pack(side="left", padx=(8, 0))
        self.status = ttk.Label(btn_frame, text="Ready")
        self.status.pack(side="right")

        progress_frame = ttk.Frame(main)
        progress_frame.pack(fill="x", pady=(0, 8))
        self.progress = ttk.Progressbar(
            progress_frame,
            mode="determinate",
            maximum=100,
            value=0,
        )
        self.progress.pack(side="left", fill="x", expand=True)
        self.progress_stage = ttk.Label(progress_frame, text="0%", width=5, anchor="e")
        self.progress_stage.pack(side="right", padx=(8, 0))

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

    def _on_download_mode_change(self):
        state = "normal" if self.var_download_mode.get() == "episodes" else "disabled"
        self.episodes_entry.configure(state=state)

    def _update_drama_preview(self):
        value = self.var_url.get().strip()
        drama_id = extract_drama_id(value)
        if value and drama_id:
            self.preview_id.configure(text=drama_id)
        else:
            self.preview_id.configure(text="xxxxxxxxxxxxxxxxxxxxxxxx")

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

    def _set_progress(self, percent: float, stage: str):
        value = max(0.0, min(100.0, percent))

        def update():
            self.progress.configure(value=value)
            self.progress_stage.configure(text=f"{value:.0f}%")
            self.status.configure(text=stage)

        try:
            self.root.after(0, update)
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

    def _show_full_summary(self):
        summary = getattr(self, "_preview_summary_full", "-")
        window = self.tk.Toplevel(self.root)
        window.title("Drama summary")
        window.geometry("520x260")
        window.minsize(400, 180)

        text = self.scrolledtext.ScrolledText(
            window,
            wrap="word",
            font=("Helvetica", 10),
            padx=10,
            pady=10,
        )
        text.pack(fill="both", expand=True, padx=10, pady=10)
        text.insert("1.0", summary)
        text.configure(state="disabled")

    def _cancel(self):
        if not self.is_running:
            return
        self.cancel_event.set()
        self.status.configure(text="Cancelling...")
        self.btn_cancel.configure(state="disabled")
        self._log("[CANCEL] Cancellation request accepted")

    def _show_drama_preview(self, drama):
        def update():
            summary = drama.description.strip() if drama.description else "-"
            self._preview_summary_full = summary
            total = drama.total_episodes or len(drama.episodes)
            captured = f"{len(drama.episodes)} captured"
            episode_text = str(total) if total else captured
            if total and len(drama.episodes) and total != len(drama.episodes):
                episode_text = f"{total} ({captured})"
            self.preview_title.configure(text=f"Title: {drama.name}")
            self.preview_summary.configure(text=f"Summary: {summary}")
            self.preview_episode_count.configure(text=f"Episode count: {episode_text}")
            self.preview_see_more.configure(
                state="normal" if summary != "-" else "disabled"
            )
            if drama.thumbnail_url:
                thread = threading.Thread(
                    target=self._load_thumbnail,
                    args=(drama.thumbnail_url,),
                    daemon=True,
                )
                thread.start()
        try:
            self.root.after(0, update)
        except Exception:
            pass

    def _load_thumbnail(self, url: str):
        try:
            import io
            import urllib.request
            from PIL import Image, ImageTk

            request = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            with urllib.request.urlopen(request, timeout=15) as response:
                data = response.read()

            image = Image.open(io.BytesIO(data))
            image.thumbnail((220, 140), Image.Resampling.LANCZOS)

            def render():
                self._thumbnail_image = ImageTk.PhotoImage(image)
                self.thumbnail_label.configure(
                    image=self._thumbnail_image,
                    text="",
                    width=image.width,
                    height=image.height,
                )
            self.root.after(0, render)
        except Exception:
            pass

    def _start(self):
        if self.is_running:
            self.messagebox.showwarning("Busy", "Already running")
            return
        user_value = self.var_url.get().strip()
        url = normalize_drama_input(user_value)
        if not url:
            self.messagebox.showerror(
                "Error",
                "Enter a valid drama ID or TikTok short-drama URL",
            )
            return
        proxy = self.var_proxy.get().strip() or None
        download_mode = self.var_download_mode.get()
        episode_expression = self.var_episodes.get().strip()
        self.is_running = True
        self.cancel_event.clear()
        self.btn_start.configure(state="disabled")
        self.btn_cancel.configure(state="normal")
        self.progress.configure(value=0)
        self.progress_stage.configure(text="0%")
        self.status.configure(text="Starting...")
        self.worker = threading.Thread(
            target=self._work,
            args=(url, proxy, download_mode, episode_expression),
            daemon=True,
        )
        self.worker.start()

    def _work(
        self, url: str, proxy: Optional[str], download_mode: str,
        episode_expression: str,
    ):
        try:
            finder = None
            download_cookie_file = None
            self._log("=" * 60)
            self._log(f"[TARGET] {url}")

            # Create backend (ChromeBackend for now; Firefox added in Task 5/7)
            browser = self.var_browser.get()
            cookie_source = self.var_cookie_source.get()
            cookie_file = None
            cookies_from_browser = "chrome" if browser == "Chrome" else "firefox"

            if cookie_source == "file":
                cookie_file = self.var_cookie_file.get().strip() or None
                cookies_from_browser = None  # cookie_file takes priority

            if browser == "Chrome":
                backend = ChromeBackend(
                    self._log, proxy=proxy, headless=True, cookie_file=cookie_file)
            elif browser == "Firefox":
                backend = FirefoxBackend(
                    self._log, proxy=proxy, headless=True, cookie_file=cookie_file)
            else:
                backend = ChromeBackend(
                    self._log, proxy=proxy, headless=True, cookie_file=cookie_file)

            self._set_progress(5, "Finding drama")
            finder = DramaFinder(self._log, backend=backend)
            drama = finder.find_drama(url)
            if self.cancel_event.is_set():
                self._log("[CANCEL] Download cancelled")
                return
            self._set_progress(25, "Drama details found")
            self._show_drama_preview(drama)
            self._log(f"[INFO] {drama.name} - {drama.total_episodes} episodes total, {len(drama.episodes)} captured")

            # ── Cookie auth for yt-dlp downloads ──────────────────────────
            # Priority (highest first):
            #   1. User-provided cookie FILE → pass directly to yt-dlp cookiefile
            #      (no conversion — the file is already Netscape format)
            #   2. Browser auto-detect → yt-dlp cookiesfrombrowser
            #      (yt-dlp reads the browser's SQLite DB directly)
            #   3. Session-exported temp file → last resort
            #      (from _export_cookies → Selenium get_cookies → Netscape;
            #       this double-conversion can lose cookies, so use only as
            #       fallback)
            download_cookie_file = None
            download_cookies_from_browser = None

            if cookie_file:
                # User provided a cookie file — use it DIRECTLY for yt-dlp.
                # This file is already in valid Netscape format; passing it
                # through _export_cookies would convert it (lose data).
                download_cookie_file = cookie_file
                self._log(f"[INFO] Download auth: cookie file ({Path(cookie_file).name})")
            elif cookies_from_browser:
                # Browser auto-detect — let yt-dlp extract cookies directly
                # from the browser database. This is reliable and avoids
                # any format conversion.
                download_cookies_from_browser = cookies_from_browser
                self._log(f"[INFO] Download auth: browser ({cookies_from_browser})")
            elif finder.cookie_file:
                # Last resort: use the session-exported temp file.
                # _export_cookies did Selenium get_cookies → Netscape.
                download_cookie_file = finder.cookie_file
                self._log(f"[INFO] Download auth: session export (fallback)")

            ep_nums = requested_episode_numbers(
                drama, download_mode, episode_expression
            )
            if not ep_nums:
                self._log("[FAIL] Invalid episode range")
                return
            if download_mode == "full":
                self._log(f"[INFO] Requested: full drama ({len(ep_nums)} captured episodes)")
            else:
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
            write_drama_info(drama_dir, drama)
            if drama.thumbnail_url:
                thumbnail_path = drama_dir / "thumbnail.jpg"
                if download_drama_thumbnail(drama.thumbnail_url, thumbnail_path):
                    self._log(f"[INFO] Thumbnail: {thumbnail_path}")
            info_path = drama_dir / "info.txt"
            self._log(f"[INFO] Drama info: {info_path}")
            self._log(f"[INFO] Output: {drama_dir}")
            self._set_progress(30, "Preparing episode downloads")

            dl = EpisodeDownloader(self._log, proxy=proxy,
                                   cookies_from_browser=download_cookies_from_browser,
                                   cookie_file=download_cookie_file,
                                   cancel_event=self.cancel_event)
            ok_count, fail_count = 0, 0
            for episode_index, ep in enumerate(selected):
                if self.cancel_event.is_set():
                    self._log("[CANCEL] Download cancelled")
                    break
                progress_start = 30 + 65 * episode_index / len(selected)
                progress_end = 30 + 65 * (episode_index + 1) / len(selected)
                self._set_progress(
                    progress_start,
                    f"Downloading episode {episode_index + 1}/{len(selected)}",
                )
                dl.progress_callback = lambda fraction: self._set_progress(
                    progress_start + (progress_end - progress_start) * fraction,
                    f"Downloading episode {episode_index + 1}/{len(selected)}",
                )
                result = dl.download_episode(ep, drama_dir, drama.author)
                if result:
                    ok_count += 1
                    size_mb = result.stat().st_size // 1024 // 1024
                    self._log(f"  [OK] Ep{ep.episode_number}: {result.name} ({size_mb}MB)")
                else:
                    fail_count += 1
                    # Retry once with a delay for rate-limited downloads
                    if self.cancel_event.is_set():
                        break
                    self._log(f"    [RETRY] Ep{ep.episode_number} — waiting 5s...")
                    for _ in range(5):
                        if self.cancel_event.is_set():
                            break
                        time.sleep(1)
                    if self.cancel_event.is_set():
                        break
                    result = dl.download_episode(ep, drama_dir, drama.author)
                    if result:
                        ok_count += 1
                        fail_count -= 1
                        size_mb = result.stat().st_size // 1024 // 1024
                        self._log(f"  [OK] Ep{ep.episode_number}: {result.name} ({size_mb}MB)")
                    else:
                        self._log(f"  [FAIL] Ep{ep.episode_number} after retry")
                if not self.cancel_event.is_set():
                    self._set_progress(
                        progress_end,
                        f"Downloaded episode {episode_index + 1}/{len(selected)}",
                    )

                # Pause between downloads to avoid rate limiting
                if ok_count + fail_count < len(selected):
                    for _ in range(3):
                        if self.cancel_event.is_set():
                            break
                        time.sleep(1)

            if self.cancel_event.is_set():
                self._log("[CANCEL] Download cancelled")
                return
            self._set_progress(97, "Finishing")
            self._log("=" * 60)
            self._log(f"[DONE] Success: {ok_count}, Failed: {fail_count}")
            self._log(f"[PATH] {drama_dir}")
            self._set_progress(100, "Complete")
        except Exception as e:
            self._log(f"[ERROR] {e}")
            import traceback
            self._log(traceback.format_exc())
        finally:
            # Clean up temp cookie file from session export
            # (only cleanup files created by _export_cookies, not user's own cookie file)
            try:
                if finder is not None and finder.cookie_file:
                    cf = finder.cookie_file
                    if cf.exists() and "tiktok_cookies_" in str(cf):
                        cf.unlink()
            except Exception:
                pass
            self.is_running = False
            try:
                self.root.after(0, self._done)
            except Exception:
                pass

    def _done(self):
        self.btn_start.configure(state="normal")
        self.btn_cancel.configure(state="disabled")
        self.status.configure(
            text="Cancelled" if self.cancel_event.is_set() else "Done"
        )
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
