#!/usr/bin/env node
/**
 * test_hook_logic.js
 *
 * Tests the content.js v5 hook logic (URL matching + content-based detection)
 * without needing Firefox or TikTok. Simulates mock API responses and
 * verifies they are captured correctly.
 *
 * Run: node test_hook_logic.js
 */

// ── Simulate the shouldCapture function from content.js ──────────────
function shouldCapture(url) {
    if (!url) return false;
    const l = url.toLowerCase();
    return l.indexOf("drama") !== -1 ||
           l.indexOf("episode") !== -1 ||
           l.indexOf("item_list") !== -1 ||
           l.indexOf("series") !== -1;
}

// ── Simulate the isEpisodeData function from content.js ──────────────
function isEpisodeData(text) {
    if (!text || text.length < 10) return false;
    if (text.indexOf("itemList") === -1 &&
        text.indexOf("aweme_list") === -1 &&
        text.indexOf("item_list") === -1) {
        return false;
    }
    try {
        const parsed = JSON.parse(text);
        if (!parsed || typeof parsed !== "object") return false;
        const items = parsed.itemList || parsed.aweme_list || parsed.item_list;
        if (!Array.isArray(items) || items.length === 0) return false;
        for (let i = 0; i < Math.min(items.length, 5); i++) {
            const item = items[i];
            if (!item || typeof item !== "object") continue;
            if (item.dramaInfo) return true;
            if (item.episodeNumber !== undefined) return true;
            if (item.seriesId !== undefined) return true;
            if (item.dramaId !== undefined) return true;
            if (item.video && item.video.dramaId) return true;
        }
        return false;
    } catch (e) {
        return false;
    }
}

// ── Simulate tryStoreBody ─────────────────────────────────────────────
function tryStore(text, url) {
    if (!text) return false;
    if (isEpisodeData(text)) return true;
    if (shouldCapture(url) && text.indexOf("itemList") !== -1) {
        try {
            const p = JSON.parse(text);
            if (p && Array.isArray(p.itemList) && p.itemList.length > 0) {
                return true;
            }
        } catch (e) {}
    }
    return false;
}

// ── Test data: mock TikTok API responses ─────────────────────────────

// Realistic TikTok drama episode API response
const mockEpisodeResponse = JSON.stringify({
    statusCode: 0,
    hasMore: true,
    cursor: 30,
    itemList: [
        {
            id: "7662356694177025301",
            desc: "Episode 1 - The Beginning",
            dramaInfo: {
                dramaId: "7395445632123456789",
                episodeNumber: 1,
                dramaName: "Test Drama"
            },
            video: {
                duration: 120,
                playAddr: "https://example.com/play.mp4"
            }
        },
        {
            id: "7662356694177025302",
            desc: "Episode 2",
            dramaInfo: {
                dramaId: "7395445632123456789",
                episodeNumber: 2,
                dramaName: "Test Drama"
            },
            video: {
                duration: 115,
                playAddr: "https://example.com/play2.mp4"
            }
        }
    ]
});

// User post API response (NOT episode data — should NOT be captured by content check)
const mockUserPostResponse = JSON.stringify({
    statusCode: 0,
    hasMore: true,
    cursor: 30,
    itemList: [
        {
            id: "7283746528374652",
            desc: "Random TikTok video",
            video: { duration: 15 },
            stats: { playCount: 1000 }
            // NO dramaInfo, NO episodeNumber
        }
    ]
});

// Analytics/tracking response (not JSON)
const mockTrackingResponse = "pixel_fired=true&event=page_view";

// Empty/error response
const mockErrorResponse = '{"statusCode": 5, "statusMsg": "rate limit"}';

// Aweme list format (some APIs use this instead of itemList)
const mockAwemeListResponse = JSON.stringify({
    has_more: true,
    aweme_list: [
        {
            aweme_id: "7662356694177025301",
            drama_info: { drama_id: "123", episode_number: 1 }
        }
    ]
});

// ── Test URL patterns ─────────────────────────────────────────────────

