"""
Подгонка весов под то, что физически есть у атлета: ряд гантелей (мин / макс / шаг)
и минимальный блин для штанги. Модель может ошибиться с округлением, поэтому итоговые веса
всегда проходят через этот модуль — и при составлении программы, и при пересчёте по отчётам.

Формат weights_range (хранится в профиле):
  {"dumbbell_min": 4, "dumbbell_max": 32, "dumbbell_step": 2, "plate_min_kg": 1.25}
Любой ключ может отсутствовать — тогда соответствующее ограничение просто не применяется.
"""

from typing import Any, Dict, Optional

from core import exercises_db

BAR_KG = 20.0  # стандартный гриф; для более лёгких (женских, тренировочных) весов подгонка не делается


def exercise_kind(ex: Dict[str, Any]) -> Optional[str]:
    """'dumbbell' / 'barbell' / None — какой снаряд определяет шаг веса упражнения."""
    lib = exercises_db.EXERCISES_BY_ID.get(ex.get("exercise_id") or "")
    if lib:
        equipment = set(lib.get("equipment", []))
        # Z-гриф весит иначе, чем олимпийский (≈7–10 кг, а не 20): сетку весов штанги к нему не применяем
        if "dumbbells" in equipment:
            return "dumbbell"
        if "barbell" in equipment:
            return "barbell"
        return None
    # Упражнение из программы атлета (нет id в библиотеке) — определяем по названию
    name = str(ex.get("exercise_name") or "").lower()
    if "z-гриф" in name or "z гриф" in name or "изогнут" in name:
        return None
    if "гантел" in name:
        return "dumbbell"
    if "штанг" in name:
        return "barbell"
    return None


def _grid_step(kind: str, wr: Dict[str, Any]) -> Optional[float]:
    if kind == "dumbbell":
        step = wr.get("dumbbell_step")
    else:
        plate = wr.get("plate_min_kg")
        step = plate * 2 if plate else None  # блины вешаются с двух сторон
    return float(step) if step and step > 0 else None


def snap_weight(weight: float, kind: Optional[str], wr: Optional[Dict[str, Any]]) -> float:
    """Ближайший реально собираемый вес. Без данных об оборудовании возвращает вес как есть."""
    if not kind or not wr or weight <= 0:
        return weight

    if kind == "dumbbell":
        lo, hi = wr.get("dumbbell_min"), wr.get("dumbbell_max")
        step = _grid_step(kind, wr)
        if lo is None or hi is None:
            return weight
        w = min(max(weight, lo), hi)
        if step:
            w = lo + round((w - lo) / step) * step
            w = min(w, hi)
        return round(w, 2)

    # штанга
    step = _grid_step(kind, wr)
    if step is None or weight < BAR_KG:
        return weight
    return round(BAR_KG + round((weight - BAR_KG) / step) * step, 2)


def next_up(weight: float, kind: Optional[str], wr: Optional[Dict[str, Any]]) -> float:
    """Следующий доступный вес выше текущего; если выше ничего нет (максимум гантелей) — текущий."""
    if not kind or not wr:
        return weight
    if kind == "dumbbell":
        hi = wr.get("dumbbell_max")
        step = _grid_step(kind, wr)
        if hi is None or not step:
            return weight
        nxt = snap_weight(weight, kind, wr)
        if nxt <= weight:
            nxt = round(nxt + step, 2)
        return min(nxt, hi) if nxt <= hi else weight
    step = _grid_step(kind, wr)
    if step is None or weight < BAR_KG:
        return weight
    nxt = snap_weight(weight, kind, wr)
    return nxt if nxt > weight else round(nxt + step, 2)


# ---------- Мягкая прогрессия: новички, большие веса, застой ----------
HEAVY_BARBELL_KG = 100.0   # штанга / тренажёр / блок: от этого веса прибавки мельче и реже
HEAVY_DUMBBELL_KG = 24.0   # гантель на руку
DEFAULT_BARBELL_STEP = 2.5  # без данных о блинах: стандартный набор (от 1.25 кг с каждой стороны)
DEFAULT_DUMBBELL_STEP = 1.0
DEFAULT_OTHER_STEP = 2.5    # тренажёры и блоки


