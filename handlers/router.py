"""
Маршрутизация входящих сообщений: онбординг -> команды -> отчёты о тренировках.
К VK этот модуль не привязан: ответы уходят через переданную функцию send(text, keyboard=None),
поэтому всю логику можно проверять тестами без сети.
"""

import datetime
import logging
import os
import re
import threading
import time
from collections import deque
from typing import Callable, Deque, Dict, Optional, Tuple

from zoneinfo import ZoneInfo

from core import coach, docs, generator, llm, reminders, technique, tzutil, variants
from db import database as db
from handlers import intents, lifecycle, menu, onboarding

log = logging.getLogger("trainer-bot.router")

Send = Callable[..., None]  # send(text, keyboard=None)
SendFile = Optional[Callable[[str, bytes], None]]  # send_file(имя_файла, содержимое .docx)

MAX_LLM_CALLS_PER_DAY = int(os.getenv("MAX_LLM_CALLS_PER_DAY", "40"))  # защита от лишних трат на DeepSeek
RATE_LIMIT_MESSAGES = 10   # не больше стольких сообщений ...
RATE_LIMIT_WINDOW = 60.0   # ... за столько секунд от одного пользователя

HELP_TEXT = (
    "Я — AI-тренер. Как мной пользоваться:\n"
    "• Командам не обязательно быть точными: пиши обычными словами — «покажи технику жима», «что у меня завтра», "
    "«замени упражнение», «выключи напоминания». Если не пойму, переспрошу.\n"
    "• После тренировки пришли отчёт: упражнения и веса, например «Жим 80 3х8, присед 90 3х6» "
    "или «Всё по плану». Я проверю отчёт и пересчитаю веса на следующую тренировку.\n"
    "• Если пропустил тренировку — так и напиши.\n"
    "• Ошиблся в отчёте — напиши «Исправление: ...» и что именно поправить.\n"
    "• Хочешь изменить программу — напиши «Правка: ...», например «Правка: больше упражнений на плечи» "
    "или «Правка: убери жим стоя, болит плечо». Учту, если это безопасно и не нарушит баланс, и запомню, "
    "что это упражнение ставить не надо.\n"
    "• Изменились условия — напиши «Условия: ...», например «Условия: набрал массу, хочу сушку», "
    "«Условия: теперь 4 раза в неделю» или «Условия: начал бокс по вторникам и четвергам, тяжёлые спарринги». "
    "Я уточню, что понял, и пересоберу программу: базу и рабочие веса сохраню.\n"
    "• Отчёт не в тренировочный день по расписанию? Я спрошу, за какую тренировку он, — так веса растут честно.\n"
    "• Примерно раз в 8 недель я сам предложу обновить программу, чтобы нагрузка оставалась свежей.\n\n"
    "Команды (английские названия тоже работают):\n"
    "/программа — моя программа и текущие веса (/my_program)\n"
    "/следующая — только ближайшая тренировка с текущими весами (/next_workout, /next)\n"
    "/новая — составить новую программу, заменит текущую (/generate)\n"
    "/техника — техника упражнения: список из твоей программы, номер или название (/technique)\n"
    "/правка — пожелание по корректировке программы, или просто «Правка: ...» (/adjust)\n"
    "/условия — сменить цель, вес, дни, сплит, добавить спорт, или «Условия: ...» (/update)\n"
    "/обновить — обновить программу для разнообразия, базу и веса сохраню (/refresh)\n"
    "/откат — вернуть прежнюю версию программы (/rollback)\n"
    "/исключения — упражнения, которые я не ставлю; /вернуть N — вернуть упражнение (/exclusions, /include N)\n"
    "/сброс — заново пройти анкету (/reset)\n"
    "/расписание — изменить дни и длительность тренировок (/schedule)\n"
    "/напоминания_выкл — выключить напоминания о тренировках (/reminders_off)\n"
    "/напоминания_вкл — включить напоминания обратно (/reminders_on)\n"
    "/пояс — часовой пояс для напоминаний, например «/пояс Екатеринбург» (/timezone)\n"
    "/аккаунт — логин на сайте, привязка VK, пояс, напоминания (/account)\n"
    "/web — как открыть веб-версию; /web_logout — закрыть все входы с сайта\n"
    "/меню — кнопки с командами\n"
    "/помощь — эта подсказка (/help)"
)
REPORT_HINT = (
    "Не похоже на отчёт о тренировке. Пришли упражнения с весами, например «Жим 80 3х8, присед 90 3х6», "
    "или напиши «Всё по плану». Подсказка по командам — /help."
)
GENERATION_FAIL_TEXT = (
    "⚠️ Не получилось составить программу (сервис временно недоступен). "
    "Попробуй ещё раз через минуту командой /generate."
)
CUSTOM_FAIL_TEXT = (
    "⚠️ Не смог разобрать твою программу. Пришли её ещё раз одним сообщением: "
    "по строке на упражнение, с подходами, повторениями и весом. Или напиши /generate — составлю программу сам."
)
ADJUST_FAIL_TEXT = (
    "⚠️ Не получилось внести правку (сервис временно недоступен или пожелание не удалось разобрать). "
    "Программа осталась прежней. Попробуй ещё раз через минуту, сформулировав пожелание иначе."
)
ADJUST_HINT = (
    "Напиши, что изменить в программе, например:\n"
    "• «Правка: больше упражнений на плечи»\n"
    "• «Правка: убери жим стоя, болит плечо»\n"
    "• «Правка: сделай тренировки короче»\n"
    "Я учту пожелание, если оно безопасно, укладывается во время и не ломает баланс мышц."
)
ADJUST_PREFIX_HINT = (
    "Похоже, ты хочешь изменить программу. Чтобы я ничего не поменял случайно, напиши пожелание с префиксом, "
    "например: «Правка: {request}»."
)
DAILY_LIMIT_TEXT = "На сегодня лимит обращений к тренеру исчерпан. Попробуй завтра."
GENERIC_ERROR_TEXT = "⚠️ Что-то пошло не так на моей стороне. Попробуй ещё раз через минуту."


