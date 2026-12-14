const CACHE_NAME = "tiue-static-v2";
const APP_SHELL = [
  "./",
  "./index.html",
  "./styles.css",
  "./app.js",
  "./manifest.webmanifest",
  "./schedule.json",
  "./static/icons/icon-192.png",
  "./static/icons/icon.svg"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => cache.addAll(APP_SHELL.map((path) =>
        new Request(new URL(path, self.registration.scope), {cache: "reload"})
      )))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((names) => Promise.all(
        names.filter((name) => name.startsWith("tiue-static-") && name !== CACHE_NAME)
          .map((name) => caches.delete(name))
      ))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin) return;

  const isSchedule = url.pathname.endsWith("/schedule.json");
  const isShell = APP_SHELL.some((path) => new URL(path, self.registration.scope).pathname === url.pathname);
  const isPage = request.mode === "navigate";
  if (!isSchedule && !isShell && !isPage) return;

  event.respondWith((async () => {
    const cache = await caches.open(CACHE_NAME);
    try {
      const response = await fetch(request, {cache: "no-cache"});
      if (response.ok) await cache.put(request, response.clone());
      return response;
    } catch (error) {
      const cached = await cache.match(request) || (isPage ? await cache.match("./index.html") : undefined);
      if (!cached) throw error;
      if (!isSchedule) return cached;
      const headers = new Headers(cached.headers);
      headers.set("X-Schedule-Offline", "true");
      return new Response(cached.body, {status: cached.status, statusText: cached.statusText, headers});
    }
  })());
});
