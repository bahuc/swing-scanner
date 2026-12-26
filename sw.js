// Prosty service worker: pozwala zainstalować stronę jak aplikację i otworzyć jej "powłokę" bez internetu.
// Dane (Firebase) nie są tu cache'owane – strona sama trzyma ostatnie dane w pamięci przeglądarki.
const CACHE = "swing-shell-v25.10";
const SHELL = ["./", "index.html", "terminal.js?v=25.10", "terminal.css?v=25.10", "manifest.webmanifest", "icon-192.png", "icon-512.png", "apple-touch-icon.png"];
self.addEventListener("install", e => { e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting())); });
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", e => {
  const u = new URL(e.request.url);
  if (e.request.method !== "GET" || u.origin !== location.origin) return;
  // najpierw sieć (żeby nowa wersja strony była widoczna od razu), w razie braku internetu – kopia z pamięci
  e.respondWith(fetch(e.request).then(r => { const copy = r.clone(); caches.open(CACHE).then(c => c.put(e.request, copy)); return r; })
    .catch(() => caches.match(e.request).then(m => m || caches.match("index.html"))));
});
