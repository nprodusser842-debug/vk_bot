"""
Операции над веб-сессиями, которых нет в db.database (там создание, проверка и выход из одной сессии)."""

import time
from typing import Optional

from db import database as _db

VK_LOGIN_FRESH_SECONDS = 900   # столько минут после входа через VK можно задать новый пароль без старого


def delete_other_sessions(user_id: int, keep_token: Optional[str]) -> int:
    """Закрывает веб-входы аккаунта на всех устройствах, кроме текущего (keep_token). Возвращает, сколько закрыто."""
    with _db.get_connection() as conn:
        return conn.execute(
            "DELETE FROM web_sessions WHERE user_id = ? AND token_hash != ?",
            (user_id, _db._token_hash(keep_token or "")),
        ).rowcount


def _ensure_marks(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS web_session_marks (token_hash TEXT PRIMARY KEY, kind TEXT NOT NULL, created REAL NOT NULL)"
    )


def mark_vk_login(token: Optional[str]) -> None:
    """Запоминает: эта сессия получена входом через VK (код подтверждён в VK). Так можно сбросить забытый пароль."""
    if not token:
        return
    with _db.get_connection() as conn:
        _ensure_marks(conn)
        conn.execute("DELETE FROM web_session_marks WHERE created < ?", (time.time() - 86400,))
        conn.execute("INSERT OR REPLACE INTO web_session_marks(token_hash, kind, created) VALUES(?, 'vk_login', ?)",
                     (_db._token_hash(token), time.time()))


def is_recent_vk_login(token: Optional[str], max_age: int = VK_LOGIN_FRESH_SECONDS) -> bool:
    if not token:
        return False
    with _db.get_connection() as conn:
        _ensure_marks(conn)
        row = conn.execute("SELECT created FROM web_session_marks WHERE token_hash = ? AND kind = 'vk_login'",
                           (_db._token_hash(token),)).fetchone()
    return bool(row and time.time() - row["created"] <= max_age)
