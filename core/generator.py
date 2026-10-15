"""
Генерация программы (с нуля) и импорт программы, присланной атлетом текстом.
Ответ модели ВСЕГДА проходит через normalize_program(): модель может вернуть вес строкой
(«Свой вес»), подходы диапазоном («3-4») и т. п., а база ожидает числа.
"""

import json
import logging
import re
from typing import Any, Dict, Optional

from core import balance, exercises_db, llm, weights
from core.prompt import CUSTOM_PROGRAM_PROMPT, build_adjustment_prompt, build_generation_prompt
from db import database as db

log = logging.getLogger("trainer-bot.generator")

MAX_DAYS = 7
MAX_EXERCISES_PER_DAY = 20
MAX_CUSTOM_PROGRAM_CHARS = 6000
MAX_OVERVIEW_CHARS = 2500
MAX_ADJUSTMENT_CHARS = 700


def _strip_markdown(value: Any) -> str:
    """Текст от модели без Markdown-разметки (VK и Word её не рендерят)."""
    text = re.sub(r"\*\*|__|`", "", str(value or ""))
    return re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", text).strip()


def _first_number(value: Any) -> Optional[float]:
    """Первое число из значения: 3, '3-4' -> 3, '26 кг/гантель' -> 26, '82,5' -> 82.5."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        m = re.search(r"\d+(?:[.,]\d+)?", value)
        if m:
            return float(m.group(0).replace(",", "."))
    return None


def _clamp_int(value: Any, default: int, lo: int, hi: int) -> int:
    num = _first_number(value)
    if num is None:
        return default
    return max(lo, min(hi, int(round(num))))


def _drop_same_day_variants(exercises: list) -> list:
    """Два варианта одного движения в один день (например, оба грифа на бицепс) — лишнее: оставляем первый."""
    seen, result = set(), []
    for ex in exercises:
        group = (exercises_db.EXERCISES_BY_ID.get(ex["exercise_id"] or "") or {}).get("variant_group")
        if group:
            if group in seen:
                continue
            seen.add(group)
        result.append(ex)
    return result


def normalize_program(raw: Any, weights_range: Optional[dict] = None) -> dict:
    """
    Приводит ответ модели к виду, который принимает db.save_program. ValueError — если программы нет.
    weights_range — ряд гантелей/блинов атлета: веса подгоняются под то, что реально можно собрать.
    """
    if not isinstance(raw, dict):
        raise ValueError("Модель вернула не объект")
    raw_days = raw.get("days")
    if not isinstance(raw_days, list) or not raw_days:
        raise ValueError("В ответе модели нет дней тренировок")

    days = []
    for d_idx, raw_day in enumerate(raw_days[:MAX_DAYS], start=1):
        if not isinstance(raw_day, dict):
            continue
        day_name = str(raw_day.get("day_name") or f"День {d_idx}").strip()[:60] or f"День {d_idx}"
        exercises = []
        for raw_ex in (raw_day.get("exercises") or [])[:MAX_EXERCISES_PER_DAY]:
            if not isinstance(raw_ex, dict):
                continue
            ex_id = raw_ex.get("exercise_id")
            ex_id = ex_id if isinstance(ex_id, str) and ex_id in exercises_db.EXERCISES_BY_ID else None
            name = str(raw_ex.get("exercise_name") or raw_ex.get("name") or "").strip()
            if not name and ex_id:
                name = exercises_db.EXERCISES_BY_ID[ex_id]["name"]
            if ex_id and exercises_db.EXERCISES_BY_ID[ex_id].get("variant_group"):
                # Варианты одного движения (прямой/Z-гриф, прямая/канатная рукоять) — разные упражнения с отдельной
                # прогрессией; вариант должен быть явно назван в программе, поэтому имя берём из библиотеки
                name = exercises_db.EXERCISES_BY_ID[ex_id]["name"]
            if not name:
                continue

            weight = _first_number(raw_ex.get("target_weight"))
            if weight is None or weight < 0 or weight > 1000:
                weight = 0.0
            if weight and weights_range:
                weight = weights.snap_weight(weight, weights.exercise_kind({"exercise_id": ex_id, "exercise_name": name}), weights_range)

            reps = str(raw_ex.get("reps") or "8-12").strip()[:20] or "8-12"
            exercises.append({
                "exercise_id": ex_id,
                "exercise_name": name[:120],
                "sets": _clamp_int(raw_ex.get("sets"), 3, 1, 10),
                "reps": reps,
                "target_weight": weight,
                "rir": _clamp_int(raw_ex.get("rir"), 2, 0, 5),
                "rest_seconds": _clamp_int(raw_ex.get("rest_seconds"), 90, 15, 600),
            })
        exercises = _drop_same_day_variants(exercises)
        if exercises:
            days.append({"day_name": day_name, "exercises": exercises})

    if not days:
        raise ValueError("После проверки не осталось ни одного упражнения")

    # Одинаковые названия дней ломают сопоставление отчёта с днём — делаем их уникальными
    seen = {}
    for day in days:
        key = day["day_name"].casefold()
        seen[key] = seen.get(key, 0) + 1
        if seen[key] > 1:
            day["day_name"] = f"{day['day_name']} ({seen[key]})"

    title = str(raw.get("title") or "Моя программа").strip()[:100] or "Моя программа"
    overview = _strip_markdown(raw.get("overview"))[:MAX_OVERVIEW_CHARS]
    return {"title": title, "days": days, "overview": overview or None}


def _balance_feedback(issues: list) -> str:
    return (
        "Проверка программы нашла перекосы:\n- " + "\n- ".join(issues) + "\n\n"
        "Исправь программу: сохрани число дней, длительность дней, формат сплита и уже подходящие упражнения, "
        "но устрани эти перекосы (замени/добавь упражнения, перераспредели подходы), по-прежнему укладываясь во время "
        "каждого дня. Верни ПОЛНУЮ исправленную программу в том же JSON-формате, включая поле overview."
    )


def _check_balance(prog: dict, profile: dict, equipment: list) -> list:
    available = balance.available_buckets_for(equipment, profile["injuries"], profile["allow_axial"])
    return balance.analyze(
        prog, profile.get("muscle_focus"), profile.get("muscle_skip"), available_buckets=available
    )["issues"]


def generate_program_for_user(user_id: int) -> dict:
    """
    Составляет программу под профиль и инвентарь пользователя. Бросает ValueError / llm.LLMError.
    Если в программе есть перекос по группам мышц, модель получает список проблем и один раз исправляет программу.
    """
    profile = db.get_user_profile(user_id)
    if profile is None:
        raise ValueError("Профиль пользователя не найден — анкета не завершена")
    equipment = db.get_user_equipment(user_id)

    library_text = exercises_db.format_library_summary_for_prompt(
        available_equipment=equipment,
        injuries=profile["injuries"],
        allow_axial=profile["allow_axial"],
    )
    messages = [
        {"role": "system", "content": build_generation_prompt(profile, equipment, library_text)},
        {"role": "user", "content": "Составь программу. Ответ — JSON."},
    ]
    weights_range = profile.get("weights_range")
    raw = llm.chat_json(messages, temperature=0.4, max_tokens=5000)
    prog = normalize_program(raw, weights_range)

    issues = _check_balance(prog, profile, equipment)
    if issues:
        log.info("Перекосы в программе пользователя %s: %s — прошу модель исправить", user_id, issues)
        retry_messages = messages + [
            {"role": "assistant", "content": json.dumps(raw, ensure_ascii=False)},
            {"role": "user", "content": _balance_feedback(issues)},
        ]
        try:
            fixed = normalize_program(llm.chat_json(retry_messages, temperature=0.3, max_tokens=5000), weights_range)
            if len(_check_balance(fixed, profile, equipment)) < len(issues):
                prog = fixed
        except (llm.LLMError, ValueError) as exc:  # исправление не вышло — остаёмся с первой версией
            log.warning("Исправление перекоса не удалось: %s", exc)
    return prog


def _program_json_for_model(prog: Dict[str, Any]) -> str:
    days = [
        {
            "day_name": d["day_name"],
            "exercises": [
                {
                    "exercise_id": ex.get("exercise_id"),
                    "exercise_name": ex["exercise_name"],
                    "sets": ex["sets"],
                    "reps": ex["reps"],
                    "target_weight": ex["target_weight"],
                    "rir": ex.get("rir"),
                    "rest_seconds": ex.get("rest_seconds"),
                }
                for ex in d["exercises"]
            ],
        }
        for d in prog["days"]
    ]
    return json.dumps({"title": prog["title"], "days": days}, ensure_ascii=False, indent=1)


def _ex_key(ex: Dict[str, Any]) -> str:
    return re.sub(r"\s+", " ", (ex.get("exercise_name") or "").lower().replace("ё", "е")).strip()


def adjust_program(user_id: int, request: str) -> Dict[str, Any]:
    """
    Правка активной программы по пожеланию атлета. Возвращает
    {"status": "applied"|"partial"|"declined"|"unclear", "message": str, "program": dict | None}.
    program (нормализованная, с прежними названиями дней и текущими весами) есть только при applied/partial.
    Бросает ValueError / llm.LLMError.
    """
    profile = db.get_user_profile(user_id)
    current = db.get_active_program(user_id)
    if profile is None or current is None:
        raise ValueError("Нет профиля или активной программы")
    equipment = db.get_user_equipment(user_id)
    library_text = exercises_db.format_library_summary_for_prompt(
        available_equipment=equipment, injuries=profile["injuries"], allow_axial=profile["allow_axial"]
    )
    request = request.strip()[:MAX_ADJUSTMENT_CHARS]
    messages = [
        {"role": "system", "content": build_adjustment_prompt(
            profile, equipment, library_text, _program_json_for_model(current), request)},
        {"role": "user", "content": f"Пожелание атлета: {request}\nОтвет — JSON."},
    ]
    raw = llm.chat_json(messages, temperature=0.3, max_tokens=5000)

    status = str(raw.get("status") or "").strip().lower()
    message = _strip_markdown(raw.get("message"))
    if status in ("declined", "unclear"):
        return {"status": status, "message": message or "Не получилось применить это пожелание. Опиши, пожалуйста, подробнее.", "program": None}
    if status not in ("applied", "partial"):
        raise ValueError(f"Неожиданный status от модели: {status!r}")

    raw.setdefault("title", current["title"])
    prog = normalize_program(raw, profile.get("weights_range"))
    if len(prog["days"]) != len(current["days"]):
        return {
            "status": "declined",
            "message": "Число тренировочных дней в программе я менять не могу — оно задаётся расписанием. "
                       "Чтобы изменить его, пришли /schedule, а потом пересобери программу: /generate да.",
            "program": None,
        }

    # Дни — на тех же местах и с теми же названиями (по ним ведётся цикл тренировок и история отчётов);
    # у упражнений, которые остались в программе, сохраняется текущий рабочий вес.
    old_weights: Dict[str, Dict[str, float]] = {
        d["day_name"]: {_ex_key(ex): ex["target_weight"] for ex in d["exercises"]} for d in current["days"]
    }
    all_weights = {k: w for d in old_weights.values() for k, w in d.items()}
    # Для упражнений-вариантов имя теперь берётся из библиотеки (могло измениться), поэтому вес ищем ещё и по id
    old_by_id: Dict[str, Dict[str, float]] = {
        d["day_name"]: {ex["exercise_id"]: ex["target_weight"] for ex in d["exercises"] if ex.get("exercise_id")}
        for d in current["days"]
    }
    all_by_id = {k: w for d in old_by_id.values() for k, w in d.items()}
    for new_day, old_day in zip(prog["days"], current["days"]):
        new_day["day_name"] = old_day["day_name"]
        for ex in new_day["exercises"]:
            key = _ex_key(ex)
            if key in old_weights[old_day["day_name"]]:
                ex["target_weight"] = old_weights[old_day["day_name"]][key]
            elif key in all_weights:
                ex["target_weight"] = all_weights[key]
            elif ex.get("exercise_id") in old_by_id[old_day["day_name"]]:
                ex["target_weight"] = old_by_id[old_day["day_name"]][ex["exercise_id"]]
            elif ex.get("exercise_id") in all_by_id:
                ex["target_weight"] = all_by_id[ex["exercise_id"]]
    prog["overview"] = prog["overview"] or current.get("overview")
    return {"status": status, "message": message or "Готово, программа обновлена.", "program": prog}


def parse_custom_program(user_id: int, raw_text: str) -> dict:
    """Превращает текст пользователя в программу для сохранения в БД."""
    messages = [
        {"role": "system", "content": CUSTOM_PROGRAM_PROMPT},
        {"role": "user", "content": f"Вот программа атлета:\n{raw_text[:MAX_CUSTOM_PROGRAM_CHARS]}"},
    ]
    return normalize_program(llm.chat_json(messages, temperature=0.1, max_tokens=5000))
