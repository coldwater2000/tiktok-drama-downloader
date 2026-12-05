"""Tests for downloading episodes without a TikTok author name."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))


def test_missing_author_uses_direct_cdn_url(tmp_path, monkeypatch):
    import downloader

    episode = downloader.EpisodeInfo(
        video_id="episode-1",
        episode_number=1,
        title="Episode 1",
        download_addr="https://cdn.example/video.mp4",
    )
    logs = []
    direct_urls = []

    def download_direct(self, url, output):
        direct_urls.append(url)
        output.write_bytes(b"video")
        return True

    def unexpected_format_lookup(self, _):
        raise AssertionError("yt-dlp should be skipped")

    monkeypatch.setattr(downloader.EpisodeDownloader, "_download_direct", download_direct)
    monkeypatch.setattr(downloader.EpisodeDownloader, "_probe_audio", lambda self, _: True)
    monkeypatch.setattr(downloader.EpisodeDownloader, "_list_formats", unexpected_format_lookup)

    instance = downloader.EpisodeDownloader(
        log=logs.append,
        cookies_from_browser=None,
    )
    result = instance.download_episode(episode, tmp_path, author="")

    assert direct_urls == ["https://cdn.example/video.mp4"]
    assert result is not None and result.name == "1.mp4" and result.exists()
    assert any("using the direct CDN URL" in message for message in logs)