def is_heavy_weight(weight: float, kind: Optional[str]) -> bool:
    """Большой рабочий вес: прогрессировать на нём надо мельче и реже."""
    limit = HEAVY_DUMBBELL_KG if kind == "dumbbell" else HEAVY_BARBELL_KG
    return weight >= limit


def min_step(kind: Optional[str], wr: Optional[Dict[str, Any]]) -> float:
    """Минимальная прибавка, которую атлет может физически набрать (по его гантелям/блинам или стандартному набору)."""
    step = _grid_step(kind, wr or {}) if kind else None
    if step:
        return step
    if kind == "dumbbell":
        return DEFAULT_DUMBBELL_STEP
    if kind == "barbell":
        return DEFAULT_BARBELL_STEP
    return DEFAULT_OTHER_STEP


def limit_progression(
    ex: Dict[str, Any],
    new_w: float,
    old_w: float,
    wr: Optional[Dict[str, Any]] = None,
    *,
    beginner: bool = False,
    plateau: bool = False,
    raised_last_time: bool = False,
) -> float:
    """
    Страховка поверх ответа модели — прогрессия мягче там, где перегрузка вероятнее:
      • новичок или большой вес: не чаще одного повышения за две тренировки (после повышения — вес прежний);
      • новичок, большой вес или застой: прибавка не больше минимального доступного шага.
    Снижения веса и неизменный вес не трогает.
    """
    if old_w <= 0 or new_w <= old_w:
        return new_w
    kind = exercise_kind(ex)
    heavy = is_heavy_weight(old_w, kind)
    if (beginner or heavy) and raised_last_time:
        return old_w
    if beginner or heavy or plateau:
        return min(new_w, round(old_w + min_step(kind, wr), 2))
    return new_w


def missed_progression(
    ex: Dict[str, Any],
    model_w: float,
    old_w: float,
    actual_w: Optional[float],
    previous_missed: bool,
    wr: Optional[Dict[str, Any]] = None,
) -> tuple:
    """
    Вес на следующую тренировку, если норма упражнения не выполнена. Возвращает (вес, "hold" | "drop").
      • первый недобор: вес остаётся прежним, прибавки нет (меньший вес от модели — например, при боли — сохраняем);
      • недобор повторился (и в прошлый раз норма тоже не выполнена): вес снижается до фактического, чтобы атлет видел
        реальную цель. Если факт не назван или не меньше планового (недобор повторов на том же весе) — на один шаг ниже.
    """
    if old_w <= 0:
        return model_w, "hold"
    if not previous_missed:
        return min(model_w, old_w), "hold"
    if actual_w and 0 < actual_w < old_w:
        target = actual_w
    else:
        lower = round(old_w - min_step(exercise_kind(ex), wr), 2)
        target = lower if lower > 0 else old_w
    return min(model_w, target), "drop"


RETURN_WEIGHT_SHARE = 0.95   # вернувшееся после замены упражнение начинаем чуть легче, чем закончили


def returning_weight(last_weight: float, ex: Dict[str, Any], wr: Optional[Dict[str, Any]]) -> float:
    """Рабочий вес упражнения, к которому атлет возвращается после замены: чуть меньше последнего, под его оборудование."""
    if last_weight <= 0:
        return last_weight
    w = round(last_weight * RETURN_WEIGHT_SHARE * 2) / 2
    snapped = snap_weight(w, exercise_kind(ex), wr)
    return min(snapped, last_weight) if snapped > 0 else w


