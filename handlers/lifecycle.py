"""
Сценарии «жизни» программы после составления: смена условий свободным текстом (с подтверждением), плановое
обновление, откат на прежнюю версию, исключённые упражнения и уточнение дня для отчёта, присланного не в тренировочный день.

Диалоги с вопросом «да/нет» живут в FSM-состояниях (PENDING_STATES); чужие сообщения в этих состояниях не блокируют
бота: команды и отчёты обрабатываются как обычно, а ожидание сбрасывается. Модуль не знает про VK: ответы уходят
через переданную функцию send(text, keyboard=None). С router.py связан лениво (импорт внутри функций), чтобы не было цикла.
"""

import datetime
import logging
import re
from typing import Any, Collection, Dict, List, Optional

from core import coach, generator, llm, progress, refresh, report_names
from core.ui import Color, Keyboard
from db import database as db
from handlers import changes, onboarding

log = logging.getLogger("trainer-bot.lifecycle")

PENDING_STATES = {"CONFIRM_CHANGE", "CLARIFY_CHANGE", "CONFIRM_REFRESH", "ASK_REPORT_DAY", "CLARIFY_REPORT_EXERCISE"}
PENDING_TTL = datetime.timedelta(hours=24)

CHANGE_PREFIX_RE = re.compile(r"^\s*(?:условия|смена\s+условий|поменялось|изменилось)\s*[:\-—]\s*(.*)$", re.I | re.S)
# Намёки на смену условий без префикса. Срабатывают только на короткие сообщения без «подходов×повторов»:
# окончательное решение принимает модель (not_change — и сообщение идёт дальше как обычно).
CHANGE_INTENT_RE = re.compile(
    r"сушк|сушит|подсуш|похуде|сбросить вес|набрал[аи]?\s+(?:нужн|массу|вес)|хочу\s+(?:набрат|набор|рельеф|смен|перейти)|"
    r"сменить\s+(?:цель|сплит)|поменять\s+(?:цель|сплит|дни)|\d\s*(?:раз|дн)\w*\s+в\s+недел|"
    r"теперь\s+(?:тренируюсь|могу|хожу|вешу|вес|буду)|начал[аи]?\s+(?:ходить|заниматься|играть|бегать|плавать)|"
    r"записал(?:ся|ась)\s+на|новый\s+спорт|появил(?:ась|ся|ось)\s+(?:тренировка|нагрузка|спорт)|вес\s+(?:теперь|стал)|"
    r"стал[аи]?\s+(?:весить|вешать)|бросил[аи]?\s+\w+|перестал[аи]?\s+(?:ходить|заниматься)"
)
SETS_REPS_RE = re.compile(r"\d+\s*[xх×*]\s*\d+")
REPORT_HINT_RE = re.compile(r"по плану|пропуст|пропущ|пропуск|исправлен|подход|повтор")

CHANGE_FAIL_TEXT = "⚠️ Не получилось разобрать изменения (сервис временно недоступен). Ничего не изменилось — попробуй ещё раз через минуту."
REBUILD_FAIL_TEXT = (
    "⚠️ Не получилось пересобрать программу (сервис временно недоступен). Программа осталась прежней, "
    "условия сохранены — пересобрать можно позже командой /refresh."
)
NO_REPORT_SLOT_TEXT = (
    "Сегодня по расписанию не тренировочный день, а все тренировки за эту неделю уже отчитаны, поэтому новый отчёт я не засчитаю: "
    "иначе веса росли бы быстрее, чем ты успеваешь восстанавливаться. Если ты поменял расписание — пришли /schedule."
)


# ======================================================================
# Вспомогательное
# ======================================================================

def _router():
    from handlers import router  # ленивый импорт: router импортирует этот модуль
    return router


def _yes_no_keyboard() -> Keyboard:
    color = Color
    return onboarding.build_keyboard([[("Да", color.POSITIVE), ("Нет", color.NEGATIVE)]])


def _refresh_keyboard() -> Keyboard:
    color = Color
    return onboarding.build_keyboard([[("Да, обновить", color.POSITIVE)], [("Позже", color.SECONDARY), ("Нет", color.NEGATIVE)]])


