// Lieferroute – Offline-Speicher für die Oberfläche. Daten (/api) gehen immer live zum Server.
const CACHE = "lieferroute-2.10.0";
const SHELL = ["./", "manifest.webmanifest", "icon-192.png", "icon-512.png", "apple-touch-icon.png"];

self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).catch(() => {}).then(() => self.skipWaiting()));
});
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys()
    .then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener("fetch", e => {
  const u = new URL(e.request.url);
  if(e.request.method !== "GET" || u.origin !== location.origin) return;
  if(u.pathname.includes("/api/") || u.pathname.endsWith("/login") || u.pathname.endsWith("/logout")) return;
  // Netz zuerst, damit Updates sofort ankommen; bei Funkloch aus dem Speicher
  e.respondWith(
    fetch(e.request).then(r => {
      if(r.ok && !r.redirected){ const copy = r.clone(); caches.open(CACHE).then(c => c.put(e.request, copy)); }
      return r;
    }).catch(() => caches.match(e.request).then(r => r || caches.match("./")))
  );
});