def fit_progression(
    ex: Dict[str, Any], new_w: float, old_w: float, wr: Optional[Dict[str, Any]]
) -> float:
    """
    Приводит вес, предложенный моделью, к реальному набору. Если вес должен был вырасти, но после
    округления не вырос (шаг крупнее, чем прибавка), поднимаем до следующего доступного значения.
    Если упираемся в максимум гантелей — вес остаётся прежним (сообщение тренера предложит другой путь).
    """
    kind = exercise_kind(ex)
    if not kind or not wr:
        return new_w
    fitted = snap_weight(new_w, kind, wr)
    if new_w > old_w and fitted <= old_w:
        fitted = max(fitted, next_up(old_w, kind, wr))
    return fitted


# Новое упражнение, у которого ещё нет рабочего веса: оценка от родственного упражнения, которое атлет уже делает.
# id нового -> [(id известного, коэффициент)]. Для гантелей вес — на ОДНУ гантель. Коэффициенты консервативные:
# лучше начать легче, чем заставить новичка в упражнении тяжёлый вес — первый же отчёт поднимет его.
RELATED_WEIGHT_RATIOS = {
    "bench_press_dumbbells": [("bench_press_barbell", 0.38), ("incline_barbell_press", 0.4)],
    "incline_dumbbell_press": [("incline_barbell_press", 0.38), ("bench_press_barbell", 0.32)],
    "incline_barbell_press": [("bench_press_barbell", 0.8)],
    "bench_press_barbell": [("bench_press_dumbbells", 2.3), ("incline_barbell_press", 1.2)],
    "seated_dumbbell_press": [("overhead_press_barbell", 0.38), ("bench_press_barbell", 0.28)],
    "overhead_press_barbell": [("seated_dumbbell_press", 2.3), ("bench_press_barbell", 0.6)],
    "sumo_squat_barbell": [("back_squat", 0.8)],
    "back_squat": [("sumo_squat_barbell", 1.2)],
    "sumo_squat_dumbbell": [("goblet_squat", 1.1), ("back_squat", 0.3)],
    "goblet_squat": [("sumo_squat_dumbbell", 0.9), ("back_squat", 0.27)],
    "romanian_deadlift_dumbbells": [("romanian_deadlift_barbell", 0.4)],
    "romanian_deadlift_barbell": [("romanian_deadlift_dumbbells", 2.4)],
    "dumbbell_row_bench": [("barbell_row", 0.4)],
    "barbell_row": [("dumbbell_row_bench", 2.2)],
    # Варианты, которые чередуются по неделям (core.variants): Z-гриф и канат обычно легче прямого грифа/рукояти
    "biceps_curl_ez_bar": [("biceps_curl_barbell", 0.85)],
    "biceps_curl_barbell": [("biceps_curl_ez_bar", 1.1)],
    "triceps_pushdown_rope": [("triceps_pushdown_cable", 0.85)],
    "triceps_pushdown_cable": [("triceps_pushdown_rope", 1.1)],
}
MAX_ESTIMATE_DEVIATION = 1.6   # вес от модели, отличающийся от оценки больше чем в столько раз, считаем ошибкой модели


def estimate_related_weight(ex_id: Optional[str], known: Dict[str, float]) -> Optional[float]:
    """Оценка рабочего веса по родственному упражнению из known {id: вес}; None — оценить не от чего."""
    for source_id, ratio in RELATED_WEIGHT_RATIOS.get(ex_id or "", []):
        base = known.get(source_id)
        if base and base > 0:
            return round(base * ratio * 2) / 2
    return None


def sanitize_new_weight(
    ex: Dict[str, Any], model_weight: float, known: Dict[str, float], wr: Optional[Dict[str, Any]]
) -> float:
    """
    Вес НОВОГО упражнения: берём вес модели, но если он нулевой (хотя нужен вес) или в разы расходится с оценкой
    от родственного упражнения — используем оценку. Результат подгоняется под оборудование атлета.
    """
    estimate = estimate_related_weight(ex.get("exercise_id"), known)
    weight = model_weight
    if estimate:
        if not weight or weight > estimate * MAX_ESTIMATE_DEVIATION or weight < estimate / MAX_ESTIMATE_DEVIATION:
            weight = estimate
    return snap_weight(weight, exercise_kind(ex), wr) if weight else weight