# ======================================================================
# Лимиты
# ======================================================================

_rate_lock = threading.Lock()
_rate_hits: Dict[int, Deque[float]] = {}
_rate_warned: Dict[int, float] = {}


def check_rate_limit(user_id: int, now: Optional[float] = None) -> str:
    """'ok' — обрабатываем, 'warn' — первый отказ в окне (стоит ответить), 'drop' — молча игнорируем."""
    now = time.monotonic() if now is None else now
    with _rate_lock:
        hits = _rate_hits.setdefault(user_id, deque())
        while hits and now - hits[0] > RATE_LIMIT_WINDOW:
            hits.popleft()
        if len(hits) < RATE_LIMIT_MESSAGES:
            hits.append(now)
            return "ok"
        if now - _rate_warned.get(user_id, -RATE_LIMIT_WINDOW) > RATE_LIMIT_WINDOW:
            _rate_warned[user_id] = now
            return "warn"
        return "drop"


_user_locks: Dict[int, threading.Lock] = {}
_user_locks_guard = threading.Lock()


def user_lock(user_id: int) -> threading.Lock:
    """
    Общий замок аккаунта: сообщения одного человека обрабатываются строго по очереди, даже если он
    пишет одновременно из VK и из веба (каналы делят этот замок).
    """
    with _user_locks_guard:
        return _user_locks.setdefault(user_id, threading.Lock())


_usage_lock = threading.Lock()
_usage: Dict[int, Tuple[str, int]] = {}


def _take_llm_slot(user_id: int, today: str) -> bool:
    """Учитывает обращение к модели; False, если дневной лимит пользователя исчерпан."""
    with _usage_lock:
        day, count = _usage.get(user_id, (today, 0))
        if day != today:
            day, count = today, 0
        if count >= MAX_LLM_CALLS_PER_DAY:
            return False
        _usage[user_id] = (day, count + 1)
        return True


