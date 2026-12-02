// Medical Toolkit service worker: makes the website installable (and the base
// of the Android app). It deliberately caches almost nothing -- the app is
// always fetched fresh, so an update reaches everyone at once -- and only
// steps in when the device is offline, with a short "you're offline" page.

const OFFLINE_HTML = `<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Medical Toolkit</title>
<style>body{font-family:system-ui,sans-serif;background:#1C74D2;color:#fff;display:flex;align-items:center;
justify-content:center;min-height:100vh;margin:0;text-align:center;padding:24px}h1{font-size:22px}</style></head>
<body><div><h1>You're offline</h1><p>Medical Toolkit needs an internet connection. Check your connection and try again.</p>
<p><button onclick="location.reload()" style="font-size:16px;padding:10px 18px;border-radius:10px;border:0">Try again</button></p></div></body></html>`;

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("fetch", (event) => {
  // Only page loads: everything else (API calls, books, uploads) goes straight to the network.
  if (event.request.mode !== "navigate") return;
  event.respondWith(
    fetch(event.request).catch(() => new Response(OFFLINE_HTML, { headers: { "Content-Type": "text/html; charset=utf-8" } }))
  );
});
