(function () {
  "use strict";
  var log = document.getElementById("log");
  var form = document.getElementById("form");
  var input = document.getElementById("input");
  var sendBtn = document.getElementById("send");
  var startBox = document.getElementById("start");
  var typing = document.getElementById("typing");
  var toast = document.getElementById("toast");
  var statusEl = document.getElementById("status");

  var accountBtn = document.getElementById("accountBtn");
  var dlg = document.getElementById("authDialog");
  var dlg2 = document.getElementById("accountDialog");
  var quickBox = document.getElementById("quick");
  var authForm = document.getElementById("authForm");
  var authMode = "login";      // "login" | "register"
  var me = null;

  var BASE_TITLE = document.title;
  var unread = 0;
  var loaded = false;        // первая загрузка истории прошла: дальше новые сообщения считаются «свежими»

  var lastId = 0;
  var waiting = false;       // отправили сообщение и ждём ответ бота
  var waitingSince = 0;
  var all = [];              // все сообщения, нужны чтобы показывать кнопки только у последнего ответа
  var timer = null;
  var failures = 0;          // опросов подряд не удалось: после двух показываем статус, паузы между повторами растут
  var polling = false;       // запрос за новыми сообщениями уже идёт: второй параллельный не запускаем
  var lastActivity = Date.now();   // последнее действие человека (ввод, нажатие, новое сообщение): чем дольше тишина, тем реже опрос
  var nextDelay = 5000;      // пауза до ближайшего опроса: если она длинная, а человек вернулся, опрашиваем сразу
  var seen = {};             // id уже показанных сообщений: защита от дублей, если ответы на два опроса пересеклись

  function api(path, opts) {
    opts = opts || {};
    opts.credentials = "same-origin";
    return fetch(path, opts);
  }

  function showToast(text) {
    toast.textContent = text;
    toast.hidden = false;
    setTimeout(function () { toast.hidden = true; }, 5000);
  }

  function fmtTime(s) {
    if (!s) return "";
    var d = new Date(s.replace(" ", "T") + "Z");
    return isNaN(d) ? "" : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  function notifyIncoming(msgs) {
    if (!document.hidden) return;                      // страницу и так видно
    unread += msgs.length;
    document.title = "(" + unread + ") " + BASE_TITLE;
    if ("Notification" in window && Notification.permission === "granted") {
      try {
        var last = msgs[msgs.length - 1];
        new Notification("AI-тренер", { body: (last.text || "").slice(0, 140), tag: "trainer-msg" });
      } catch (e) {}
    }
  }

  function clearUnread() { unread = 0; document.title = BASE_TITLE; }

  function nearBottom() {
    return log.scrollHeight - log.scrollTop - log.clientHeight < 120;
  }

  // Текст сообщения: ссылки кликабельные, а гифки с техникой показываются прямо в чате (не загрузилась — остаётся ссылка)
  function appendRich(box, text, stick) {
    var parts = window.Rich ? window.Rich.splitRich(text) : [{ type: "text", value: text }];
    var images = [];
    parts.forEach(function (p) {
      if (p.type === "link") {
        var a = document.createElement("a");
        a.className = "ext";
        a.href = p.url;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.textContent = p.image ? "открыть гифку ↗" : (p.label || p.url);
        a.title = p.url;
        box.appendChild(a);
        if (p.image) images.push(p.url);
      } else {
        box.appendChild(document.createTextNode(p.value));
      }
    });
    images.forEach(function (url) { box.appendChild(gifPreview(url, stick)); });
  }

  function gifPreview(url, stick) {
    var link = document.createElement("a");
    link.className = "gif";
    link.href = url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    var img = document.createElement("img");
    img.alt = "Техника упражнения";
    img.addEventListener("error", function () { link.remove(); });
    img.addEventListener("load", function () { if (stick) log.scrollTop = log.scrollHeight; });
    img.src = url;
    link.appendChild(img);
    return link;
  }

  var rendered = 0;   // сколько сообщений из all уже нарисовано: старые не перерисовываем, иначе пропадает выделенный текст

  // идёт ли выделение текста в чате (на телефоне — долгое нажатие и маркеры): в это время не прокручиваем ленту сами
  function selecting() {
    var sel = window.getSelection && window.getSelection();
    return !!sel && !sel.isCollapsed && !!sel.anchorNode && log.contains(sel.anchorNode);
  }

  function legacyCopy(text) {
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.cssText = "position:fixed;top:0;left:0;opacity:0;font-size:16px";   // 16px: иначе iOS приближает страницу
    document.body.appendChild(ta);
    ta.select();
    ta.setSelectionRange(0, text.length);
    var ok = false;
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    ta.remove();
    return ok;
  }

  // Копирование целого сообщения одной кнопкой: на телефоне выделять длинный текст маркерами неудобно
  function copyText(text) {
    function done(ok) { showToast(ok ? "Скопировано ✓" : "Не удалось скопировать. Выдели текст вручную."); }
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(function () { done(true); }, function () { done(legacyCopy(text)); });
    } else {
      done(legacyCopy(text));   // сайт открыт без https — современный буфер обмена недоступен
    }
  }

  function messageBox(m, stick) {
    var box = document.createElement("div");
    box.className = "msg " + (m.direction === "in" ? "in" : "out");
    appendRich(box, m.text, stick);
    if (m.has_file) {
      var a = document.createElement("a");
      a.className = "file";
      a.href = "/api/files/" + m.id;
      a.textContent = "📎 Скачать " + (m.file_name || "план.docx");
      box.appendChild(document.createElement("br"));
      box.appendChild(a);
    }
    var ts = document.createElement("span");
    ts.className = "time";
    var t = fmtTime(m.created_at);
    if (t) ts.appendChild(document.createTextNode(t));
    if (m.text) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "copy";
      btn.textContent = "Копировать";
      btn.setAttribute("aria-label", "Копировать сообщение");
      btn.addEventListener("click", function () { copyText(m.text); });
      ts.appendChild(btn);
    }
    box.appendChild(ts);
    return box;
  }

  function render() {
    var stick = nearBottom() && !selecting();
    var oldChoices = log.querySelector(".choices");
    if (oldChoices) oldChoices.remove();
    for (; rendered < all.length; rendered++) log.appendChild(messageBox(all[rendered], stick));
    var last = all[all.length - 1];
    if (last && last.direction === "out" && last.keyboard && last.keyboard.rows.length) {
      log.appendChild(renderChoices(last.keyboard));
    }
    startBox.hidden = all.length > 0;
    renderQuick();
    if (stick) log.scrollTop = log.scrollHeight;
  }

  function renderChoices(kb) {
    var wrap = document.createElement("div");
    wrap.className = "choices";
    kb.rows.forEach(function (row) {
      var r = document.createElement("div");
      r.className = "row";
      row.forEach(function (b) {
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn " + (b.style === "primary" ? "" : b.style);
        btn.textContent = b.label;
        btn.addEventListener("click", function () { send(b.label); });
        r.appendChild(btn);
      });
      wrap.appendChild(r);
    });
    return wrap;
  }

  function updateTyping() {
    if (waiting && Date.now() - waitingSince > 180000) waiting = false;
    typing.hidden = !waiting;
    if (!typing.hidden && nearBottom() && !selecting()) log.scrollTop = log.scrollHeight;
  }

  // Пауза между опросами: быстро, пока человек что-то делает или ждёт ответ бота, и всё реже, пока вкладка простаивает
  // (меньше запросов к хостингу). При сбоях паузы растут отдельно (см. failures).
  function pollDelay() {
    if (failures > 0) return Math.min(30000, 3000 * Math.pow(2, failures - 1));   // 3, 6, 12, 24, 30 секунд
    if (waiting) return 1500;
    var idle = Date.now() - lastActivity;
    if (document.hidden) return idle > 600000 ? 60000 : 15000;
    return idle > 600000 ? 30000 : (idle > 120000 ? 10000 : 5000);
  }

  function activity() {
    var wasSlow = nextDelay > 6000;
    lastActivity = Date.now();
    if (wasSlow && !polling) poll();   // вернулись после долгой тишины: не ждём длинную паузу
  }

  function poll() {
    clearTimeout(timer);
    if (polling) return;   // текущий опрос сам назначит следующий
    polling = true;
    api("/api/messages?after=" + lastId).then(function (r) {
      if (!r.ok) { var err = new Error("http"); err.status = r.status; throw err; }   // ответ-ошибка сервера, а не обрыв связи
      return r.json();
    }).then(function (data) {
      var fresh = (data.messages || []).filter(function (m) { return !seen[m.id]; });
      if (fresh.length) {
        var incoming = [];
        fresh.forEach(function (m) {
          seen[m.id] = true;
          all.push(m);
          lastId = Math.max(lastId, m.id);
          if (m.direction === "out") { waiting = false; incoming.push(m); }
        });
        lastActivity = Date.now();
        render();
        if (loaded && incoming.length) notifyIncoming(incoming);
        if (incoming.length && me && !me.ready) refreshMe();   // бот мог закончить анкету: тогда появятся быстрые кнопки
      }
      loaded = true;
      failures = 0;
      statusEl.textContent = "";
      startBox.hidden = all.length > 0;   // пустая история — показываем «Начать»
    }).catch(function (e) {
      failures += 1;
      if (failures >= 2) {   // единичный сбой (смена сети, перезапуск сервера) не показываем: следующий опрос всё исправит
        statusEl.textContent = navigator.onLine === false ? "нет интернета…"
          : (e && e.status ? "сервер временно не отвечает, переподключаюсь…" : "нет связи, переподключаюсь…");
      }
    }).then(function () {
      polling = false;
      updateTyping();
      nextDelay = pollDelay();
      timer = setTimeout(poll, nextDelay);
    });
  }

  // Быстрые кнопки над полем ввода: только когда анкета пройдена, иначе «План на завтра» ушло бы ответом на вопрос анкеты
  var QUICK = [["📅 План на завтра", "send", "План на завтра"], ["📋 Моя программа", "send", "Моя программа"],
               ["🎯 Техника", "send", "Техника"], ["📝 Пример отчёта", "fill", "Жим 80 3х8, присед 90 3х6"]];

  function renderQuick() {
    var show = !!(me && me.ready && all.length > 0);
    quickBox.hidden = !show;
    if (!show || quickBox.childNodes.length) return;
    QUICK.forEach(function (q) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = "btn";
      b.textContent = q[0];
      b.addEventListener("click", function () {
        if (q[1] === "send") { send(q[2]); return; }
        input.value = q[2];
        autosize();
        input.focus();
      });
      quickBox.appendChild(b);
    });
  }

  function refreshMe() {
    api("/api/me").then(function (r) { return r.json(); }).then(function (d) { me = d; renderQuick(); }).catch(function () {});
  }

  function send(text) {
    text = (text || "").trim();
    if (!text) return;
    sendBtn.disabled = true;
    api("/api/message", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: text })
    }).then(function (r) {
      if (r.status === 429) { showToast("Слишком много сообщений. Подожди минуту."); return; }
      if (r.status === 413) { showToast("Сообщение слишком длинное."); return; }
      if (r.status === 401) { openAuth("login"); return; }
      if (r.status >= 500) { showToast("Сервер временно недоступен. Сообщение не отправлено — попробуй ещё раз через минуту."); return; }
      if (!r.ok) { showToast("Не удалось отправить. Попробуй ещё раз."); return; }
      input.value = "";
      autosize();
      waiting = true;
      waitingSince = Date.now();
      lastActivity = waitingSince;
      poll();
    }).catch(function () {
      showToast(navigator.onLine === false ? "Нет интернета. Сообщение не отправлено — попробуй ещё раз."
        : "Нет связи с сервером. Сообщение не отправлено — попробуй ещё раз.");
    }).then(function () {
      sendBtn.disabled = false;
      input.focus();
    });
  }

  function autosize() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 140) + "px";
  }

  form.addEventListener("submit", function (e) { e.preventDefault(); send(input.value); });
  input.addEventListener("input", autosize);
  input.addEventListener("keydown", function (e) {
    // Enter отправляет на компьютере; на телефоне Enter — перенос строки, отправка кнопкой
    var touch = window.matchMedia("(pointer: coarse)").matches;
    if (e.key === "Enter" && !e.shiftKey && !touch) { e.preventDefault(); send(input.value); }
  });
  document.getElementById("startBtn").addEventListener("click", function () { send("Привет"); });
  document.addEventListener("visibilitychange", function () { if (!document.hidden) { lastActivity = Date.now(); clearUnread(); poll(); } });
  ["pointerdown", "keydown", "touchstart"].forEach(function (ev) { document.addEventListener(ev, activity, { passive: true }); });
  window.addEventListener("focus", activity);
  window.addEventListener("online", function () { failures = 0; poll(); });

  // ---------- вход и регистрация ----------
  var ERRORS = {
    bad_login: "Логин: 3–32 символа, латиница, цифры и _ . -",
    bad_password: "Пароль: от 8 до 128 символов и не такой же, как логин.",
    login_taken: "Этот логин занят.",
    bad_credentials: "Неверный логин или пароль.",
    too_many_attempts: "Слишком много попыток. Подожди несколько минут.",
    bad_invite: "Неверный код приглашения.",
    already_registered: "У тебя уже есть логин.",
    login_required: "Войди или зарегистрируйся."
  };

  function el(id) { return document.getElementById(id); }

  function setAuthMode(mode) {
    authMode = mode;
    var reg = mode === "register";
    var keeps = me && me.authenticated && me.guest;
    el("authTitle").textContent = reg ? "Регистрация" : "Вход";
    el("authSubmit").textContent = reg ? "Создать аккаунт" : "Войти";
    el("authSwitch").textContent = reg ? "Уже есть аккаунт? Войти" : "Нет аккаунта? Зарегистрироваться";
    el("authPass").autocomplete = reg ? "new-password" : "current-password";
    el("inviteRow").hidden = !(reg && me && me.invite_required);
    el("authHint").textContent = reg
      ? (keeps ? "Твоя переписка и программа сохранятся. " : "") + "Пароль — от 8 символов."
      : "";
    el("authError").hidden = true;
  }

  function openAuth(mode) {
    setAuthMode(mode);
    if (!dlg.open) dlg.showModal();
    el("authLogin").focus();
  }

  // После входа страница перезагружается. Но если браузер не сохранил cookie сессии (сайт открыт по http, а cookie помечена
  // «только https»; либо cookie запрещены), человек после обновления снова «не вошёл» и ничего не понимает. Поэтому
  // сначала проверяем, что сессия на самом деле есть, а если нет — объясняем причину (onLost получает текст).
  function sessionLostText() {
    return location.protocol === "http:"
      ? "Вход выполнен, но сайт открыт без защищённого соединения (http), и браузер не сохраняет вход. Открой сайт по адресу, который начинается с https://"
      : "Вход выполнен, но браузер не сохранил сессию. Проверь, что cookie для этого сайта не заблокированы, и попробуй ещё раз.";
  }

  function reloadIfSessionKept(onLost) {
    api("/api/me").then(function (r) { return r.json(); }).then(function (d) {
      if (d && d.authenticated && (d.login || d.vk_linked)) location.reload();
      else onLost(sessionLostText());
    }).catch(function () { location.reload(); });
  }

  function submitAuth(e) {
    e.preventDefault();
    var body = { login: el("authLogin").value.trim(), password: el("authPass").value };
    if (authMode === "register") body.invite = el("authInvite").value;
    el("authSubmit").disabled = true;
    api("/api/auth/" + authMode, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) { return { ok: r.ok, status: r.status, data: data }; });
    }).then(function (res) {
      if (res.ok) {
        reloadIfSessionKept(function (text) { el("authError").textContent = text; el("authError").hidden = false; });
        return;
      }
      var msg = ERRORS[res.data.error] || (res.status === 429 ? ERRORS.too_many_attempts : "Не получилось. Попробуй ещё раз.");
      el("authError").textContent = msg;
      el("authError").hidden = false;
    }).catch(function () {
      el("authError").textContent = "Нет связи с сервером.";
      el("authError").hidden = false;
    }).then(function () { el("authSubmit").disabled = false; });
  }

  function isKnown() { return !!(me && me.authenticated && (me.login || me.vk_linked)); }

  function renderAccount() {
    accountBtn.hidden = false;
    accountBtn.textContent = isKnown() ? "👤 " + (me.login || "VK") : "Войти";
    el("authVk").hidden = !(me && me.vk_login_enabled);
  }

  function openAccount() {
    el("accountLogin").textContent = me.login ? "Логин: " + me.login : "Логин и пароль не заданы — вход только через VK.";
    el("accountVk").textContent = me.vk_linked ? "VK: привязан ✓" : "VK: не привязан";
    el("accountAddVk").hidden = me.vk_linked || !me.vk_login_enabled;
    el("accountAddLogin").hidden = !!me.login;
    el("accountPassword").hidden = !me.login;
    el("accountTz").textContent = "Часовой пояс: " + me.timezone + (me.timezone_set ? "" : " (по умолчанию)");
    var browserTz = detectTz();
    var differs = browserTz && browserTz !== me.timezone;
    el("accountSetTz").hidden = !(differs || !me.timezone_set);
    if (!el("accountSetTz").hidden) el("accountSetTz").textContent = "Использовать пояс браузера (" + browserTz + ")";
    renderNotify();
    renderInstall();
    dlg2.showModal();
  }

  function detectTz() {
    try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch (e) { return ""; }
  }

  function saveTz(name) {
    return api("/api/timezone", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ timezone: name }) })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (d) me = d; return d; });
  }

  // ---------- установка на экран телефона / компьютера (PWA) ----------
  var installEvt = null;
  function isStandalone() {
    return (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches) || window.navigator.standalone === true;
  }
  function isIos() { return /iphone|ipad|ipod/i.test(navigator.userAgent); }

  window.addEventListener("beforeinstallprompt", function (e) { e.preventDefault(); installEvt = e; });
  window.addEventListener("appinstalled", function () { installEvt = null; });

  function renderInstall() {
    var hint = el("accountInstall"), btn = el("accountInstallBtn");
    btn.hidden = true;
    hint.hidden = true;
    if (isStandalone()) return;
    if (installEvt) {
      btn.hidden = false;
    } else if (isIos()) {
      hint.textContent = "Чтобы установить как приложение: кнопка «Поделиться» в Safari → «На экран Домой».";
      hint.hidden = false;
    }
  }

  el("accountInstallBtn").addEventListener("click", function () {
    if (!installEvt) return;
    installEvt.prompt();
    installEvt.userChoice.then(function () { installEvt = null; renderInstall(); });
  });

  if ("serviceWorker" in navigator) {
    window.addEventListener("load", function () {
      navigator.serviceWorker.register("/sw.js").catch(function () {});
    });
  }

  function renderNotify() {
    var supported = "Notification" in window;
    var perm = supported ? Notification.permission : "unsupported";
    el("accountNotify").textContent = perm === "granted" ? "Уведомления в браузере: включены ✓ (пока вкладка открыта)"
      : perm === "denied" ? "Уведомления заблокированы в настройках браузера."
      : perm === "default" ? "Уведомления в браузере: выключены"
      : "Этот браузер не поддерживает уведомления.";
    el("accountEnableNotify").hidden = perm !== "default";
  }

  el("accountSetTz").addEventListener("click", function () {
    saveTz(detectTz()).then(function (d) {
      if (d) openAccountRefresh(); else showToast("Не удалось сохранить пояс.");
    });
  });
  el("accountEnableNotify").addEventListener("click", function () {
    try { Notification.requestPermission().then(renderNotify); } catch (e) { renderNotify(); }
  });
  function openAccountRefresh() { dlg2.close(); openAccount(); }

  accountBtn.addEventListener("click", function () {
    if (isKnown()) openAccount(); else openAuth("login");
  });
  el("accountClose").addEventListener("click", function () { dlg2.close(); });
  el("accountLogout").addEventListener("click", function () {
    api("/api/auth/logout", { method: "POST" }).then(function () { location.reload(); });
  });
  el("accountAddLogin").addEventListener("click", function () { dlg2.close(); openAuth("register"); });
  el("accountAddVk").addEventListener("click", function () { dlg2.close(); startVk(); });
  el("authVk").addEventListener("click", function () { dlg.close(); startVk(); });

  // ---------- вход и привязка VK по коду ----------
  var VK_ERRORS = {
    web_has_other_vk: "К этому аккаунту уже привязан другой VK.",
    vk_has_other_web: "Этот VK уже связан с другим логином. Выйди и войди под ним.",
    no_conflict: "Выбор уже не нужен или код устарел. Получи новый код.",
    expired: "Код истёк. Получи новый.",
    forbidden: "Этот выбор можно сделать только в том браузере, где ты запрашивал код.",
    failed: "Не получилось. Попробуй ещё раз с новым кодом."
  };
  var vkToken = null, vkTimer = null, vkTick = null, vkExpiresAt = 0;

  function vkStop() { clearTimeout(vkTimer); clearInterval(vkTick); vkTimer = vkTick = null; }

  function vkShow(state, message) {
    el("vkWaiting").hidden = state !== "waiting";
    el("vkConflict").hidden = state !== "conflict";
    el("vkRetry").hidden = !(state === "failed");
    el("vkError").hidden = !message;
    el("vkError").textContent = message || "";
  }

  function startVk() {
    vkStop();
    vkShow("waiting");
    el("vkCode").textContent = "––––-––––";
    el("vkOpen").hidden = true;
    el("vkStatus").textContent = "Получаю код…";
    if (!el("vkDialog").open) el("vkDialog").showModal();
    api("/api/auth/vk/start", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" })
      .then(function (r) {
        if (r.status === 429) throw new Error("Слишком много попыток. Подожди немного.");
        if (!r.ok) throw new Error("Вход через VK сейчас недоступен.");
        return r.json();
      })
      .then(function (d) {
        vkToken = d.poll_token;
        vkExpiresAt = Date.now() + d.expires_in * 1000;
        el("vkTitle").textContent = (d.kind === "link" && isKnown()) ? "Привязка VK" : "Вход через VK";
        el("vkCode").textContent = d.code;
        if (d.vk_url) { el("vkOpen").href = d.vk_url; el("vkOpen").hidden = false; }
        vkTick = setInterval(vkUpdateLeft, 1000);
        vkUpdateLeft();
        vkPoll();
      })
      .catch(function (e) { vkShow("failed", e.message || "Не получилось."); });
  }

  function vkUpdateLeft() {
    var left = Math.max(0, Math.round((vkExpiresAt - Date.now()) / 1000));
    el("vkStatus").textContent = "Жду подтверждения… код действует ещё " + Math.floor(left / 60) + ":" + ("0" + (left % 60)).slice(-2);
  }

  function vkPoll() {
    api("/api/auth/vk/status", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ poll_token: vkToken }) })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d.status === "done") { vkStop(); reloadIfSessionKept(function (text) { vkShow("failed", text); }); return; }
        if (d.status === "conflict") { vkStop(); vkShow("conflict"); return; }
        if (d.status === "failed") { vkStop(); vkShow("failed", VK_ERRORS[d.reason] || VK_ERRORS.failed); return; }
        if (d.status === "expired") { vkStop(); vkShow("failed", VK_ERRORS.expired); return; }
        vkTimer = setTimeout(vkPoll, 2000);
      })
      .catch(function () { vkTimer = setTimeout(vkPoll, 4000); });
  }

  function vkResolve(keep) {
    var what = keep === "vk" ? "из веба" : "из VK";
    if (!confirm("Данные " + what + " будут удалены безвозвратно. Продолжить?")) return;
    api("/api/auth/vk/resolve", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ poll_token: vkToken, keep: keep }) })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d.status === "done") { reloadIfSessionKept(function (text) { vkShow("failed", text); }); return; }
        vkShow("failed", VK_ERRORS[d.reason] || VK_ERRORS.failed);
      })
      .catch(function () { vkShow("conflict", "Нет связи с сервером."); });
  }

  el("vkKeepVk").addEventListener("click", function () { vkResolve("vk"); });
  el("vkKeepWeb").addEventListener("click", function () { vkResolve("web"); });
  el("vkRetry").addEventListener("click", startVk);
  el("vkCancel").addEventListener("click", function () { vkStop(); el("vkDialog").close(); });
  el("vkDialog").addEventListener("close", vkStop);
  el("vkCopy").addEventListener("click", function () {
    var text = el("vkCode").textContent;
    var btn = el("vkCopy");
    try {
      navigator.clipboard.writeText(text).then(function () {
        btn.textContent = "Скопировано ✓";
        setTimeout(function () { btn.textContent = "Скопировать код"; }, 2000);
      });
    } catch (e) {}
  });

  // ---------- смена пароля ----------
  var PW_ERRORS = {
    bad_password: "Пароль: от 8 до 128 символов и не такой же, как логин.",
    bad_credentials: "Неверный текущий пароль.",
    too_many_attempts: "Слишком много попыток. Подожди несколько минут.",
    no_login: "Логин не задан: создай логин и пароль в разделе «Аккаунт».",
    login_required: "Войди заново."
  };

  function openPassword() {
    var fresh = !!(me && me.recent_vk_login);    // только что вошли через VK: старый пароль не нужен
    el("pwOldRow").hidden = fresh;
    el("pwHint").textContent = (fresh ? "Ты вошёл через VK, старый пароль не нужен. " : "") +
      "От 8 символов, не такой же, как логин. Входы на других устройствах закроются.";
    el("pwOld").value = "";
    el("pwNew").value = "";
    el("pwError").hidden = true;
    if (!el("pwDialog").open) el("pwDialog").showModal();
    (fresh ? el("pwNew") : el("pwOld")).focus();
  }

  function submitPassword(e) {
    e.preventDefault();
    var body = { new_password: el("pwNew").value };
    if (!el("pwOldRow").hidden) body.old_password = el("pwOld").value;
    el("pwSubmit").disabled = true;
    api("/api/auth/password", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (data) { return { ok: r.ok, status: r.status, data: data }; });
      })
      .then(function (res) {
        if (res.ok) { el("pwDialog").close(); showToast("Пароль изменён ✓"); refreshMe(); return; }
        el("pwError").textContent = PW_ERRORS[res.data.error] || (res.status >= 500 ? "Сервер временно недоступен. Попробуй ещё раз." : "Не получилось. Попробуй ещё раз.");
        el("pwError").hidden = false;
      })
      .catch(function () { el("pwError").textContent = "Нет связи с сервером."; el("pwError").hidden = false; })
      .then(function () { el("pwSubmit").disabled = false; });
  }

  el("pwForm").addEventListener("submit", submitPassword);
  el("pwCancel").addEventListener("click", function () { el("pwDialog").close(); });
  el("accountPassword").addEventListener("click", function () { dlg2.close(); openPassword(); });
  // «Забыли пароль?»: заходим через VK (если VK привязан к этому логину), и сразу открывается смена пароля без старого
  el("authForgot").addEventListener("click", function () {
    if (!(me && me.vk_login_enabled)) {
      el("authError").textContent = "Сбросить пароль без привязанного VK нельзя: напиши администратору.";
      el("authError").hidden = false;
      return;
    }
    try { sessionStorage.setItem("forgot", "1"); } catch (e) {}
    dlg.close();
    startVk();
  });

  authForm.addEventListener("submit", submitAuth);
  el("authSwitch").addEventListener("click", function () { setAuthMode(authMode === "login" ? "register" : "login"); });
  el("authCancel").addEventListener("click", function () { dlg.close(); });

  function boot() {
    api("/api/me").then(function (r) { return r.json(); }).then(function (data) {
      me = data;
      renderAccount();
      renderQuick();
      var forgot = false;
      try { forgot = sessionStorage.getItem("forgot") === "1"; sessionStorage.removeItem("forgot"); } catch (e) {}
      if (forgot && me.login && me.recent_vk_login) openPassword();
      else if (forgot) showToast("Вход через VK не привязан к логину: пароль сбросить нельзя.");
      if (!me.authenticated) openAuth("login");   // гостевой режим выключен — сначала вход
      else if (!me.timezone_set && detectTz()) saveTz(detectTz());   // первый заход: берём пояс из браузера
      poll();
    }).catch(function () { poll(); });
  }
  boot();
})();
