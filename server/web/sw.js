// PyroDisplay service worker: only here so browsers treat the page as an installable app.
// It does not cache anything, so the display always shows live data.
self.addEventListener("install", function(){ self.skipWaiting(); });
self.addEventListener("activate", function(e){ e.waitUntil(self.clients.claim()); });
self.addEventListener("fetch", function(){});
