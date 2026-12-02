const CACHE_NAME = 'warracker-cache-v20261201003';
const urlsToCache = [
  // Core HTML app shell
  './',
  './index.html',
  './status.html',
  './settings-new.html',

  // Core Stylesheets (versioned)
  './style.css?v=20261129002',
  './header-fix.css?v=20250119001',
  './mobile-header.css?v=20261127001',

  // Core JavaScript (versioned)
  './auth.js?v=20250119001',
  './theme-loader.js?v=20250119001',
  './include-auth-new.js?v=20250119001',
  './file-utils.js?v=20261127001',
  './fix-auth-buttons-loader.js?v=20250119001',
  './auth-redirect.js?v=20260518001',
  './mobile-menu.js?v=20261127001',

  // i18n libraries and config (versioned)
  './js/i18n.js?v=20261129001',
  './js/lib/i18next.min.js?v=20250119001',
  './js/lib/i18nextBrowserLanguageDetector.min.js?v=20250119001',

  // App manifest and core icons
  './manifest.json',
  './favicon.ico',
  './img/favicon-32x32.png?v=2'
];

self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then(cache => {
        console.log('Opened cache');
        // Cache each URL on its own: cache.addAll is atomic, so one
        // missing file used to roll back the whole batch and leave
        // offline caching silently empty (MISC-01). A file that fails
        // to cache now logs a warning instead of voiding the rest.
        return Promise.all(urlsToCache.map(url =>
          cache.add(url).catch(error => {
            console.warn('Service worker: failed to precache ' + url, error);
          })
        ));
      })
  );
  // Activate the new service worker immediately after installation
  self.skipWaiting();
});

function responseAllowsCaching(networkResponse) {
  if (!networkResponse || networkResponse.status !== 200) {
    return false;
  }
  const cacheControl = (networkResponse.headers.get('Cache-Control') || '').toLowerCase();
  if (cacheControl.includes('no-store')) {
    return false;
  }
  return true;
}

self.addEventListener('fetch', event => {
  if (event.request.method !== 'GET') {
    return;
  }

  const requestUrl = new URL(event.request.url);
  const isSameOrigin = requestUrl.origin === self.location.origin;

  // Never intercept or cache authenticated API / file-download endpoints (L-01).
  if (isSameOrigin && requestUrl.pathname.startsWith('/api/')) {
    return;
  }

  // Scripts: cache-first for explicitly versioned (?v=...) assets since their
  // URL changes on every update; network-first for unversioned ES modules.
  if (event.request.destination === 'script') {
    if (isSameOrigin && requestUrl.searchParams.has('v')) {
      event.respondWith(
        caches.match(event.request).then(cachedResponse => {
          if (cachedResponse) return cachedResponse;
          return fetch(event.request).then(networkResponse => {
            if (responseAllowsCaching(networkResponse)) {
              const responseToCache = networkResponse.clone();
              caches.open(CACHE_NAME).then(cache => cache.put(event.request, responseToCache));
            }
            return networkResponse;
          });
        })
      );
      return;
    }

    event.respondWith(
      fetch(event.request)
        .then(networkResponse => {
          if (isSameOrigin && responseAllowsCaching(networkResponse)) {
            const responseToCache = networkResponse.clone();
            caches.open(CACHE_NAME).then(cache => cache.put(event.request, responseToCache));
          }
          return networkResponse;
        })
        .catch(() => {
          return caches.match(event.request).then(cachedResponse => {
            if (cachedResponse) return cachedResponse;
            return Promise.reject(new Error('Network error and no cache.'));
          });
        })
    );
    return;
  }

  // Cache-first for everything else (images, fonts, CSS, HTML).
  event.respondWith(
    caches.match(event.request).then(cachedResponse => {
      const fetchPromise = fetch(event.request)
        .then(networkResponse => {
          const okToCache = isSameOrigin && responseAllowsCaching(networkResponse) &&
            ['document', 'style', 'image', 'font'].includes(event.request.destination);

          if (okToCache) {
            const responseToCache = networkResponse.clone();
            caches.open(CACHE_NAME).then(cache => cache.put(event.request, responseToCache));
          }
          return networkResponse;
        })
        .catch(() => {
          if (cachedResponse) return cachedResponse;
          if (event.request.mode === 'navigate') {
            return caches.match('./index.html');
          }
          return Promise.reject(new Error('Network error and no cache.'));
        });

      return cachedResponse || fetchPromise;
    })
  );
});

self.addEventListener('activate', event => {
  const cacheWhitelist = [CACHE_NAME];
  event.waitUntil(
    caches.keys().then(cacheNames => {
      return Promise.all(
        cacheNames.map(cacheName => {
          if (cacheWhitelist.indexOf(cacheName) === -1) {
            return caches.delete(cacheName);
          }
        })
      );
    }).then(() => self.clients.claim())
  );
}); 