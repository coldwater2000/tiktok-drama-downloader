// content.js - Firefox WebExtension content script (v6)
//
// === ROOT CAUSE OF v5 FAILURE ===
// v5: fetches=4 matches=0 — only 4 fetch calls intercepted total,
//     none matching drama/episode API. Possible causes:
//     1. Episode data is server-side rendered in the initial HTML
//        (FALLBACK A in downloader.py should find it)
//     2. exportFunction wrapper uses `arguments` object which can fail
//        with Xray in certain contexts
//     3. TikTok may have changed API endpoints
//
// === v6 FIXES ===
// 1. NAMED PARAMS: Use `function(input, init)` instead of accessing
//    `arguments` object. In Firefox, `arguments` inside exportFunction
//    wrappers is Xray-wrapped and `Array.prototype.slice.call(arguments)`
//    or `.length` access may throw "Permission denied".
// 2. CONSOLE.LOG: Every intercepted URL is logged to browser console
//    for debugging (visible in Firefox Browser Console, not Web Console).
// 3. ALL_URLS: Now records up to 100 URLs for better diagnostics.
// 4. KEEP all v5 features: content-based detection, broad URL matching,
//    dual-method capture (intercept + re-fetch), XHR hook.
// 5. SAFER orignOpen call: Use named params for XHR open hook too
//    to avoid `arguments` in `origOpen.apply(this, arguments)`.
//
// === XRAY SAFETY ===
// All data stored in content-script closure variables.
// Exposed via __getCaptureState() returning JSON.stringify().
// JSON string is a primitive -> passes through Xray without errors.
(function () {
    try {
        var pageWin = window.wrappedJSObject;
        if (!pageWin) {
            return;
        }

        pageWin.__cs_ran = true;

        // ================================================================
        // Data stored in CONTENT-SCRIPT closure (NOT on pageWin).
        // ================================================================
        var bodies = [];
        var apiUrls = [];
        var allUrls = [];
        var fetchCount = 0;
        var xhrCount = 0;
        var matchCount = 0;
        var errorMsg = null;

        function recordUrl(u) {
            if (allUrls.length < 100) {
                allUrls.push(u);
            }
        }

        // Console log for debugging (appears in Firefox Browser Console)
        function dbg(msg) {
            try { console.log("[TikTokHook]", msg); } catch (_) {}
        }

        // ================================================================
        // Broadened URL matching — catch any drama/episode/series API
        // ================================================================
        function shouldCapture(url) {
            if (!url) return false;
            var lower = url.toLowerCase();
            return lower.indexOf("drama") !== -1 ||
                   lower.indexOf("episode") !== -1 ||
                   lower.indexOf("item_list") !== -1 ||
                   lower.indexOf("series") !== -1;
        }

        // ================================================================
        // CONTENT-BASED DETECTION: check if response body is episode data
        // ================================================================
        function isEpisodeData(text) {
            if (!text || text.length < 10) return false;
            // Quick check: must contain one of these keys
            if (text.indexOf("itemList") === -1 &&
                text.indexOf("aweme_list") === -1 &&
                text.indexOf("item_list") === -1) {
                return false;
            }
            try {
                var parsed = JSON.parse(text);
                if (!parsed || typeof parsed !== "object") return false;

                // TikTok web API uses itemList; some APIs use aweme_list
                var items = parsed.itemList || parsed.aweme_list || parsed.item_list;
                if (!Array.isArray(items) || items.length === 0) return false;

                // Check if items look like episode data
                for (var i = 0; i < Math.min(items.length, 5); i++) {
                    var item = items[i];
                    if (!item || typeof item !== "object") continue;
                    // Episode items have dramaInfo with episodeNumber
                    if (item.dramaInfo) return true;
                    if (item.episodeNumber !== undefined) return true;
                    if (item.seriesId !== undefined) return true;
                    if (item.dramaId !== undefined) return true;
                    // Some items have nested dramaInfo
                    if (item.video && item.video.dramaId) return true;
                }

                return false;
            } catch (e) {
                return false;
            }
        }

        // ================================================================
        // Store body if it looks like episode data
        // ================================================================
        function tryStoreBody(text, url) {
            if (!text) return false;

            var stored = false;

            // Content-based detection (primary)
            if (isEpisodeData(text)) {
                bodies.push(text);
                if (apiUrls.indexOf(url) === -1) {
                    apiUrls.push(url);
                }
                matchCount++;
                stored = true;
                dbg("MATCH(content): " + url.substring(0, 100));
            }

            // URL-based fallback: if URL matches pattern and response
            // has itemList (even if content check didn't confirm episodes)
            if (!stored && shouldCapture(url) && text.indexOf("itemList") !== -1) {
                try {
                    var parsed = JSON.parse(text);
                    if (parsed && Array.isArray(parsed.itemList) && parsed.itemList.length > 0) {
                        bodies.push(text);
                        if (apiUrls.indexOf(url) === -1) {
                            apiUrls.push(url);
                        }
                        matchCount++;
                        stored = true;
                        dbg("MATCH(url): " + url.substring(0, 100));
                    }
                } catch (e) {
                    // not JSON, ignore
                }
            }

            return stored;
        }

        // ================================================================
        // Expose data getter as JSON string (primitive, Xray-safe)
        // ================================================================
        exportFunction(function () {
            return JSON.stringify({
                ran: true,
                err: errorMsg,
                fetches: fetchCount,
                xhrs: xhrCount,
                matches: matchCount,
                api_urls: apiUrls,
                all_urls: allUrls,
                bodies: bodies
            });
        }, pageWin, { defineAs: "__getCaptureState" });

        // ================================================================
        // Hook window.fetch — v6: named params to avoid Xray arguments
        // ================================================================
        var origFetch = pageWin.fetch;
        exportFunction(function (input, init) {
            // --- Extract URL from named params (NO arguments access!) ---
            var url = "";
            try {
                if (typeof input === "string") {
                    url = input;
                } else if (input && typeof input === "object") {
                    url = (input.url) ? input.url : "";
                }
            } catch (_) {}

            fetchCount++;
            recordUrl(url);
            dbg("fetch[" + fetchCount + "] " + url.substring(0, 120));

            // Call original fetch with named params
            var promise = origFetch.call(this, input, init);

            // For ALL API calls, try to capture the response
            var isApiCall = url.indexOf("/api/") !== -1 || shouldCapture(url);
            if (isApiCall) {
                // --- Method 1: Intercept original response ---
                try {
                    promise.then(function (resp) {
                        try {
                            resp.clone().text().then(function (text) {
                                tryStoreBody(text, url);
                            }).catch(function () {});
                        } catch (e) {
                            if (!errorMsg) {
                                errorMsg = "fetch_clone: " + String(e);
                            }
                        }
                    }).catch(function () {
                        // Network error — ignore
                    });
                } catch (e) {
                    if (!errorMsg) {
                        errorMsg = "fetch_then: " + String(e);
                    }
                }

                // --- Method 2: Re-fetch via content-script fetch ---
                // Only for drama/episode URLs (to reduce server load).
                if (shouldCapture(url)) {
                    try {
                        fetch(url).then(function (resp) {
                            if (!resp.ok) {
                                return null;
                            }
                            return resp.text();
                        }).then(function (text) {
                            if (text) {
                                tryStoreBody(text, url);
                            }
                        }).catch(function (e) {
                            if (!errorMsg) {
                                errorMsg = "refetch: " + String(e);
                            }
                        });
                    } catch (e) {
                        if (!errorMsg) {
                            errorMsg = "refetch_call: " + String(e);
                        }
                    }
                }
            }

            // CRITICAL: always return ORIGINAL promise
            return promise;
        }, pageWin, { defineAs: "fetch" });

        // ================================================================
        // Hook XMLHttpRequest.prototype.open — v6: named params
        // ================================================================
        var origOpen = pageWin.XMLHttpRequest.prototype.open;
        exportFunction(function (method, url, async, user, password) {
            try {
                if (typeof url === "string") {
                    recordUrl(url);
                    xhrCount++;
                    dbg("xhr[" + xhrCount + "] " + method + " " + url.substring(0, 120));

                    var isApiCall = url.indexOf("/api/") !== -1 || shouldCapture(url);
                    if (isApiCall) {
                        // Re-fetch via content-script fetch (GET only)
                        if (!method || method.toUpperCase() === "GET") {
                            try {
                                fetch(url).then(function (resp) {
                                    if (!resp.ok) {
                                        return null;
                                    }
                                    return resp.text();
                                }).then(function (text) {
                                    if (text) {
                                        tryStoreBody(text, url);
                                    }
                                }).catch(function (e) {
                                    if (!errorMsg) {
                                        errorMsg = "xhr_refetch: " + String(e);
                                    }
                                });
                            } catch (e) {
                                if (!errorMsg) {
                                    errorMsg = "xhr_refetch_call: " + String(e);
                                }
                            }
                        }
                    }
                }
            } catch (_) {}
            // Use named params to call original (NO arguments access)
            return origOpen.call(this, method, url, async, user, password);
        }, pageWin.XMLHttpRequest.prototype, { defineAs: "open" });

    } catch (e) {
        try {
            window.wrappedJSObject.__cs_error = "init: " + String(e);
        } catch (_) {}
    }
})();
