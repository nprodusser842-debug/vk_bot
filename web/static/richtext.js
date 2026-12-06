(function (root) {
  "use strict";
  // Разбор текста сообщения на куски: обычный текст и ссылки. Чистая функция без DOM — её проверяют тесты (node).
  // Ссылки на картинки и гифки с наших хранилищ помечаются image: чат показывает их прямо в сообщении.
  var URL_RE = /https?:\/\/[^\s<>"']+/g;
  var IMG_RE = /\.(?:gif|png|jpe?g|webp)$/i;
  var IMG_HOSTS = ["cdn.jsdelivr.net", "raw.githubusercontent.com"];   // те же адреса разрешены в CSP (web/app.py)

  function parseUrl(url) {
    try {
      var u = new URL(url);
      return (u.protocol === "https:" || u.protocol === "http:") ? u : null;
    } catch (e) {
      return null;
    }
  }

  function isInlineImage(url) {
    var u = parseUrl(url);
    return !!u && u.protocol === "https:" && IMG_HOSTS.indexOf(u.hostname) !== -1 && IMG_RE.test(u.pathname);
  }

  // Подпись ссылки в чате: короткие адреса показываем целиком, длинные (поиск, параметры) — только сайт
  function shortLabel(url) {
    var u = parseUrl(url);
    var bare = url.replace(/^https?:\/\//, "");
    if (!u || bare.length <= 40) return bare;
    return u.hostname.replace(/^www\./, "") + "/…";
  }

  function splitRich(text) {
    text = String(text == null ? "" : text);
    var parts = [], pos = 0, m;
    URL_RE.lastIndex = 0;
    while ((m = URL_RE.exec(text)) !== null) {
      var url = m[0].replace(/[.,;:!?)\]»”]+$/, "");   // знаки препинания в конце фразы — не часть ссылки
      if (!parseUrl(url)) continue;
      if (m.index > pos) parts.push({ type: "text", value: text.slice(pos, m.index) });
      parts.push({ type: "link", url: url, image: isInlineImage(url), label: shortLabel(url) });
      pos = m.index + url.length;
      URL_RE.lastIndex = pos;
    }
    if (pos < text.length) parts.push({ type: "text", value: text.slice(pos) });
    return parts;
  }

  var api = { splitRich: splitRich, isInlineImage: isInlineImage };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.Rich = api;
})(typeof window !== "undefined" ? window : this);
