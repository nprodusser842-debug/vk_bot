"""
Баланс программы: сколько подходов в неделю приходится на каждую группу мышц.

Используется в трёх местах:
  • после генерации — проверяем, нет ли перекоса (нет ног, тяг меньше жимов и т. п.) и, если есть,
    просим модель исправить программу (один повтор);
  • в обзоре программы — атлету показываются реальные цифры, а не то, что «сказала» модель;
  • в Word-файле программы.

Ничего не знает про VK и базу: принимает программу в виде словаря {"days": [{"exercises": [...]}]}.
"""

import re
from typing import Any, Dict, Iterable, List, Optional, Set

from core import exercise_match, exercises_db

# Группы мышц для подсчёта (порядок = порядок вывода)
BUCKET_LABELS = {
    "chest": "Грудь",
    "back": "Спина",
    "delts": "Плечи (дельты)",
    "quads": "Квадрицепсы",
    "hams_glutes": "Бицепс бедра и ягодицы",
    "biceps": "Бицепс",
    "triceps": "Трицепс",
    "core": "Пресс / кор",
}
MAIN_BUCKETS = ("chest", "back", "delts", "quads", "hams_glutes")
MINOR_BUCKETS = ("biceps", "triceps", "core")

# Что пользователь называет словами -> какие группы за этим стоят
USER_GROUPS = {
    "chest": ("chest",),
    "back": ("back",),
    "shoulders": ("delts",),
    "legs": ("quads", "hams_glutes"),
    "arms": ("biceps", "triceps"),
    "core": ("core",),
}
USER_GROUP_LABELS = {
    "chest": "грудь",
    "back": "спина",
    "shoulders": "плечи",
    "legs": "ноги и ягодицы",
    "arms": "руки",
    "core": "пресс",
}

MAX_SHARE = 0.30          # доля одной основной группы от всех подходов недели, выше которой — перекос
PULL_PUSH_MIN = 0.8       # подходов тяги (спина + задняя дельта) не меньше 80% от подходов жимов
LEG_PAIR_MIN = 0.6        # квадрицепс и бицепс бедра — не меньше 60% друг от друга
FOCUS_MIN_RATIO = 1.2     # приоритетная группа — минимум в 1,2 раза больше среднего по остальным основным

_NAME_TO_ID = {re.sub(r"\s+", " ", ex["name"].lower().replace("ё", "е")).strip(): ex["id"] for ex in exercises_db.EXERCISE_LIBRARY}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower().replace("ё", "е")).strip()


