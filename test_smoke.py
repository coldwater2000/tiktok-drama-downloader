"""Smoke-test for downloader.py (no GUI, no Selenium drama discovery).

Verifies:
- parse_episode_range
- sanitize_filename
- DramaInfo URL builder / get_episodes filtering
- EpisodeDownloader runs end-to-end on a known video_id (real download + audio fix)
"""
import sys
import os
from pathlib import Path

# Make module importable
sys.path.insert(0, str(Path(__file__).parent))

# Use macOS tools (tests are local; the app auto-detects Windows when run there)
os.environ["PATH"] = f"/Users/zhichunzhang/miniconda3/bin:{os.environ['PATH']}"

from downloader import (
    EpisodeInfo, DramaInfo,
    parse_episode_range, sanitize_filename,
    EpisodeDownloader,
    is_windows, is_macos, DEFAULT_PROXY,
)

print("--- parse_episode_range tests ---")
for s, mx in [("1-5", 20), ("1,3,5", 20), ("1-3,7,9-12", 20),
              ("all", 5), ("*", 5), ("12", 100), ("   1 - 4  ", 20)]:
    print(f"  parse_episode_range({s!r:18}, max={mx:3}) -> {parse_episode_range(s, mx)}")

print("\n--- sanitize_filename ---")
samples = [
    'The Drama: <Name>"with bad/\\chars|?*',
    "..hidden..",
    "",
    "Too Late to Love You",
]
for s in samples:
    print(f"  {s!r:50} -> {sanitize_filename(s)!r}")

print(f"\n--- Platform: is_windows={is_windows()}, is_macos={is_macos()}, proxy={DEFAULT_PROXY!r}")

print("\n--- DramaInfo end-to-end ---")
ep_list = [
    EpisodeInfo(video_id="7664552719624998165", episode_number=1, duration=159, title="Too Late to Love You"),
    EpisodeInfo(video_id="7664552726168145172", episode_number=2, duration=235, title="Too Late to Love You"),
    EpisodeInfo(video_id="7664552720350596372", episode_number=3, duration=149, title="Too Late to Love You"),
    EpisodeInfo(video_id="7664552716659723540", episode_number=4, duration=154, title="Too Late to Love You"),
    EpisodeInfo(video_id="7664552730815434005", episode_number=5, duration=123, title="Too Late to Love You"),
]
drama = DramaInfo(
    drama_id="7663443811468661780",
    name="Too Late to Love You",
    author="fionna1860",
    total_episodes=52,
    episodes=ep_list,
)
print(f"  drama = {drama.name}, author=@{drama.author}, total={drama.total_episodes}")
print(f"  get_episodes([1,3]) -> ep nums: {[e.episode_number for e in drama.get_episodes([1,3])]}")
print(f"  video_url(ep1 id) -> {drama.video_url('7664552719624998165')}")
print(f"  get_episodes(['all' style range 2-4]) -> {[e.episode_number for e in drama.get_episodes(parse_episode_range('2-4', 52))]}")

print("\n--- EpisodeDownloader: real download test (ep 1, was silent before fix) ---")
log_lines: list[str] = []

def log(msg: str):
    log_lines.append(msg)
    print(f"  {msg}")

# Use the already-known good URL; bypass DramaFinder
dl = EpisodeDownloader(log, proxy=DEFAULT_PROXY)
output = Path("/tmp/tk_dl_app_test")
output.mkdir(exist_ok=True)

# Download just episode 1 (silent in original download)
ep1 = ep_list[0]
result = dl.download_episode(ep1, output, author=drama.author)
if result:
    size_mb = result.stat().st_size // 1024 // 1024
    print(f"\n  [OK] Saved: {result} ({size_mb}MB)")
    # Verify audio with ffprobe
    import subprocess
    fp = subprocess.run(
        ["/Users/zhichunzhang/miniconda3/bin/ffprobe",
         "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height",
         "-of", "compact=p=0:nk=0", str(result)],
        capture_output=True, text=True
    )
    print(f"  Streams: {fp.stdout.strip().replace(chr(10), ' + ')}")
else:
    print("\n  [FAIL] download_episode returned None")
