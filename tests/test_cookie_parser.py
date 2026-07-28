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
