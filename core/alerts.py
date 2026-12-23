"""
Оповещения владельца о сбоях модели (DeepSeek): закончились деньги, не принят ключ, нет связи.

Включаются, когда в .env задан ADMIN_VK_ID (числовой id владельца в VK; он должен хотя бы раз написать сообществу).
Без него модуль ничего не делает и в базу не пишет.

Состояние лежит в таблице admin_alerts общей базы, потому что сбои видят оба процесса: бот (VK) и веб (Passenger).
Веб-процесс только кладёт текст в очередь (pending), а отправляет его процесс бота: flush() вызывается из его цикла.
Правила: «чинится только руками» (нет ключа, ключ не принят, нет денег) — сообщаем сразу; сеть, 5xx, лимит запросов, таймаут —
после STREAK_FOR_OTHERS сбоев подряд; не чаще раза в COOLDOWN_SECONDS на один вид сбоя; после восстановления — одно сообщение.
"""

import logging
import os
import time
from typing import Callable, Dict, Optional

from db import database as db

log = logging.getLogger("trainer-bot.alerts")

COOLDOWN_SECONDS = 1800
CRITICAL = {"no_key", "auth", "balance"}
STREAK_FOR_OTHERS = 3
RECOVERED_KIND = "recovered"
RECOVERED_TEXT = "✅ DeepSeek снова работает."

MESSAGES: Dict[str, str] = {
    "balance": "💸 DeepSeek: на счёте закончились деньги. Бот не может составлять программы и разбирать отчёты. "
               "Пополните счёт на platform.deepseek.com — после этого всё заработает само.",
    "auth": "🔑 DeepSeek не принимает ключ. Проверьте DEEPSEEK_API_KEY в файле .env на хостинге и перезапустите бота: "
            "bash ~/vk_bot/restart.sh",
    "no_key": "🔑 Не задан DEEPSEEK_API_KEY. Впишите ключ в файл .env на хостинге и перезапустите бота: "
              "bash ~/vk_bot/restart.sh",
    "network": "📡 Нет связи с api.deepseek.com ({n} сбоя подряд). Возможно, хостинг блокирует исходящие соединения "
               "или проблема у DeepSeek. Проверка: python manage.py health",
    "server": "🛠 Сервер DeepSeek отвечает ошибкой 5xx ({n} сбоя подряд). Обычно проходит само; проверка: python manage.py health",
    "timeout": "⏱ DeepSeek не отвечает вовремя ({n} сбоя подряд). Обычно проходит само; проверка: python manage.py health",
    "rate_limit": "🚦 DeepSeek ограничивает частоту запросов ({n} раза подряд). Обычно проходит само.",
}


def admin_id() -> Optional[int]:
    raw = os.getenv("ADMIN_VK_ID", "").strip()
    return int(raw) if raw.isdigit() else None


def enabled() -> bool:
    return admin_id() is not None


def _ensure(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS admin_alerts ("
        "kind TEXT PRIMARY KEY, streak INTEGER NOT NULL DEFAULT 0, last_sent REAL NOT NULL DEFAULT 0, pending TEXT)"
    )


def record_failure(kind: str) -> None:
    """Запоминает сбой модели; при необходимости ставит оповещение в очередь. Никогда не бросает исключений."""
    if not enabled() or kind not in MESSAGES:
        return
    try:
        now = time.time()
        with db.get_connection() as conn:
            _ensure(conn)
            row = conn.execute("SELECT streak, last_sent FROM admin_alerts WHERE kind = ?", (kind,)).fetchone()
            streak = (row["streak"] if row else 0) + 1
            last_sent = row["last_sent"] if row else 0
            due = (kind in CRITICAL or streak >= STREAK_FOR_OTHERS) and now - last_sent >= COOLDOWN_SECONDS
            if due:
                conn.execute(
                    "INSERT INTO admin_alerts(kind, streak, last_sent, pending) VALUES(?, ?, ?, ?) "
                    "ON CONFLICT(kind) DO UPDATE SET streak = excluded.streak, last_sent = excluded.last_sent, "
                    "pending = excluded.pending",
                    (kind, streak, now, MESSAGES[kind].format(n=streak)),
                )
            else:
                conn.execute(
                    "INSERT INTO admin_alerts(kind, streak) VALUES(?, ?) ON CONFLICT(kind) DO UPDATE SET streak = excluded.streak",
                    (kind, streak),
                )
    except Exception:
        log.exception("Не удалось записать сбой модели для оповещения")


def record_success() -> None:
    """Успешный запрос к модели: сбрасывает счётчики; если владельцу уже писали о сбое — ставит «снова работает»."""
    if not enabled():
        return
    try:
        with db.get_connection() as conn:
            _ensure(conn)
            rows = conn.execute(
                "SELECT last_sent, pending FROM admin_alerts WHERE kind != ? AND (streak > 0 OR last_sent > 0)",
                (RECOVERED_KIND,),
            ).fetchall()
            if not rows:
                return
            delivered = any(r["last_sent"] > 0 and r["pending"] is None for r in rows)   # о сбое владелец уже узнал
            conn.execute("UPDATE admin_alerts SET streak = 0, last_sent = 0, pending = NULL WHERE kind != ?", (RECOVERED_KIND,))
            if delivered:
                conn.execute(
                    "INSERT INTO admin_alerts(kind, pending) VALUES(?, ?) ON CONFLICT(kind) DO UPDATE SET pending = excluded.pending",
                    (RECOVERED_KIND, RECOVERED_TEXT),
                )
    except Exception:
        log.exception("Не удалось сбросить счётчики сбоев модели")


def flush(send: Callable[[int, str], bool]) -> int:
    """Отправляет владельцу накопленные оповещения (зовёт процесс бота). Возвращает, сколько отправлено."""
    owner = admin_id()
    if owner is None:
        return 0
    try:
        with db.get_connection() as conn:
            _ensure(conn)
            rows = conn.execute("SELECT kind, pending FROM admin_alerts WHERE pending IS NOT NULL").fetchall()
        sent = 0
        for row in rows:
            if send(owner, row["pending"]):
                sent += 1
            else:
                log.warning("Не удалось отправить оповещение владельцу (ADMIN_VK_ID=%s): он писал сообществу?", owner)
            with db.get_connection() as conn:   # очищаем в любом случае: повтор раз в 30 секунд забил бы лог
                conn.execute("UPDATE admin_alerts SET pending = NULL WHERE kind = ? AND pending = ?", (row["kind"], row["pending"]))
        return sent
    except Exception:
        log.exception("Ошибка при отправке оповещений владельцу")
        return 0


def status() -> list:
    """Для manage.py health: [(вид сбоя, сбоев подряд, когда последний раз оповещали или 0)]."""
    try:
        with db.get_connection() as conn:
            _ensure(conn)
            return [(r["kind"], r["streak"], r["last_sent"]) for r in
                    conn.execute("SELECT kind, streak, last_sent FROM admin_alerts WHERE streak > 0 OR last_sent > 0")]
    except Exception:
        return []
