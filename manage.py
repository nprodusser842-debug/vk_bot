"""
Служебные команды (запускать на компьютере, где работает бот):
  python manage.py list-users          — аккаунты: логин, привязка VK
  python manage.py set-password ЛОГИН  — задать новый пароль (старые входы в вебе закроются)
  python manage.py backup [ПАПКА] [СКОЛЬКО_ХРАНИТЬ]
                                       — копия базы данных в ПАПКУ (по умолчанию backups, хранить 14 последних).
                                         Можно запускать, пока бот работает: копия получается целостной.
  python manage.py check-llm           — проверка связи с DeepSeek: ключ, баланс, сеть. Показывает точную причину,
                                         если бот отвечает «сервис временно недоступен».
  python manage.py cleanup [--vacuum] — убрать старые Word-файлы и сообщения из базы сейчас; --vacuum ещё и сжимает файл
                                         базы (делайте при остановленном боте: kill $(cat ~/vk_bot/bot.pid))
  python manage.py health [--no-llm]   — полный отчёт о состоянии: настройки, база, бот, связь с VK и DeepSeek, бэкапы,
                                         оповещения. --no-llm — не делать тестовый запрос к DeepSeek.
"""

import datetime
import getpass
import glob
import os
import sqlite3
import subprocess
import sys
import time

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


PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))


def cleanup(vacuum: bool = False) -> int:
    """Чистка базы вручную: старые файлы и сообщения (бот делает это раз в сутки сам); по желанию — сжатие файла базы."""
    if not os.path.exists(db.DB_FILE):
        print(f"База данных не найдена: {db.DB_FILE}")
        return 1
    before = os.path.getsize(db.DB_FILE)
    files, messages = db.prune_files(), db.prune_messages()
    print(f"Убрано Word-файлов старше {db.file_retention_days()} дней: {files}; удалено сообщений старше {db.MESSAGE_RETENTION_DAYS} дней: {messages}")
    if vacuum:
        try:
            conn = sqlite3.connect(db.DB_FILE, timeout=60)
            try:
                conn.execute("VACUUM")
            finally:
                conn.close()
        except sqlite3.OperationalError as exc:
            print(f"Сжать базу не удалось ({exc}). Остановите бота и повторите: kill $(cat ~/vk_bot/bot.pid)")
            return 1
    after = os.path.getsize(db.DB_FILE)
    print(f"Размер базы: {before / 1_048_576:.1f} МБ -> {after / 1_048_576:.1f} МБ"
          + ("" if vacuum else " (файл не уменьшается, пока не сделать --vacuum; освобождённое место используется заново)"))
    return 0


def _load_env() -> None:
    try:
        from dotenv import load_dotenv

        load_dotenv(os.path.join(PROJECT_DIR, ".env"))
    except ImportError:
        pass