def library_exercise(ex: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Упражнение из библиотеки по id или (запасной вариант) по названию: точному либо написанному человеком."""
    lib = exercises_db.EXERCISES_BY_ID.get(ex.get("exercise_id") or "")
    if lib:
        return lib
    ex_id = _NAME_TO_ID.get(_norm(ex.get("exercise_name", "")))
    if ex_id:
        return exercises_db.EXERCISES_BY_ID.get(ex_id)
    # название написал человек («Жим лёжа», «Присед со штангой»): узнаём «по-человечески», а не по точному совпадению
    return exercise_match.match_name(ex.get("exercise_name", ""))


def bucket_of(lib: Dict[str, Any]) -> Optional[str]:
    pattern, group = lib["pattern"], lib["muscle_group"]
    if pattern == "horizontal_push":
        return "chest"
    if pattern in ("vertical_push", "isolation_delts"):
        return "delts"
    if pattern in ("vertical_pull", "horizontal_pull"):
        return "back"
    if pattern == "knee_dominant":
        return "quads"
    if pattern == "hip_dominant":
        return "hams_glutes"
    if pattern == "isolation_arms":
        return "triceps" if "Трицепс" in group else "biceps"
    if pattern == "core":
        return "core"
    return None


def expand_groups(user_groups: Iterable[str]) -> Set[str]:
    """Названия групп из анкеты («legs», «arms») -> группы подсчёта."""
    result: Set[str] = set()
    for g in user_groups or []:
        result.update(USER_GROUPS.get(g, ()))
    return result


def analyze(
    program: Dict[str, Any],
    focus: Iterable[str] = (),
    skip: Iterable[str] = (),
    available_buckets: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """
    Считает подходы и дни по группам и ищет перекосы.
    focus / skip — группы из анкеты («back», «legs»…). available_buckets — группы, для которых у атлета есть
    хоть одно подходящее упражнение (None — не проверять доступность).
    Возвращает {"sets": {...}, "days": {...}, "issues": [...]}.
    """
    focus, skip = list(focus or []), list(skip or [])
    focus_b, skip_b = expand_groups(focus), expand_groups(skip)
    sets = {b: 0 for b in BUCKET_LABELS}
    day_hits: Dict[str, Set[int]] = {b: set() for b in BUCKET_LABELS}
    rear_delts = 0
    total_exercises = 0
    days = program.get("days") or []

    for d_idx, day in enumerate(days):
        for ex in day.get("exercises") or []:
            total_exercises += 1
            lib = library_exercise(ex)
            bucket = bucket_of(lib) if lib else None
            if bucket is None:
                continue
            n = int(ex.get("sets") or 0)
            sets[bucket] += n
            day_hits[bucket].add(d_idx)
            if lib["pattern"] == "isolation_delts" and "Задняя" in lib["muscle_group"]:
                rear_delts += n

    def usable(bucket: str) -> bool:
        return available_buckets is None or bucket in available_buckets

    issues: List[str] = []
    n_days = max(len(days), 1)
    total_sets = sum(sets.values()) or 1
    min_sets = 3 if n_days == 1 else 6
    have_room = total_exercises >= 12

    for b in MAIN_BUCKETS:
        if b in skip_b or not usable(b):
            continue
        if sets[b] == 0:
            issues.append(f"совсем нет упражнений на группу «{BUCKET_LABELS[b]}»")
        elif sets[b] < min_sets and b not in focus_b:
            issues.append(f"на группу «{BUCKET_LABELS[b]}» всего {sets[b]} подходов в неделю — маловато (нужно хотя бы {min_sets})")
    for b in MINOR_BUCKETS:
        if b in skip_b or not usable(b) or sets[b] > 0:
            continue
        if have_room or b in focus_b:
            issues.append(f"нет прямой работы на группу «{BUCKET_LABELS[b]}»")

    if usable("delts") and "delts" not in skip_b and sets["delts"] and rear_delts == 0 and have_room:
        issues.append("нет упражнений на заднюю дельту (добавь разведения/face pull)")

    push = sets["chest"] + (sets["delts"] - rear_delts)
    pull = sets["back"] + rear_delts
    if push and "back" not in skip_b and pull < PULL_PUSH_MIN * push and "chest" not in focus_b and "shoulders" not in focus:
        issues.append(f"перекос в жимы: тяги {pull} подходов против {push} подходов жимов — тяг должно быть не меньше")

    quads, hams = sets["quads"], sets["hams_glutes"]
    if "legs" not in skip:
        if quads and usable("hams_glutes") and hams < LEG_PAIR_MIN * quads:
            issues.append(f"перекос в передней поверхности бедра: квадрицепс {quads} подходов, бицепс бедра/ягодицы {hams}")
        if hams and usable("quads") and quads < LEG_PAIR_MIN * hams:
            issues.append(f"перекос в заднюю поверхность бедра: бицепс бедра/ягодицы {hams} подходов, квадрицепс {quads}")

    for b in MAIN_BUCKETS:
        if b in focus_b or b in skip_b:
            continue
        if sets[b] / total_sets > MAX_SHARE and total_exercises >= 8:
            issues.append(f"перекос: на «{BUCKET_LABELS[b]}» приходится {round(100 * sets[b] / total_sets)}% всех подходов")

    others = [sets[b] for b in MAIN_BUCKETS if b not in focus_b and b not in skip_b and usable(b)]
    if others:
        avg = sum(others) / len(others)
        for b in focus_b:
            if b in MAIN_BUCKETS and usable(b) and b not in skip_b and sets[b] < FOCUS_MIN_RATIO * avg and total_exercises >= 8:
                issues.append(f"приоритетная группа «{BUCKET_LABELS[b]}» получила {sets[b]} подходов — это не больше остальных, добавь объёма")

    return {"sets": sets, "days": {b: len(v) for b, v in day_hits.items()}, "issues": issues}


def available_buckets_for(
    equipment: Iterable[str], injuries: Iterable[str], allow_axial: bool, exclude_ids: Optional[Iterable[str]] = None
) -> Set[str]:
    """Группы, на которые у атлета есть хотя бы одно допустимое (и не исключённое им) упражнение."""
    result: Set[str] = set()
    for lib in exercises_db.get_available_exercises(equipment, injuries, allow_axial, exclude_ids):
        b = bucket_of(lib)
        if b:
            result.add(b)
    return result


def _times(n: int) -> str:
    return f"{n} {'день' if n == 1 else 'дня' if 2 <= n <= 4 else 'дней'}"


def report_lines(program: Dict[str, Any]) -> List[str]:
    """Строки «Грудь — 9 подходов, 2 дня» для групп, которые реально есть в программе."""
    stats = analyze(program)
    return [
        f"{BUCKET_LABELS[b]} — {stats['sets'][b]} подх., {_times(stats['days'][b])} в неделю"
        for b in BUCKET_LABELS
        if stats["sets"][b] > 0
    ]


def format_focus(focus: Iterable[str]) -> str:
    return ", ".join(USER_GROUP_LABELS.get(g, g) for g in focus or [])