def refresh_offer_keyboard() -> Keyboard:
    """Клавиатура под предложение обновить программу (её же использует рассылка в main.py)."""
    return _refresh_keyboard()


def _stamp(now: datetime.datetime, **extra: Any) -> Dict[str, Any]:
    return {"_ts": now.isoformat(), **extra}


def _expired(draft: Dict[str, Any], now: datetime.datetime) -> bool:
    try:
        return now - datetime.datetime.fromisoformat(draft["_ts"]) > PENDING_TTL
    except (KeyError, TypeError, ValueError):
        return False


def looks_like_workout_report(text: str) -> bool:
    """Похоже на отчёт о тренировке (а не на ответ «да/нет» или уточнение)."""
    low = text.lower().replace("ё", "е")
    return bool(SETS_REPS_RE.search(low) or REPORT_HINT_RE.search(low) or len(re.findall(r"\d+", low)) >= 5)


def looks_like_profile_change(text: str) -> bool:
    low = text.lower().replace("ё", "е")
    if SETS_REPS_RE.search(low) or REPORT_HINT_RE.search(low) or len(re.findall(r"\d+", low)) > 4:
        return False
    return bool(CHANGE_INTENT_RE.search(low))


def extract_change(text: str) -> Optional[str]:
    """Текст после «Условия:» (пустая строка — префикс без текста); None — префикса нет."""
    m = CHANGE_PREFIX_RE.match(text or "")
    return m.group(1).strip() if m else None


def _restore_changes(raw: Dict[str, Any]) -> Dict[str, Any]:
    """JSON превращает числовые ключи в строки — возвращаем дням расписания их int-ключи."""
    result = dict(raw)
    sch = result.get("schedule")
    if isinstance(sch, dict):
        result["schedule"] = {
            "days": [int(d) for d in sch.get("days", [])],
            "minutes_by_day": {int(k): int(v) for k, v in (sch.get("minutes_by_day") or {}).items()},
        }
        if "ranges_by_day" in sch:   # ключ есть, даже пустой: «диапазонов нет» отличается от «не менялось»
            result["schedule"]["ranges_by_day"] = {
                int(k): (int(v[0]), int(v[1])) for k, v in (sch.get("ranges_by_day") or {}).items()
            }
    return result


# ======================================================================
# Пересборка программы (общая для смены условий, планового обновления и /refresh)
# ======================================================================

def run_rebuild(
    user_id: int, now: datetime.datetime, send, send_file, reason: str, kind: str,
    previous_goal: Optional[str] = None, explicit_lifts: Optional[Dict[str, float]] = None, intro: str = "",
) -> bool:
    router = _router()
    if not router._take_llm_slot(user_id, now.date().isoformat()):
        send(router.DAILY_LIMIT_TEXT)
        return False
    send("⏳ Пересобираю программу с учётом твоих результатов и условий — это займёт до минуты…")
    try:
        current = db.get_active_program(user_id)
        result = generator.rebuild_program(
            user_id, reason, kind=kind, today=now.date(), previous_goal=previous_goal, explicit_lifts=explicit_lifts)
        prog = result["program"]
        db.save_program(
            user_id, prog["title"], "ai_generated", prog["days"], overview=prog.get("overview"),
            parent_program_id=current["id"], change_reason=reason[:500],
        )
    except (llm.LLMError, ValueError) as exc:
        log.error("Пересборка программы пользователя %s не удалась: %s", user_id, exc)
        send(REBUILD_FAIL_TEXT)
        return False
    db.update_profile_fields(user_id, {"refresh_next_offer": None})  # отсчёт 8 недель пошёл заново (от создания версии)
    saved = db.get_active_program(user_id)
    parts = [f"{intro}✅ Программа обновлена!".strip(), result["message"]]
    if result["removed"] or result["added"]:
        change = []
        if result["removed"]:
            change.append("убрал: " + ", ".join(result["removed"][:8]))
        if result["added"]:
            change.append("добавил: " + ", ".join(result["added"][:8]))
        parts.append("🔁 Что поменялось — " + "; ".join(change) + ".")
    parts.append("Рабочие веса упражнений, которые остались, сохранены. Файл с программой — ниже. "
                 "Не понравилась новая версия — верни прежнюю командой /rollback.")
    send("\n\n".join(p for p in parts if p))
    router._deliver_doc(coach.program_document(saved), send_file, send, fallback_text=coach.format_program_for_view(saved))
    return True


