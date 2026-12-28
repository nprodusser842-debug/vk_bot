"""
Обработка отчёта о тренировке: определяет день программы, спрашивает у модели вердикт и новые веса,
проверяет их и записывает в БД одной транзакцией. VK здесь не используется — модуль легко тестируется.
"""

import datetime
import logging
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from core import balance, docs, exercises_db, llm, locations, progress, report_names, technique, variants, weights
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
WEEKDAY_SHORT_RU = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]

NO_PROGRAM_TEXT = (
    "У тебя пока нет активной программы.\n"
    "• Напиши /generate — я составлю программу под твой профиль.\n"
    "• Или пришли свою программу одним сообщением (упражнения, подходы, веса)."
)
LLM_FAIL_TEXT = "⚠️ Не получилось получить ответ тренера (сервис временно недоступен). Отчёт не потерян — отправь его ещё раз через минуту."
LLM_OWNER_SIDE_TEXT = (
    "⚠️ Тренер сейчас недоступен: сбой на нашей стороне, не по твоей вине. "
    "Отчёт не потерян — отправь его ещё раз позже, когда сервис заработает."
)


def is_correction(text: str) -> bool:
    return _norm(text).startswith(CORRECTION_PREFIX)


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


def exercise_cells(
    ex: Dict[str, Any], weight: Optional[float] = None, both_variants: bool = False
) -> Tuple[str, str, str, str, str]:
    """
    Упражнение как набор ячеек: (название, вес, подходы×повторы, отдых, RIR).
    both_variants — для показа всей программы: у упражнения с чередованием в названии оба варианта через дробь.
    """
    w = ex["target_weight"] if weight is None else weight
    name = (variants.both_variants_name(ex) if both_variants else None) or ex["exercise_name"]
    rest = ex.get("rest_seconds") or 90
    rest_txt = f"{rest // 60} мин" if rest >= 120 and rest % 60 == 0 else f"{rest} с"
    rir = 2 if ex.get("rir") is None else ex["rir"]
    return name, fmt_weight(w, _needs_weight(ex)), f"{ex['sets']}×{ex['reps']}", rest_txt, str(rir)


def fmt_exercise_line(ex: Dict[str, Any], weight: Optional[float] = None, both_variants: bool = False) -> str:
    name, w, sets_reps, rest, rir = exercise_cells(ex, weight, both_variants)
    line = f"{name} | {w} | {sets_reps} | отдых {rest} | RIR {rir}"
    url = technique.video_url_for(ex)
    return f"{line} | ▶️ {url}" if url else line


def doc_rows(
    exercises: List[Dict[str, Any]], weights: Optional[Dict[int, float]] = None, both_variants: bool = False
) -> List[Tuple[Any, ...]]:
    """Строки таблицы Word: если для упражнения есть видео техники, название становится гиперссылкой."""
    rows = []
    for ex in exercises:
        cells = exercise_cells(ex, (weights or {}).get(ex["id"]), both_variants)
        url = technique.video_url_for(ex)
        rows.append(((cells[0], url), *cells[1:]) if url else cells)
    return rows


PLAN_IN_FILE_HINT = "📎 План на следующую тренировку — в файле ниже."
DOC_FOOTER = ("Для гантелей вес указан на одну гантель. Техника упражнений — команда /technique в чате с тренером. "
              "Подробности и отчёты — там же.")


VARIANTS_FOOTER = (" Упражнения с двумя вариантами через дробь (прямой гриф / Z-гриф, прямая / канатная рукоять) "
                   "чередуются по неделям: вариант на текущую неделю указан рядом, вес у каждого варианта свой.")


def _has_variants(prog: Dict[str, Any]) -> bool:
    return any(ex.get("alt_exercise_id") for d in prog["days"] for ex in d["exercises"])


def program_intro(prog: Dict[str, Any]) -> List[Tuple[str, List[str]]]:
    """Вводные блоки Word-файла: обзор программы («почему такая») и охват мышц за неделю."""
    intro: List[Tuple[str, List[str]]] = []
    if prog.get("overview"):
        intro.append(("Обзор программы", [p.strip() for p in prog["overview"].split("\n") if p.strip()]))
    lines = balance.report_lines(prog)
    if lines:
        intro.append(("Охват мышц за неделю", lines))
    return intro


def day_title(day: Dict[str, Any], emoji: bool = True) -> str:
    """Название дня; у смешанной программы с местом: «День 2 · 🌳 Улица» (в Word — без эмодзи)."""
    place = locations.label(locations.day_location_of(day), emoji=emoji)
    return f"{day['day_name']} · {place}" if place else day["day_name"]


