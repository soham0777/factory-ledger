// Keeps the salesman screens and their assets available with no network.
const CACHE = 'factory-ledger-v1';
const PRECACHE = ['/static/style.css', '/static/offline.js', '/m', '/m/orders'];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => Promise.all(PRECACHE.map((u) => c.add(u).catch(() => null)))));
  self.skipWaiting();
});

self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));

self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== location.origin) return;
  if (url.pathname.startsWith('/static/')) {
    e.respondWith(caches.match(e.request).then((r) => r || fetch(e.request)));
  } else if (url.pathname === '/m' || url.pathname === '/m/orders') {
    e.respondWith(
      fetch(e.request)
        .then((r) => {
          if (r.ok && !r.redirected) { const copy = r.clone(); caches.open(CACHE).then((c) => c.put(e.request, copy)); }
          return r;
        })
        .catch(() => caches.match(e.request))
    );
  }
});