# ======================================================================
# Смена условий свободным текстом
# ======================================================================

def start_profile_change(user_id: int, text: str, now: datetime.datetime, send, explicit: bool = True) -> bool:
    """
    Разбирает «что изменилось» и просит подтверждения. explicit=True — атлет прямо написал «Условия: ...» или /update;
    False — это догадка по формулировке: если модель решит, что это не смена условий, возвращаем False и сообщение
    обрабатывается дальше как обычно (например, как отчёт). Возвращает True, если сообщение обработано здесь.
    """
    router = _router()
    if db.get_user_profile(user_id) is None:
        if explicit:
            send("Сначала нужна анкета. Напиши /reset и ответь на вопросы.")
        return explicit
    if explicit and not text:
        send(changes.NOT_CHANGE_HINT)
        return True
    if not router._take_llm_slot(user_id, now.date().isoformat()):
        if explicit:
            send(router.DAILY_LIMIT_TEXT)
        return explicit
    if explicit:
        send("⏳ Разбираю, что изменилось…")
    try:
        result = changes.parse_changes(user_id, text)
    except (llm.LLMError, ValueError) as exc:
        log.error("Разбор смены условий пользователя %s не удался: %s", user_id, exc)
        if explicit:
            send(CHANGE_FAIL_TEXT)
        return explicit
    if result["status"] == "not_change":
        if explicit:
            send(changes.NOT_CHANGE_HINT)
        return explicit
    if result["status"] == "unclear":
        db.set_fsm(user_id, "CLARIFY_CHANGE", _stamp(now, text=text[:changes.MAX_CHANGE_CHARS]))
        send(result["message"])
        return True
    _ask_confirmation(user_id, text, result["changes"], now, send)
    return True


def _ask_confirmation(user_id: int, text: str, ch: Dict[str, Any], now: datetime.datetime, send) -> None:
    profile = db.get_user_profile(user_id) or {}
    lines = changes.describe_changes(ch, profile)
    has_program = db.get_active_program(user_id) is not None
    if changes.needs_rebuild(ch) and has_program:
        note = ("После подтверждения я пересоберу программу под новые условия: базовые движения и твои рабочие веса сохраню, "
                "остальное подстрою (прежнюю версию можно вернуть — /rollback).")
    elif changes.needs_rebuild(ch):
        note = "Программы пока нет — как только мы её составим (/generate), эти изменения будут учтены."
    else:
        note = "Программу менять не нужно — обновлю только данные профиля."
    db.set_fsm(user_id, "CONFIRM_CHANGE", _stamp(now, text=text[:changes.MAX_CHANGE_CHARS], changes=ch))
    send(
        "Понял так:\n" + "\n".join(f"• {line}" for line in lines) + f"\n\n{note}\n\n"
        "Всё верно? Ответь «да» или «нет» — или поправь одним сообщением, что понял не так.",
        _yes_no_keyboard(),
    )


def _commit_change(user_id: int, draft: Dict[str, Any], now: datetime.datetime, send, send_file) -> None:
    ch = _restore_changes(draft.get("changes") or {})
    profile = db.get_user_profile(user_id) or {}
    lines = changes.describe_changes(ch, profile)
    has_program = db.get_active_program(user_id) is not None
    db.set_fsm(user_id, "ACTIVE", {})
    previous_goal = changes.apply_changes(user_id, ch)
    if not (changes.needs_rebuild(ch) and has_program):
        extra = "" if has_program else "\nПрограммы пока нет — напиши /generate, и я составлю её уже с учётом этого."
        send("✅ Записал.\n" + "\n".join(f"• {line}" for line in lines) + extra)
        return
    run_rebuild(
        user_id, now, send, send_file, changes.rebuild_reason(lines, draft.get("text", "")), "change",
        previous_goal=previous_goal, explicit_lifts=ch.get("base_lifts"),
    )


