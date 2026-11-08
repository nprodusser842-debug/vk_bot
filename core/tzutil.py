"""
Часовой пояс человека. У каждого аккаунта может быть свой (users.timezone); если не задан — пояс бота (BOT_TIMEZONE).
По нему считаются «сегодня/завтра», время напоминаний и дни тренировок.
"""

import datetime
import re
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from db import database as db

# Названия, которые люди пишут в чат: у VK-пользователей нет браузера, который сам скажет пояс
_ALIASES = {
    "калининград": "Europe/Kaliningrad", "москва": "Europe/Moscow", "питер": "Europe/Moscow",
    "санкт-петербург": "Europe/Moscow", "минск": "Europe/Minsk", "киев": "Europe/Kyiv",
    "самара": "Europe/Samara", "екатеринбург": "Asia/Yekaterinburg", "челябинск": "Asia/Yekaterinburg",
    "пермь": "Asia/Yekaterinburg", "тюмень": "Asia/Yekaterinburg", "омск": "Asia/Omsk",
    "новосибирск": "Asia/Novosibirsk", "красноярск": "Asia/Krasnoyarsk", "иркутск": "Asia/Irkutsk",
    "якутск": "Asia/Yakutsk", "чита": "Asia/Chita", "владивосток": "Asia/Vladivostok",
    "хабаровск": "Asia/Vladivostok", "магадан": "Asia/Magadan", "сахалин": "Asia/Sakhalin",
    "камчатка": "Asia/Kamchatka", "алматы": "Asia/Almaty", "ташкент": "Asia/Tashkent",
    "баку": "Asia/Baku", "тбилиси": "Asia/Tbilisi", "ереван": "Asia/Yerevan",
}
_OFFSET_RE = re.compile(r"^(?:utc|gmt|мск)?\s*([+-])\s*(\d{1,2})(?::?00)?$")


def parse_timezone(text: str) -> Optional[str]:
    """
    Превращает ввод человека в IANA-имя пояса или None, если не понял. Понимает: «Asia/Yekaterinburg»,
    города («Екатеринбург»), смещение от UTC («+5», «UTC+5») и от Москвы («МСК+2»).
    """
    raw = (text or "").strip()
    if not raw or len(raw) > 60:
        return None
    low = raw.lower().replace("ё", "е")
    if low in _ALIASES:
        return _ALIASES[low]
    m = _OFFSET_RE.match(low)
    if m:
        value = int(m.group(2)) * (1 if m.group(1) == "+" else -1)
        if low.startswith("мск"):
            value += 3  # «МСК+2» — это UTC+5
        if not -12 <= value <= 14:
            return None
        # В названиях Etc/GMT знак обратный: Etc/GMT-5 — это UTC+5
        return "UTC" if value == 0 else f"Etc/GMT{'-' if value > 0 else '+'}{abs(value)}"
    return raw if is_valid(raw) else None


def is_valid(name: Optional[str]) -> bool:
    if not name or len(name) > 60 or not re.match(r"^[A-Za-z0-9_+\-/]+$", name):
        return False
    try:
        ZoneInfo(name)
        return True
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False


def zone_for(user_id: int, default: ZoneInfo) -> ZoneInfo:
    """Пояс аккаунта; если не задан или повреждён — пояс бота."""
    name = db.get_user_timezone(user_id)
    if name and is_valid(name):
        return ZoneInfo(name)
    return default


def now_for(user_id: int, default: ZoneInfo) -> datetime.datetime:
    return datetime.datetime.now(zone_for(user_id, default))
