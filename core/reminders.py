# reminders.py
"""
Напоминания о тренировках: вечером накануне тренировочного дня и утром в сам день.

Логика не привязана к VK: принимает функцию send(user_id, text) и момент времени "now"
в часовом поясе бота, поэтому легко тестируется и может вызываться из любого планировщика.
Идемпотентность (чтобы не продублировать напоминание при перезапуске бота или повторной
проверке в том же часе) обеспечивает db.claim_reminder — атомарная вставка в reminder_log.

Сами программы в напоминаниях не пересылаются: только день, время и короткая подсказка.
"""

import datetime
import logging
import os
from typing import Callable, Collection, Optional

from core import coach, variants
from db import database as db

log = logging.getLogger("trainer-bot.reminders")

Send = Callable[[int, str], None]

# Час рассылки (в часовом поясе бота, BOT_TIMEZONE)
EVENING_HOUR = int(os.getenv("REMINDER_EVENING_HOUR", "20"))
MORNING_HOUR = int(os.getenv("REMINDER_MORNING_HOUR", "8"))


def _minutes_hint(user_id: int, weekday: int) -> str:
    profile = db.get_user_profile(user_id) or {}
    rng = (profile.get("session_ranges_by_day") or {}).get(weekday)
    if rng:
        return f", около {rng[0]}–{rng[1]} мин"
    minutes = (profile.get("session_minutes_by_day") or {}).get(weekday) or profile.get("session_minutes")
    return f", около {minutes} мин" if minutes else ""


def _expected_day_name(user_id: int, when: Optional[datetime.date] = None) -> Optional[str]:
    """
    Ближайший по циклу день программы для напоминания (None, если определить нельзя). Для смешанной программы
    к названию добавляется место дня: «День 2 · 🌳 Улица» — атлет сразу знает, куда идти и что брать.
    when — дата тренировки: у новой программы без отчётов день определяется по ней (см. coach.cycle_day_name).
    """
    prog = db.get_active_program(user_id)
    if not prog:
        return None
    try:
        # цикл от последнего отчёта или пропуска (как в /next_workout), у новой версии программы — от предшественницы
        name = coach.cycle_day_name(user_id, prog, when)
        day = next((d for d in prog["days"] if d["day_name"] == name), None)
        return coach.day_title(day) if day else name
    except Exception:
        return None


def build_evening_text(user_id: int, tomorrow_weekday: int, today: str) -> str:
    profile = db.get_user_profile(user_id) or {}
    today_weekday = datetime.date.fromisoformat(today).weekday()
    # Если сегодня тоже тренировка и отчёта по ней ещё нет, непонятно, какой день будет завтра — не гадаем
    today_pending = today_weekday in (profile.get("training_days") or []) and not db.has_submitted_on(user_id, today)
    day = None if today_pending else _expected_day_name(user_id, datetime.date.fromisoformat(today) + datetime.timedelta(days=1))
    day_part = f": {day}" if day else ""
    return (
        f"🔔 Завтра тренировка{day_part}{_minutes_hint(user_id, tomorrow_weekday)}. "
        "Ляг пораньше, поешь заранее и подготовь форму 💪"
    )


def _has_unresolved_slot(user_id: int, today: datetime.date) -> bool:
    """Есть прошедшая тренировка без отчёта и без пропуска: какой день сегодня, пока непонятно."""
    prog = db.get_active_program(user_id)
    return bool(prog and coach.unresolved_slots(user_id, today, db.get_cycle_log(user_id, prog)))


def build_morning_text(user_id: int, weekday: int, today: Optional[datetime.date] = None) -> str:
    # вчерашняя тренировка ещё не разобрана (отчёт или пропуск) — день не называем, чтобы не гадать
    day = None if today and _has_unresolved_slot(user_id, today) else _expected_day_name(user_id, today)
    day_part = f": {day}" if day else ""
    return (
        f"☀️ Сегодня тренировка{day_part}{_minutes_hint(user_id, weekday)}. "
        "Тренировка на сегодня — по команде /next_workout, вся программа — /my_program. После тренировки пришли отчёт, и я пересчитаю веса."
    )


def _send_for_weekday(kind: str, weekday: int, local_date: str, build_text: Callable[[int], str], send: Send,
                      users: Optional[Collection[int]] = None) -> int:
    """Рассылает напоминания вида kind всем, у кого на weekday (0=Пн..6=Вс) стоит тренировка."""
    sent = 0
    for user_id in db.get_users_for_reminder(weekday):
        if users is not None and user_id not in users:
            continue  # рассылка идёт по часовым поясам: этот человек в другой группе
        if not db.get_active_program(user_id):
            continue  # анкета пройдена, но программы нет — напоминать не о чем
        if kind == "morning" and db.has_submitted_on(user_id, local_date):
            continue  # уже потренировался и отчитался — утреннее напоминание не нужно
        if not db.claim_reminder(user_id, local_date, kind):
            continue  # уже отправляли сегодня этот тип напоминания
        try:
            variants.sync_week(user_id, datetime.date.fromisoformat(local_date))
            send(user_id, build_text(user_id))
            sent += 1
        except Exception:
            log.exception("Не удалось отправить напоминание (%s) пользователю %s", kind, user_id)
    return sent


def send_evening_reminders(now: datetime.datetime, send: Send, users: Optional[Collection[int]] = None) -> int:
    """Вызывать вечером: предупреждает о тренировке, которая стоит на ЗАВТРА."""
    today = now.date().isoformat()
    tomorrow_wd = (now + datetime.timedelta(days=1)).weekday()
    return _send_for_weekday("evening", tomorrow_wd, today, lambda uid: build_evening_text(uid, tomorrow_wd, today), send, users)


def send_morning_reminders(now: datetime.datetime, send: Send, users: Optional[Collection[int]] = None) -> int:
    """Вызывать утром: предупреждает о тренировке СЕГОДНЯ."""
    weekday = now.weekday()
    return _send_for_weekday(
        "morning", weekday, now.date().isoformat(), lambda uid: build_morning_text(uid, weekday, now.date()), send, users)
