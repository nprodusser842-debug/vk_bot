// Service worker: оболочка страницы доступна без сети. Данные пользователя (/api/...) не кешируются никогда.
// При изменении любого файла оболочки увеличивайте номер версии: старый кеш удалится при активации.
var CACHE = "trainer-shell-v2";
var SHELL = ["/", "/static/style.css", "/static/menu.css", "/static/richtext.js", "/static/app.js", "/static/menu.js",
             "/static/favicon.svg", "/static/icons/icon-192.png", "/manifest.webmanifest"];

// Запросы в обход HTTP-кеша браузера: иначе service worker может «обновить» кеш устаревшими файлами
function fresh(req) {
  return fetch(req, { cache: "no-cache" });
}

// Ответ после редиректа нельзя отдавать как ответ на переход по ссылке (браузер покажет ошибку): копируем без пометки redirected
function plain(res) {
  if (!res.redirected) return Promise.resolve(res);
  return res.blob().then(function (b) { return new Response(b, { status: res.status, statusText: res.statusText, headers: res.headers }); });
}

self.addEventListener("install", function (event) {
  event.waitUntil(
    caches.open(CACHE).then(function (c) {
      return Promise.all(SHELL.map(function (u) {
        return fresh(new Request(u)).then(plain).then(function (res) { if (res.ok) return c.put(u, res); });
      }));
    }).then(function () { return self.skipWaiting(); })
  );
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
    fresh(req).then(plain).then(function (res) {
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