def _refund_llm_slot(user_id: int, today: str, exc: Exception) -> None:
    """Запрос к модели не состоялся (нет денег, нет связи…): возвращаем обращение в дневной лимит человека."""
    if not (isinstance(exc, llm.LLMError) and exc.kind in llm.UNBILLED_KINDS):
        return
    with _usage_lock:
        day, count = _usage.get(user_id, (today, 0))
        if day == today and count > 0:
            _usage[user_id] = (day, count - 1)


OWNER_SIDE_FAIL_TEXT = (
    "⚠️ Тренер сейчас недоступен: сбой на нашей стороне, не по твоей вине. "
    "Попробуй позже — программа и данные сохранены."
)


def _fail_text(exc: Exception, default: str) -> str:
    """Деньги или ключ на нашей стороне быстро не починятся: не обещаем «через минуту»."""
    return OWNER_SIDE_FAIL_TEXT if llm.is_owner_side(exc) else default


# ======================================================================
# Вспомогательное
# ======================================================================

def clean_markdown(text: str) -> str:
    """VK не рендерит Markdown — убираем разметку, если модель всё же её вставила."""
    text = re.sub(r"\*\*|__|`", "", text)
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", text)
    return text.strip()


ADJUST_PREFIX_RE = re.compile(
    r"^\s*(?:правк\w*|пожелани\w*|корректировк\w*|скорректируй\w*|измени\w*)\s*[:\-—]\s*(.*)$", re.IGNORECASE | re.DOTALL
)
ADJUST_WORDS_RE = re.compile(
    r"добав|убер|убра|замен|поменя|измен|хочу|хотел|больше|меньше|исключ|пожелан|подправ|вместо|акцент|упор|"
    r"корректир|слишком|многовато|маловато"
)
REPORT_WORDS_RE = re.compile(r"по плану|пропуст|пропущ|пропуск|выполнил|сделал|исправлен")


def extract_adjustment(text: str) -> Optional[str]:
    """Текст пожелания, если сообщение начинается с «Правка:» (и синонимов); пустая строка — префикс без пожелания."""
    m = ADJUST_PREFIX_RE.match(text or "")
    return m.group(1).strip() if m else None


def looks_like_adjustment(text: str) -> bool:
    """Пожелание без префикса — разрешаем только до первой тренировки и только если текст не похож на отчёт."""
    low = text.lower().replace("ё", "е")
    return bool(ADJUST_WORDS_RE.search(low)) and not REPORT_WORDS_RE.search(low) and len(re.findall(r"\d+", low)) <= 1


def _looks_like_skip(text: str) -> bool:
    """«Пропустил тренировку» без чисел: ни весов, ни повторов — вопрос о дне не нужен (в базу такое не пишется)."""
    low = text.lower().replace("ё", "е")
    return bool(re.search(r"пропуст|пропущ|пропуск", low)) and not re.search(r"\d", low)


def looks_like_report(text: str) -> bool:
    low = text.lower().replace("ё", "е")
    return bool(re.search(r"\d", low) or re.search(r"план|пропуск|пропуст|пропущ|исправлен", low))


def _deliver_doc(doc: Optional[dict], send_file: SendFile, send: Send, fallback_text: Optional[str] = None) -> None:
    """
    Отправляет Word-файл. Если файл отправить нельзя (нет функции отправки или сборка .docx не удалась),
    и передан fallback_text — присылаем программу текстом, чтобы пользователь не остался без ответа
    (пункт "не прописывать программу в сообщении, если ворд отправляется").
    """
    if not doc:
        return
    fallback_text = fallback_text or doc.get("fallback_text")
    if send_file is None:
        if fallback_text:
            send(fallback_text)
        return
    try:
        data = docs.build_docx(doc["title"], doc["sections"], doc.get("footer"), doc.get("intro"))
    except Exception:
        log.exception("Не удалось собрать Word-файл")
        if fallback_text:
            send(fallback_text)
        return
    try:
        send_file(doc["filename"], data)
    except Exception:
        log.exception("Не удалось отправить Word-файл")
        if fallback_text:
            send(fallback_text)


# ======================================================================
# Сценарии
# ======================================================================

