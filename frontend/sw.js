const CACHE_NAME = 'warracker-cache-v20261225002';
const urlsToCache = [
  './',
  './index.html',
  './status.html',
  './settings-new.html',
  './style.css?v=20261220001',
  './mobile-header.css?v=20261127001',
  './js/services/authService.js?v=20261201001',
  './theme-loader.js?v=20250119001',
  './file-utils.js?v=20261127001',
  './auth-redirect.js?v=20261207003',
  './mobile-menu.js?v=20261127001',
  './js/i18n.js?v=20261220001',
  './js/lib/i18next.min.js?v=20250119001',
  './js/lib/i18nextBrowserLanguageDetector.min.js?v=20250119001',
  './manifest.json',
  './favicon.ico',
  './img/favicon-32x32.png?v=2'
];

const SENSITIVE_DOCUMENT_PATHS = new Set([
  '/reset-password.html',
  '/auth-redirect.html',
  '/login.html',
  '/register.html',
]);

const isCacheableDocumentRequest = (requestUrl) =>
  !requestUrl.search && !SENSITIVE_DOCUMENT_PATHS.has(requestUrl.pathname);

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
  if (isSameOrigin && event.request.destination === 'document' && !isCacheableDocumentRequest(requestUrl)) {
    return;
  }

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
          const canCacheDest = event.request.destination === 'document'
            ? isCacheableDocumentRequest(requestUrl)
            : ['style', 'image', 'font'].includes(event.request.destination);
          if (isSameOrigin && responseAllowsCaching(res) && canCacheDest) {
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