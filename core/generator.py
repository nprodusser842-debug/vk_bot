"""
Генерация программы (с нуля) и импорт программы, присланной атлетом текстом.
Ответ модели ВСЕГДА проходит через normalize_program(): модель может вернуть вес строкой
(«Свой вес»), подходы диапазоном («3-4») и т. п., а база ожидает числа.
"""

import datetime
import json
import logging
import re
from typing import Any, Dict, Iterable, List, Optional

from core import balance, exercises_db, llm, locations, progress, variants, weights
from core.prompt import (
    CUSTOM_PROGRAM_PROMPT, build_adjustment_prompt, build_generation_prompt, build_rebuild_prompt,
)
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


def _check_balance(prog: dict, profile: dict, equipment: list, excluded_ids: Iterable[str] = ()) -> list:
    available = balance.available_buckets_for(equipment, profile["injuries"], profile["allow_axial"], excluded_ids)
    return balance.analyze(
        prog, profile.get("muscle_focus"), profile.get("muscle_skip"), available_buckets=available
    )["issues"]


def _library_context(user_id: int, profile: dict, excluded_ids: Iterable[str]):
    """
    Инвентарь и список упражнений для промпта. Для смешанной программы у каждого места свой инвентарь:
    в profile кладётся location_equipment, а список упражнений делится на разделы по местам.
    Возвращает (общий инвентарь, текст библиотеки).
    """
    equipment = db.get_user_equipment(user_id)
    if not locations.is_mixed(profile):
        text = exercises_db.format_library_summary_for_prompt(
            available_equipment=equipment, injuries=profile["injuries"], allow_axial=profile["allow_axial"],
            exclude_ids=excluded_ids,
        )
        return equipment, text
    by_loc = locations.equipment_by_location(profile, db.get_location_equipment(user_id), equipment)
    profile["location_equipment"] = by_loc
    text = exercises_db.format_library_summary_by_location(
        by_loc, injuries=profile["injuries"], allow_axial=profile["allow_axial"], exclude_ids=excluded_ids,
    )
    return equipment, text


def _program_day_locations(prog: dict, profile: dict, current: Optional[dict] = None) -> Optional[List[str]]:
    """
    Места дней новой программы: i-й день программы — место i-го дня расписания (так же, как длительность дня).
    Если число дней не совпало с расписанием, а прежняя программа была с местами — берём места прежней по порядку.
    None — программа не смешанная (место у дней не хранится).
    """
    if not locations.is_mixed(profile):
        return None
    scheduled = locations.day_locations(profile)
    if len(scheduled) == len(prog["days"]):
        return scheduled
    if current:
        previous = [locations.day_location_of(d) for d in current["days"]]
        if len(previous) == len(prog["days"]) and all(previous):
            return previous
    return None


def _location_issues(prog: dict, profile: dict, locs: Optional[List[str]]) -> list:
    """Упражнения с id из библиотеки, для которых в месте дня нет оборудования (модель ошиблась разделом списка)."""
    if not locs:
        return []
    by_loc = profile.get("location_equipment") or {}
    issues = []
    for i, (day, loc) in enumerate(zip(prog["days"], locs), start=1):
        available = by_loc.get(loc)
        if available is None:
            continue
        for ex in day["exercises"]:
            lib = exercises_db.EXERCISES_BY_ID.get(ex.get("exercise_id") or "")
            missing = exercises_db.missing_equipment(lib, available) if lib else []
            if missing:
                issues.append(
                    f"день {i} проходит {locations.place(loc)}, а упражнение «{ex['exercise_name']}» требует "
                    f"({', '.join(missing)}), чего там нет — замени на упражнение из раздела этого места"
                )
    return issues


def _apply_day_locations(prog: dict, profile: dict, current: Optional[dict] = None) -> dict:
    """
    Последняя гарантия для смешанной программы: каждому дню — место из расписания, а упражнения, которых
    в этом месте выполнить нельзя, убираются. Если день остался бы пустым — ValueError (лучше отказ, чем невыполнимая тренировка).
    """
    locs = _program_day_locations(prog, profile, current)
    if not locs:
        return prog
    by_loc = profile.get("location_equipment") or {}
    for day, loc in zip(prog["days"], locs):
        day["location"] = loc
        available = by_loc.get(loc)
        if available is None:
            continue
        kept = []
        for ex in day["exercises"]:
            lib = exercises_db.EXERCISES_BY_ID.get(ex.get("exercise_id") or "")
            if lib and exercises_db.missing_equipment(lib, available):
                continue
            kept.append(ex)
        if not kept:
            raise ValueError(f"В дне «{day['day_name']}» ({locations.label(loc, emoji=False)}) не осталось выполнимых упражнений")
        day["exercises"] = kept
    return prog


