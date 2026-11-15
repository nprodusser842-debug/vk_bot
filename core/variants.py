"""
Чередование вариантов одного движения по неделям: бицепс — прямой гриф / Z-гриф, трицепс на блоке — прямая / канатная
рукоять. Варианты — разные упражнения (у каждого свой вес и прогрессия), поэтому в строке программы лежит вариант
ТЕКУЩЕЙ недели (с его весом), а второй вариант и его вес хранятся рядом (alt_exercise_id / alt_target_weight).
Смена недели просто меняет их местами, так что остальной код (отчёты, прогрессия, показ) работает как раньше.

Неделя — календарная, с понедельника по воскресенье: 0 — неделя, в которую создана программа (даже если до воскресенья
осталось пара дней), дальше по одной. Вариант на неделю один для всех дней программы; варианты соседних недель разные.
"""

import datetime
import logging
import re
from typing import Any, Dict, Iterable, List, Optional

from core import exercises_db, weights
from db import database as db

log = logging.getLogger("trainer-bot.variants")


def _monday(day: datetime.date) -> datetime.date:
    return day - datetime.timedelta(days=day.weekday())


def week_index(created: datetime.date, today: datetime.date) -> int:
    """Номер недели программы (пн–вс): 0 — неделя создания программы, 1 — следующая и т. д."""
    return max(0, (_monday(today) - _monday(created)).days // 7)


def _stored_week(prog: Dict[str, Any], created: datetime.date) -> int:
    """
    Номер недели, которой соответствуют сохранённые в программе варианты. Программы, у которых вариант менялся по старой
    схеме (через 7 дней после создания, поле variant_cal = 0), пересчитываем в календарную неделю той же даты:
    так текущий вариант не «перевернётся» при переходе на недели пн–вс.
    """
    stored = int(prog.get("variant_week") or 0)
    if prog.get("variant_cal"):
        return stored
    return week_index(created, created + datetime.timedelta(days=7 * stored))


def _created_date(prog: Dict[str, Any]) -> Optional[datetime.date]:
    try:
        return datetime.date.fromisoformat(str(prog.get("created_at") or "")[:10])
    except ValueError:
        return None


def alt_variant_id(exercise_id: Optional[str], available_ids: Optional[Iterable[str]] = None) -> Optional[str]:
    """
    Второй вариант того же движения, который атлет может выполнить (available_ids — id доступных ему упражнений;
    None — не проверять). None — у упражнения нет вариантов или второй недоступен (нет Z-грифа/блока, травма).
    """
    group = (exercises_db.EXERCISES_BY_ID.get(exercise_id or "") or {}).get("variant_group")
    if not group:
        return None
    allowed = None if available_ids is None else set(available_ids)
    for ex in exercises_db.EXERCISE_LIBRARY:
        if ex.get("variant_group") == group and ex["id"] != exercise_id and (allowed is None or ex["id"] in allowed):
            return ex["id"]
    return None


def attach_alternates(
    days: List[Dict[str, Any]], available_ids: Optional[Iterable[str]] = None,
    weights_range: Optional[dict] = None, known_weights: Optional[Dict[str, float]] = None,
) -> None:
    """
    Для упражнений-вариантов программы (нормализованные days, меняются на месте): во всех днях ставит ОДИН основной
    вариант на каждое движение (тот, что встретился первым) и записывает второй вариант с оценкой его веса.
    Если второго варианта у атлета нет, упражнение остаётся как есть — без чередования.
    known_weights {id: вес} — уже известные рабочие веса (прежняя программа, включая её вторые варианты): вес второго
    варианта берётся оттуда, а не оценивается.
    """
    primary: Dict[str, str] = {}              # variant_group -> id основного варианта
    known: Dict[str, float] = {}              # id -> первый ненулевой вес из программы
    for day in days:
        for ex in day["exercises"]:
            lib = exercises_db.EXERCISES_BY_ID.get(ex.get("exercise_id") or "") or {}
            group = lib.get("variant_group")
            if not group:
                continue
            primary.setdefault(group, ex["exercise_id"])
            if ex["target_weight"] > 0:
                known.setdefault(ex["exercise_id"], ex["target_weight"])
    extra = {k: w for k, w in (known_weights or {}).items() if w and w > 0}

    for day in days:
        for ex in day["exercises"]:
            lib = exercises_db.EXERCISES_BY_ID.get(ex.get("exercise_id") or "") or {}
            group = lib.get("variant_group")
            if not group:
                continue
            main_id = primary[group]
            alt_id = alt_variant_id(main_id, available_ids)
            if main_id != ex["exercise_id"]:
                # другой вариант того же движения на другом дне: вариант на неделю один для всех дней
                ex["exercise_id"] = main_id
                ex["exercise_name"] = exercises_db.EXERCISES_BY_ID[main_id]["name"]
                ex["target_weight"] = known.get(main_id, ex["target_weight"])
            if not alt_id:
                ex["alt_exercise_id"], ex["alt_target_weight"] = None, None
                continue
            alt_weight = known.get(alt_id) or extra.get(alt_id) or weights.estimate_related_weight(alt_id, known) or 0.0
            if alt_weight:
                alt = {"exercise_id": alt_id, "exercise_name": exercises_db.EXERCISES_BY_ID[alt_id]["name"]}
                alt_weight = weights.snap_weight(alt_weight, weights.exercise_kind(alt), weights_range)
            ex["alt_exercise_id"], ex["alt_target_weight"] = alt_id, alt_weight or None


def sync_week(user_id: int, today: datetime.date) -> bool:
    """
    Приводит активную программу к варианту текущей недели. Возвращает True, если варианты поменялись местами.
    Безопасно вызывать сколько угодно раз: пока неделя та же, ничего не происходит.
    """
    prog = db.get_active_program(user_id)
    if not prog:
        return False
    created = _created_date(prog)
    if created is None:
        return False
    current = week_index(created, today)
    stored = _stored_week(prog, created)
    if current == stored:
        return False

    swaps: List[Dict[str, Any]] = []
    if (current - stored) % 2:   # вариантов два: нечётная разница недель — меняем, чётная — всё как было
        for day in prog["days"]:
            for ex in day["exercises"]:
                alt_id = ex.get("alt_exercise_id")
                if not alt_id or alt_id not in exercises_db.EXERCISES_BY_ID:
                    continue
                swaps.append({
                    "id": ex["id"],
                    "exercise_id": alt_id,
                    "exercise_name": exercises_db.EXERCISES_BY_ID[alt_id]["name"],
                    "target_weight": ex.get("alt_target_weight") or 0.0,
                    "alt_exercise_id": ex.get("exercise_id"),
                    "alt_target_weight": ex.get("target_weight"),
                })
    db.swap_program_variants(prog["id"], current, swaps)
    return bool(swaps)


def plan_view(
    prog: Dict[str, Any], day: Dict[str, Any], weights: Dict[int, float], target_date: Optional[datetime.date],
) -> tuple:
    """
    День для плана на дату target_date (дата следующей тренировки): если к этой дате начнётся другая неделя программы,
    в плане сразу вариант новой недели с его весом, хотя в БД программа переключится позже (sync_week).
    Возвращает (день, веса {id строки: вес}); сами программа и БД не меняются.
    """
    created = _created_date(prog)
    if created is None or target_date is None:
        return day, weights
    if (week_index(created, target_date) - _stored_week(prog, created)) % 2 == 0:
        return day, weights
    new_weights = dict(weights)
    exercises = []
    for ex in day["exercises"]:
        alt_id = ex.get("alt_exercise_id")
        if not alt_id or alt_id not in exercises_db.EXERCISES_BY_ID:
            exercises.append(ex)
            continue
        alt_weight = ex.get("alt_target_weight") or 0.0
        exercises.append({
            **ex,
            "exercise_id": alt_id,
            "exercise_name": exercises_db.EXERCISES_BY_ID[alt_id]["name"],
            "target_weight": alt_weight,
            "alt_exercise_id": ex.get("exercise_id"),
            "alt_target_weight": ex.get("target_weight"),
        })
        new_weights[ex["id"]] = alt_weight
    return {**day, "exercises": exercises}, new_weights


def _split_name(ex_id: str) -> tuple:
    """«Сгибание … стоя (Z-гриф)» -> («Сгибание … стоя», «Z-гриф»)."""
    name = exercises_db.EXERCISES_BY_ID[ex_id]["name"]
    m = re.match(r"^(.*?)\s*\(([^()]+)\)\s*$", name)
    return (m.group(1), m.group(2)) if m else (name, "")


def both_variants_name(ex: Dict[str, Any]) -> Optional[str]:
    """
    Название упражнения с обоими вариантами через дробь для показа всей программы:
    «Сгибание рук на бицепс со штангой стоя (прямой гриф / Z-гриф) — на этой неделе: Z-гриф».
    None — у упражнения нет второго варианта (показываем обычное название).
    """
    main_id, alt_id = ex.get("exercise_id"), ex.get("alt_exercise_id")
    if not main_id or not alt_id or main_id not in exercises_db.EXERCISES_BY_ID or alt_id not in exercises_db.EXERCISES_BY_ID:
        return None
    order = [e["id"] for e in exercises_db.EXERCISE_LIBRARY]
    first, second = sorted((main_id, alt_id), key=order.index)
    base, label_first = _split_name(first)
    _, label_second = _split_name(second)
    _, label_now = _split_name(main_id)
    if not label_first or not label_second:
        return None
    return f"{base} ({label_first} / {label_second}) — на этой неделе: {label_now}"
