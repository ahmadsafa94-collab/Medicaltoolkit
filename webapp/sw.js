// Medical Toolkit service worker: makes the website installable (and the base
// of the Android app). The app itself is always fetched fresh, so an update
// reaches everyone at once. Only the offline page is kept on the device: the
// clinical calculators (offline.html), shown when there is no connection.
// VERSION and FILES are written by build_offline.py: a change to an offline
// file changes VERSION, and the device fetches them again.
const VERSION = "16af9499b0d6";
const FILES = ["offline.html", "style.css", "calc-engine.js", "calc.js", "offline.js", "icons/icon-192.png"];
const CACHE = `offline-${VERSION}`;

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE)
      .then((c) => c.addAll(FILES.map((f) => new Request(`/webapp/${f}`, { cache: "reload" }))))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k.startsWith("offline-") && k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  if (req.mode === "navigate") {
    event.respondWith(fetch(req).catch(() => caches.match("/webapp/offline.html")));
    return;
  }
  // The offline page's own files: the network first, the kept copy when it can't be reached. Everything else (API
  // calls, books, uploads) goes straight to the network.
  const url = new URL(req.url);
  if (url.origin !== location.origin || !FILES.includes(url.pathname.replace(/^\/webapp\//, ""))) return;
  event.respondWith(fetch(req).catch(() => caches.match(url.pathname).then((r) => r || Response.error())));
});
