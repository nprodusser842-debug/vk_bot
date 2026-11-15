// Service worker: оболочка страницы доступна без сети. Данные пользователя (/api/...) не кешируются никогда.
var CACHE = "trainer-shell-v1";
var SHELL = ["/", "/static/style.css", "/static/app.js", "/static/favicon.svg",
             "/static/icons/icon-192.png", "/manifest.webmanifest"];

self.addEventListener("install", function (event) {
  event.waitUntil(caches.open(CACHE).then(function (c) { return c.addAll(SHELL); }).then(function () { return self.skipWaiting(); }));
});

self.addEventListener("activate", function (event) {
  event.waitUntil(
    caches.keys().then(function (keys) {
      return Promise.all(keys.filter(function (k) { return k !== CACHE; }).map(function (k) { return caches.delete(k); }));
    }).then(function () { return self.clients.claim(); })
  );
});

// Сначала сеть (после обновления сайта сразу видна новая версия), без сети — копия из кеша
self.addEventListener("fetch", function (event) {
  var req = event.request;
  if (req.method !== "GET") return;
  var url = new URL(req.url);
  if (url.origin !== self.location.origin || url.pathname.indexOf("/api/") === 0 || url.pathname === "/sw.js") return;
  event.respondWith(
    fetch(req).then(function (res) {
      if (res.status === 200 && res.type === "basic") {   // частичные (206) и чужие ответы в кеш не кладём
        var copy = res.clone();
        caches.open(CACHE).then(function (c) { c.put(req, copy); });
      }
      return res;
    }).catch(function () {
      return caches.match(req).then(function (hit) {
        return hit || (req.mode === "navigate" ? caches.match("/") : Response.error());
      });
    })
  );
});