def _sync_variants(user_id: int, now: datetime.datetime) -> None:
    """Новая неделя программы — меняем варианты бицепса/трицепса (прямой/Z-гриф, прямая/канатная рукоять)."""
    try:
        variants.sync_week(user_id, now.date())
    except Exception:
        log.exception("Не удалось сменить вариант упражнений для %s", user_id)


NEXT_STEPS_TEXT = (
    "Что дальше:\n"
    "1️⃣ Посмотри программу в файле (потом её всегда можно открыть командой /программа).\n"
    "2️⃣ После тренировки пришли отчёт: «Жим 80 3х8, присед 90 3х6» или «Всё по плану».\n"
    "3️⃣ Хочешь что-то поменять — напиши обычными словами («замени жим лёжа на жим гантелей») "
    "или «Правка: больше внимания плечам».\n"
    "Кнопки команд — в меню, полный список — /help."
)


def _generate_program(
    user_id: int, now: datetime.datetime, send: Send, send_file: SendFile = None, intro: str = "", fresh_start: bool = False,
) -> None:
    """
    intro — сообщение о конце анкеты: уходит вместе с «Составляю программу…», чтобы не плодить отдельные сообщения.
    fresh_start — программа составлена по новой анкете (/reset): прежние отчёты, пропуски и веса удаляются, история начинается с нуля.
    """
    if not _take_llm_slot(user_id, now.date().isoformat()):
        send(DAILY_LIMIT_TEXT)
        return
    send((f"{intro}\n\n" if intro else "") + "⏳ Составляю программу под твой профиль, это займёт до минуты…")
    try:
        prog = generator.generate_program_for_user(user_id)
        program_id = db.save_program(user_id, prog["title"], "ai_generated", prog["days"], overview=prog.get("overview"))
    except (llm.LLMError, ValueError) as exc:
        log.error("Генерация программы для %s не удалась: %s", user_id, exc)
        _refund_llm_slot(user_id, now.date().isoformat(), exc)
        send(_fail_text(exc, GENERATION_FAIL_TEXT))
        return
    if fresh_start:   # только после успеха: если программу составить не удалось, прежняя история остаётся
        db.clear_training_history(user_id, program_id)
    saved = db.get_active_program(user_id)
    review = coach.program_review_text(saved)
    send(
        "✅ Программа готова!" + (" Анкета завершена." if intro else "") + " Файл с ней отправляю следующим сообщением.\n\n"
        + (f"{review}\n\n" if review else "")
        + "Рабочие веса мы подберём по твоим первым отчётам.\n\n"
        + NEXT_STEPS_TEXT,
        menu.MENU_KEYBOARD,
    )
    _deliver_doc(
        coach.program_document(saved), send_file, send,
        fallback_text=coach.format_program_for_view(saved),
    )


def _adjust_program(user_id: int, request: str, now: datetime.datetime, send: Send, send_file: SendFile = None) -> None:
    """Правка активной программы по пожеланию атлета (с учётом здравого смысла — см. build_adjustment_prompt)."""
    if not request:
        send(ADJUST_HINT)
        return
    if db.get_user_profile(user_id) is None or db.get_active_program(user_id) is None:
        send(coach.NO_PROGRAM_TEXT)
        return
    if not _take_llm_slot(user_id, now.date().isoformat()):
        send(DAILY_LIMIT_TEXT)
        return
    send("⏳ Смотрю, как это вписать в программу…")
    try:
        result = generator.adjust_program(user_id, request, now.date())
        prog = result["program"]
        if prog is not None:
            current = db.get_active_program(user_id)
            db.update_program_content(current["id"], prog["title"], prog["days"], prog.get("overview"))
            db.add_exclusions(user_id, result.get("exclude") or [])
    except (llm.LLMError, ValueError) as exc:
        log.error("Правка программы пользователя %s не удалась: %s", user_id, exc)
        _refund_llm_slot(user_id, now.date().isoformat(), exc)
        send(_fail_text(exc, ADJUST_FAIL_TEXT))
        return
    if prog is None:
        send(result["message"])
        return
    saved = db.get_active_program(user_id)
    remembered = ""
    if result.get("exclude"):
        names = ", ".join(e["exercise_name"] for e in result["exclude"])
        remembered = f"\n\n🚫 Запомнил: больше не ставлю в программу — {names}. Список и возврат — /exclusions."
    send(f"{result['message']}{remembered}\n\n📎 Обновлённая программа — в файле ниже. Текущие рабочие веса сохранены.")
    _deliver_doc(
        coach.program_document(saved), send_file, send,
        fallback_text=coach.format_program_for_view(saved),
    )