def _handle_change_state(user_id: int, text: str, user: Dict[str, Any], now: datetime.datetime, send, send_file) -> bool:
    state, draft = user["fsm_state"], user["fsm_draft"]
    if state == "CONFIRM_CHANGE":
        if changes.is_yes(text):
            _commit_change(user_id, draft, now, send, send_file)
            return True
        if changes.is_no(text):
            db.set_fsm(user_id, "ACTIVE", {})
            send("Ок, ничего не менял. Если что-то изменится — напиши «Условия: ...».")
            return True
    elif changes.is_no(text):  # CLARIFY_CHANGE: «нет»/«отмена»
        db.set_fsm(user_id, "ACTIVE", {})
        send("Ок, ничего не менял.")
        return True
    if looks_like_workout_report(text) and not changes.is_yes(text):
        db.set_fsm(user_id, "ACTIVE", {})
        return False  # это отчёт, а не ответ на вопрос — обработаем как обычно
    # Уточнение: разбираем исходный текст вместе с поправкой
    router = _router()
    combined = f"{draft.get('text', '')[:400]}\nУточнение атлета: {text[:300]}"
    if not router._take_llm_slot(user_id, now.date().isoformat()):
        send(router.DAILY_LIMIT_TEXT)
        return True
    try:
        result = changes.parse_changes(user_id, combined)
    except (llm.LLMError, ValueError) as exc:
        log.error("Уточнение смены условий пользователя %s не разобрано: %s", user_id, exc)
        send(CHANGE_FAIL_TEXT)
        return True
    if result["status"] == "not_change":
        send("Не понял поправку. Ответь «да», если всё верно, «нет», чтобы отменить, или опиши изменение иначе.")
    elif result["status"] == "unclear":
        db.set_fsm(user_id, "CLARIFY_CHANGE", _stamp(now, text=combined[:changes.MAX_CHANGE_CHARS]))
        send(result["message"])
    else:
        _ask_confirmation(user_id, combined, result["changes"], now, send)
    return True


# ======================================================================
# Плановое обновление программы и откат
# ======================================================================

def start_refresh(user_id: int, now: datetime.datetime, send) -> None:
    """/refresh: атлет сам просит обновить программу — объясняем, что будет, и ждём «да»."""
    if db.get_active_program(user_id) is None or db.get_user_profile(user_id) is None:
        send(coach.NO_PROGRAM_TEXT)
        return
    db.set_fsm(user_id, "CONFIRM_REFRESH", _stamp(now))
    send(refresh.offer_text(None), _refresh_keyboard())


