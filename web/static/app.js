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

  var lastId = 0;
  var waiting = false;       // отправили сообщение и ждём ответ бота
  var waitingSince = 0;
  var all = [];              // все сообщения, нужны чтобы показывать кнопки только у последнего ответа
  var timer = null;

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

  function nearBottom() {
    return log.scrollHeight - log.scrollTop - log.clientHeight < 120;
  }

  function render() {
    var stick = nearBottom();
    log.textContent = "";
    var last = all[all.length - 1];
    all.forEach(function (m) {
      var box = document.createElement("div");
      box.className = "msg " + (m.direction === "in" ? "in" : "out");
      box.appendChild(document.createTextNode(m.text));
      if (m.has_file) {
        var a = document.createElement("a");
        a.className = "file";
        a.href = "/api/files/" + m.id;
        a.textContent = "📎 Скачать " + (m.file_name || "план.docx");
        box.appendChild(document.createElement("br"));
        box.appendChild(a);
      }
      var t = fmtTime(m.created_at);
      if (t) {
        var ts = document.createElement("span");
        ts.className = "time";
        ts.textContent = t;
        box.appendChild(ts);
      }
      log.appendChild(box);
      if (m === last && m.direction === "out" && m.keyboard && m.keyboard.rows.length) {
        log.appendChild(renderChoices(m.keyboard));
      }
    });
    startBox.hidden = all.length > 0;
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
    if (!typing.hidden) log.scrollTop = log.scrollHeight;
  }

  function poll() {
    clearTimeout(timer);
    api("/api/messages?after=" + lastId).then(function (r) { return r.json(); }).then(function (data) {
      var fresh = data.messages || [];
      if (fresh.length) {
        fresh.forEach(function (m) {
          all.push(m);
          lastId = Math.max(lastId, m.id);
          if (m.direction === "out") waiting = false;
        });
        render();
      }
      statusEl.textContent = "";
      startBox.hidden = all.length > 0;   // пустая история — показываем «Начать»
    }).catch(function () {
      statusEl.textContent = "нет связи…";
    }).then(function () {
      updateTyping();
      var delay = waiting ? 1500 : (document.hidden ? 15000 : 5000);
      timer = setTimeout(poll, delay);
    });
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
      if (!r.ok) { showToast("Не удалось отправить. Попробуй ещё раз."); return; }
      input.value = "";
      autosize();
      waiting = true;
      waitingSince = Date.now();
      poll();
    }).catch(function () {
      showToast("Нет связи с сервером.");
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
  document.addEventListener("visibilitychange", function () { if (!document.hidden) poll(); });

  api("/api/me").then(function () { poll(); }).catch(function () { poll(); });
})();