def _attach_variants(
    prog: dict, user_id: int, profile: Optional[dict], excluded_ids: Iterable[str] = (), current: Optional[dict] = None,
) -> dict:
    """
    Второй вариант для упражнений с чередованием по неделям (прямой/Z-гриф, прямая/канатная рукоять): записывается,
    только если он доступен атлету (оборудование, травмы, исключения; в смешанной программе — во всех местах дней).
    Вес второго варианта берётся из прежней программы (current), иначе оценивается от основного.
    """
    profile = profile or {}
    equipment = db.get_user_equipment(user_id)
    kwargs = dict(injuries=profile.get("injuries"), allow_axial=profile.get("allow_axial", True), exclude_ids=excluded_ids)
    available = {e["id"] for e in exercises_db.get_available_exercises(equipment, **kwargs)}
    if locations.is_mixed(profile):
        by_loc = profile.get("location_equipment") or locations.equipment_by_location(
            profile, db.get_location_equipment(user_id), equipment)
        for day in prog["days"]:
            loc_equipment = by_loc.get(day.get("location"))
            if loc_equipment is not None:
                available &= {e["id"] for e in exercises_db.get_available_exercises(loc_equipment, **kwargs)}
    known: Dict[str, float] = {}
    for d in (current or {}).get("days", []):
        for ex in d["exercises"]:
            if ex.get("exercise_id") and ex["target_weight"] > 0:
                known.setdefault(ex["exercise_id"], ex["target_weight"])
            if ex.get("alt_exercise_id") and ex.get("alt_target_weight"):
                known.setdefault(ex["alt_exercise_id"], ex["alt_target_weight"])
    variants.attach_alternates(prog["days"], available, profile.get("weights_range"), known_weights=known)
    return prog


def generate_program_for_user(user_id: int) -> dict:
    """
    Составляет программу под профиль и инвентарь пользователя. Бросает ValueError / llm.LLMError.
    Если в программе есть перекос по группам мышц, модель получает список проблем и один раз исправляет программу.
    """
    profile = db.get_user_profile(user_id)
    if profile is None:
        raise ValueError("Профиль пользователя не найден — анкета не завершена")
    excluded_ids = _excluded_ids(db.get_exclusions(user_id, datetime.date.today().isoformat()))
    equipment, library_text = _library_context(user_id, profile, excluded_ids)
    messages = [
        {"role": "system", "content": build_generation_prompt(profile, equipment, library_text)},
        {"role": "user", "content": "Составь программу. Ответ — JSON."},
    ]
    weights_range = profile.get("weights_range")

    def issues_of(p: dict) -> list:
        return _check_balance(p, profile, equipment, excluded_ids) + _location_issues(p, profile, _program_day_locations(p, profile))

    raw = llm.chat_json(messages, temperature=0.4, max_tokens=5000)
    prog = normalize_program(raw, weights_range)

    issues = issues_of(prog)
    if issues:
        log.info("Перекосы в программе пользователя %s: %s — прошу модель исправить", user_id, issues)
        retry_messages = messages + [
            {"role": "assistant", "content": json.dumps(raw, ensure_ascii=False)},
            {"role": "user", "content": _balance_feedback(issues)},
        ]
        try:
            fixed = normalize_program(llm.chat_json(retry_messages, temperature=0.3, max_tokens=5000), weights_range)
            if len(issues_of(fixed)) < len(issues):
                prog = fixed
        except (llm.LLMError, ValueError) as exc:  # исправление не вышло — остаёмся с первой версией
            log.warning("Исправление перекоса не удалось: %s", exc)
    prog = _apply_day_locations(prog, profile)
    prog = _strip_excluded(prog, db.get_exclusions(user_id, datetime.date.today().isoformat()))
    return _attach_variants(prog, user_id, profile, excluded_ids)


def _excluded_ids(exclusions: List[Dict[str, Any]]) -> set:
    return {e["exercise_id"] for e in exclusions if e.get("exercise_id")}


def _exclusions_text(exclusions: List[Dict[str, Any]]) -> str:
    lines = []
    for e in exclusions:
        ident = f" [{e['exercise_id']}]" if e.get("exercise_id") else ""
        reason = f" — {e['reason']}" if e.get("reason") else ""
        lines.append(f"- {e['exercise_name']}{ident}{reason}")
    return "\n".join(lines)


