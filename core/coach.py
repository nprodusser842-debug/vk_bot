"""
Обработка отчёта о тренировке: определяет день программы, спрашивает у модели вердикт и новые веса,
проверяет их и записывает в БД одной транзакцией. VK здесь не используется — модуль легко тестируется.
"""

import datetime
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from core import balance, docs, exercises_db, llm, technique, weights
from core.prompt import COACH_SYSTEM_PROMPT, build_coach_user_message, format_weights_constraint
from db import database as db

log = logging.getLogger("trainer-bot.coach")

CORRECTION_PREFIX = "исправление:"
MAX_REPORT_CHARS = 3500
MAX_WEIGHT_JUMP_KG = 5.0       # защита от «галлюцинаций» модели: за раз вес растёт не больше чем на это
MAX_WEIGHT_KG = 600.0
HISTORY_LOGS = 3
HISTORY_ITEM_CHARS = 700

DAY_NAMES_RU = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]

NO_PROGRAM_TEXT = (
    "У тебя пока нет активной программы.\n"
    "• Напиши /generate — я составлю программу под твой профиль.\n"
    "• Или пришли свою программу одним сообщением (упражнения, подходы, веса)."
)
LLM_FAIL_TEXT = "⚠️ Не получилось получить ответ тренера (сервис временно недоступен). Отчёт не потерян — отправь его ещё раз через минуту."


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower().replace("ё", "е")).strip()


def _needs_weight(ex: Dict[str, Any]) -> bool:
    """True, если упражнение по библиотеке выполняется с оборудованием (то есть «0 кг» значит «вес ещё не подобран»)."""
    lib = exercises_db.EXERCISES_BY_ID.get(ex.get("exercise_id") or "")
    return bool(lib and set(lib["equipment"]) - {"bodyweight"})


def fmt_weight(w: float, needs_weight: bool = False) -> str:
    if w:
        return f"{w:g} кг"
    return "вес подбери сам" if needs_weight else "свой вес"


def exercise_cells(ex: Dict[str, Any], weight: Optional[float] = None) -> Tuple[str, str, str, str, str]:
    """Упражнение как набор ячеек: (название, вес, подходы×повторы, отдых, RIR)."""
    w = ex["target_weight"] if weight is None else weight
    rest = ex.get("rest_seconds") or 90
    rest_txt = f"{rest // 60} мин" if rest >= 120 and rest % 60 == 0 else f"{rest} с"
    rir = 2 if ex.get("rir") is None else ex["rir"]
    return ex["exercise_name"], fmt_weight(w, _needs_weight(ex)), f"{ex['sets']}×{ex['reps']}", rest_txt, str(rir)


def fmt_exercise_line(ex: Dict[str, Any], weight: Optional[float] = None) -> str:
    name, w, sets_reps, rest, rir = exercise_cells(ex, weight)
    line = f"{name} | {w} | {sets_reps} | отдых {rest} | RIR {rir}"
    url = technique.video_url_for(ex)
    return f"{line} | ▶️ {url}" if url else line


def doc_rows(exercises: List[Dict[str, Any]], weights: Optional[Dict[int, float]] = None) -> List[Tuple[Any, ...]]:
    """Строки таблицы Word: если для упражнения есть видео техники, название становится гиперссылкой."""
    rows = []
    for ex in exercises:
        cells = exercise_cells(ex, (weights or {}).get(ex["id"]))
        url = technique.video_url_for(ex)
        rows.append(((cells[0], url), *cells[1:]) if url else cells)
    return rows


PLAN_IN_FILE_HINT = "📎 План на следующую тренировку — в файле ниже."
DOC_FOOTER = ("Для гантелей вес указан на одну гантель. Техника упражнений — команда /technique в чате с тренером. "
              "Подробности и отчёты — там же.")


def program_intro(prog: Dict[str, Any]) -> List[Tuple[str, List[str]]]:
    """Вводные блоки Word-файла: обзор программы («почему такая») и охват мышц за неделю."""
    intro: List[Tuple[str, List[str]]] = []
    if prog.get("overview"):
        intro.append(("Обзор программы", [p.strip() for p in prog["overview"].split("\n") if p.strip()]))
    lines = balance.report_lines(prog)
    if lines:
        intro.append(("Охват мышц за неделю", lines))
    return intro