def _import_custom_program(
    user_id: int, text: str, now: datetime.datetime, send: Send, send_file: SendFile = None, intro: str = "",
    fresh_start: bool = False,
) -> None:
    if not _take_llm_slot(user_id, now.date().isoformat()):
        send(DAILY_LIMIT_TEXT)
        return
    send((f"{intro}\n\n" if intro else "") + "⏳ Разбираю твою программу…")
    try:
        prog = generator.parse_custom_program(user_id, text)
        program_id = db.save_program(user_id, prog["title"], "custom", prog["days"])
    except (llm.LLMError, ValueError) as exc:
        log.error("Импорт программы пользователя %s не удался: %s", user_id, exc)
        _refund_llm_slot(user_id, now.date().isoformat(), exc)
        send(_fail_text(exc, CUSTOM_FAIL_TEXT))
        return
    if fresh_start:
        db.clear_training_history(user_id, program_id)
    saved = db.get_active_program(user_id)
    send(
        "✅ Программа импортирована!" + (" Анкета завершена." if intro else "") + " Файл с ней отправляю следующим сообщением.\n\n"
        "Проверь упражнения и веса. Если что-то распознано неверно, напиши, что исправить — например: "
        "«Правка: в день 1 жим лёжа 80 кг, а не 70» или «замени присед на жим ногами». "
        "Начать всё заново — /reset.\n\n"
        + NEXT_STEPS_TEXT,
        menu.MENU_KEYBOARD,
    )
    _deliver_doc(
        coach.program_document(saved), send_file, send,
        fallback_text=coach.format_program_for_view(saved),
    )


def _onboarding(user_id: int, text: str, user: dict, now: datetime.datetime, send: Send, send_file: SendFile = None) -> None:
    response, keyboard = onboarding.handle_onboarding_step(user_id, text, user)
    if response in (onboarding.ACTION_GENERATE_PROGRAM, onboarding.ACTION_PARSE_CUSTOM_PROGRAM):
        intro = onboarding.completion_summary(db.get_user_profile(user_id))   # конец анкеты: что я записал
        if response == onboarding.ACTION_GENERATE_PROGRAM:
            _generate_program(user_id, now, send, send_file, intro=intro, fresh_start=True)
        else:
            _import_custom_program(user_id, text, now, send, send_file, intro=intro, fresh_start=True)
    else:
        send(response, keyboard)


def _account_text(user_id: int) -> str:
    """Что известно об аккаунте: логин на сайте, привязка VK, пояс, напоминания, программа (одинаково в VK и в вебе)."""
    profile = db.get_user_profile(user_id) or {}
    login = db.get_login(user_id)
    timezone = db.get_user_timezone(user_id)
    prog = db.get_active_program(user_id)
    lines = ["👤 Твой аккаунт"]
    lines.append(f"• Вход на сайте: логин «{login}»" if login else
                 "• Вход на сайте: логин и пароль не заданы (на сайте войди через VK и создай их в разделе «Аккаунт»)")
    lines.append("• VK: привязан ✓" if db.get_external_id(user_id, "vk") is not None else
                 "• VK: не привязан (на сайте: кнопка с логином → «Привязать VK»)")
    lines.append(f"• Часовой пояс: {timezone}" if timezone else "• Часовой пояс: по умолчанию, сменить — /пояс")
    lines.append("• Напоминания: включены (выключить — /напоминания_выкл)" if profile.get("reminders_enabled", True) else
                 "• Напоминания: выключены (включить — /напоминания_вкл)")
    lines.append(f"• Программа: «{prog.get('title') or 'без названия'}», тренировок в цикле: {len(prog.get('days') or [])}"
                 if prog else "• Программа: ещё нет (/новая)")
    lines.append("Как открыть сайт и связать аккаунты — /web.")
    return "\n".join(lines)


