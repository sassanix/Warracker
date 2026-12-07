const CACHE_NAME = 'warracker-cache-v20261207003';
const urlsToCache = [
  './',
  './index.html',
  './status.html',
  './settings-new.html',
  './style.css?v=20261207003',
  './mobile-header.css?v=20261127001',
  './js/services/authService.js?v=20261201001',
  './theme-loader.js?v=20250119001',
  './file-utils.js?v=20261127001',
  './auth-redirect.js?v=20261207003',
  './mobile-menu.js?v=20261127001',
  './js/i18n.js?v=20261207003',
  './js/lib/i18next.min.js?v=20250119001',
  './js/lib/i18nextBrowserLanguageDetector.min.js?v=20250119001',
  './manifest.json',
  './favicon.ico',
  './img/favicon-32x32.png?v=2'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) =>
      Promise.all(urlsToCache.map((url) =>
        cache.add(url).catch((err) => console.warn('Service worker: failed to precache ' + url, err))
      ))
    )
  );
  self.skipWaiting();
});

const responseAllowsCaching = (res) =>
  Boolean(res && res.status === 200 && !(res.headers.get('Cache-Control') || '').toLowerCase().includes('no-store'));

const putInCache = (req, res) => {
  const clone = res.clone();
  caches.open(CACHE_NAME).then((cache) => cache.put(req, clone));
};

self.addEventListener('fetch', (event) => {
  if (event.request.method !== 'GET') return;
  const requestUrl = new URL(event.request.url);
  const isSameOrigin = requestUrl.origin === self.location.origin;
  if (isSameOrigin && requestUrl.pathname.startsWith('/api/')) return;

  if (event.request.destination === 'script') {
    if (isSameOrigin && requestUrl.searchParams.has('v')) {
      event.respondWith(
        caches.match(event.request).then((cached) =>
          cached || fetch(event.request).then((res) => { if (responseAllowsCaching(res)) putInCache(event.request, res); return res; })
        )
      );
      return;
    }
    event.respondWith(
      fetch(event.request)
        .then((res) => { if (isSameOrigin && responseAllowsCaching(res)) putInCache(event.request, res); return res; })
        .catch(() => caches.match(event.request).then((c) => c || Promise.reject(new Error('Network error and no cache.'))))
    );
    return;
  }

  event.respondWith(
    caches.match(event.request).then((cached) => {
      const network = fetch(event.request)
        .then((res) => {
          if (isSameOrigin && responseAllowsCaching(res) && ['document', 'style', 'image', 'font'].includes(event.request.destination)) {
            putInCache(event.request, res);
          }
          return res;
        })
        .catch(() => cached || (event.request.mode === 'navigate' ? caches.match('./index.html') : Promise.reject(new Error('Network error and no cache.'))));
      return cached || network;
    })
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((names) => Promise.all(names.filter((n) => n !== CACHE_NAME).map((n) => caches.delete(n))))
      .then(() => self.clients.claim())
  );
});