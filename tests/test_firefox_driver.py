"""Tests for Firefox geckodriver resolution."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))


def test_get_driver_path_prefers_installed_geckodriver(monkeypatch):
    import downloader

    monkeypatch.setattr(downloader.shutil, "which", lambda name: "C:/tools/geckodriver.exe")
    backend = downloader.FirefoxBackend(log=lambda _: None)

    assert backend._get_driver_path() == "C:/tools/geckodriver.exe"


def test_get_driver_path_keeps_cached_driver_for_a_year(monkeypatch):
    import downloader
    from webdriver_manager.core import driver_cache
    from webdriver_manager import firefox

    observed = {}

    class FakeCacheManager:
        def __init__(self, valid_range):
            observed["valid_range"] = valid_range

    class FakeGeckoDriverManager:
        def __init__(self, cache_manager):
            observed["cache_manager"] = cache_manager

        def install(self):
            return "cached/geckodriver"

    monkeypatch.setattr(downloader.shutil, "which", lambda _: None)
    monkeypatch.setattr(driver_cache, "DriverCacheManager", FakeCacheManager)
    monkeypatch.setattr(firefox, "GeckoDriverManager", FakeGeckoDriverManager)
    backend = downloader.FirefoxBackend(log=lambda _: None)

    assert backend._get_driver_path() == "cached/geckodriver"
    assert observed["valid_range"] == 365


def test_empty_proxy_disables_proxy_in_firefox_options():
    import downloader

    backend = downloader.FirefoxBackend(log=lambda _: None, proxy=None)
    options = backend._build_options(profile_dir=None)

    assert options.preferences["network.proxy.type"] == 0


def test_github_rate_limit_does_not_retry_browser_launch(monkeypatch):
    import downloader

    class RateLimitedBackend:
        def __init__(self):
            self.launch_count = 0

        def get_browser_name(self):
            return "Firefox"

        def launch(self):
            self.launch_count += 1
            raise RuntimeError("API rate limit exceeded")

    backend = RateLimitedBackend()
    finder = downloader.DramaFinder(log=lambda _: None, backend=backend)
    monkeypatch.setattr(downloader.time, "sleep", lambda _: None)

    try:
        finder.find_drama("https://www.tiktok.com/shortdrama/episode/example/1")
    except RuntimeError as error:
        assert "Retry after the reset" in str(error)
    else:
        raise AssertionError("Expected launch failure")

    assert backend.launch_count == 1


def test_proxy_connection_failure_does_not_retry_browser_launch(monkeypatch):
    import downloader

    class ProxyFailureBackend:
        def __init__(self):
            self.launch_count = 0

        def get_browser_name(self):
            return "Firefox"

        def launch(self):
            self.launch_count += 1
            raise RuntimeError("Reached error page: about:neterror?e=proxyConnectFailure")

    backend = ProxyFailureBackend()
    finder = downloader.DramaFinder(log=lambda _: None, backend=backend)
    monkeypatch.setattr(downloader.time, "sleep", lambda _: None)

    try:
        finder.find_drama("https://www.tiktok.com/shortdrama/episode/example/1")
    except RuntimeError as error:
        assert "Clear the Proxy field" in str(error)
    else:
        raise AssertionError("Expected launch failure")

    assert backend.launch_count == 1