def program_document(prog: Dict[str, Any]) -> Dict[str, Any]:
    """Данные для Word-файла со всей программой (см. core.docs.build_docx)."""
    return {
        "filename": f"{docs.safe_filename(prog['title'], 'Программа')}.docx",
        "title": prog["title"],
        "sections": [(d["day_name"], doc_rows(d["exercises"])) for d in prog["days"]],
        "footer": DOC_FOOTER,
        "intro": program_intro(prog),
    }


def program_review_text(prog: Dict[str, Any]) -> str:
    """Обзор программы для сообщения: объяснение от тренера + реальный охват мышц, посчитанный кодом."""
    parts = []
    if prog.get("overview"):
        parts.append(f"📌 Почему такая программа\n{prog['overview']}")
    lines = balance.report_lines(prog)
    if lines:
        parts.append("📊 Охват мышц за неделю\n" + "\n".join(f"• {line}" for line in lines))
    return "\n\n".join(parts)


def format_program_for_view(prog: Optional[Dict[str, Any]]) -> str:
    if not prog:
        return NO_PROGRAM_TEXT
    lines = [f"📄 Программа: {prog['title']}"]
    for day in prog["days"]:
        lines.append(f"\n— {day['day_name']} —")
        for i, ex in enumerate(day["exercises"], start=1):
            lines.append(f"{i}. {fmt_exercise_line(ex)}")
    return "\n".join(lines)


def _program_text_for_model(prog: Dict[str, Any], weights_override: Optional[Dict[int, float]] = None) -> str:
    lines = []
    for day in prog["days"]:
        lines.append(f"{day['day_name']}:")
        for ex in day["exercises"]:
            w = ex["target_weight"]
            if weights_override and ex["id"] in weights_override:
                w = weights_override[ex["id"]]
            lines.append(f"  - {ex['exercise_name']}: вес {w:g} кг, {ex['sets']}×{ex['reps']}, RIR {2 if ex.get('rir') is None else ex['rir']}")
    return "\n".join(lines)


def _history_for_model(user_id: int, program_id: int, skip_log_id: Optional[int] = None) -> str:
    items = []
    for log_row in db.get_recent_logs(user_id, limit=HISTORY_LOGS + 1, program_id=program_id):
        if skip_log_id is not None and log_row["id"] == skip_log_id:
            continue
        reply = (log_row["coach_reply"] or "")[:HISTORY_ITEM_CHARS]
        report = (log_row["user_report"] or "")[:HISTORY_ITEM_CHARS]
        items.append(f"Дата: {log_row['workout_date']}, день: {log_row['day_name']}\nОтчёт: {report}\nОтвет тренера: {reply}")
        if len(items) >= HISTORY_LOGS:
            break
    return "\n\n".join(items)


def expected_day_name(prog: Dict[str, Any], last_log: Optional[Dict[str, Any]]) -> str:
    """Следующий по циклу день: после последнего отчёта по программе; без отчётов — первый день."""
    names = [d["day_name"] for d in prog["days"]]
    if last_log and last_log.get("day_name") in names:
        return names[(names.index(last_log["day_name"]) + 1) % len(names)]
    return names[0]


def _find_day(prog: Dict[str, Any], name: Optional[str]) -> Optional[Dict[str, Any]]:
    if not name:
        return None
    target = _norm(name)
    for day in prog["days"]:
        if _norm(day["day_name"]) == target:
            return day
    for day in prog["days"]:  # мягкое совпадение: «день 1» внутри «День 1 (Full Body A)»
        dn = _norm(day["day_name"])
        if target in dn or dn in target:
            return day
    return None


