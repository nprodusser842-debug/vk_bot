"""
Служебные команды (запускать на компьютере, где работает бот):
  python manage.py list-users          — аккаунты: логин, привязка VK
  python manage.py set-password ЛОГИН  — задать новый пароль (старые входы в вебе закроются)
  python manage.py backup [ПАПКА] [СКОЛЬКО_ХРАНИТЬ]
                                       — копия базы данных в ПАПКУ (по умолчанию backups, хранить 14 последних).
                                         Можно запускать, пока бот работает: копия получается целостной.
  python manage.py check-llm           — проверка связи с DeepSeek: ключ, баланс, сеть. Показывает точную причину,
                                         если бот отвечает «сервис временно недоступен».
"""

import datetime
import getpass
import glob
import os
import sqlite3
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


def backup(target_dir: str = "backups", keep: int = 14) -> str:
    """
    Целостная копия базы (встроенный механизм SQLite, а не простое копирование файла — оно при работающем боте
    может дать битую копию). Проверяет копию и удаляет самые старые, оставляя keep последних. Возвращает путь к копии.
    """
    os.makedirs(target_dir, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    path = os.path.join(target_dir, f"fitness_bot-{stamp}.db")
    src = sqlite3.connect(db.DB_FILE)
    dst = sqlite3.connect(path)
    try:
        src.backup(dst)
        if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("Копия не прошла проверку целостности")
    except Exception:
        dst.close()
        src.close()
        if os.path.exists(path):
            os.remove(path)
        raise
    dst.close()
    src.close()
    try:
        os.chmod(path, 0o600)  # в копии пароли (хеши) и личные данные: чужим читать незачем
    except OSError:
        pass
    old = sorted(glob.glob(os.path.join(target_dir, "fitness_bot-*.db")))[:-max(1, keep)]
    for name in old:
        os.remove(name)
    return path


def check_llm() -> int:
    """Один тестовый запрос к модели: либо «всё работает», либо понятная причина сбоя."""
    try:  # .env читаем до импорта core.llm: модель и адрес берутся из окружения при импорте
        from dotenv import load_dotenv

        load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
    except ImportError:
        pass
    from core import llm

    key = os.getenv("DEEPSEEK_API_KEY")
    print(f"Ключ DEEPSEEK_API_KEY: {'задан (' + str(len(key)) + ' симв.)' if key else 'НЕ ЗАДАН'}")
    print(f"Модель: {llm.MODEL}\nАдрес: {llm.BASE_URL}")
    try:
        result = llm.chat_json(
            [{"role": "user", "content": 'Верни JSON-объект {"ok": true}.'}], temperature=0, max_tokens=50
        )
    except llm.LLMError as exc:
        print(f"\nОШИБКА ({exc.kind}): {exc}")
        return 1
    print(f"\nГотово, модель отвечает: {result}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "check-llm":
        sys.exit(check_llm())
    elif len(sys.argv) == 2 and sys.argv[1] == "list-users":
        list_users()
    elif len(sys.argv) == 3 and sys.argv[1] == "set-password":
        sys.exit(set_password(sys.argv[2]))
    elif len(sys.argv) in (2, 3, 4) and sys.argv[1] == "backup":
        if not os.path.exists(db.DB_FILE):
            sys.exit(f"База данных не найдена: {db.DB_FILE}")
        keep_count = int(sys.argv[3]) if len(sys.argv) == 4 and sys.argv[3].isdigit() else 14
        print("Копия сохранена:", backup(sys.argv[2] if len(sys.argv) >= 3 else "backups", keep_count))
    else:
        print(__doc__)
        sys.exit(2)
