"""
Генерация программы (с нуля) и импорт программы, присланной атлетом текстом.
Ответ модели ВСЕГДА проходит через normalize_program(): модель может вернуть вес строкой
(«Свой вес»), подходы диапазоном («3-4») и т. п., а база ожидает числа.
"""

import re
from typing import Any, Optional

from core import exercises_db, llm, weights
from core.prompt import CUSTOM_PROGRAM_PROMPT, build_generation_prompt
from db import database as db

MAX_DAYS = 7
MAX_EXERCISES_PER_DAY = 20
MAX_CUSTOM_PROGRAM_CHARS = 6000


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
    return {"title": title, "days": days}


def generate_program_for_user(user_id: int) -> dict:
    """Составляет программу под профиль и инвентарь пользователя. Бросает ValueError / llm.LLMError."""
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
    return normalize_program(llm.chat_json(messages, temperature=0.4, max_tokens=5000), profile.get("weights_range"))


def parse_custom_program(user_id: int, raw_text: str) -> dict:
    """Превращает текст пользователя в программу для сохранения в БД."""
    messages = [
        {"role": "system", "content": CUSTOM_PROGRAM_PROMPT},
        {"role": "user", "content": f"Вот программа атлета:\n{raw_text[:MAX_CUSTOM_PROGRAM_CHARS]}"},
    ]
    return normalize_program(llm.chat_json(messages, temperature=0.1, max_tokens=5000))
