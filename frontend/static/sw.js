// Service worker for the home-screen app. Deliberately tiny: it caches nothing,
// so a deploy is never hidden behind a stale copy. Push handling can go here later.
self.addEventListener('install', function () { self.skipWaiting(); });
self.addEventListener('activate', function (event) { event.waitUntil(self.clients.claim()); });
