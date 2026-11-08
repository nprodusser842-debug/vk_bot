"""
Служебные команды (запускать на компьютере, где работает бот):
  python manage.py list-users          — аккаунты: логин, привязка VK
  python manage.py set-password ЛОГИН  — задать новый пароль (старые входы в вебе закроются)
"""

import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from db import database as db  # noqa: E402
from web import auth  # noqa: E402


def list_users() -> None:
    db.init_db()
    with db.get_connection() as conn:
        rows = conn.execute("""
            SELECT u.user_id, u.fsm_state, c.login,
                   (SELECT external_id FROM identities i WHERE i.user_id = u.user_id AND i.provider = 'vk') AS vk
            FROM users u LEFT JOIN web_credentials c ON c.user_id = u.user_id
            ORDER BY u.created_at
        """).fetchall()
    print(f"{'логин':<20}{'VK ID':<14}{'состояние'}")
    for r in rows:
        print(f"{(r['login'] or '—'):<20}{(r['vk'] or '—'):<14}{r['fsm_state']}")


def set_password(login: str) -> int:
    db.init_db()
    password = getpass.getpass("Новый пароль: ")
    if password != getpass.getpass("Ещё раз: "):
        print("Пароли не совпадают.")
        return 1
    error = auth.validate_password(password, login)
    if error:
        print(f"Пароль не подходит: от {auth.MIN_PASSWORD} до {auth.MAX_PASSWORD} символов, не такой же, как логин.")
        return 1
    if not db.set_password_hash(login, auth.hash_password(password)):
        print(f"Логин «{login}» не найден.")
        return 1
    print("Готово. Старые входы в вебе закрыты.")
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "list-users":
        list_users()
    elif len(sys.argv) == 3 and sys.argv[1] == "set-password":
        sys.exit(set_password(sys.argv[2]))
    else:
        print(__doc__)
        sys.exit(2)