def _command(user_id: int, text: str, now: datetime.datetime, send: Send, send_file: SendFile = None) -> None:
    low = text.lower().split()
    cmd = low[0] if low else ""
    confirmed = len(low) > 1 and low[1] in ("да", "yes")

    if cmd == "/my_program":
        prog = db.get_active_program(user_id)
        if prog:
            # программа — в Word-файле; текстом она уходит, только если файл отправить не удалось
            _deliver_doc(coach.program_document(prog), send_file, send, fallback_text=coach.format_program_for_view(prog))
        else:
            send(coach.NO_PROGRAM_TEXT)
    elif cmd == "/account":
        send(_account_text(user_id))
    elif cmd in ("/next_workout", "/next"):
        prog = db.get_active_program(user_id)
        if prog:
            note = coach.next_workout_note(user_id, now.date(), low[1] if len(low) > 1 else "")
            if note:   # спросили про «завтра»/«сегодня»: сначала скажем, есть ли тренировка в этот день
                send(note)
            # только ближайшая тренировка (в файле); текстом — если файл отправить не удалось
            _deliver_doc(coach.next_workout_document(user_id, prog, now.date()), send_file, send)
        else:
            send(coach.NO_PROGRAM_TEXT)
    elif cmd == "/generate":
        prog = db.get_active_program(user_id)
        if db.get_user_profile(user_id) is None:
            send("Сначала нужна анкета. Напиши /reset и ответь на вопросы.")
        elif prog and not confirmed:
            send(
                f"⚠️ У тебя уже есть программа «{prog['title']}». Новая заменит её, а накопленные веса пропадут. "
                "Если уверен — напиши «/generate да»."
            )
        else:
            _generate_program(user_id, now, send, send_file)
    elif cmd == "/technique":
        send(technique.technique_reply(text[len("/technique"):].strip(), db.get_active_program(user_id)))
    elif cmd == "/adjust":
        _adjust_program(user_id, text[len("/adjust"):].strip(), now, send, send_file)
    elif cmd == "/update":
        lifecycle.start_profile_change(user_id, text[len("/update"):].strip(), now, send, explicit=True)
    elif cmd == "/refresh":
        lifecycle.start_refresh(user_id, now, send)
    elif cmd == "/rollback":
        lifecycle.cmd_rollback(user_id, confirmed, now, send, send_file)
    elif cmd == "/exclusions":
        lifecycle.cmd_exclusions(user_id, now, send)
    elif cmd == "/include":
        lifecycle.cmd_include(user_id, text[len("/include"):], now, send)
    elif cmd == "/schedule":
        if db.get_user_profile(user_id) is None:
            send("Сначала нужна анкета. Напиши /reset и ответь на вопросы.")
        else:
            db.update_fsm_state(user_id, "EDIT_SCHEDULE", {})
            send(onboarding.schedule_prompt_for_user(user_id), onboarding.get_step_keyboard("EDIT_SCHEDULE", {}))
    elif cmd in ("/reminders_off", "/reminders_on"):
        if db.get_user_profile(user_id) is None:
            send("Сначала нужна анкета. Напиши /reset и ответь на вопросы.")
        else:
            enabled = cmd == "/reminders_on"
            db.set_reminders_enabled(user_id, enabled)
            send(
                "🔕 Напоминания о тренировках выключены. Включить обратно — /reminders_on."
                if not enabled else
                "🔔 Напоминания о тренировках включены: вечером накануне и утром в день тренировки."
            )
    elif cmd == "/menu":
        send(menu.MENU_TEXT, menu.MENU_KEYBOARD)
    else:
        send(HELP_TEXT, menu.MENU_KEYBOARD)


