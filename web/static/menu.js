(function () {
  "use strict";
  // Боковая панель с командами. Кнопка отправляет команду тем же путём, что и ручной ввод (через форму чата),
  // поэтому лимиты, вход и обработка ошибок работают как обычно. Черновик в поле ввода сохраняется.
  var GROUPS = [
    { title: "Основное", items: [
      ["📋 Моя программа", "/программа"],
      ["▶️ Следующая тренировка", "/следующая"],
      ["🎯 Техника упражнений", "/техника"],
      ["❓ Помощь", "/помощь"]
    ]},
    { title: "Изменить программу", items: [
      ["✏️ Правка программы", "/правка"],
      ["⚙️ Изменились условия", "/условия"],
      ["🔄 Обновить программу", "/обновить"],
      ["↩️ Вернуть прежнюю версию", "/откат"],
      ["🚫 Исключённые упражнения", "/исключения"],
      ["🆕 Новая программа", "/новая"]
    ]},
    { title: "Настройки", items: [
      ["🗓 Расписание", "/расписание"],
      ["🌍 Часовой пояс", "/пояс"],
      ["🔔 Напоминания: включить", "/напоминания_вкл"],
      ["🔕 Напоминания: выключить", "/напоминания_выкл"]
    ]}
  ];

  var form = document.getElementById("form");
  var input = document.getElementById("input");
  var top = document.querySelector(".top");
  if (!form || !input || !top) return;

  var side = document.createElement("nav");
  side.id = "side";
  side.className = "side";
  side.setAttribute("aria-label", "Команды");

  var backdrop = document.createElement("div");
  backdrop.className = "backdrop";

  var toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "btn small menu-toggle";
  toggle.textContent = "☰ Команды";
  toggle.setAttribute("aria-controls", "side");
  toggle.setAttribute("aria-expanded", "false");

  function setOpen(open) {
    side.classList.toggle("open", open);
    backdrop.classList.toggle("open", open);
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
  }

  function run(cmd) {
    var draft = input.value;
    input.value = cmd;
    if (form.requestSubmit) form.requestSubmit();
    else form.dispatchEvent(new Event("submit", { cancelable: true, bubbles: true }));
    // Успешная отправка очищает поле; при ошибке команда остаётся — в обоих случаях возвращаем черновик.
    setTimeout(function () {
      if (input.value === cmd || input.value === "") {
        input.value = draft;
        input.dispatchEvent(new Event("input"));
      }
      if (window.matchMedia("(pointer: coarse)").matches) input.blur();   // на телефоне не открываем клавиатуру
    }, 1500);
  }

  var title = document.createElement("h2");
  title.textContent = "Команды";
  side.appendChild(title);

  GROUPS.forEach(function (g) {
    var box = document.createElement("div");
    box.className = "group";
    var h = document.createElement("div");
    h.className = "group-title";
    h.textContent = g.title;
    box.appendChild(h);
    g.items.forEach(function (it) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = "btn";
      b.textContent = it[0];
      b.addEventListener("click", function () { setOpen(false); run(it[1]); });
      box.appendChild(b);
    });
    side.appendChild(box);
  });

  toggle.addEventListener("click", function () { setOpen(!side.classList.contains("open")); });
  backdrop.addEventListener("click", function () { setOpen(false); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") setOpen(false); });

  top.appendChild(toggle);
  document.body.appendChild(side);
  document.body.appendChild(backdrop);
})();
