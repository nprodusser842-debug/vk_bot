"""
Русские названия команд и меню с кнопками.

Русские команды (/программа, /техника, ...) превращаются в привычные английские (/my_program, /technique, ...),
поэтому остальной код бота о них не знает. Английские команды продолжают работать.

Кнопки VK — постоянная клавиатура (MENU_KEYBOARD). Нажатие на кнопку отправляет её подпись как обычное сообщение;
normalize_label() превращает подпись в команду (только когда анкета пройдена и бот ждёт обычных сообщений).
В вебе меню рисует панель сбоку (web/static/menu.js), поэтому в историю чата клавиатура-меню попадает «пустой»
(см. Keyboard.to_dict) и под сообщением кнопки не дублируются.
"""

import re

from core.ui import Color, Keyboard

# Русское имя команды (без «/», строчными, «ё» → «е») -> каноническая команда
RU_COMMANDS = {
    "помощь": "/help",
    "справка": "/help",
    "меню": "/menu",
    "назад": "/back",
    "программа": "/my_program",
    "моя_программа": "/my_program",
    "следующая": "/next_workout",
    "следующая_тренировка": "/next_workout",
    "ближайшая": "/next_workout",
    "новая": "/generate",
    "новая_программа": "/generate",
    "техника": "/technique",
    "правка": "/adjust",
    "корректировка": "/adjust",
    "условия": "/update",
    "обновить": "/refresh",
    "обновить_программу": "/refresh",
    "откат": "/rollback",
    "исключения": "/exclusions",
    "вернуть": "/include",
    "сброс": "/reset",
    "расписание": "/schedule",
    "напоминания_выкл": "/reminders_off",
    "напоминания_выключить": "/reminders_off",
    "напоминания_вкл": "/reminders_on",
    "напоминания_включить": "/reminders_on",
    "пояс": "/timezone",
    "часовой_пояс": "/timezone",
    "аккаунт": "/account",
}

# Подписи кнопок меню (без эмодзи, строчными) -> команда. Работают только как всё сообщение целиком.
LABELS = {
    "моя программа": "/my_program",
    "следующая тренировка": "/next_workout",
    "техника": "/technique",
    "правка": "/adjust",
    "условия": "/update",
    "обновить программу": "/refresh",
    "расписание": "/schedule",
    "помощь": "/help",
    "меню": "/menu",
    "откат": "/rollback",
    "исключения": "/exclusions",
    "новая программа": "/generate",     # если программа уже есть, бот сначала просит подтверждение
    "часовой пояс": "/timezone",
    "напоминания вкл": "/reminders_on",
    "напоминания выкл": "/reminders_off",
    "аккаунт": "/account",
}

_SLASH_RE = re.compile(r"^/([^\W\d]\w*)(?:\s+(.*))?$", re.DOTALL)


def _fold(s: str) -> str:
    return s.lower().replace("ё", "е")


def normalize_command(text: str) -> str:
    """«/программа» -> «/my_program», «/вернуть 1» -> «/include 1». Всё остальное возвращается без изменений."""
    m = _SLASH_RE.match((text or "").strip())
    if not m:
        return text
    canon = RU_COMMANDS.get(_fold(m.group(1)))
    if not canon:
        return text
    rest = (m.group(2) or "").strip()
    return f"{canon} {rest}".strip()


def normalize_label(text: str) -> str:
    """Нажатие кнопки меню («📋 Моя программа») -> команда. Остальной текст возвращается без изменений."""
    key = re.sub(r"\s+", " ", re.sub(r"^[\W_]+|[\W_]+$", "", _fold(text or "")))
    return LABELS.get(key, text)


MENU_TEXT = (
    "Меню команд: в VK — кнопки под полем ввода, на сайте — панель справа (на телефоне — кнопка «Команды»). "
    "Все команды — /помощь."
)

MENU_KEYBOARD = Keyboard.build(
    [
        [("📋 Моя программа", Color.PRIMARY), ("▶️ Следующая тренировка", Color.PRIMARY)],
        [("🎯 Техника", Color.SECONDARY), ("✏️ Правка", Color.SECONDARY)],
        [("⚙️ Условия", Color.SECONDARY), ("🔄 Обновить программу", Color.SECONDARY)],
        [("🗓 Расписание", Color.SECONDARY), ("❓ Помощь", Color.SECONDARY)],
        [("↩️ Откат", Color.SECONDARY), ("🚫 Исключения", Color.SECONDARY)],
        [("🆕 Новая программа", Color.SECONDARY), ("🌍 Часовой пояс", Color.SECONDARY)],
        [("🔔 Напоминания вкл", Color.SECONDARY), ("🔕 Напоминания выкл", Color.SECONDARY)],
        [("👤 Аккаунт", Color.SECONDARY)],
    ],
    one_time=False,
    menu=True,
)