def program_document(prog: Dict[str, Any]) -> Dict[str, Any]:
    """Данные для Word-файла со всей программой (см. core.docs.build_docx)."""
    return {
        "filename": f"{docs.safe_filename(prog['title'], 'Программа')}.docx",
        "title": prog["title"],
        "sections": [(day_title(d, emoji=False), doc_rows(d["exercises"], both_variants=True)) for d in prog["days"]],
        "footer": DOC_FOOTER + (VARIANTS_FOOTER if _has_variants(prog) else ""),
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
        lines.append(f"\n— {day_title(day)} —")
        for i, ex in enumerate(day["exercises"], start=1):
            lines.append(f"{i}. {fmt_exercise_line(ex, both_variants=True)}")
    if _has_variants(prog):
        lines.append("\n" + VARIANTS_FOOTER.strip())
    return "\n".join(lines)


def _program_text_for_model(prog: Dict[str, Any], weights_override: Optional[Dict[int, float]] = None) -> str:
    lines = []
    for day in prog["days"]:
        place = locations.label(locations.day_location_of(day), emoji=False)
        lines.append(f"{day['day_name']}{f' (место: {place})' if place else ''}:")
        for ex in day["exercises"]:
            w = ex["target_weight"]
            if weights_override and ex["id"] in weights_override:
                w = weights_override[ex["id"]]
            lines.append(f"  - {ex['exercise_name']}: вес {w:g} кг, {ex['sets']}×{ex['reps']}, RIR {2 if ex.get('rir') is None else ex['rir']}")
    return "\n".join(lines)


def _history_for_model(user_id: int, program_id: Optional[int], skip_log_id: Optional[int] = None) -> str:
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


def _is_true(value: Any) -> bool:
    return value is True or (isinstance(value, str) and value.strip().lower() in ("true", "да", "yes", "1"))


def _missed_note(name: str, outcome: str, weight: float) -> str:
    if outcome == "drop":
        return (f"⚖️ «{name}»: норма не выполнена второй раз подряд — снижаю вес до {weight:g} кг, чтобы цель была реальной. "
                "Выполни его по плану, дальше будем расти.")
    return f"⚖️ «{name}»: норма не выполнена — вес остаётся {weight:g} кг, без прибавки. Выполни его в следующий раз."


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


BEGINNER_HINT_MARKER = "Если вес не идёт"
BEGINNER_HINT = (
    "💡 " + BEGINNER_HINT_MARKER + " — это нормально, особенно в начале. Возьми вес полегче (на 5–10%), закрой все повторы "
    "чисто и с запасом в 2 повтора, и только потом повышай. Техника и стабильность важнее цифры на штанге."
)
MAX_PLATEAU_OFFERS = 2   # сколько упражнений с застоем разбираем в одном ответе


def is_beginner(profile: Optional[Dict[str, Any]]) -> bool:
    """Новичок — как и в промптах: нет данных об опыте считаем новичком (безопаснее)."""
    return ((profile or {}).get("training_exp") or "beginner") == "beginner"


def _ex_points(history: Optional[Dict[str, List[Dict[str, Any]]]], ex: Dict[str, Any]) -> List[Dict[str, Any]]:
    return (history or {}).get(db.exercise_key(ex.get("exercise_id"), ex["exercise_name"]), [])


def _with_baselines(
    history: Dict[str, List[Dict[str, Any]]],
    prog: Dict[str, Any],
    last_log: Optional[Dict[str, Any]],
) -> Dict[str, List[Dict[str, Any]]]:
    """
    В истории весов записан только вес ПОСЛЕ каждого отчёта, поэтому после первого отчёта не видно, поднялся ли вес.
    Если в истории упражнения одна точка и она от последнего отчёта по этой программе, добавляем перед ней
    вес до отчёта из снимка weights_before.
    """
    if not last_log:
        return history
    day = next((d for d in prog["days"] if d["day_name"] == last_log.get("day_name")), None)
    if day is None:
        return history
    before = last_log.get("weights_before") or {}
    result = dict(history)
    for ex in day["exercises"]:
        key = db.exercise_key(ex.get("exercise_id"), ex["exercise_name"])
        points = history.get(key, [])
        base = before.get(ex["id"])
        if len(points) == 1 and points[0].get("log_id") == last_log["id"] and base and base > 0:
            result[key] = [{**points[0], "weight": base, "log_id": None, "missed": False}] + points
    return result


def progress_notes(
    prog: Dict[str, Any],
    history: Optional[Dict[str, List[Dict[str, Any]]]],
    beginner: bool,
) -> str:
    """Подсказки модели по упражнениям программы: застой, большой вес, повышение уже было в прошлый раз."""
    lines: List[str] = []
    seen = set()
    for day in prog["days"]:
        for ex in day["exercises"]:
            key = db.exercise_key(ex.get("exercise_id"), ex["exercise_name"])
            if key in seen or ex["target_weight"] <= 0:
                continue
            seen.add(key)
            points = _ex_points(history, ex)
            heavy = weights.is_heavy_weight(ex["target_weight"], weights.exercise_kind(ex))
            raised = progress.raised_last_time(points)
            if progress.in_plateau(points):
                lines.append(
                    f"- {ex['exercise_name']}: ЗАСТОЙ — вес не растёт {progress.flat_streak(points)} отчётов подряд. "
                    "Повышай вес максимум на минимальный шаг; предложение заменить упражнение бот добавит сам, "
                    "в message его не пиши."
                )
            elif (beginner or heavy) and raised:
                lines.append(
                    f"- {ex['exercise_name']}: вес повышали в прошлый раз — сейчас оставь прежним (повышаем не чаще раза в 2 тренировки)."
                )
            elif heavy:
                lines.append(f"- {ex['exercise_name']}: большой вес — повышай только на минимальный доступный шаг.")
    return "\n".join(lines)


def plateau_offer_text(names_and_streaks: List[Tuple[str, int]]) -> str:
    """Предложение сменить упражнение, в котором вес долго не растёт."""
    parts = []
    for name, streak in names_and_streaks[:MAX_PLATEAU_OFFERS]:
        parts.append(
            f"🔁 «{name}»: вес не растёт уже {streak} тренировок подряд — это плато, оно бывает у всех. "
            f"Чтобы его пробить, замени упражнение на 4–6 недель близким вариантом на те же мышцы: напиши «Правка: замени {name}». "
            f"Потом его можно вернуть: «Правка: верни {name}» — вес подберу от твоего последнего результата. "
            "Шаг прибавки для него я уже уменьшил."
        )
    return "\n".join(parts)


def report_hints(
    day: Dict[str, Any],
    weights_before: Dict[int, float],
    weights_final: Dict[int, float],
    history: Optional[Dict[str, List[Dict[str, Any]]]],
    beginner: bool,
    last_reply: Optional[str],
) -> str:
    """Дополнения к ответу тренера, которые считает код: смена упражнения при плато и подсказка новичку."""
    offers: List[Tuple[str, int]] = []
    held = False
    for ex in day["exercises"]:
        old_w, new_w = weights_before.get(ex["id"], ex["target_weight"]), weights_final.get(ex["id"], ex["target_weight"])
        if old_w <= 0:
            continue
        points = _ex_points(history, ex)
        if new_w <= old_w:
            held = True
            if progress.plateau_offer_due(points):
                offers.append((ex["exercise_name"], progress.flat_streak(points) + 1))
    parts = []
    if offers:
        parts.append(plateau_offer_text(offers))
    if beginner and held and BEGINNER_HINT_MARKER not in (last_reply or ""):
        parts.append(BEGINNER_HINT)
    return "\n\n".join(parts)


def _match_updates(
    day: Dict[str, Any],
    raw_updates: Any,
    weights_now: Dict[int, float],
    weights_range: Optional[Dict[str, Any]] = None,
    history: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    beginner: bool = False,
    notes: Optional[List[str]] = None,
    missed_ids: Optional[set] = None,
) -> Dict[int, float]:
    """
    Сопоставляет обновления модели с упражнениями дня и отбрасывает неправдоподобные значения.
    Прогрессия смягчается кодом: для новичков, на больших весах и при застое (см. weights.limit_progression).
    Недобор нормы (missed): первый раз вес без прибавки, повторно — снижение до фактического (weights.missed_progression);
    id таких упражнений попадают в missed_ids, а пояснения для атлета — в notes.
    """
    if not isinstance(raw_updates, list):
        return {}
    by_name = {_norm(ex["exercise_name"]): ex for ex in day["exercises"]}
    updates: Dict[int, float] = {}
    for item in raw_updates:
        if not isinstance(item, dict):
            continue
        raw_name = str(item.get("exercise_name", ""))
        # модель обязана писать название «как в программе», но может сократить («Жим лёжа»): тогда ищем упражнение дня по смыслу
        ex = by_name.get(_norm(raw_name)) or report_names.resolve_in_day(raw_name, day["exercises"])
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
        points = _ex_points(history, ex)
        if _is_true(item.get("missed")) and old_w > 0:
            new_w, outcome = weights.missed_progression(
                ex, new_w, old_w, _coerce_weight(item.get("actual_weight")),
                bool(points and points[-1].get("missed")), weights_range,
            )
            if missed_ids is not None:
                missed_ids.add(ex["id"])
            if notes is not None:
                notes.append(_missed_note(ex["exercise_name"], outcome, new_w))
        limited = weights.limit_progression(
            ex, new_w, old_w, weights_range, beginner=beginner,
            plateau=progress.in_plateau(points), raised_last_time=progress.raised_last_time(points),
        )
        if limited != new_w:
            log.info("Прогрессия %s смягчена: %s -> %s", ex["exercise_name"], new_w, limited)
            new_w = limited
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
    return f"📋 {title} — {day_title(day)}:\n" + "\n".join(lines)


def _plan_document(title: str, day: Dict[str, Any], weights: Dict[int, float]) -> Dict[str, Any]:
    return {
        "filename": f"{docs.safe_filename(day['day_name'], 'plan')}.docx",
        "title": f"{title} — {day_title(day, emoji=False)}",
        "sections": [(day_title(day, emoji=False), doc_rows(day["exercises"], weights))],
        "footer": DOC_FOOTER,
        # если Word-файл не удастся отправить, план уйдёт текстом — иначе атлет останется без плана
        "fallback_text": _plan_text(title, day, weights),
    }


def next_workout_date(user_id: int, today: datetime.date, include_today: Optional[bool] = None) -> datetime.date:
    """
    Дата ближайшей тренировки по расписанию. Сегодня считается, если это тренировочный день и отчёта за него ещё нет
    (include_today можно задать явно); без расписания — следующий день.
    """
    days = set((db.get_user_profile(user_id) or {}).get("training_days") or [])
    if include_today is None:
        include_today = today.weekday() in days and not _slot_closed(user_id, today)
    if not days:
        return today if include_today else today + datetime.timedelta(days=1)
    for offset in range(0 if include_today else 1, 8):
        candidate = today + datetime.timedelta(days=offset)
        if candidate.weekday() in days:
            return candidate
    return today + datetime.timedelta(days=1)


def next_workout_document(user_id: int, prog: Dict[str, Any], today: Optional[datetime.date] = None) -> Dict[str, Any]:
    """
    Ближайшая тренировка по циклу (следующий день после последнего отчёта) с текущими рабочими весами.
    today — сегодняшняя дата: если ближайшая тренировка уже в новой неделе программы, в плане вариант новой недели.
    """
    when = next_workout_date(user_id, today) if today is not None else None
    day = _day_by_name(prog, cycle_day_name(user_id, prog, when))
    current = {ex["id"]: ex["target_weight"] for ex in day["exercises"]}
    if when is not None:
        day, current = variants.plan_view(prog, day, current, when)
    return _plan_document("Ближайшая тренировка", day, current)


_WEEKDAY_NOM = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
_WEEKDAY_ACC = ["в понедельник", "во вторник", "в среду", "в четверг", "в пятницу", "в субботу", "в воскресенье"]
_MONTHS_GEN = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря"]


def _date_ru(day: datetime.date) -> str:
    return f"{day.day} {_MONTHS_GEN[day.month - 1]}"


def next_workout_note(user_id: int, today: datetime.date, day_arg: str) -> str:
    """
    Пояснение перед ближайшей тренировкой, когда спросили про конкретный день («план на завтра»): есть ли тренировка
    именно в этот день. Пустая строка — день не называли.
    """
    if day_arg not in ("today", "tomorrow"):
        return ""
    target = today if day_arg == "today" else today + datetime.timedelta(days=1)
    when = next_workout_date(user_id, today)
    if when == target:
        word = "Сегодня" if day_arg == "today" else "Завтра"
        return f"{word} тренировка: {_WEEKDAY_NOM[when.weekday()]}, {_date_ru(when)}."
    delta = (when - today).days
    if delta == 0:
        ahead = f"сегодня, {_date_ru(when)}"
    elif delta == 1:
        ahead = f"завтра, {_date_ru(when)}"
    elif delta == 2:
        ahead = f"послезавтра, {_date_ru(when)}"
    else:
        ahead = f"{_WEEKDAY_ACC[when.weekday()]}, {_date_ru(when)}"
    first = "Завтра отдых." if day_arg == "tomorrow" else "Сегодня тренировки нет."
    return f"{first} Ближайшая тренировка — {ahead}."


def cycle_day_name(
    user_id: int, prog: Dict[str, Any], when: Optional[datetime.date] = None, cycle: Optional[Dict[str, Any]] = None,
) -> str:
    """
    День программы на тренировку даты when. Цикл уже идёт (есть отчёт или пропуск) — следующий день после него.
    Цикл ещё не начался (новая программа без отчётов и пропусков) — день по дате: день №i программы соответствует
    i-му дню расписания (так программа и составляется), поэтому если ближайшая тренировка в пятницу, а расписание
    Пн/Ср/Пт, это день 3, а не первый. Нет даты или расписания, либо число дней программы не совпадает с ним —
    как раньше, первый день. cycle можно передать, если он уже получен (иначе берётся последний отчёт/пропуск).
    """
    if cycle is None:
        cycle = db.get_cycle_log(user_id, prog)
    names = [d["day_name"] for d in prog["days"]]
    if cycle is None and when is not None:
        schedule = sorted((db.get_user_profile(user_id) or {}).get("training_days") or [])
        if len(schedule) == len(names) and when.weekday() in schedule:
            return names[schedule.index(when.weekday())]
    return expected_day_name(prog, cycle)


REPORT_BACK_DAYS = 6    # отчёт «за прошедшую тренировку» принимаем не дальше чем на столько дней назад
REPORT_AHEAD_DAYS = 2   # и за тренировку, которую атлет сделал раньше срока, — не дальше чем на столько вперёд


def report_day_options(user_id: int, now: datetime.datetime) -> Optional[List[datetime.date]]:
    """
    Защита от «накрутки» отчётов. Если сегодня день по расписанию (или расписания нет), уточнять нечего: None.
    Если сегодня НЕ тренировочный день, отчёт нужно привязать к одному из дней расписания: возвращаем даты слотов
    (за последние дни и ближайшие вперёд), по которым отчёта ещё нет. Пустой список — принимать нечего:
    все тренировки недели по расписанию уже отчитаны.
    """
    profile = db.get_user_profile(user_id)
    days = set((profile or {}).get("training_days") or [])
    today = now.date()
    if not days or today.weekday() in days:
        return None
    floor = db.first_program_date(user_id)  # до появления первой программы тренироваться по ней было нельзя
    options = []
    for offset in range(-REPORT_BACK_DAYS, REPORT_AHEAD_DAYS + 1):
        day = today + datetime.timedelta(days=offset)
        if day == today or day.weekday() not in days:
            continue
        if floor and day.isoformat() < floor:
            continue
        if db.has_submitted_on(user_id, day.isoformat()):
            continue
        options.append(day)
    return options


def report_name_questions(
    user_id: int, text: str, now: datetime.datetime, report_date: Optional[datetime.date] = None,
) -> List[Dict[str, Any]]:
    """
    Неоднозначные названия в отчёте: слово подходит к нескольким упражнениям ожидаемого дня («жим» при жиме лёжа и жиме гантелей).
    Пустой список — всё понятно. Вопросы задаёт lifecycle до обращения к модели.
    """
    prog = db.get_active_program(user_id)
    text = (text or "").strip()
    if not prog or not text:
        return []
    report_text = text
    if is_correction(text):
        previous_log = db.get_last_log(user_id, program_id=prog["id"])
        if previous_log is None:
            return []
        report_text = text[len(CORRECTION_PREFIX):].strip() or text
        last_two = db.get_recent_logs(user_id, limit=2, program_id=prog["id"])
        expected = cycle_day_name(user_id, prog, _log_date(previous_log), last_two[1] if len(last_two) > 1 else None)
    else:
        if db.has_submitted_on(user_id, (report_date or now.date()).isoformat()):
            return []   # отчёт за сегодня уже есть: ответ «уже принят» важнее уточнений
        expected = cycle_day_name(user_id, prog, report_date or now.date())
    day = next((d for d in prog["days"] if d["day_name"] == expected), None)
    if day is None:
        return []
    return report_names.find_ambiguities(report_text, day["exercises"], offset=text.find(report_text))


class DayClarificationNeeded(Exception):
    """Отчёт принят моделью как выполненная тренировка, но прислан не в тренировочный день и не привязан к дню расписания."""

    def __init__(self, options: List[datetime.date]):
        super().__init__("report day clarification needed")
        self.options = options


def format_slot(day: datetime.date) -> str:
    """«Пн 12.10» — так день показывается на кнопках и в вопросе."""
    return f"{WEEKDAY_SHORT_RU[day.weekday()]} {day.strftime('%d.%m')}"


def parse_report_day(text: str, options: List[datetime.date], now: datetime.datetime) -> Optional[datetime.date]:
    """Дата слота из ответа атлета: «Пн 12.10», «пн», «понедельник», «12.10», «вчера», «позавчера». None — не понял."""
    low = _norm(text)
    today = now.date()
    if not low:
        return None
    by_offset = {"вчера": -1, "позавчера": -2, "завтра": 1}
    for word, offset in by_offset.items():
        if re.search(rf"\b{word}\b", low):
            day = today + datetime.timedelta(days=offset)
            return day if day in options else None
    m = re.search(r"\b(\d{1,2})[.\-/](\d{1,2})\b", low)
    if m:
        for day in options:
            if (day.day, day.month) == (int(m.group(1)), int(m.group(2))):
                return day
        return None
    matches = [day for day in options if _weekday_matches(low, day.weekday())]
    if len(matches) == 1:
        return matches[0]
    return None  # ничего не названо или названо неоднозначно (два одинаковых дня недели в окне)


_WEEKDAY_WORDS = [r"пн|поне\w*", r"вт|втор\w*", r"ср|сред\w*", r"чт|четв\w*", r"пт|пятн\w*", r"сб|субб\w*", r"вс|воскр\w*"]


def _weekday_matches(low: str, weekday: int) -> bool:
    return bool(re.search(rf"(?<![а-я])(?:{_WEEKDAY_WORDS[weekday]})(?![а-я])", low))


def _is_open_slot_today(user_id: int, now: datetime.datetime, report_date: Optional[datetime.date]) -> bool:
    """
    Остаётся ли сегодняшняя тренировка впереди: сегодня тренировочный день, а отчёт сейчас не за него и за него не отправлен.
    Нужно, чтобы понять дату следующей тренировки (сегодня или позже) при отчёте о прошлой тренировке.
    """
    today = now.date()
    if report_date is None or report_date == today:
        return False   # отчёт за сегодняшнюю тренировку: следующая будет позже
    days = set((db.get_user_profile(user_id) or {}).get("training_days") or [])
    return today.weekday() in days and not _slot_closed(user_id, today)


def _slot_closed(user_id: int, day: datetime.date) -> bool:
    """По тренировке этого дня уже есть отчёт или записан пропуск."""
    return db.has_submitted_on(user_id, day.isoformat()) or db.has_skipped_on(user_id, day.isoformat())


# ======================================================================
# Пропуск тренировки: пропущенный день считается пройденным, на ближайшую тренировку приходит следующий день программы
# ======================================================================

MISSED_LOOKBACK_DAYS = 3    # разбираем неотчитанные тренировки только за последние дни: старые уже не вернуть


def _log_date(log_row: Optional[Dict[str, Any]]) -> Optional[datetime.date]:
    try:
        return datetime.date.fromisoformat(str((log_row or {}).get("workout_date") or "")[:10])
    except ValueError:
        return None


def unresolved_slots(user_id: int, today: datetime.date, cycle_log: Optional[Dict[str, Any]]) -> List[datetime.date]:
    """
    Прошедшие (строго до today) тренировки по расписанию, по которым нет ни отчёта, ни пропуска, — только после
    последнего отчёта/пропуска (раньше разбираться поздно: цикл уже ушёл вперёд). Без расписания — пусто.
    """
    days = set((db.get_user_profile(user_id) or {}).get("training_days") or [])
    if not days:
        return []
    last = _log_date(cycle_log)
    if last is None:   # отчётов ещё не было: считаем от дня после появления первой программы
        try:
            last = datetime.date.fromisoformat(db.first_program_date(user_id) or "")
        except ValueError:
            return []
    day = max(last + datetime.timedelta(days=1), today - datetime.timedelta(days=MISSED_LOOKBACK_DAYS))
    result = []
    while day < today:
        if day.weekday() in days and not _slot_closed(user_id, day):
            result.append(day)
        day += datetime.timedelta(days=1)
    return result


def _register_skips(
    user_id: int, prog: Dict[str, Any], slots: List[datetime.date], cycle: Optional[Dict[str, Any]], today: datetime.date,
) -> Tuple[List[str], Dict[str, Any]]:
    """Записывает пропуски по слотам по порядку; возвращает названия пропущенных дней и состояние цикла после них."""
    names = []
    for slot in slots:
        day_name = cycle_day_name(user_id, prog, slot, cycle)
        db.add_skip(user_id, prog["id"], slot.isoformat(), day_name, today.isoformat())
        cycle = {"day_name": day_name, "workout_date": slot.isoformat(), "skipped": True}
        names.append(day_title(_day_by_name(prog, day_name), emoji=False))
    return names, cycle


def _skip_reply(
    user_id: int, prog: Dict[str, Any], now: datetime.datetime, lead: str, skipped: List[str],
    doc_out: Optional[List[Dict[str, Any]]],
) -> str:
    """
    Ответ после пропуска: следующий день программы на ближайшую тренировку по расписанию с ТЕКУЩИМИ весами —
    прогрессии после пропуска нет. План уходит Word-файлом (doc_out), а без него — текстом.
    """
    cycle = db.get_cycle_log(user_id, prog)
    when = next_workout_date(user_id, now.date())   # сегодня — только если сегодняшняя тренировка ещё впереди
    upcoming = _day_by_name(prog, cycle_day_name(user_id, prog, when, cycle))
    current = {ex["id"]: ex["target_weight"] for d in prog["days"] for ex in d["exercises"]}
    upcoming, current = variants.plan_view(prog, upcoming, current, when)
    if len(skipped) == 1:
        head = f"🔁 Тренировку «{skipped[0]}» засчитываю как пропущенную — программа идёт дальше."
    elif skipped:
        head = f"🔁 Тренировки {', '.join(f'«{n}»' for n in skipped)} засчитываю как пропущенные — программа идёт дальше."
    else:
        head = "🔁 Программа идёт дальше."
    note = (f"{head} Следующая тренировка по расписанию — {format_slot(when)}: {day_title(upcoming, emoji=False)}. "
            "Веса в плане прежние: после пропуска ничего не повышаю.")
    message = f"{lead}\n\n{note}" if lead else note
    if doc_out is not None:
        doc_out.append(_plan_document("План на следующую тренировку", upcoming, current))
        return f"{message}\n\n{PLAN_IN_FILE_HINT}"
    return f"{message}\n\n{_plan_text('План на следующую тренировку', upcoming, current)}"


def explicit_skip(
    user_id: int, prog: Dict[str, Any], message: str, now: datetime.datetime, doc_out: Optional[List[Dict[str, Any]]],
) -> str:
    """
    Атлет сам написал, что пропустил тренировку. Пропущенной считается неотчитанная тренировка, о которой бот ещё
    не знает: прошедшая (если их несколько — все), иначе сегодняшняя (в тренировочный день). Если пропускать нечего
    (всё уже учтено), пропуск не записывается, но план на ближайшую тренировку всё равно приходит.
    """
    today = now.date()
    slots = unresolved_slots(user_id, today, db.get_cycle_log(user_id, prog))
    if not slots:
        days = set((db.get_user_profile(user_id) or {}).get("training_days") or [])
        if (not days or today.weekday() in days) and not _slot_closed(user_id, today) \
                and not db.has_skip_recorded_on(user_id, today.isoformat()):
            slots = [today]
    names, _ = _register_skips(user_id, prog, slots, db.get_cycle_log(user_id, prog), today)
    return _skip_reply(user_id, prog, now, message, names, doc_out)


def missed_check_text(user_id: int, now: datetime.datetime) -> Optional[str]:
    """Утренний вопрос, если вчера была тренировка по расписанию, а отчёта нет (вдруг просто не скинул). None — спрашивать не о чем."""
    prog = db.get_active_program(user_id)
    if not prog:
        return None
    today = now.date()
    cycle = db.get_cycle_log(user_id, prog)
    slots = unresolved_slots(user_id, today, cycle)
    yesterday = today - datetime.timedelta(days=1)
    if yesterday not in slots:
        return None
    what = (f" ({day_title(_day_by_name(prog, cycle_day_name(user_id, prog, slots[0], cycle)), emoji=False)})"
            if len(slots) == 1 else "")
    return (f"❓ Вчера ({format_slot(yesterday)}) по расписанию была тренировка{what}, а отчёта нет. "
            "Если ты тренировался — пришли отчёт, вдруг просто забыл его скинуть. Если пропустил — так и напиши. "
            "Если до вечера ответа не будет, посчитаю тренировку пропущенной и пришлю план на следующую.")


def auto_skip_unreported(user_id: int, now: datetime.datetime, doc_out: Optional[List[Dict[str, Any]]]) -> Optional[str]:
    """Конец дня: прошедшие тренировки без отчёта и без ответа считаются пропущенными; возвращает текст с планом или None."""
    prog = db.get_active_program(user_id)
    if not prog:
        return None
    today = now.date()
    cycle = db.get_cycle_log(user_id, prog)
    slots = unresolved_slots(user_id, today, cycle)
    if not slots:
        return None
    names, _ = _register_skips(user_id, prog, slots, cycle, today)
    when = ", ".join(format_slot(d) for d in slots)
    return _skip_reply(user_id, prog, now, f"📭 За {when} отчёта так и нет — считаю тренировку пропущенной. Бывает, главное вернуться в режим.", names, doc_out)


@dataclass
class _ReportPlan:
    """К чему относится отчёт: новый или исправление, какую тренировку по циклу ждём и что было принято раньше."""
    user_id: int
    prog: Dict[str, Any]
    now: datetime.datetime
    report_date: Optional[datetime.date]
    today: str                                   # дата тренировки, к которой относится отчёт (ISO)
    is_correction: bool
    report_text: str                             # без слова «Исправление:»
    previous_log: Optional[Dict[str, Any]]       # исправляемый отчёт
    weights_override: Optional[Dict[int, float]]
    expected: str                                # название дня, который ждём по циклу


@dataclass
class _ReportInputs:
    """Что собрано для запроса к модели и снова нужно при разборе её ответа."""
    messages: List[Dict[str, str]]
    profile: Optional[Dict[str, Any]]
    beginner: bool
    weight_history: Dict[Any, Any]
    last_logs: List[Dict[str, Any]]


@dataclass
class _ScoredReport:
    """Итог подсчёта весов по ответу модели."""
    updates: Dict[int, float]
    missed_ids: set
    weights_before: Dict[int, float]
    weights_final: Dict[int, float]
    message: str                                 # ответ модели + пометки о пропущенном и подсказки кода


def _check_report_text(text: str) -> Optional[str]:
    """Пустой или слишком длинный отчёт: готовый ответ атлету, иначе None."""
    if not text:
        return "Пришли отчёт текстом: что и с какими весами ты сделал."
    if len(text) > MAX_REPORT_CHARS:
        return f"Отчёт слишком длинный (больше {MAX_REPORT_CHARS} символов). Сократи его и отправь ещё раз."
    return None


def _plan_report(
    user_id: int, prog: Dict[str, Any], text: str, now: datetime.datetime, report_date: Optional[datetime.date],
) -> "_ReportPlan | str":
    """Новый отчёт или исправление, и какой день ждём. Строка вместо плана — готовый ответ атлету (нечего исправлять и т. п.)."""
    today = (report_date or now.date()).isoformat()
    corrected = is_correction(text)
    report_text = text
    previous_log: Optional[Dict[str, Any]] = None
    weights_override: Optional[Dict[int, float]] = None

    if corrected:
        previous_log = db.get_last_log(user_id, program_id=prog["id"])
        if previous_log is None:
            return "Исправлять пока нечего: принятых отчётов нет. Просто пришли отчёт."
        report_text = text[len(CORRECTION_PREFIX):].strip() or text
        weights_override = previous_log["weights_before"] or None
        last_two = db.get_recent_logs(user_id, limit=2, program_id=prog["id"])
        prior = last_two[1] if len(last_two) > 1 else None
        expected = cycle_day_name(user_id, prog, _log_date(previous_log), prior)
    else:
        if db.has_submitted_on(user_id, today):
            return ("Отчёт за сегодня уже принят. Если нужно что-то поправить, напиши сообщение, "
                    "которое начинается с «Исправление:», например: «Исправление: присед был 95, а не 90».")
        expected = cycle_day_name(user_id, prog, report_date or now.date())
    return _ReportPlan(user_id, prog, now, report_date, today, corrected, report_text, previous_log, weights_override, expected)


def _build_coach_request(plan: _ReportPlan) -> _ReportInputs:
    """Собирает сообщения для модели: программа, отчёт, история, ограничения по весам, подсказки по прогрессии."""
    user_id, prog, now, report_date, previous_log = plan.user_id, plan.prog, plan.now, plan.report_date, plan.previous_log
    date_line = f"[Дата отправки отчёта: {now.date().isoformat()}, {DAY_NAMES_RU[now.weekday()]}]"
    if report_date and report_date != now.date():
        date_line += f"\n[Атлет отнёс отчёт к тренировке {plan.today} ({DAY_NAMES_RU[report_date.weekday()]}) по расписанию]"
    # у новой версии программы своих отчётов ещё нет — берём историю атлета целиком, а не пустоту
    history = _history_for_model(
        user_id, None if prog.get("parent_program_id") else prog["id"],
        skip_log_id=previous_log["id"] if previous_log else None,
    )
    profile = db.get_user_profile(user_id)
    weights_constraint = None
    if profile:
        weights_constraint = format_weights_constraint(profile, db.get_user_equipment(user_id))
    beginner = is_beginner(profile)
    # История весов нужна для мягкой прогрессии (застой, повышение в прошлый раз); при исправлении
    # точки исправляемого отчёта не считаем — иначе повышение «из-за него» заблокирует само себя
    weight_history = db.get_weight_history(user_id)
    if previous_log:
        weight_history = {
            k: [p for p in pts if p.get("log_id") != previous_log["id"]] for k, pts in weight_history.items()
        }
    last_logs = db.get_recent_logs(user_id, limit=2, program_id=prog["id"])
    weight_history = _with_baselines(weight_history, prog, last_logs[0] if last_logs else None)

    messages = [
        {"role": "system", "content": COACH_SYSTEM_PROMPT},
        {"role": "user", "content": build_coach_user_message(
            program_text=_program_text_for_model(prog, plan.weights_override),
            expected_day=plan.expected,
            report_text=plan.report_text,
            date_line=date_line,
            history_text=history or None,
            previous_report=previous_log["user_report"] if previous_log else None,
            weights_constraint=weights_constraint,
            athlete_level="новичок" if beginner else None,
            progress_notes=progress_notes(prog, weight_history, beginner) or None,
        )},
    ]
    return _ReportInputs(messages, profile, beginner, weight_history, last_logs)


def _score_report(
    plan: _ReportPlan, inputs: _ReportInputs, day: Dict[str, Any], result: Dict[str, Any], message: str,
) -> _ScoredReport:
    """Новые веса по ответу модели (с проверками и лимитом скачка) и подсказки, которые дописывает код, а не модель."""
    prog, previous_log = plan.prog, plan.previous_log
    weights_now = {ex["id"]: ex["target_weight"] for d in prog["days"] for ex in d["exercises"]}
    # «до отчёта»: при исправлении — снимок исходного отчёта, иначе текущие веса программы
    weights_before = {**weights_now, **(plan.weights_override or {})} if plan.is_correction else weights_now

    # лимит скачка считаем от веса ДО отчёта
    miss_notes: List[str] = []
    missed_ids: set = set()
    updates = _spread_to_other_days(
        prog, day,
        _match_updates(
            day, result.get("updates"), weights_before, inputs.profile.get("weights_range") if inputs.profile else None,
            history=inputs.weight_history, beginner=inputs.beginner, notes=miss_notes, missed_ids=missed_ids,
        ),
    )
    weights_final = {**weights_before, **updates}
    # код дописывает то, что не должно зависеть от настроения модели: смена упражнения при плато и подсказка новичку
    last_reply = next((l["coach_reply"] for l in inputs.last_logs if not previous_log or l["id"] != previous_log["id"]), None)
    hints = report_hints(day, weights_before, weights_final, inputs.weight_history, inputs.beginner, last_reply)
    if miss_notes:
        message = f"{message}\n\n" + "\n".join(miss_notes)
    if hints:
        message = f"{message}\n\n{hints}"
    return _ScoredReport(updates, missed_ids, weights_before, weights_final, message)


def _save_report(
    plan: _ReportPlan, day: Dict[str, Any], scored: _ScoredReport, doc_out: Optional[List[Dict[str, Any]]],
) -> str:
    """План следующей тренировки, запись отчёта в БД одной транзакцией и итоговый ответ атлету."""
    user_id, prog, now, report_date, previous_log = plan.user_id, plan.prog, plan.now, plan.report_date, plan.previous_log
    next_day = _day_by_name(prog, expected_day_name(prog, {"day_name": day["day_name"]}))
    # если следующая тренировка уже в новой неделе программы, в плане сразу её вариант (бицепс/трицепс чередуются)
    next_day, plan_weights = variants.plan_view(
        prog, next_day, scored.weights_final,
        next_workout_date(user_id, now.date(), include_today=_is_open_slot_today(user_id, now, report_date)),
    )
    # План следующей тренировки — только в Word-файле; в тексте он нужен лишь если файл отправить некому (doc_out нет)
    if doc_out is not None:
        reply = f"{scored.message}\n\n{PLAN_IN_FILE_HINT}"
    else:
        reply = f"{scored.message}\n\n{_plan_text('План на следующую тренировку', next_day, plan_weights)}"

    saved = db.apply_report(
        user_id=user_id,
        program_id=prog["id"],
        date_str=plan.today,
        day_name=day["day_name"],
        report=plan.report_text,
        reply=reply,
        updates=scored.updates,
        weights_before=scored.weights_before,
        replace_log_id=previous_log["id"] if previous_log else None,
        day_weights={ex["id"]: scored.weights_final[ex["id"]] for ex in day["exercises"]},
        missed_ids=scored.missed_ids,
    )
    if not saved:
        return "Отчёт за сегодня уже принят. Для правок начни сообщение со слова «Исправление:»."
    if doc_out is not None:
        doc_out.append(_plan_document("План на следующую тренировку", next_day, plan_weights))
    return reply


def process_workout_report(
    user_id: int,
    text: str,
    now: datetime.datetime,
    doc_out: Optional[List[Dict[str, Any]]] = None,
    report_date: Optional[datetime.date] = None,
) -> str:
    """
    Возвращает текст ответа атлету. now — «сейчас» в часовом поясе бота.
    Если передан список doc_out, в него добавляется описание Word-файла с планом (только при успешном ответе).
    report_date — дата тренировки, к которой атлет отнёс отчёт, если отправил его не в тренировочный день
    (см. report_day_options); по умолчанию — сегодня.
    Шаги: проверить текст -> понять, что это за отчёт -> спросить модель -> разобрать ответ -> посчитать веса -> сохранить.
    """
    text = (text or "").strip()
    early = _check_report_text(text)
    if early is not None:
        return early

    prog = db.get_active_program(user_id)
    if not prog:
        return NO_PROGRAM_TEXT

    plan = _plan_report(user_id, prog, text, now, report_date)
    if isinstance(plan, str):
        return plan
    inputs = _build_coach_request(plan)

    try:
        result = llm.chat_json(inputs.messages, temperature=0.2, max_tokens=2500)
    except llm.LLMError as exc:
        log.error("Ошибка модели при разборе отчёта: %s", exc)
        return LLM_OWNER_SIDE_TEXT if llm.is_owner_side(exc) else LLM_FAIL_TEXT

    status = str(result.get("status", "")).strip().lower()
    message = str(result.get("message") or "").strip()

    if status in ("incomplete", "need_day"):
        return message or "Уточни, пожалуйста, за какой день отчёт и по каким упражнениям."
    if status == "skipped":
        # Пропуск: тренировка записывается как пропущенная (цикл идёт дальше), отчёт и веса не трогаем,
        # план на ближайшую тренировку по расписанию приходит сразу
        return explicit_skip(user_id, prog, message or "Принято, пропуск без упрёков. Главное — вернуться в режим.", now, doc_out)
    if status != "ok":
        log.error("Неожиданный status от модели: %r", status)
        return LLM_FAIL_TEXT

    if report_date is None and not plan.is_correction:
        # Страховка от обхода вопроса о дне (например, «пропустил, но вот результаты: ...» в нетренировочный день)
        options = report_day_options(user_id, now)
        if options is not None:
            raise DayClarificationNeeded(options)

    day = _find_day(prog, result.get("day_name"))
    if day is None:
        names = ", ".join(d["day_name"] for d in prog["days"])
        return f"Не смог понять, за какой день отчёт. Напиши название дня: {names}."

    scored = _score_report(plan, inputs, day, result, message)
    return _save_report(plan, day, scored, doc_out)
