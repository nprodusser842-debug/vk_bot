"""
Периодическое предложение обновить программу (по умолчанию — не раньше чем через 8 недель).
Бот сам программу не меняет: он объясняет, зачем обновление, и ждёт согласия атлета («да» / «позже» / «нет»).
Дубли исключены: отправку предложения защищает reminder_log, а дату следующего предложения хранит профиль.
Модуль не знает про VK: принимает функцию send(user_id, text, keyboard=None).
"""

import datetime
import logging
import os
from typing import Any, Callable, Collection, Dict, List, Optional

from core import progress
from db import database as db

log = logging.getLogger("trainer-bot.refresh")

REFRESH_AFTER_WEEKS = int(os.getenv("REFRESH_AFTER_WEEKS", "8"))
OFFER_HOUR = int(os.getenv("REFRESH_OFFER_HOUR", "19"))   # час предложения (в часовом поясе бота)
REMIND_EVERY_DAYS = int(os.getenv("REFRESH_REMIND_DAYS", "7"))   # как часто напоминать, если не ответил или «позже»
SNOOZE_IGNORED_DAYS = REMIND_EVERY_DAYS   # не ответил — напомним ещё раз через столько дней
SNOOZE_LATER_DAYS = REMIND_EVERY_DAYS     # «позже»
SNOOZE_DECLINED_DAYS = 28  # «нет»
MIN_LOGS_FLOOR = 6         # меньше стольких отчётов программа не «отработана», как бы давно она ни была составлена
MIN_LOGS_SHARE = 0.6       # доля запланированных за срок тренировок, которая должна быть реально отчитана


def _created_date(prog: Dict[str, Any]) -> Optional[datetime.date]:
    try:
        return datetime.date.fromisoformat(str(prog.get("created_at") or "")[:10])
    except ValueError:
        return None


def min_logs_required(days_per_week: Optional[int]) -> int:
    return max(MIN_LOGS_FLOOR, round((days_per_week or 3) * REFRESH_AFTER_WEEKS * MIN_LOGS_SHARE))


def refresh_status(user_id: int, today: datetime.date) -> Optional[Dict[str, Any]]:
    """
    Данные для предложения или None, если пока рано: программа ведётся меньше REFRESH_AFTER_WEEKS недель
    или по ней слишком мало отчётов (атлет почти не тренировался — обновлять нечего).
    """
    prog = db.get_active_program(user_id)
    profile = db.get_user_profile(user_id)
    if not prog or not profile:
        return None
    created = _created_date(prog)
    if created is None:
        return None
    weeks = (today - created).days // 7
    logs = db.count_logs(user_id, prog["id"])
    if weeks < REFRESH_AFTER_WEEKS or logs < min_logs_required(len(profile.get("training_days") or []) or profile.get("days_per_week")):
        return None
    stagnant = [s["name"] for s in progress.stagnant_exercises(db.get_weight_history(user_id, since=created.isoformat()))]
    return {"weeks": weeks, "logs": logs, "stagnant": stagnant}


EXPLANATION = (
    "Зачем обновлять программу: организм привыкает к одному и тому же набору упражнений — прогресс замедляется, "
    "а однообразие надоедает. Свежая нагрузка возвращает рост.\n\n"
    "Что я сделаю:\n"
    "• базовые движения (жим, присед, тяги) оставлю, но подходы можно слегка разнообразить — например, жим штанги и жим гантелей "
    "или классический присед и сумо;\n"
    "• около трети вспомогательных упражнений заменю на другие на те же мышцы;\n"
    "• сохраню твои текущие рабочие веса и учту, что растёт, а что стоит на месте;\n"
    "• старую версию можно вернуть командой /rollback."
)


def remind_phrase() -> str:
    """«через неделю» / «через 10 дн.» — как бот говорит о следующем напоминании."""
    return "через неделю" if SNOOZE_LATER_DAYS == 7 else f"через {SNOOZE_LATER_DAYS} дн."


ANSWER_HINT = (
    "Если что-то изменилось — цель (набор → сушка), вес, дни тренировок, появился новый спорт, — напиши об этом сразу, "
    "например: «Условия: хочу сушку, теперь 4 раза в неделю». Иначе ответь «да», чтобы просто обновить, "
    "«позже» — напомню " + remind_phrase() + ", «нет» — не буду предлагать месяц."
)


def offer_text(status: Optional[Dict[str, Any]] = None) -> str:
    """Текст предложения. status=None — обновление запросил сам атлет (/refresh): без вступления про сроки."""
    head = "🔄 Предлагаю обновить программу."
    if status:
        head = (
            f"🔄 Ты тренируешься по этой программе уже {status['weeks']} нед. (отчётов: {status['logs']}) — самое время её обновить."
        )
        if status["stagnant"]:
            head += "\nВес не растёт в упражнениях: " + ", ".join(status["stagnant"][:5]) + " — начну замену с них."
    return f"{head}\n\n{EXPLANATION}\n\n{ANSWER_HINT}"


def snooze(user_id: int, today: datetime.date, days: int) -> None:
    db.update_profile_fields(user_id, {"refresh_next_offer": (today + datetime.timedelta(days=days)).isoformat()})


def send_refresh_offers(now: datetime.datetime, send: Callable[..., None], keyboard: Optional[Any] = None,
                        users: Optional[Collection[int]] = None) -> int:
    """Вызывать раз в день в OFFER_HOUR: предлагает обновление тем, кому оно уже нужно. Возвращает число предложений."""
    today = now.date()
    sent = 0
    for user_id in db.get_refresh_candidates(today.isoformat()):
        if users is not None and user_id not in users:
            continue
        status = refresh_status(user_id, today)
        if status is None:
            continue
        if not db.claim_reminder(user_id, today.isoformat(), "refresh"):
            continue
        if not db.offer_refresh_state(user_id, {"_ts": now.isoformat()}):
            continue  # атлет сейчас посреди анкеты или другого диалога — не перебиваем
        try:
            text = offer_text(status)
            send(user_id, text, keyboard) if keyboard else send(user_id, text)
            snooze(user_id, today, SNOOZE_IGNORED_DAYS)   # если не ответит — напомним позже, а не завтра
            sent += 1
        except Exception:
            log.exception("Не удалось отправить предложение обновить программу пользователю %s", user_id)
            db.set_fsm(user_id, "ACTIVE", {})
    return sent