def _handle_refresh_state(user_id: int, text: str, user: Dict[str, Any], now: datetime.datetime, send, send_file) -> bool:
    low = text.lower().strip()
    if changes.is_yes(text) or re.match(r"^(?:да,?\s*)?(?:обнов\w*|давай|го)\W*$", low):
        db.set_fsm(user_id, "ACTIVE", {})
        prog = db.get_active_program(user_id)
        weeks = max(0, (now.date() - datetime.date.fromisoformat(str(prog["created_at"])[:10])).days // 7) if prog else 0
        reason = (f"Плановое обновление: текущая версия программы ведётся {weeks} нед. Нужна свежая нагрузка для разнообразия "
                  "и продолжения прогресса; условия атлета не менялись.")
        run_rebuild(user_id, now, send, send_file, reason, "refresh")
        return True
    if re.match(r"^(?:позже|потом|не сейчас|напомни\w*)\W*$", low):
        db.set_fsm(user_id, "ACTIVE", {})
        refresh.snooze(user_id, now.date(), refresh.SNOOZE_LATER_DAYS)
        send(f"Хорошо, напомню {refresh.remind_phrase()}. Если захочешь раньше — команда /refresh.")
        return True
    if changes.is_no(text):
        db.set_fsm(user_id, "ACTIVE", {})
        refresh.snooze(user_id, now.date(), refresh.SNOOZE_DECLINED_DAYS)
        send("Ок, не буду предлагать ближайший месяц. Когда понадобится — команда /refresh.")
        return True
    db.set_fsm(user_id, "ACTIVE", {})
    return False  # другое сообщение (отчёт, «Условия: ...», команда): ожидание снято, обрабатываем как обычно


def cmd_rollback(user_id: int, confirmed: bool, now: datetime.datetime, send, send_file) -> None:
    router = _router()
    current = db.get_active_program(user_id)
    parent = db.get_program(current["parent_program_id"]) if current and current.get("parent_program_id") else None
    if not parent:
        send("Откатывать нечего: у текущей программы нет предыдущей версии.")
        return
    if not confirmed:
        send(f"Вернуть прежнюю версию программы «{parent['title']}»? Текущая версия станет неактивной, а рабочие веса, "
             "накопленные с момента обновления, я перенесу. Если уверен — напиши «/rollback да».")
        return
    now_weights = progress.current_weights(current)
    # вес второго варианта (бицепс/трицепс чередуются по неделям) тоже накоплен — переносим и его
    for day in current["days"]:
        for ex in day["exercises"]:
            if ex.get("alt_exercise_id") and ex.get("alt_target_weight"):
                now_weights.setdefault(ex["alt_exercise_id"], float(ex["alt_target_weight"]))
    carried = {
        ex["id"]: now_weights[db.exercise_key(ex.get("exercise_id"), ex["exercise_name"])]
        for day in parent["days"] for ex in day["exercises"]
        if db.exercise_key(ex.get("exercise_id"), ex["exercise_name"]) in now_weights
    }
    if db.rollback_program(user_id, carried) is None:
        send("Откатывать нечего: у текущей программы нет предыдущей версии.")
        return
    refresh.snooze(user_id, now.date(), refresh.SNOOZE_DECLINED_DAYS)
    saved = db.get_active_program(user_id)
    send(f"↩️ Вернул прежнюю версию программы «{saved['title']}». Рабочие веса переносились: то, что выросло после обновления, сохранено. "
         "Файл с программой — ниже.")
    router._deliver_doc(coach.program_document(saved), send_file, send, fallback_text=coach.format_program_for_view(saved))


# ======================================================================
# Исключённые упражнения
# ======================================================================

def cmd_exclusions(user_id: int, now: datetime.datetime, send) -> None:
    items = db.get_exclusions(user_id, now.date().isoformat())
    if not items:
        send("Исключённых упражнений нет. Если что-то делать нельзя или не хочется, напиши, например: "
             "«Правка: убери жим стоя, болит плечо» — я заменю упражнение и больше не буду его ставить.")
        return
    lines = []
    for i, item in enumerate(items, start=1):
        reason = f" — {item['reason']}" if item.get("reason") else ""
        until = f" (до {item['expires_on']})" if item.get("expires_on") else ""
        lines.append(f"{i}. {item['exercise_name']}{reason}{until}")
    send("🚫 Упражнения, которые я не ставлю в программу:\n" + "\n".join(lines) +
         "\n\nВернуть упражнение: /include и номер, например «/include 1».")


def cmd_include(user_id: int, arg: str, now: datetime.datetime, send) -> None:
    items = db.get_exclusions(user_id, now.date().isoformat())
    if not arg.strip().isdigit() or not 1 <= int(arg) <= len(items):
        send("Напиши номер упражнения из списка /exclusions, например «/include 1».")
        return
    item = items[int(arg) - 1]
    db.remove_exclusion(user_id, item["id"])
    send(f"Вернул «{item['exercise_name']}»: оно снова может появляться в программе (при следующей пересборке или правке).")


# ======================================================================
# Отчёт не в тренировочный день: уточняем, за какой день
# ======================================================================

def ask_report_day(user_id: int, text: str, options: List[datetime.date], now: datetime.datetime, send) -> None:
    """Сегодня не день по расписанию: просим привязать отчёт к тренировке. Без этого «накрутить» веса можно было бы ежедневно."""
    if not options:
        send(NO_REPORT_SLOT_TEXT)
        return
    db.set_fsm(user_id, "ASK_REPORT_DAY", _stamp(now, report=text))
    send(_ask_day_text(now, options), _day_keyboard(options))


def _ask_day_text(now: datetime.datetime, options: List[datetime.date]) -> str:
    return (
        f"📅 Сегодня ({coach.format_slot(now.date())}) по расписанию не тренировочный день, поэтому уточню: за какую тренировку этот отчёт? "
        "Выбери день из списка (если тренировался вне расписания — день, который она заменяет). "
        "Отчёт я сохранил и обработаю сразу после ответа."
    )


def _day_keyboard(options: List[datetime.date]) -> Keyboard:
    color = Color
    rows = [[(coach.format_slot(d), color.PRIMARY)] for d in options]
    rows.append([("Отмена", color.NEGATIVE)])
    return onboarding.build_keyboard(rows)


def ask_report_exercise(
    user_id: int, text: str, report_date: Optional[datetime.date], questions: List[Dict[str, Any]], now: datetime.datetime,
    send, answers: Optional[List[str]] = None,
) -> None:
    """Слово из отчёта подходит к нескольким упражнениям дня: спрашиваем, какое имелось в виду (отчёт сохранён до ответа)."""
    answers = answers or []
    db.set_fsm(user_id, "CLARIFY_REPORT_EXERCISE", _stamp(
        now, report=text, report_date=report_date.isoformat() if report_date else None, questions=questions, answers=answers,
    ))
    send(*_exercise_question(questions[len(answers)], len(answers) + 1, len(questions)))


def _exercise_question(q: Dict[str, Any], number: int, total: int):
    options = q["options"]
    lines = "\n".join(f"{i}. {name}" for i, name in enumerate(options, start=1))
    progress = f" ({number} из {total})" if total > 1 else ""
    text = (
        f"❓ Уточни{progress}: «{q['text']}» в отчёте — это какое упражнение?\n{lines}\n\n"
        "Выбери кнопкой или напиши номер. Отчёт я сохранил и обработаю сразу после ответа; «Отмена» — не принимать отчёт."
    )
    rows = [[(f"{i}. {report_names.short_label(name, 34)}", Color.PRIMARY)] for i, name in enumerate(options, start=1)]
    rows.append([("Отмена", Color.NEGATIVE)])
    return text, onboarding.build_keyboard(rows)


def _handle_report_exercise_state(user_id: int, text: str, user: Dict[str, Any], now: datetime.datetime, send, send_file) -> bool:
    draft = user["fsm_draft"]
    questions, answers = draft.get("questions") or [], list(draft.get("answers") or [])
    if changes.is_no(text) or text.strip().lower() in ("отмена", "cancel"):
        db.set_fsm(user_id, "ACTIVE", {})
        send("Ок, отчёт не принят. Пришли его снова, когда будешь готов.")
        return True
    if len(answers) >= len(questions):   # состояние повреждено: не держим человека в вопросе без ответа
        db.set_fsm(user_id, "ACTIVE", {})
        return False
    q = questions[len(answers)]
    picked = report_names.pick_option(text, q["options"])
    if picked is None:
        question, keyboard = _exercise_question(q, len(answers) + 1, len(questions))
        send("Не понял, какое именно.\n\n" + question, keyboard)
        return True
    answers.append(q["options"][picked])
    report_date = datetime.date.fromisoformat(draft["report_date"]) if draft.get("report_date") else None
    if len(answers) < len(questions):
        ask_report_exercise(user_id, draft.get("report", ""), report_date, questions, now, send, answers)
        return True
    db.set_fsm(user_id, "ACTIVE", {})
    process_report(user_id, report_names.apply_choices(draft.get("report", ""), questions, answers), now, send, send_file,
                   report_date=report_date, check_names=False)
    return True


def process_report(
    user_id: int, text: str, now: datetime.datetime, send, send_file, report_date: Optional[datetime.date] = None,
    check_names: bool = True,
) -> None:
    """Принимает отчёт (учёт лимита обращений к модели, ответ и Word-файл с планом)."""
    router = _router()
    if check_names:
        questions = coach.report_name_questions(user_id, text, now, report_date)
        if questions:   # до обращения к модели: лимит не тратим, а упражнение не угадываем
            ask_report_exercise(user_id, text, report_date, questions, now, send)
            return
    if not router._take_llm_slot(user_id, now.date().isoformat()):
        send(router.DAILY_LIMIT_TEXT)
        return
    docs_out: list = []
    try:
        reply = coach.process_workout_report(user_id, text, now, doc_out=docs_out, report_date=report_date)
    except coach.DayClarificationNeeded as exc:  # страховка: отчёт «проскочил» без вопроса о дне
        ask_report_day(user_id, text, exc.options, now, send)
        return
    send(router.clean_markdown(reply))
    for doc in docs_out:
        router._deliver_doc(doc, send_file, send)


def _handle_report_day_state(user_id: int, text: str, user: Dict[str, Any], now: datetime.datetime, send, send_file) -> bool:
    report = user["fsm_draft"].get("report", "")
    options = coach.report_day_options(user_id, now)
    if changes.is_no(text):
        db.set_fsm(user_id, "ACTIVE", {})
        send("Ок, отчёт не принят. Пришлёшь его снова, когда определишься с днём.")
        return True
    if options is None:  # расписание успели изменить — теперь день тренировочный, никаких уточнений не нужно
        db.set_fsm(user_id, "ACTIVE", {})
        process_report(user_id, report, now, send, send_file)
        return True
    day = coach.parse_report_day(text, options, now)
    if day is None:
        if not options:
            db.set_fsm(user_id, "ACTIVE", {})
            send(NO_REPORT_SLOT_TEXT)
        else:
            send("Не понял, за какой день. Выбери кнопкой или напиши день недели / дату, например «Пн 12.10». «Отмена» — не принимать отчёт.",
                 _day_keyboard(options))
        return True
    db.set_fsm(user_id, "ACTIVE", {})
    process_report(user_id, report, now, send, send_file, report_date=day)
    return True


# ======================================================================
# Точка входа для роутера
# ======================================================================

def handle_pending(user_id: int, text: str, user: Dict[str, Any], now: datetime.datetime, send, send_file=None) -> bool:
    """
    Сообщение в состоянии ожидания ответа. True — обработано здесь. False — ожидание снято, а сообщение надо
    обработать как обычно (команда, отчёт, устаревший вопрос); после этого роутер перечитывает пользователя.
    """
    if _expired(user["fsm_draft"], now) or text.startswith("/"):
        db.set_fsm(user_id, "ACTIVE", {})
        return False
    state = user["fsm_state"]
    if state in ("CONFIRM_CHANGE", "CLARIFY_CHANGE"):
        return _handle_change_state(user_id, text, user, now, send, send_file)
    if state == "CONFIRM_REFRESH":
        return _handle_refresh_state(user_id, text, user, now, send, send_file)
    if state == "ASK_REPORT_DAY":
        return _handle_report_day_state(user_id, text, user, now, send, send_file)
    if state == "CLARIFY_REPORT_EXERCISE":
        return _handle_report_exercise_state(user_id, text, user, now, send, send_file)
    db.set_fsm(user_id, "ACTIVE", {})
    return False


# ======================================================================
# Тренировка без отчёта: утром спрашиваем, где отчёт, к вечеру считаем пропуском и присылаем план на следующую
# ======================================================================

def send_missed_checks(now: datetime.datetime, send, users: Optional[Collection[int]] = None) -> int:
    """Утром: если вчера была тренировка по расписанию, а отчёта нет, спрашивает, где отчёт. send(user_id, text)."""
    today, sent = now.date().isoformat(), 0
    for user_id in db.get_reminder_users():
        if users is not None and user_id not in users:
            continue
        try:
            text = coach.missed_check_text(user_id, now)
            if text and db.claim_reminder(user_id, today, "missed_check"):
                send(user_id, text)
                sent += 1
        except Exception:
            log.exception("Не удалось спросить про отчёт у пользователя %s", user_id)
    return sent


def resolve_missed_workouts(now: datetime.datetime, send, send_file, users: Optional[Collection[int]] = None) -> int:
    """
    Вечером: тренировки без отчёта и без ответа считаются пропущенными, атлету уходит план на следующую.
    send(user_id, text), send_file(user_id, filename, data). Вызывать до вечерних напоминаний: они берут день из цикла.
    """
    router, sent = _router(), 0
    for user_id in db.get_reminder_users():
        if users is not None and user_id not in users:
            continue
        try:
            docs_out: list = []
            text = coach.auto_skip_unreported(user_id, now, docs_out)
            if not text:
                continue
            send(user_id, router.clean_markdown(text))
            for doc in docs_out:
                router._deliver_doc(
                    doc, lambda filename, data, uid=user_id: send_file(uid, filename, data),
                    lambda msg, uid=user_id: send(uid, msg))
            sent += 1
        except Exception:
            log.exception("Не удалось разобрать пропущенную тренировку пользователя %s", user_id)
    return sent
