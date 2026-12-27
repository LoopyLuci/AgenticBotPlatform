// ABP's service worker (served at /sw.js so it covers the whole address). It does one thing: when the ABP server cannot be
// reached, the installed app shows a page that says so. It keeps nothing else. The dashboard page can carry the access token
// and is never stored, and scripts, styles and API answers always come from the server, so an update of ABP shows at once.
const CACHE = 'abp-offline-1';
const OFFLINE = '/static/offline.html';

self.addEventListener('install', (event) => {
  self.skipWaiting();
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll([OFFLINE, '/static/icons/app-192.png'].map((u) => new Request(u, { cache: 'reload' })))));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(caches.keys().then((names) => Promise.all(names.filter((n) => n.startsWith('abp-') && n !== CACHE).map((n) => caches.delete(n))))
    .then(() => self.clients.claim()));
});

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);
  if (url.origin !== self.location.origin) return;
  if (event.request.mode === 'navigate' && url.pathname === '/') {
    event.respondWith(fetch(event.request).catch(() => caches.match(OFFLINE)));
  } else if (url.pathname === '/static/icons/app-192.png') {
    event.respondWith(fetch(event.request).catch(() => caches.match('/static/icons/app-192.png')));
  }
});