def _is_excluded(ex: Dict[str, Any], exclusions: List[Dict[str, Any]]) -> bool:
    keys = {e["exercise_key"] for e in exclusions}
    return db.exercise_key(ex.get("exercise_id"), ex.get("exercise_name")) in keys or \
        (ex.get("exercise_id") in _excluded_ids(exclusions))


def _excluded_names_in(prog: dict, exclusions: List[Dict[str, Any]]) -> List[str]:
    return [ex["exercise_name"] for d in prog["days"] for ex in d["exercises"] if _is_excluded(ex, exclusions)]


def _strip_excluded(prog: dict, exclusions: List[Dict[str, Any]]) -> dict:
    """Последняя гарантия: исключённых упражнений в программе нет, даже если модель их вернула."""
    if not exclusions:
        return prog
    for day in prog["days"]:
        kept = [ex for ex in day["exercises"] if not _is_excluded(ex, exclusions)]
        if not kept:
            raise ValueError(f"В дне «{day['day_name']}» остались бы одни исключённые упражнения")
        day["exercises"] = kept
    return prog


def _parse_exclusions(raw_list: Any, today: datetime.date) -> List[Dict[str, Any]]:
    """Исключения из ответа модели: id проверяется по библиотеке, срок (недели) превращается в дату."""
    result = []
    for item in (raw_list if isinstance(raw_list, list) else [])[:10]:
        if not isinstance(item, dict):
            continue
        ex_id = item.get("exercise_id")
        ex_id = ex_id if isinstance(ex_id, str) and ex_id in exercises_db.EXERCISES_BY_ID else None
        name = _strip_markdown(item.get("exercise_name"))
        if not name and ex_id:
            name = exercises_db.EXERCISES_BY_ID[ex_id]["name"]
        if not name:
            continue
        weeks = _first_number(item.get("weeks"))
        expires = (today + datetime.timedelta(weeks=min(int(weeks), 52))).isoformat() if weeks and weeks >= 1 else None
        result.append({
            "exercise_id": ex_id,
            "exercise_name": exercises_db.EXERCISES_BY_ID[ex_id]["name"] if ex_id else name,
            "reason": _strip_markdown(item.get("reason"))[:200] or None,
            "expires_on": expires,
        })
    return result


def _carry_weights(prog: Dict[str, Any], current: Dict[str, Any], keep_day_names: bool) -> List[Dict[str, Any]]:
    """
    Переносит рабочие веса из текущей программы в новую по названию и id упражнения (а не по тому, что вернула модель).
    keep_day_names — дни новой программы встают на места прежних и получают их названия (по ним ведётся цикл
    тренировок). Возвращает упражнения, которых раньше в программе не было (у них вес пока от модели).
    """
    old_weights: Dict[str, Dict[str, float]] = {
        d["day_name"]: {_ex_key(ex): ex["target_weight"] for ex in d["exercises"]} for d in current["days"]
    }
    all_weights = {k: w for d in old_weights.values() for k, w in d.items()}
    # Для упражнений-вариантов имя берётся из библиотеки (могло измениться), поэтому вес ищем ещё и по id
    old_by_id: Dict[str, Dict[str, float]] = {
        d["day_name"]: {ex["exercise_id"]: ex["target_weight"] for ex in d["exercises"] if ex.get("exercise_id")}
        for d in current["days"]
    }
    all_by_id = {k: w for d in old_by_id.values() for k, w in d.items()}
    # Второй вариант чередуемого упражнения (core.variants) тоже уже «известен»: его вес не теряется при пересборке
    for d in current["days"]:
        for ex in d["exercises"]:
            if ex.get("alt_exercise_id") and ex.get("alt_target_weight"):
                all_by_id.setdefault(ex["alt_exercise_id"], ex["alt_target_weight"])
    new_exercises: List[Dict[str, Any]] = []
    for i, new_day in enumerate(prog["days"]):
        old_day = current["days"][i] if keep_day_names and i < len(current["days"]) else None
        if old_day:
            new_day["day_name"] = old_day["day_name"]
        for ex in new_day["exercises"]:
            key = _ex_key(ex)
            if old_day and key in old_weights[old_day["day_name"]]:
                ex["target_weight"] = old_weights[old_day["day_name"]][key]
            elif key in all_weights:
                ex["target_weight"] = all_weights[key]
            elif old_day and ex.get("exercise_id") in old_by_id[old_day["day_name"]]:
                ex["target_weight"] = old_by_id[old_day["day_name"]][ex["exercise_id"]]
            elif ex.get("exercise_id") in all_by_id:
                ex["target_weight"] = all_by_id[ex["exercise_id"]]
            else:
                new_exercises.append(ex)
    return new_exercises