def _coerce_weight(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        w = float(value)
    elif isinstance(value, str):
        m = re.search(r"\d+(?:[.,]\d+)?", value)
        if not m:
            return None
        w = float(m.group(0).replace(",", "."))
    else:
        return None
    if w != w or w < 0 or w > MAX_WEIGHT_KG:
        return None
    return round(w * 2) / 2  # кратно 0.5 кг


def _match_updates(
    day: Dict[str, Any],
    raw_updates: Any,
    weights_now: Dict[int, float],
    weights_range: Optional[Dict[str, Any]] = None,
) -> Dict[int, float]:
    """Сопоставляет обновления модели с упражнениями дня и отбрасывает неправдоподобные значения."""
    if not isinstance(raw_updates, list):
        return {}
    by_name = {_norm(ex["exercise_name"]): ex for ex in day["exercises"]}
    updates: Dict[int, float] = {}
    for item in raw_updates:
        if not isinstance(item, dict):
            continue
        ex = by_name.get(_norm(str(item.get("exercise_name", ""))))
        new_w = _coerce_weight(item.get("new_weight"))
        if ex is None or new_w is None:
            continue
        old_w = weights_now.get(ex["id"], ex["target_weight"])
        if new_w == 0 and old_w > 0:
            log.warning("Модель обнулила вес %s (был %s) — игнорирую", ex["exercise_name"], old_w)
            continue
        if old_w > 0 and new_w > old_w + MAX_WEIGHT_JUMP_KG:
            log.warning("Слишком большой скачок веса %s: %s -> %s, ограничиваю", ex["exercise_name"], old_w, new_w)
            new_w = old_w + MAX_WEIGHT_JUMP_KG
        fitted = weights.fit_progression(ex, new_w, old_w, weights_range)
        if fitted != new_w:
            log.info("Вес %s подогнан под оборудование атлета: %s -> %s", ex["exercise_name"], new_w, fitted)
        updates[ex["id"]] = fitted
    return updates


def _spread_to_other_days(prog: Dict[str, Any], day: Dict[str, Any], updates: Dict[int, float]) -> Dict[int, float]:
    """Одно и то же упражнение в разных днях ведётся сквозным весом: побеждает последний результат."""
    new_by_name = {_norm(ex["exercise_name"]): updates[ex["id"]] for ex in day["exercises"] if ex["id"] in updates}
    result = dict(updates)
    for other in prog["days"]:
        if other is day:
            continue
        for ex in other["exercises"]:
            key = _norm(ex["exercise_name"])
            if key in new_by_name:
                result[ex["id"]] = new_by_name[key]
    return result


def _day_by_name(prog: Dict[str, Any], name: str) -> Dict[str, Any]:
    return next(d for d in prog["days"] if d["day_name"] == name)


def _plan_text(title: str, day: Dict[str, Any], weights: Dict[int, float]) -> str:
    lines = [f"{i}. {fmt_exercise_line(ex, weights.get(ex['id']))}" for i, ex in enumerate(day["exercises"], start=1)]
    return f"📋 {title} — {day['day_name']}:\n" + "\n".join(lines)


def _plan_document(title: str, day: Dict[str, Any], weights: Dict[int, float]) -> Dict[str, Any]:
    return {
        "filename": f"{docs.safe_filename(day['day_name'], 'plan')}.docx",
        "title": f"{title} — {day['day_name']}",
        "sections": [(day["day_name"], doc_rows(day["exercises"], weights))],
        "footer": DOC_FOOTER,
        # если Word-файл не удастся отправить, план уйдёт текстом — иначе атлет останется без плана
        "fallback_text": _plan_text(title, day, weights),
    }


def process_workout_report(
    user_id: int,
    text: str,
    now: datetime.datetime,
    doc_out: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """
    Возвращает текст ответа атлету. now — «сейчас» в часовом поясе бота.
    Если передан список doc_out, в него добавляется описание Word-файла с планом (только при успешном ответе).
    """
    text = (text or "").strip()
    if not text:
        return "Пришли отчёт текстом: что и с какими весами ты сделал."
    if len(text) > MAX_REPORT_CHARS:
        return f"Отчёт слишком длинный (больше {MAX_REPORT_CHARS} символов). Сократи его и отправь ещё раз."

    prog = db.get_active_program(user_id)
    if not prog:
        return NO_PROGRAM_TEXT

    today = now.date().isoformat()
    is_correction = _norm(text).startswith(CORRECTION_PREFIX)
    report_text = text
    previous_log: Optional[Dict[str, Any]] = None
    weights_override: Optional[Dict[int, float]] = None

    if is_correction:
        previous_log = db.get_last_log(user_id, program_id=prog["id"])
        if previous_log is None:
            return "Исправлять пока нечего: принятых отчётов нет. Просто пришли отчёт."
        report_text = text[len(CORRECTION_PREFIX):].strip() or text
        weights_override = previous_log["weights_before"] or None
        last_two = db.get_recent_logs(user_id, limit=2, program_id=prog["id"])
        prior = last_two[1] if len(last_two) > 1 else None
        expected = expected_day_name(prog, prior)
    else:
        if db.has_submitted_on(user_id, today):
            return ("Отчёт за сегодня уже принят. Если нужно что-то поправить, напиши сообщение, "
                    "которое начинается с «Исправление:», например: «Исправление: присед был 95, а не 90».")
        expected = expected_day_name(prog, db.get_last_log(user_id, program_id=prog["id"]))

    date_line = f"[Дата отправки отчёта: {today}, {DAY_NAMES_RU[now.weekday()]}]"
    history = _history_for_model(user_id, prog["id"], skip_log_id=previous_log["id"] if previous_log else None)
    profile = db.get_user_profile(user_id)
    weights_constraint = None
    if profile:
        weights_constraint = format_weights_constraint(profile, db.get_user_equipment(user_id))

    messages = [
        {"role": "system", "content": COACH_SYSTEM_PROMPT},
        {"role": "user", "content": build_coach_user_message(
            program_text=_program_text_for_model(prog, weights_override),
            expected_day=expected,
            report_text=report_text,
            date_line=date_line,
            history_text=history or None,
            previous_report=previous_log["user_report"] if previous_log else None,
            weights_constraint=weights_constraint,
        )},
    ]

    try:
        result = llm.chat_json(messages, temperature=0.2, max_tokens=2500)
    except llm.LLMError as exc:
        log.error("Ошибка модели при разборе отчёта: %s", exc)
        return LLM_FAIL_TEXT

    status = str(result.get("status", "")).strip().lower()
    message = str(result.get("message") or "").strip()

    if status in ("incomplete", "need_day"):
        return message or "Уточни, пожалуйста, за какой день отчёт и по каким упражнениям."
    if status == "skipped":
        # Пропуск тренировки: ничего не записываем, цикл дней не сдвигается, веса прежние
        current = {ex["id"]: ex["target_weight"] for d in prog["days"] for ex in d["exercises"]}
        upcoming = _day_by_name(prog, expected)
        message = message or "Принято, пропуск без упрёков. Главное — вернуться в режим."
        if doc_out is not None:
            doc_out.append(_plan_document("Ближайшая тренировка", upcoming, current))
            return f"{message}\n\n{PLAN_IN_FILE_HINT}"
        return f"{message}\n\n{_plan_text('Ближайшая тренировка', upcoming, current)}"
    if status != "ok":
        log.error("Неожиданный status от модели: %r", status)
        return LLM_FAIL_TEXT

    day = _find_day(prog, result.get("day_name"))
    if day is None:
        names = ", ".join(d["day_name"] for d in prog["days"])
        return f"Не смог понять, за какой день отчёт. Напиши название дня: {names}."

    weights_now = {ex["id"]: ex["target_weight"] for d in prog["days"] for ex in d["exercises"]}
    # «до отчёта»: при исправлении — снимок исходного отчёта, иначе текущие веса программы
    weights_before = {**weights_now, **(weights_override or {})} if is_correction else weights_now

    # лимит скачка считаем от веса ДО отчёта
    updates = _spread_to_other_days(
        prog, day,
        _match_updates(day, result.get("updates"), weights_before, profile.get("weights_range") if profile else None),
    )
    weights_final = {**weights_before, **updates}

    next_day = _day_by_name(prog, expected_day_name(prog, {"day_name": day["day_name"]}))
    # План следующей тренировки — только в Word-файле; в тексте он нужен лишь если файл отправить некому (doc_out нет)
    if doc_out is not None:
        reply = f"{message}\n\n{PLAN_IN_FILE_HINT}"
    else:
        reply = f"{message}\n\n{_plan_text('План на следующую тренировку', next_day, weights_final)}"

    saved = db.apply_report(
        user_id=user_id,
        program_id=prog["id"],
        date_str=today,
        day_name=day["day_name"],
        report=report_text,
        reply=reply,
        updates=updates,
        weights_before=weights_before,
        replace_log_id=previous_log["id"] if previous_log else None,
    )
    if not saved:
        return "Отчёт за сегодня уже принят. Для правок начни сообщение со слова «Исправление:»."
    if doc_out is not None:
        doc_out.append(_plan_document("План на следующую тренировку", next_day, weights_final))
    return reply
