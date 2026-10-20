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
from typing import Callable, Optional

from core import coach, variants
from db import database as db

log = logging.getLogger("trainer-bot.reminders")

Send = Callable[[int, str], None]

# Час рассылки (в часовом поясе бота, BOT_TIMEZONE)
EVENING_HOUR = int(os.getenv("REMINDER_EVENING_HOUR", "20"))
MORNING_HOUR = int(os.getenv("REMINDER_MORNING_HOUR", "8"))


def _minutes_hint(user_id: int, weekday: int) -> str:
    profile = db.get_user_profile(user_id) or {}
    minutes = (profile.get("session_minutes_by_day") or {}).get(weekday) or profile.get("session_minutes")
    return f", около {minutes} мин" if minutes else ""


def _expected_day_name(user_id: int) -> Optional[str]:
    """
    Ближайший по циклу день программы для напоминания (None, если определить нельзя). Для смешанной программы
    к названию добавляется место дня: «День 2 · 🌳 Улица» — атлет сразу знает, куда идти и что брать.
    """
    prog = db.get_active_program(user_id)
    if not prog:
        return None
    try:
        # цикл считается от последнего отчёта (у новой версии программы — от отчёта предшественницы), как в /next_workout
        name = coach.expected_day_name(prog, db.get_cycle_log(user_id, prog))
        day = next((d for d in prog["days"] if d["day_name"] == name), None)
        return coach.day_title(day) if day else name
    except Exception:
        return None


MISSED_NOTE = " Прошлую тренировку ты пропустил — не страшно, она переехала на этот день, программа сдвинулась."


def _missed_note(user_id: int, today: datetime.date) -> str:
    """Приписка, если после последнего отчёта была пропущена тренировка по расписанию (тихий пропуск без сообщения боту)."""
    prog = db.get_active_program(user_id)
    if not prog:
        return ""
    try:
        return MISSED_NOTE if coach.missed_slots(user_id, db.get_cycle_log(user_id, prog), today) else ""
    except Exception:
        return ""


def build_evening_text(user_id: int, tomorrow_weekday: int, today: str) -> str:
    profile = db.get_user_profile(user_id) or {}
    today_date = datetime.date.fromisoformat(today)
    # Если сегодня тоже тренировка и отчёта по ней ещё нет, непонятно, какой день будет завтра — не гадаем
    today_pending = today_date.weekday() in (profile.get("training_days") or []) and not db.has_submitted_on(user_id, today)
    day = None if today_pending else _expected_day_name(user_id)
    day_part = f": {day}" if day else ""
    note = "" if today_pending else _missed_note(user_id, today_date)
    return (
        f"🔔 Завтра тренировка{day_part}{_minutes_hint(user_id, tomorrow_weekday)}.{note} "
        "Ляг пораньше, поешь заранее и подготовь форму 💪"
    )


def build_morning_text(user_id: int, weekday: int, today: Optional[datetime.date] = None) -> str:
    day = _expected_day_name(user_id)
    day_part = f": {day}" if day else ""
    note = _missed_note(user_id, today) if today else ""
    return (
        f"☀️ Сегодня тренировка{day_part}{_minutes_hint(user_id, weekday)}.{note} "
        "Тренировка на сегодня — по команде /next_workout, вся программа — /my_program. После тренировки пришли отчёт, и я пересчитаю веса."
    )


def _send_for_weekday(kind: str, weekday: int, local_date: str, build_text: Callable[[int], str], send: Send) -> int:
    """Рассылает напоминания вида kind всем, у кого на weekday (0=Пн..6=Вс) стоит тренировка."""
    sent = 0
    for user_id in db.get_users_for_reminder(weekday):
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


def send_evening_reminders(now: datetime.datetime, send: Send) -> int:
    """Вызывать вечером: предупреждает о тренировке, которая стоит на ЗАВТРА."""
    today = now.date().isoformat()
    tomorrow_wd = (now + datetime.timedelta(days=1)).weekday()
    return _send_for_weekday("evening", tomorrow_wd, today, lambda uid: build_evening_text(uid, tomorrow_wd, today), send)


def send_morning_reminders(now: datetime.datetime, send: Send) -> int:
    """Вызывать утром: предупреждает о тренировке СЕГОДНЯ."""
    weekday = now.weekday()
    return _send_for_weekday(
        "morning", weekday, now.date().isoformat(), lambda uid: build_morning_text(uid, weekday, now.date()), send)