def _process_info(pid: int):
    """(жив ли процесс, сколько он работает). «Зомби» считается неживым."""
    try:
        os.kill(pid, 0)
    except OSError:
        return False, ""
    try:
        out = subprocess.run(["ps", "-o", "stat=,etime=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout.split()
    except Exception:
        return True, ""
    if not out:
        return False, ""
    return out[0][:1] != "Z", out[1] if len(out) > 1 else ""


def _check_vk(token: str) -> str:
    """Один лёгкий запрос к VK API. Возвращает пустую строку, если всё хорошо, иначе — причину."""
    try:
        import vk_api

        session = vk_api.VkApi(token=token)
        original = session.http.request
        session.http.request = lambda *args, **kwargs: original(*args, **{"timeout": 10, **kwargs})
        session.method("groups.getById")
        return ""
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"


def _check_deepseek():
    """(None, '') — модель отвечает; иначе (вид сбоя, подробности)."""
    from core import llm

    try:
        llm.chat_json([{"role": "user", "content": 'Верни JSON-объект {"ok": true}.'}], temperature=0, max_tokens=50)
        return None, ""
    except llm.LLMError as exc:
        return exc.kind, str(exc)


def _newest_backup():
    candidates = [os.getenv("BACKUP_DIR", "").strip(), os.path.join(PROJECT_DIR, "backups"),
                  os.path.join(os.path.dirname(PROJECT_DIR), "vk_backups")]
    files = []
    for folder in candidates:
        if folder:
            files += glob.glob(os.path.join(folder, "fitness_bot-*.db"))
    return max(files, key=os.path.getmtime) if files else None


def collect_health(llm_check: bool = True) -> list:
    """Проверки состояния. Возвращает [(уровень, текст)], уровень: ok | warn | fail."""
    from core import alerts

    results = []

    def add(level: str, text: str) -> None:
        results.append((level, text))

    # 1. Настройки
    for name in ("VK_TOKEN", "DEEPSEEK_API_KEY"):
        add("ok" if os.getenv(name, "").strip() else "fail", f"{name} {'задан' if os.getenv(name, '').strip() else 'НЕ ЗАДАН (впишите в .env)'}")
    if alerts.enabled():
        add("ok", f"оповещения о сбоях включены (ADMIN_VK_ID={alerts.admin_id()})")
    else:
        add("warn", "оповещения о сбоях выключены: задайте в .env ADMIN_VK_ID (ваш числовой id в VK)")

    # 2. База данных
    if not os.path.exists(db.DB_FILE):
        add("fail", f"база данных не найдена: {db.DB_FILE}")
    else:
        try:
            conn = sqlite3.connect(f"file:{db.DB_FILE}?mode=ro", uri=True)
            try:
                integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
                users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
                msgs, files, file_bytes = conn.execute(
                    "SELECT COUNT(*), COUNT(file_data), COALESCE(SUM(LENGTH(file_data)), 0) FROM messages").fetchone()
            finally:
                conn.close()
            size_mb = os.path.getsize(db.DB_FILE) / 1_048_576
            add("ok" if integrity == "ok" else "fail", f"база: целостность {integrity}, {size_mb:.1f} МБ, людей {users}, сообщений {msgs}")
            add("warn" if file_bytes > 100 * 1_048_576 else "ok", f"Word-файлов в базе: {files} ({file_bytes / 1_048_576:.1f} МБ)")
        except Exception as exc:
            add("fail", f"базу не удалось проверить: {exc}")

    # 3. Процесс бота
    pid_file = os.path.join(PROJECT_DIR, "bot.pid")
    try:
        with open(pid_file) as f:
            pid = int(f.read().strip())
        alive, uptime = _process_info(pid)
    except (OSError, ValueError):
        pid, alive, uptime = None, False, ""
    if alive:
        add("ok", f"бот запущен (PID {pid}, работает {uptime or '?'})")
    else:
        add("fail", "бот не запущен: bash ~/vk_bot/restart.sh")

    # 4. VK
    token = os.getenv("VK_TOKEN", "").strip()
    if token:
        problem = _check_vk(token)
        add("ok" if not problem else "fail", "связь с VK API в порядке" if not problem else f"VK API не отвечает: {problem}")

    # 5. DeepSeek
    if llm_check and os.getenv("DEEPSEEK_API_KEY", "").strip():
        kind, detail = _check_deepseek()
        add("ok" if kind is None else "fail", "DeepSeek отвечает" if kind is None else f"DeepSeek: {kind}. {detail}")
    elif not llm_check:
        add("warn", "тестовый запрос к DeepSeek пропущен (--no-llm)")

    # 6. Бэкапы
    newest = _newest_backup()
    if newest is None:
        add("warn", "резервных копий базы не найдено (python manage.py backup ~/vk_backups 14, лучше по расписанию)")
    else:
        age_h = (time.time() - os.path.getmtime(newest)) / 3600
        add("ok" if age_h <= 48 else "warn", f"последняя копия базы: {os.path.basename(newest)} ({age_h:.0f} ч назад)")

    # 7. Накопленные сбои модели
    for kind, streak, last_sent in alerts.status():
        when = f", владельца оповещали {datetime.datetime.fromtimestamp(last_sent):%d.%m %H:%M}" if last_sent else ""
        add("warn", f"сбои модели «{kind}»: {streak} подряд{when}")
    return results


def health(llm_check: bool = True) -> int:
    _load_env()
    icons = {"ok": "✅", "warn": "⚠️ ", "fail": "❌"}
    results = collect_health(llm_check)
    for level, text in results:
        print(f"{icons[level]} {text}")
    fails = sum(1 for level, _ in results if level == "fail")
    warns = sum(1 for level, _ in results if level == "warn")
    print(f"\nИтого: {'всё в порядке' if not fails and not warns else f'проблем {fails}, замечаний {warns}'}")
    return 1 if fails else 0


if __name__ == "__main__":
    if len(sys.argv) in (2, 3) and sys.argv[1] == "cleanup":
        sys.exit(cleanup("--vacuum" in sys.argv[2:]))
    elif len(sys.argv) in (2, 3) and sys.argv[1] == "health":
        sys.exit(health("--no-llm" not in sys.argv[2:]))
    elif len(sys.argv) == 2 and sys.argv[1] == "check-llm":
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