def _fix_new_weights(
    prog: Dict[str, Any],
    new_exercises: List[Dict[str, Any]],
    weights_range: Optional[dict],
    history: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> None:
    """
    Вес новых упражнений: от модели, но проверенный по родственным упражнениям, которые атлет уже делает.
    Если упражнение возвращается после замены (например, после плато) и по нему есть история, берём последний
    результат атлета, чуть облегчённый, — модели угадывать тут не нужно.
    """
    known: Dict[str, float] = {}
    for d in prog["days"]:
        for ex in d["exercises"]:
            if ex.get("exercise_id") and ex["target_weight"] > 0 and not any(ex is n for n in new_exercises):
                known[ex["exercise_id"]] = ex["target_weight"]
    for ex in new_exercises:
        points = (history or {}).get(db.exercise_key(ex.get("exercise_id"), ex.get("exercise_name")), [])
        last = points[-1]["weight"] if points else 0
        if last and last > 0:
            ex["target_weight"] = weights.returning_weight(last, ex, weights_range)
            continue
        ex["target_weight"] = weights.sanitize_new_weight(ex, ex["target_weight"], known, weights_range)


def _program_json_for_model(prog: Dict[str, Any]) -> str:
    days = [
        {
            "day_name": d["day_name"],
            **({"location": d["location"]} if locations.day_location_of(d) else {}),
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


def _adjust_feedback(issues: list) -> str:
    return (
        "После этой правки в программе появились перекосы:\n- " + "\n- ".join(issues) + "\n\n"
        "Выполни пожелание атлета, но устрани эти перекосы (перераспредели подходы, замени или добавь упражнения), "
        "сохранив число дней, названия дней и всё, чего пожелание не касается. "
        "Верни ПОЛНЫЙ ответ в том же JSON-формате (status, message, overview, exclude, days)."
    )


def adjust_program(user_id: int, request: str, today: Optional[datetime.date] = None) -> Dict[str, Any]:
    """
    Правка активной программы по пожеланию атлета. Возвращает
    {"status": "applied"|"partial"|"declined"|"unclear", "message": str, "program": dict | None, "exclude": list}.
    program (нормализованная, с прежними названиями дней и текущими весами) есть только при applied/partial;
    exclude — упражнения, которые атлет не может/не хочет делать (их надо запомнить: db.add_exclusions).
    После правки проверяется баланс: если она ломает его сильнее, чем было, модель получает один шанс исправить,
    иначе правка отклоняется. Бросает ValueError / llm.LLMError.
    """
    profile = db.get_user_profile(user_id)
    current = db.get_active_program(user_id)
    if profile is None or current is None:
        raise ValueError("Нет профиля или активной программы")
    today = today or datetime.date.today()
    exclusions = db.get_exclusions(user_id, today.isoformat())
    excluded_ids = _excluded_ids(exclusions)
    equipment, library_text = _library_context(user_id, profile, excluded_ids)
    excl_block = (
        "\nИСКЛЮЧЁННЫЕ УПРАЖНЕНИЯ (атлет не может или не хочет их делать, не ставь их):\n" + _exclusions_text(exclusions) + "\n"
        if exclusions else ""
    )
    request = request.strip()[:MAX_ADJUSTMENT_CHARS]
    messages = [
        {"role": "system", "content": build_adjustment_prompt(
            profile, equipment, library_text, _program_json_for_model(current), request, exclusions_text=excl_block)},
        {"role": "user", "content": f"Пожелание атлета: {request}\nОтвет — JSON."},
    ]
    raw = llm.chat_json(messages, temperature=0.3, max_tokens=5000)

    status = str(raw.get("status") or "").strip().lower()
    message = _strip_markdown(raw.get("message"))
    if status in ("declined", "unclear"):
        return {"status": status, "message": message or "Не получилось применить это пожелание. Опиши, пожалуйста, подробнее.",
                "program": None, "exclude": []}
    if status not in ("applied", "partial"):
        raise ValueError(f"Неожиданный status от модели: {status!r}")

    raw.setdefault("title", current["title"])
    wr = profile.get("weights_range")
    prog = normalize_program(raw, wr)
    declined = {
        "status": "declined", "program": None, "exclude": [],
        "message": "Число тренировочных дней в программе я менять не могу — оно задаётся расписанием. "
                   "Чтобы изменить его, напиши «Условия: хочу N дня в неделю» (или пришли /schedule), и я пересоберу программу.",
    }
    if len(prog["days"]) != len(current["days"]):
        return declined

    # Баланс после правки: она не должна ухудшать картину по сравнению с тем, что было
    issues_before = _check_balance(current, profile, equipment, excluded_ids)
    issues = _check_balance(prog, profile, equipment, excluded_ids)
    if len(issues) > len(issues_before):
        log.info("Правка пользователя %s внесла перекосы: %s — прошу модель исправить", user_id, issues)
        retry = messages + [
            {"role": "assistant", "content": json.dumps(raw, ensure_ascii=False)},
            {"role": "user", "content": _adjust_feedback(issues)},
        ]
        try:
            raw2 = llm.chat_json(retry, temperature=0.2, max_tokens=5000)
            status2 = str(raw2.get("status") or "").strip().lower()
            if status2 in ("applied", "partial"):
                raw2.setdefault("title", current["title"])
                fixed = normalize_program(raw2, wr)
                if len(fixed["days"]) == len(current["days"]) and len(_check_balance(fixed, profile, equipment, excluded_ids)) < len(issues):
                    raw, prog, status, message = raw2, fixed, status2, _strip_markdown(raw2.get("message")) or message
                    issues = _check_balance(prog, profile, equipment, excluded_ids)
        except (llm.LLMError, ValueError) as exc:
            log.warning("Исправление перекоса после правки не удалось: %s", exc)
        if len(issues) > len(issues_before):
            return {
                "status": "declined", "program": None, "exclude": [],
                "message": "Такая правка нарушила бы баланс программы: " + "; ".join(issues[:3]) + ". "
                           "Я оставил программу прежней. Попробуй сформулировать иначе, например, «чуть больше» вместо «убери совсем».",
            }

    prog = _apply_day_locations(prog, profile, current)
    prog = _strip_excluded(prog, exclusions)
    # Дни — на тех же местах и с теми же названиями (по ним ведётся цикл тренировок и история отчётов);
    # у упражнений, которые остались в программе, сохраняется текущий рабочий вес.
    new_exercises = _carry_weights(prog, current, keep_day_names=True)
    _fix_new_weights(prog, new_exercises, wr, db.get_weight_history(user_id))
    _attach_variants(prog, user_id, profile, excluded_ids, current)
    prog["overview"] = prog["overview"] or current.get("overview")
    return {"status": status, "message": message or "Готово, программа обновлена.", "program": prog,
            "exclude": _parse_exclusions(raw.get("exclude"), today)}


def _ex_names(prog: Dict[str, Any]) -> Dict[str, str]:
    return {db.exercise_key(ex.get("exercise_id"), ex["exercise_name"]): ex["exercise_name"]
            for d in prog["days"] for ex in d["exercises"]}


def program_diff(old: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, List[str]]:
    """Что поменялось между версиями программы (считает код, а не модель): добавленные и убранные упражнения."""
    before, after = _ex_names(old), _ex_names(new)
    return {
        "added": [name for key, name in after.items() if key not in before],
        "removed": [name for key, name in before.items() if key not in after],
    }


def _rebuild_feedback(issues: list) -> str:
    return (
        "Проверка пересобранной программы нашла проблемы:\n- " + "\n- ".join(issues) + "\n\n"
        "Исправь программу: сохрани базу, формат и всё подходящее, устрани эти проблемы, укладываясь во время каждого дня. "
        "Верни ПОЛНУЮ исправленную программу в том же JSON-формате, включая поля message и overview."
    )


def rebuild_program(
    user_id: int,
    reason: str,
    kind: str = "refresh",
    today: Optional[datetime.date] = None,
    previous_goal: Optional[str] = None,
    explicit_lifts: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """
    Новая версия активной программы: плановое обновление (kind='refresh') или перестройка под изменившиеся условия
    (kind='change'). Модель видит профиль, текущую программу, прогресс по отчётам и исключённые упражнения;
    базовые движения остаются, подходы базы можно разделить между близкими вариантами, часть аксессуаров ротируется.
    Рабочие веса переносит код. Возвращает {"program", "message", "added", "removed"}; ничего в БД не пишет
    (сохраняет вызывающий: db.save_program с parent_program_id). Бросает ValueError / llm.LLMError.
    explicit_lifts — силовые, которые атлет назвал сам ({"bench_press": 100}): они важнее истории отчётов.
    """
    current = db.get_active_program(user_id)
    if db.get_user_profile(user_id) is None or current is None:
        raise ValueError("Нет профиля или активной программы")
    today = today or datetime.date.today()
    progress.refresh_profile_base_lifts(user_id, skip=tuple(explicit_lifts or ()))  # силовые — из истории отчётов
    profile = db.get_user_profile(user_id)
    exclusions = db.get_exclusions(user_id, today.isoformat())
    excluded_ids = _excluded_ids(exclusions)
    wr = profile.get("weights_range")

    equipment, library_text = _library_context(user_id, profile, excluded_ids)
    messages = [
        {"role": "system", "content": build_rebuild_prompt(
            profile, equipment, library_text, _program_json_for_model(current),
            progress.summary_for_model(user_id, current, today), _exclusions_text(exclusions),
            reason, kind=kind, previous_goal=previous_goal)},
        {"role": "user", "content": "Пересобери программу. Ответ — JSON."},
    ]
    expected_days = len(profile.get("training_days") or []) or profile.get("days_per_week")

    def issues_of(p: dict) -> list:
        found = _check_balance(p, profile, equipment, excluded_ids)
        found += [f"упражнение «{n}» атлет исключил — убери его" for n in _excluded_names_in(p, exclusions)]
        found += _location_issues(p, profile, _program_day_locations(p, profile, current))
        if expected_days and len(p["days"]) != expected_days:
            found.append(f"в программе {len(p['days'])} дн., а по расписанию нужно ровно {expected_days}")
        return found

    raw = llm.chat_json(messages, temperature=0.4, max_tokens=6000)
    raw.setdefault("title", current["title"])
    prog = normalize_program(raw, wr)
    issues = issues_of(prog)
    if issues:
        log.info("Пересборка пользователя %s: проблемы %s — прошу модель исправить", user_id, issues)
        retry = messages + [
            {"role": "assistant", "content": json.dumps(raw, ensure_ascii=False)},
            {"role": "user", "content": _rebuild_feedback(issues)},
        ]
        try:
            raw2 = llm.chat_json(retry, temperature=0.3, max_tokens=6000)
            raw2.setdefault("title", current["title"])
            fixed = normalize_program(raw2, wr)
            if len(issues_of(fixed)) < len(issues):
                raw, prog = raw2, fixed
        except (llm.LLMError, ValueError) as exc:
            log.warning("Исправление пересобранной программы не удалось: %s", exc)
    if expected_days and len(prog["days"]) != expected_days:
        raise ValueError(f"Модель не уложилась в {expected_days} дн. по расписанию")

    prog = _apply_day_locations(prog, profile, current)
    prog = _strip_excluded(prog, exclusions)
    # Тот же состав дней — прежние названия на тех же местах (цикл тренировок продолжается без сброса)
    new_exercises = _carry_weights(prog, current, keep_day_names=len(prog["days"]) == len(current["days"]))
    # Силовые, названные атлетом, важнее истории: ставим их в соответствующие базовые упражнения
    for lift, value in (explicit_lifts or {}).items():
        ex_id = progress.BASE_LIFT_EXERCISES.get(lift)
        for d in prog["days"]:
            for ex in d["exercises"]:
                if ex_id and ex.get("exercise_id") == ex_id:
                    ex["target_weight"] = weights.snap_weight(float(value), weights.exercise_kind(ex), wr)
                    new_exercises = [n for n in new_exercises if n is not ex]
    _fix_new_weights(prog, new_exercises, wr, db.get_weight_history(user_id))
    _attach_variants(prog, user_id, profile, excluded_ids, current)
    prog["overview"] = prog["overview"] or current.get("overview")
    diff = program_diff(current, prog)
    return {
        "program": prog,
        "message": _strip_markdown(raw.get("message")) or "Программа обновлена под твои текущие результаты и условия.",
        **diff,
    }


def parse_custom_program(user_id: int, raw_text: str) -> dict:
    """Превращает текст пользователя в программу для сохранения в БД."""
    messages = [
        {"role": "system", "content": CUSTOM_PROGRAM_PROMPT},
        {"role": "user", "content": f"Вот программа атлета:\n{raw_text[:MAX_CUSTOM_PROGRAM_CHARS]}"},
    ]
    prog = normalize_program(llm.chat_json(messages, temperature=0.1, max_tokens=5000))
    return _attach_variants(prog, user_id, db.get_user_profile(user_id))
