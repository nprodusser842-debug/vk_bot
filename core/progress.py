"""
Прогресс атлета по истории отчётов: как менялись рабочие веса, где застой и какие силовые сейчас.
Нужен при пересборке программы: тренер (модель) видит не только профиль из анкеты, но и реальные результаты.
Модуль не знает про VK и модель — только считает по данным из БД.
"""

import datetime
from typing import Any, Dict, List, Optional

from core import exercises_db
from db import database as db

STAGNATION_SESSIONS = 4   # столько отчётов подряд без роста веса = застой
MIN_POINTS_FOR_TREND = 2

# Ключи «известных рабочих весов» из анкеты -> упражнение библиотеки, по которому их можно обновить по отчётам.
# Становую и подтягивания не сопоставляем: в библиотеке нет классической становой, а подтягивания измеряются повторами.
BASE_LIFT_EXERCISES = {
    "bench_press": "bench_press_barbell",
    "squat": "back_squat",
    "overhead_press": "overhead_press_barbell",
}


def _fmt(w: float) -> str:
    return f"{w:g}"


def stagnant_exercises(history: Dict[str, List[Dict[str, Any]]], min_sessions: int = STAGNATION_SESSIONS) -> List[Dict[str, Any]]:
    """Упражнения, вес которых не рос последние min_sessions отчётов подряд (вес > 0)."""
    result = []
    for points in history.values():
        if len(points) < min_sessions:
            continue
        tail = points[-min_sessions:]
        weights = [p["weight"] for p in tail]
        if weights[-1] > 0 and max(weights) <= weights[0]:
            result.append({"name": tail[-1]["name"], "weight": weights[-1], "sessions": len(tail)})
    return result


PLATEAU_SESSIONS = STAGNATION_SESSIONS   # с этого застоя шаг прибавки минимальный и предлагается смена упражнения
PLATEAU_REPEAT_EVERY = 3                 # если застой тянется, предложение смены повторяем не каждый раз, а раз в столько отчётов


def flat_streak(points: List[Dict[str, Any]]) -> int:
    """Сколько последних отчётов подряд вес упражнения не рос (0 — веса нет или нет истории)."""
    if not points or not points[-1]["weight"]:
        return 0
    streak = 1
    for size in range(2, len(points) + 1):
        tail = points[-size:]
        if max(p["weight"] for p in tail) <= tail[0]["weight"]:
            streak = size
        else:
            break
    return streak


def raised_last_time(points: List[Dict[str, Any]]) -> bool:
    """Последний отчёт поднял вес этого упражнения (значит, следующий раз новичку и на больших весах — без повышения)."""
    return len(points) >= 2 and points[-1]["weight"] > points[-2]["weight"]


def in_plateau(points: List[Dict[str, Any]]) -> bool:
    return flat_streak(points) >= PLATEAU_SESSIONS


def plateau_offer_due(points: List[Dict[str, Any]]) -> bool:
    """Пора предложить смену упражнения: при появлении застоя и затем раз в PLATEAU_REPEAT_EVERY отчётов."""
    streak = flat_streak(points)
    return streak >= PLATEAU_SESSIONS and (streak - PLATEAU_SESSIONS) % PLATEAU_REPEAT_EVERY == 0


def trend_lines(history: Dict[str, List[Dict[str, Any]]], current: Optional[Dict[str, float]] = None) -> List[str]:
    """Строки «Жим лёжа: 70 → 85 кг (+15)» по упражнениям, у которых есть хотя бы две точки с весом."""
    stagnant = {s["name"] for s in stagnant_exercises(history)}
    lines = []
    for key, points in history.items():
        if len(points) < MIN_POINTS_FOR_TREND or not points[-1]["weight"]:
            continue
        first, last = points[0], points[-1]
        now = (current or {}).get(key, last["weight"])
        delta = now - first["weight"]
        mark = ", ВЕС НЕ РАСТЁТ (застой)" if last["name"] in stagnant else (", растёт" if delta > 0 else "")
        lines.append(
            f"- {last['name']}: {_fmt(first['weight'])} → {_fmt(now)} кг за {len(points)} отч.{mark}"
        )
    return lines


def current_weights(prog: Dict[str, Any]) -> Dict[str, float]:
    """{exercise_key: рабочий вес сейчас} по активной программе (при повторе упражнения в разных днях — максимум)."""
    result: Dict[str, float] = {}
    for day in prog["days"]:
        for ex in day["exercises"]:
            key = db.exercise_key(ex.get("exercise_id"), ex["exercise_name"])
            result[key] = max(result.get(key, 0.0), float(ex["target_weight"]))
    return result


def derive_base_lifts(prog: Dict[str, Any], history: Dict[str, List[Dict[str, Any]]]) -> Dict[str, float]:
    """Силовые показатели по отчётам: текущий вес ключевых упражнений, по которым уже были отчёты."""
    weights = current_weights(prog)
    lifts = {}
    for lift, ex_id in BASE_LIFT_EXERCISES.items():
        if ex_id in history and weights.get(ex_id, 0) > 0:
            lifts[lift] = weights[ex_id]
    return lifts


def refresh_profile_base_lifts(user_id: int, skip: tuple = ()) -> Dict[str, float]:
    """
    Обновляет known base_lifts профиля по истории отчётов (то, что атлет реально поднимает сейчас).
    skip — ключи, которые атлет только что назвал сам: их история не перезаписывает.
    """
    prog = db.get_active_program(user_id)
    profile = db.get_user_profile(user_id)
    if not prog or not profile:
        return {}
    derived = {k: v for k, v in derive_base_lifts(prog, db.get_weight_history(user_id)).items() if k not in skip}
    if derived:
        db.update_profile_fields(user_id, {"base_lifts": {**(profile.get("base_lifts") or {}), **derived}})
    return derived


def summary_for_model(user_id: int, prog: Dict[str, Any], today: Optional[datetime.date] = None) -> str:
    """Блок «ПРОГРЕСС АТЛЕТА» для промпта пересборки; пустая строка, если отчётов ещё нет."""
    history = db.get_weight_history(user_id)
    logs = db.count_logs(user_id)
    if not logs:
        return ""
    lines = [f"Принято отчётов: {logs}."]
    created = str(prog.get("created_at") or "")[:10]
    if created and today:
        try:
            weeks = max(0, (today - datetime.date.fromisoformat(created)).days // 7)
            lines.append(f"Текущая версия программы ведётся уже {weeks} нед.")
        except ValueError:
            pass
    trends = trend_lines(history, current_weights(prog))
    lines += trends or ["Динамики по весам пока недостаточно."]
    stagnant = stagnant_exercises(history)
    if stagnant:
        lines.append(
            "Застой (вес не растёт ≥ %d отчётов подряд): %s — такие упражнения стоит заменить близким вариантом "
            "или сменить диапазон повторов." % (STAGNATION_SESSIONS, ", ".join(s["name"] for s in stagnant))
        )
    return "\n".join(lines)


def library_name(ex_id: Optional[str]) -> str:
    return (exercises_db.EXERCISES_BY_ID.get(ex_id or "") or {}).get("name", ex_id or "")
