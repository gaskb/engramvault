/* EngramVault PWA Service Worker — v2.15.2 */

const CACHE_NAME = 'engramvault-shell-v2.15.2';

const PRECACHE_ASSETS = [
    '/static/offline.html',
    '/static/css/tailwind.css',
    '/static/vendor/marked.min.js',
    '/static/vendor/purify.min.js',
    '/manifest.json',
    '/static/favicon.svg',
    '/static/icons/icon-192x192.png',
    '/static/icons/icon-512x512.png',
    '/static/icons/icon-maskable-512x512.png',
    '/static/icons/apple-touch-icon.png',
    '/static/css/gaskb.css',
    '/static/css/tokens.css',
    '/static/css/app.css',
    '/static/css/components.css',
    '/static/css/components/layout_header.css',
    '/static/css/components/buttons_forms.css',
    '/static/css/components/cards_modals.css',
    '/static/css/themes/themes.css',
    '/static/js/core_query.js',
    '/static/js/knowledge.js',
    '/static/js/decisions_vault.js',
    '/static/js/ingest.js',
    '/static/js/settings_llm.js',
    '/static/js/i18n_jev.js',
    '/static/js/themes_security_pwa.js'
];

self.addEventListener('install', (event) => {
    event.waitUntil(
        caches.open(CACHE_NAME)
            .then((cache) => cache.addAll(PRECACHE_ASSETS))
            .then(() => self.skipWaiting())
    );
});

self.addEventListener('activate', (event) => {
    event.waitUntil(
        caches.keys().then((keys) => {
            return Promise.all(
                keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key))
            );
        }).then(() => self.clients.claim())
    );
});

self.addEventListener('fetch', (event) => {
    const request = event.request;
    const url = new URL(request.url);

    // Only process same-origin GET requests
    if (request.method !== 'GET' || url.origin !== self.location.origin) {
        return;
    }

    // Dynamic backend and API routes: always go to network
    if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/mcp')) {
        return;
    }

    // Navigation requests (HTML documents)
    if (request.mode === 'navigate') {
        event.respondWith(
            fetch(request).catch(() => {
                return caches.match('/static/offline.html');
            })
        );
        return;
    }

    // Static assets: Stale-While-Revalidate
    if (PRECACHE_ASSETS.includes(url.pathname) && !url.search) {
        event.respondWith(
            caches.open(CACHE_NAME).then((cache) => {
                return cache.match(request).then((cachedResponse) => {
                    const fetchPromise = fetch(request).then((networkResponse) => {
                        if (networkResponse && networkResponse.status === 200 && !networkResponse.redirected && !networkResponse.headers.get("Cache-Control")?.includes("no-store")) {
                            cache.put(request, networkResponse.clone());
                        }
                        return networkResponse;
                    }).catch(() => null);

                    return cachedResponse || fetchPromise.then(response => response || Response.error());
                });
            })
        );
    }
});
