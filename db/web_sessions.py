"""
Операции над веб-сессиями, которых нет в db.database (там создание, проверка и выход из одной сессии)."""

from typing import Optional

from db import database as _db


def delete_other_sessions(user_id: int, keep_token: Optional[str]) -> int:
    """Закрывает веб-входы аккаунта на всех устройствах, кроме текущего (keep_token). Возвращает, сколько закрыто."""
    with _db.get_connection() as conn:
        return conn.execute(
            "DELETE FROM web_sessions WHERE user_id = ? AND token_hash != ?",
            (user_id, _db._token_hash(keep_token or "")),
        ).rowcount
