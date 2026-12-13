const CACHE_NAME = "tiue-schedule-v1";
const APP_SHELL = ["/", "/manifest.webmanifest", "/icons/icon-192.png", "/icons/icon.svg"];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => cache.addAll(APP_SHELL))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((names) => Promise.all(
        names.filter((name) => name.startsWith("tiue-schedule-") && name !== CACHE_NAME)
          .map((name) => caches.delete(name))
      ))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin) return;
  if (url.pathname === "/admin" || url.pathname.startsWith("/api/admin/")) return;

  const cacheableApi = url.pathname === "/api/groups" || url.pathname === "/api/schedule";
  const appNavigation = request.mode === "navigate" && url.pathname === "/";
  const appAsset = url.pathname === "/manifest.webmanifest"
    || url.pathname.startsWith("/icons/");
  if (!cacheableApi && !appNavigation && !appAsset) return;

  event.respondWith((async () => {
    const cache = await caches.open(CACHE_NAME);
    try {
      const response = await fetch(request);
      if (response.ok) {
        await cache.put(request, response.clone());
        if (url.pathname === "/api/schedule") {
          const schedules = (await cache.keys())
            .filter((entry) => new URL(entry.url).pathname === "/api/schedule");
          for (const expired of schedules.slice(0, Math.max(0, schedules.length - 30))) {
            await cache.delete(expired);
          }
        }
      }
      return response;
    } catch (error) {
      const cached = await cache.match(request);
      if (cached) {
        const headers = new Headers(cached.headers);
        headers.set("X-TIUE-Offline", "true");
        return new Response(cached.body, {
          status: cached.status,
          statusText: cached.statusText,
          headers
        });
      }
      if (appNavigation) {
        const shell = await cache.match("/");
        if (shell) return shell;
      }
      throw error;
    }
  })());
});
