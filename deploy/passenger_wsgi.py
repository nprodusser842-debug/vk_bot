"""
Запуск веб-версии бота на виртуальном хостинге (Passenger). Скопируйте этот файл в корневую папку сайта
(не в папку проекта) и замените u0000000 в BASE на логин хостинга.
Бот (VK) при этом работает отдельным процессом (keep_alive.sh), а база данных у них общая.
"""

import inspect
import os
import sys

BASE = "/var/www/u0000000/data"          # <-- замените u0000000 на логин вашего хостинга
PROJECT = os.path.join(BASE, "vk_bot")
INTERP = os.path.join(BASE, "botenv", "bin", "python")

# Переключаемся на Python из нашего окружения (как в инструкции reg.ru для Flask)
if os.path.exists(INTERP) and sys.executable != INTERP:
    os.execl(INTERP, INTERP, *sys.argv)

sys.path.insert(0, PROJECT)
os.chdir(PROJECT)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(PROJECT, ".env"))

from zoneinfo import ZoneInfo  # noqa: E402

from db import database as db  # noqa: E402
from web import app as web_app  # noqa: E402
from web.service import WebChat  # noqa: E402


def _on(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() not in ("0", "false", "no")


db.init_db()
_group = os.getenv("VK_GROUP_ID", "").strip().lstrip("-")
if _group.isdigit():
    web_app.settings["vk_group_id"] = int(_group)   # ссылка «Открыть VK» на странице входа

_options = dict(
    secure_cookies=True,
    invite_code=os.getenv("WEB_INVITE_CODE", "").strip() or None,
    allow_guests=_on("WEB_ALLOW_GUESTS", "1"),
    allow_vk_login=_on("WEB_VK_LOGIN", "1"),
    # Сайт стоит за прокси хостинга: настоящий адрес посетителя берём из его заголовков.
    # Если из-за этого не работают вход или отправка сообщений (ошибка 403), добавьте в .env: WEB_TRUST_PROXY=0
    trust_proxy=_on("WEB_TRUST_PROXY", "1"),
)
# Не передаём настройки, которых нет в этой версии кода
_known = inspect.signature(web_app.create_app).parameters
_options = {k: v for k, v in _options.items() if k in _known}

# Имя именно application — этого требует Passenger
application = web_app.create_app(
    WebChat(ZoneInfo(os.getenv("BOT_TIMEZONE", "Europe/Moscow")), workers=int(os.getenv("BOT_WORKERS", "2") or 2)),
    **_options,
)