def _has_workouts(user_id: int) -> bool:
    """По текущей программе уже есть отчёты о тренировках."""
    prog = db.get_active_program(user_id)
    return bool(prog and db.get_last_log(user_id, program_id=prog["id"]) is not None)


# без программы обычными словами работают только команды, которым программа не нужна
_NO_PROGRAM_INTENTS = {"/generate", "/help", "/timezone", "/reminders_on", "/reminders_off", "/schedule"}


def _run_intent(user_id: int, intent: intents.Intent, now: datetime.datetime, send: Send, send_file: SendFile = None) -> None:
    """Выполняет команду, понятую из свободной формулировки (правилами или моделью)."""
    if intent.kind == intents.CLARIFY:
        send(intent.arg)
    elif intent.kind == intents.GREET:
        send(intents.GREETING_TEXT, menu.MENU_KEYBOARD)
    elif intent.kind == "/timezone":
        _timezone_command(user_id, intent.arg, now, send)
    elif intent.kind == "/technique":
        prog = db.get_active_program(user_id)
        reply = intents.technique_answer(intent.arg, prog) if intent.arg and not intent.arg.isdigit() else None
        send(reply or technique.technique_reply(intent.arg, prog))
    else:
        _command(user_id, f"{intent.kind} {intent.arg}".strip(), now, send, send_file)


def _llm_intent(user_id: int, text: str, now: datetime.datetime) -> Optional[intents.Intent]:
    """Запасной разбор свободной формулировки моделью: правила ничего не поняли, а на отчёт сообщение не похоже."""
    if len(text) > intents.MAX_LLM_TEXT or not re.search(r"[A-Za-zА-Яа-яЁё]{3}", text) or intents.is_smalltalk(text):
        return None
    if not _take_llm_slot(user_id, now.date().isoformat()):
        return None
    try:
        return intents.classify_with_llm(text)
    except (llm.LLMError, ValueError) as exc:
        log.warning("Не удалось разобрать свободную формулировку: %s", exc)
        _refund_llm_slot(user_id, now.date().isoformat(), exc)
        return None


def _timezone_command(user_id: int, arg: str, now: datetime.datetime, send: Send) -> None:
    """/timezone — показать пояс; /timezone <пояс> — сменить (по нему считаются «сегодня» и время напоминаний)."""
    if not arg:
        name = getattr(now.tzinfo, "key", None) or str(now.tzinfo)
        send(
            f"Сейчас у тебя часовой пояс {name}, по моим часам {now:%H:%M}.\n"
            f"Напоминания приходят вечером в {reminders.EVENING_HOUR}:00 и утром в {reminders.MORNING_HOUR}:00 "
            "по твоему времени.\n\nЧтобы поменять: /timezone Екатеринбург, /timezone +5 или /timezone Asia/Omsk"
        )
        return
    name = tzutil.parse_timezone(arg)
    if not name:
        send("Не понял часовой пояс. Напиши город («Новосибирск»), смещение от UTC («+7», «МСК+2») "
             "или название вроде Asia/Omsk.")
        return
    db.set_user_timezone(user_id, name)
    send(f"Готово: часовой пояс {name}, у тебя сейчас {datetime.datetime.now(ZoneInfo(name)):%H:%M}. "
         "Напоминания теперь приходят по этому времени.")


