// content.js - WebExtension content script
// Runs at document_start. Injects fetch hook into page main context.
// Hook code mirrors DramaFinder._fetch_hook_script() in downloader.py — keep in sync.
(function() {
    var hookCode = `
        (function() {
            window.__captured_bodies = [];
            window.__api_urls = [];
            var origFetch = window.fetch;
            window.fetch = function() {
                var args = arguments;
                var url = (typeof args[0] === 'string') ? args[0] : (args[0] && args[0].url) || '';
                if (url.indexOf('/api/drama/episode/item_list/') !== -1) {
                    window.__api_urls.push(url);
                }
                var promise = origFetch.apply(this, args);
                if (url.indexOf('/api/drama/episode/item_list/') !== -1) {
                    promise.then(function(resp) {
                        return resp.clone().text();
                    }).then(function(txt) {
                        window.__captured_bodies.push(txt);
                    }).catch(function() {});
                }
                return promise;
            };
            var origOpen = XMLHttpRequest.prototype.open;
            var origSend = XMLHttpRequest.prototype.send;
            XMLHttpRequest.prototype.open = function(method, url) {
                this.__tkUrl = url;
                return origOpen.apply(this, arguments);
            };
            XMLHttpRequest.prototype.send = function() {
                if (this.__tkUrl && this.__tkUrl.indexOf('/api/drama/episode/item_list/') !== -1) {
                    this.addEventListener('load', function() {
                        if (this.responseText) {
                            window.__captured_bodies.push(this.responseText);
                            window.__api_urls.push(this.__tkUrl);
                        }
                    });
                }
                return origSend.apply(this, arguments);
            };
        })();
    `;
    var script = document.createElement('script');
    script.textContent = hookCode;
    (document.head || document.documentElement).appendChild(script);
    script.remove();
})();
