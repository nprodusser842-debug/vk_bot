"""
Места тренировок (зал / дом / улица) и смешанные программы.

Атлет может тренироваться в нескольких местах: у каждого места свой инвентарь, а у каждого тренировочного дня
расписания — своё место. День программы №i ↔ i-й по порядку день расписания (так же, как длительность дня),
поэтому место дня программы = место i-го дня расписания; оно же записывается в строки программы (program_exercises.location).

Модуль ничего не знает про VK и базу: работает с обычными словарями профиля.
"""

import datetime
from collections import Counter
from typing import Any, Dict, Iterable, List, Optional

LOCATIONS = ("gym", "home", "street")
LOCATION_LABELS = {"gym": "Зал", "home": "Дом", "street": "Улица"}
LOCATION_EMOJI = {"gym": "🏋️", "home": "🏠", "street": "🌳"}
# Родительный падеж для фраз «в зале», «дома», «на улице»
LOCATION_PLACE = {"gym": "в зале", "home": "дома", "street": "на улице"}
MIXED = "mixed"


def label(location: Optional[str], emoji: bool = True) -> str:
    """«🏋️ Зал» (пустая строка, если места нет)."""
    if location not in LOCATION_LABELS:
        return ""
    return f"{LOCATION_EMOJI[location]} {LOCATION_LABELS[location]}" if emoji else LOCATION_LABELS[location]


def place(location: Optional[str]) -> str:
    """«в зале» / «дома» / «на улице»."""
    return LOCATION_PLACE.get(location or "", "")


def valid_location(value: Any) -> Optional[str]:
    return value if value in LOCATIONS else None


def ordered(locations: Iterable[str]) -> List[str]:
    """Без дублей и в каноническом порядке: зал, дом, улица."""
    seen = set(locations)
    return [loc for loc in LOCATIONS if loc in seen]


def primary_location(by_day: Dict[int, str], default: str = "gym") -> str:
    """Самое частое место в расписании (при равенстве — первое по каноническому порядку)."""
    counts = Counter(by_day.values())
    if not counts:
        return default
    best = max(counts.values())
    return next(loc for loc in LOCATIONS if counts.get(loc) == best)


def location_type_for(by_day: Dict[int, str], default: str = "gym") -> str:
    """Значение profiles.location_type: место, если оно одно, и 'mixed', если в расписании их несколько."""
    used = ordered(by_day.values())
    if len(used) > 1:
        return MIXED
    return used[0] if used else default


def locations_by_day(profile: Optional[Dict[str, Any]]) -> Dict[int, str]:
    """
    Место по дням недели {0: 'gym', 2: 'street'} для дней расписания.
    Старый профиль (до смешанных программ): все дни проходят в месте location_type.
    """
    profile = profile or {}
    days = list(profile.get("training_days") or [])
    stored = {int(d): loc for d, loc in (profile.get("locations_by_day") or {}).items() if valid_location(loc)}
    fallback = valid_location(profile.get("location_type")) or "gym"
    return {d: stored.get(d, fallback) for d in days}


def day_locations(profile: Optional[Dict[str, Any]]) -> List[str]:
    """Места по дням программы: i-й элемент — место i-го дня расписания (по возрастанию дней недели)."""
    by_day = locations_by_day(profile)
    return [by_day[d] for d in sorted(by_day)]


def is_mixed(profile: Optional[Dict[str, Any]]) -> bool:
    return len(set(day_locations(profile))) > 1


def location_of_weekday(profile: Optional[Dict[str, Any]], weekday: int) -> Optional[str]:
    """Место тренировки в этот день недели (None — если в этот день тренировки нет)."""
    return locations_by_day(profile).get(weekday)


def location_of_date(profile: Optional[Dict[str, Any]], day: datetime.date) -> Optional[str]:
    return location_of_weekday(profile, day.weekday())


def next_slot_location(profile: Optional[Dict[str, Any]], today: datetime.date, include_today: bool = True) -> Optional[str]:
    """
    Место ближайшей тренировки по расписанию: сегодня (если include_today и сегодня тренировочный день)
    или в ближайший следующий тренировочный день. None — расписания нет.
    """
    by_day = locations_by_day(profile)
    if not by_day:
        return None
    for offset in range(0 if include_today else 1, 8):
        loc = by_day.get((today + datetime.timedelta(days=offset)).weekday())
        if loc:
            return loc
    return None


def equipment_by_location(
    profile: Optional[Dict[str, Any]], stored: Optional[Dict[str, List[str]]], union: Iterable[str]
) -> Dict[str, List[str]]:
    """
    Инвентарь по местам, которые реально встречаются в расписании. Если по месту ничего не сохранено
    (старый профиль или единственное место), берётся общий инвентарь атлета.
    """
    used = ordered(day_locations(profile)) or [valid_location((profile or {}).get("location_type")) or "gym"]
    union = sorted(set(union))
    return {loc: sorted(set((stored or {}).get(loc) or union)) for loc in used}


def day_location_of(day: Dict[str, Any]) -> Optional[str]:
    return valid_location(day.get("location"))