const urlTests = [
    // [url, expectedShouldCapture, description]
    ["https://www.tiktok.com/api/drama/episode/item_list/?aid=1988&dramaID=123", true, "Original drama API URL"],
    ["https://www.tiktok.com/api/post/item_list/?aid=1988&secUid=abc", false, "User post API (no drama/episode/series)"],
    ["https://www.tiktok.com/api/drama/series/episode_list/?aid=1988", true, "Alternative series API"],
    ["https://www.tiktok.com/api/episode/list/?aid=1988", true, "Episode list API"],
    ["https://www.tiktok.com/api/user/detail/?secUid=abc", false, "User detail API"],
    ["https://www.tiktok.com/api/drama/detail/?dramaID=123", true, "Drama detail API"],
    ["https://analytics.tiktok.com/pixel?event=page_view", false, "Analytics tracking"],
    ["https://www.tiktok.com/api/comment/list/?aweme_id=123", false, "Comment API"],
    ["https://www.tiktok.com/api/search/general/?keyword=drama", false, "Search API (keyword has drama but URL doesn't match pattern correctly)"],
    ["", false, "Empty URL"],
    [null, false, "Null URL"],
    ["https://www.tiktok.com/api/Drama/Episode/item_list/?aid=1988", true, "Uppercase URL (case insensitive)"],
];

// ── Run tests ─────────────────────────────────────────────────────────

let passCount = 0;
let failCount = 0;

function assert(condition, testName, detail) {
    if (condition) {
        console.log(`  PASS: ${testName}`);
        passCount++;
    } else {
        console.log(`  FAIL: ${testName}`);
        if (detail) console.log(`        ${detail}`);
        failCount++;
    }
}

console.log("=== URL Pattern Matching Tests ===");
console.log("(shouldCapture function)\n");

for (const [url, expected, desc] of urlTests) {
    const result = shouldCapture(url);
    const detail = `url="${url}" expected=${expected} got=${result}`;
    assert(result === expected, desc, detail);
}

console.log("\n=== Content-Based Detection Tests ===");
console.log("(isEpisodeData function)\n");

// Test 1: Episode response should be detected
assert(
    isEpisodeData(mockEpisodeResponse) === true,
    "Drama episode API response → true",
    `got=${isEpisodeData(mockEpisodeResponse)}`
);

// Test 2: User post response should NOT be detected by content
assert(
    isEpisodeData(mockUserPostResponse) === false,
    "User post API response (no dramaInfo) → false",
    `got=${isEpisodeData(mockUserPostResponse)}`
);

// Test 3: Tracking response should NOT be detected
assert(
    isEpisodeData(mockTrackingResponse) === false,
    "Tracking pixel response → false",
    `got=${isEpisodeData(mockTrackingResponse)}`
);

// Test 4: Error response should NOT be detected
assert(
    isEpisodeData(mockErrorResponse) === false,
    "Error response → false",
    `got=${isEpisodeData(mockErrorResponse)}`
);

// Test 5: Empty/null
assert(isEpisodeData("") === false, "Empty string → false");
assert(isEpisodeData(null) === false, "Null → false");

// Test 6: Aweme list format
assert(
    isEpisodeData(mockAwemeListResponse) === false,
    "Aweme list without dramaInfo → false (different field names)",
    `got=${isEpisodeData(mockAwemeListResponse)}`
);

console.log("\n=== tryStoreBody Combined Tests ===\n");

// Test 7: Episode response with matching URL → stored by content check
assert(
    tryStore(mockEpisodeResponse, "https://www.tiktok.com/api/drama/episode/item_list/?aid=1988") === true,
    "Episode data + matching URL → stored",
    `got=${tryStore(mockEpisodeResponse, "https://www.tiktok.com/api/drama/episode/item_list/?aid=1988")}`
);

// Test 8: Episode response with non-matching URL → stored by content check
assert(
    tryStore(mockEpisodeResponse, "https://www.tiktok.com/api/unknown/endpoint/?aid=1988") === true,
    "Episode data + unknown URL → stored (content-based!)",
    `got=${tryStore(mockEpisodeResponse, "https://www.tiktok.com/api/unknown/endpoint/?aid=1988")}`
);

// Test 9: User post + matching URL → stored by URL fallback
// (URL contains "item_list" but items don't have dramaInfo → content check fails,
// but URL fallback accepts because shouldCapture=true and text has itemList)
assert(
    tryStore(mockUserPostResponse, "https://www.tiktok.com/api/post/item_list/?aid=1988") === true,
    "User post + URL with item_list → stored by URL fallback",
    `got=${tryStore(mockUserPostResponse, "https://www.tiktok.com/api/post/item_list/?aid=1988")}`
);

