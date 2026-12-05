"""Tests for selected-episode and full-drama selection."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))


def test_full_drama_uses_captured_episode_numbers():
    import downloader

    drama = downloader.DramaInfo(
        drama_id="123",
        name="Test drama",
        total_episodes=5,
        episodes=[
            downloader.EpisodeInfo("ep-1", 1),
            downloader.EpisodeInfo("ep-3", 3),
        ],
    )

    assert downloader.requested_episode_numbers(drama, "full", "1") == [1, 3]


def test_selected_mode_parses_episode_expression():
    import downloader

    drama = downloader.DramaInfo(
        drama_id="123",
        name="Test drama",
        total_episodes=5,
    )

    assert downloader.requested_episode_numbers(drama, "episodes", "1,3-4") == [1, 3, 4]
