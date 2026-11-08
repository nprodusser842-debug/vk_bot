"""
Веб-канал: принимает сообщения из браузера и передаёт их в тот же router.handle_message, что и VK.
Ответы бота пишутся только в историю переписки (messages), откуда их забирает веб-клиент.
Замок аккаунта и лимит сообщений общие с VK-каналом (см. handlers.router).
"""

import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Optional
from zoneinfo import ZoneInfo

from core import tzutil
from db import database as db
from handlers import router

log = logging.getLogger("trainer-bot.web")

MAX_TEXT_CHARS = 4000
RATE_LIMIT_TEXT = "Слишком много сообщений подряд. Подожди минуту и продолжим."


class WebChat:
    def __init__(self, tz: ZoneInfo, workers: int = 4, executor: Optional[ThreadPoolExecutor] = None):
        self.tz = tz
        self.executor = executor or ThreadPoolExecutor(max_workers=workers)

    def submit(self, user_id: int, text: str) -> str:
        """
        Принимает сообщение: 'ok' — принято (ответ появится в истории), 'limited' — слишком часто, сообщение отброшено.
        Обработка идёт в фоне: генерация программы занимает секунды, браузер просто опрашивает историю.
        """
        verdict = router.check_rate_limit(user_id)
        if verdict == "drop":
            return "limited"
        db.add_message(user_id, "in", text)
        if verdict == "warn":
            db.add_message(user_id, "out", RATE_LIMIT_TEXT)
            return "ok"
        self.executor.submit(self._process, user_id, text)
        return "ok"

    def _process(self, user_id: int, text: str) -> None:
        def send(msg, keyboard=None):
            db.add_message(user_id, "out", msg, keyboard.to_dict() if hasattr(keyboard, "to_dict") else None)

        def send_file(filename, data):
            db.add_message(user_id, "out", "📎 План в Word", file_name=filename, file_data=data)

        with router.user_lock(user_id):
            try:
                router.handle_message(user_id, text, tzutil.now_for(user_id, self.tz), send, send_file)
            except Exception:
                log.exception("Ошибка при обработке веб-сообщения аккаунта %s", user_id)
                try:
                    send(router.GENERIC_ERROR_TEXT)
                except Exception:
                    log.exception("Не удалось сохранить сообщение об ошибке аккаунта %s", user_id)
