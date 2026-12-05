"""Tests for extracting TikTok drama page metadata."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))


def test_extractor_checks_json_scripts_until_it_finds_drama_data():
    import downloader

    html = """
    <script type="application/json">{"settings":{"theme":"dark"}}</script>
    <script type="application/json">
      {"page":{"dramaInfo":{"dramaID":"12345","dramaName":"Test drama"}}}
    </script>
    """

    data = downloader.DramaFinder._extract_universal_data(html)

    assert data["page"]["dramaInfo"]["dramaID"] == "12345"


def test_finder_uses_captured_api_when_page_has_no_drama_metadata(monkeypatch):
    import json
    import downloader

    api_body = json.dumps({
        "itemList": [{
            "id": "episode-1",
            "desc": "Episode 1",
            "dramaInfo": {
                "dramaID": "12345",
                "dramaName": "Test drama",
                "numVideos": 1,
                "episodeNumber": 1,
            },
            "video": {"duration": 30},
        }]
    })

    class FakeDriver:
        title = "TikTok"
        current_url = "https://www.tiktok.com/shortdrama/episode/example/1"
        page_source = "<html></html>"

        def set_page_load_timeout(self, _):
            pass

        def set_script_timeout(self, _):
            pass

        def get(self, _):
            pass

        def execute_script(self, script):
            if "performance.getEntriesByType" in script:
                return json.dumps({"count": 0, "urls": []})
            if "__getCaptureState" in script:
                return json.dumps({
                    "ran": True,
                    "fetches": 1,
                    "xhrs": 0,
                    "matches": 1,
                    "api_urls": [],
                    "all_urls": [],
                    "bodies": [api_body],
                })
            raise AssertionError(f"Unexpected script: {script}")

    class FakeBackend:
        def get_browser_name(self):
            return "Firefox"

        def inject_hook(self, _):
            return True

    monkeypatch.setattr(downloader.time, "sleep", lambda _: None)
    finder = downloader.DramaFinder(log=lambda _: None, backend=FakeBackend())
    drama = finder._impl(
        FakeDriver(), "https://www.tiktok.com/shortdrama/episode/example/1"
    )

    assert drama.drama_id == "12345"
    assert [episode.video_id for episode in drama.episodes] == ["episode-1"]


def test_finder_extracts_author_from_captured_episode_data(monkeypatch):
    import json
    import downloader

    api_body = json.dumps({
        "itemList": [{
            "id": "episode-1",
            "author": {"uniqueId": "drama_creator"},
            "dramaInfo": {
                "dramaID": "12345",
                "dramaName": "Test drama",
                "numVideos": 1,
                "episodeNumber": 1,
            },
        }]
    })

    class FakeDriver:
        title = "TikTok"
        current_url = "https://www.tiktok.com/shortdrama/episode/example/1"
        page_source = "<html></html>"

        def set_page_load_timeout(self, _):
            pass

        def set_script_timeout(self, _):
            pass

        def get(self, _):
            pass

        def execute_script(self, script):
            if "performance.getEntriesByType" in script:
                return json.dumps({"count": 0, "urls": []})
            if "__getCaptureState" in script:
                return json.dumps({
                    "ran": True,
                    "fetches": 1,
                    "xhrs": 0,
                    "matches": 1,
                    "api_urls": [],
                    "all_urls": [],
                    "bodies": [api_body],
                })
            raise AssertionError(f"Unexpected script: {script}")

    class FakeBackend:
        def get_browser_name(self):
            return "Firefox"

        def inject_hook(self, _):
            return True

    monkeypatch.setattr(downloader.time, "sleep", lambda _: None)
    finder = downloader.DramaFinder(log=lambda _: None, backend=FakeBackend())
    drama = finder._impl(
        FakeDriver(), "https://www.tiktok.com/shortdrama/episode/example/1"
    )

    assert drama.author == "drama_creator"


def test_missing_drama_metadata_does_not_retry_browser_launch(monkeypatch):
    import downloader

    class FakeDriver:
        def quit(self):
            pass

    class FakeBackend:
        def __init__(self):
            self.launch_count = 0

        def get_browser_name(self):
            return "Firefox"

        def launch(self):
            self.launch_count += 1
            return FakeDriver()

    backend = FakeBackend()
    finder = downloader.DramaFinder(log=lambda _: None, backend=backend)

    def fail_to_parse(*_):
        raise RuntimeError("Failed to extract dramaID")

    finder._impl = fail_to_parse
    monkeypatch.setattr(downloader.time, "sleep", lambda _: None)

    try:
        finder.find_drama("https://www.tiktok.com/shortdrama/episode/example/1")
    except RuntimeError as error:
        assert "embedded data format may have changed" in str(error)
    else:
        raise AssertionError("Expected launch failure")

    assert backend.launch_count == 1