def handle_message(user_id: int, text: str, now: datetime.datetime, send: Send, send_file: SendFile = None) -> None:
    """Обрабатывает одно входящее сообщение. now — время в часовом поясе бота; send_file — отправка Word-файла."""
    text = menu.normalize_command((text or "").strip())   # «/программа» -> «/my_program»
    low = text.lower()

    if low == "/reset":
        db.reset_fsm(user_id)
        send("Анкета сброшена, начинаем заново. Твоя текущая программа сохранится, пока я не составлю новую. "
             "Когда новая программа будет готова, история отчётов и весов начнётся с нуля: можно будет сразу прислать отчёт за сегодня.")
        _onboarding(user_id, "", db.get_or_create_user(user_id), now, send, send_file)
        return

    if low == "/timezone" or low.startswith("/timezone "):
        db.get_or_create_user(user_id)
        _timezone_command(user_id, text[len("/timezone"):].strip(), now, send)
        return

    user = db.get_or_create_user(user_id)
    _sync_variants(user_id, now)

    if user["fsm_state"] == "ACTIVE":
        text = menu.normalize_label(text)   # нажатие кнопки меню («📋 Моя программа») -> команда
        low = text.lower()

    if low in ("/help", "помощь") and user["fsm_state"] == "ACTIVE":
        send(HELP_TEXT, menu.MENU_KEYBOARD)
        return

    # 0. Ответ на вопрос бота (подтверждение смены условий, обновление программы, день отчёта)
    if user["fsm_state"] in lifecycle.PENDING_STATES:
        if lifecycle.handle_pending(user_id, text, user, now, send, send_file):
            return
        user = db.get_or_create_user(user_id)  # ожидание снято — сообщение обрабатывается как обычно

    # 1. Анкета
    if user["fsm_state"] != "ACTIVE":
        _onboarding(user_id, text, user, now, send, send_file)
        return

    # 2. Команды
    if text.startswith("/"):
        _command(user_id, text, now, send, send_file)
        return

    # 2b. Смена условий: «Условия: ...» (работает и без программы — профиль всё равно обновится)
    change_text = lifecycle.extract_change(text)
    if change_text is not None:
        lifecycle.start_profile_change(user_id, change_text, now, send, explicit=True)
        return

    # 2c. Команда обычными словами: «покажи технику жима», «замени упражнение», «что у меня завтра»
    intent = intents.detect(text)
    if intent is not None:
        if intent.kind in _NO_PROGRAM_INTENTS or db.get_active_program(user_id) is not None:
            _run_intent(user_id, intent, now, send, send_file)
        else:
            send(coach.NO_PROGRAM_TEXT)   # а не пытаемся принять «покажи мою программу» за текст самой программы
        return

    # 3. Нет программы (например, генерация не удалась): принимаем программу текстом
    if db.get_active_program(user_id) is None:
        if len(text) >= onboarding.MIN_PROGRAM_LEN:
            _import_custom_program(user_id, text, now, send, send_file)
        else:
            send(coach.NO_PROGRAM_TEXT)
        return

    # 4. Пожелание по корректировке программы: «Правка: ...»; до первой тренировки — и без префикса
    request = extract_adjustment(text)
    if request is None and lifecycle.looks_like_profile_change(text):
        # «хочу сушку», «теперь 4 раза в неделю»: решает модель; если это не смена условий — сообщение идёт дальше как обычно
        if lifecycle.start_profile_change(user_id, text, now, send, explicit=False):
            return
    if request is None and looks_like_adjustment(text):
        prog = db.get_active_program(user_id)
        if prog and db.get_last_log(user_id, program_id=prog["id"]) is None:
            request = text
    if request is not None:
        _adjust_program(user_id, request, now, send, send_file)
        return

    # 5. Отчёт о тренировке
    if not text:
        send("Пришли отчёт текстом: что и с какими весами ты сделал.")
        return
    if not looks_like_report(text):
        # правила не поняли — пробуем модель (если смену условий модель уже разбирала выше, второй раз не спрашиваем)
        intent = None if lifecycle.looks_like_profile_change(text) else _llm_intent(user_id, text, now)
        if intent is not None:
            if intent.kind == "/adjust" and _has_workouts(user_id):
                # правило «без префикса — только до первой тренировки» действует и для догадки модели
                send(ADJUST_PREFIX_HINT.format(request=(intent.arg or text)[:120]))
                return
            _run_intent(user_id, intent, now, send, send_file)
            return
        send(REPORT_HINT)
        return
    # Защита от «накрутки»: отчёт не в тренировочный день нужно привязать к тренировке по расписанию
    is_correction = coach.is_correction(text)
    if not is_correction and not _looks_like_skip(text):
        options = coach.report_day_options(user_id, now)
        if options is not None:
            lifecycle.ask_report_day(user_id, text, options, now, send)
            return
    lifecycle.process_report(user_id, text, now, send, send_file)