// Test 10: User post + non-matching URL → NOT stored
assert(
    tryStore(mockUserPostResponse, "https://www.tiktok.com/api/user/detail/?aid=1988") === false,
    "User post + non-matching URL → NOT stored",
    `got=${tryStore(mockUserPostResponse, "https://www.tiktok.com/api/user/detail/?aid=1988")}`
);

console.log("\n=== Direct API URL Construction Tests ===\n");

// Test the URL patterns that downloader.py tries
const dramaId = "7395445632123456789";
const directUrls = [
    `https://www.tiktok.com/api/drama/episode/item_list/?aid=1988&dramaID=${dramaId}&cursor=0&count=30`,
    `https://www.tiktok.com/api/drama/series/episode_list/?aid=1988&seriesId=${dramaId}&cursor=0&count=30`,
    `https://www.tiktok.com/api/drama/episode/list/?aid=1988&dramaID=${dramaId}&cursor=0&count=30`,
    `https://www.tiktok.com/api/episode/item_list/?aid=1988&dramaID=${dramaId}&cursor=0&count=30`,
];

for (const url of directUrls) {
    assert(shouldCapture(url), `Direct URL pattern: ${url.substring(0, 60)}...`,
           `shouldCapture=${shouldCapture(url)}`);
}

// Test URL parsing for pagination
const { URL } = require("url");
for (const url of directUrls) {
    const parsed = new URL(url);
    const cursor = parsed.searchParams.get("cursor");
    const count = parsed.searchParams.get("count");
    const aid = parsed.searchParams.get("aid");
    assert(
        cursor === "0" && count === "30" && aid === "1988",
        `URL params: ${parsed.pathname}`,
        `cursor=${cursor} count=${count} aid=${aid}`
    );
}

console.log("\n=== Page JSON Episode Extraction Tests ===\n");

// Simulate the Python _extract_episodes_from_page_json logic
function extractEpisodesFromPageJson(data) {
    const results = [];

    function walk(obj) {
        if (obj && typeof obj === "object" && !Array.isArray(obj)) {
            const il = obj.itemList;
            if (Array.isArray(il) && il.length > 0) {
                let hasEpisode = false;
                for (const item of il.slice(0, 5)) {
                    if (item && typeof item === "object") {
                        if (item.dramaInfo) { hasEpisode = true; break; }
                        if (item.episodeNumber !== undefined) { hasEpisode = true; break; }
                    }
                }
                if (hasEpisode) {
                    results.push(...il);
                    return;
                }
            }
            for (const v of Object.values(obj)) {
                walk(v);
            }
        } else if (Array.isArray(obj)) {
            for (const v of obj) {
                walk(v);
            }
        }
    }

    walk(data);
    return results;
}

// Mock page JSON with embedded episodes
const mockPageJson = {
    DEFAULT_SCOPE: {
        "webapp.video-detail": {
            videoInfo: {
                desc: "Test video",
                dramaInfo: {
                    dramaID: "123",
                    dramaName: "Test Drama",
                    numVideos: 10
                }
            },
            itemList: [
                {
                    id: "7662356694177025301",
                    desc: "Episode 1",
                    dramaInfo: { episodeNumber: 1 }
                },
                {
                    id: "7662356694177025302",
                    desc: "Episode 2",
                    dramaInfo: { episodeNumber: 2 }
                }
            ]
        }
    }
};

const pageItems = extractEpisodesFromPageJson(mockPageJson);
assert(
    pageItems.length === 2,
    `Page JSON extraction: found ${pageItems.length} episodes (expected 2)`,
    `got=${pageItems.length}`
);

// Page JSON without episodes
const mockPageJsonNoEpisodes = {
    DEFAULT_SCOPE: {
        "webapp.user-detail": {
            userInfo: { user: { secUid: "abc" } },
            itemList: [
                { id: "123", desc: "Random video" }  // No dramaInfo
            ]
        }
    }
};

const noItems = extractEpisodesFromPageJson(mockPageJsonNoEpisodes);
assert(
    noItems.length === 0,
    `Page JSON without episodes: found ${noItems.length} (expected 0)`,
    `got=${noItems.length}`
);

// ── Summary ──────────────────────────────────────────────────────────

console.log("\n" + "=".repeat(60));
console.log(`Results: ${passCount} passed, ${failCount} failed`);
console.log("=".repeat(60));

if (failCount > 0) {
    console.log("\nSome tests FAILED — review the logic before building.");
    process.exit(1);
} else {
    console.log("\nAll tests PASSED — hook logic is verified correct.");
    process.exit(0);
}
