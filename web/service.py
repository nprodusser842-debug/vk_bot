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
from db import database as db, web_sessions
from handlers import linking, router

log = logging.getLogger("trainer-bot.web")

MAX_TEXT_CHARS = 4000
RATE_LIMIT_TEXT = "Слишком много сообщений подряд. Подожди минуту и продолжим."


class WebChat:
    def __init__(self, tz: ZoneInfo, workers: int = 4, executor: Optional[ThreadPoolExecutor] = None):
        self.tz = tz
        self.executor = executor or ThreadPoolExecutor(max_workers=workers)

    @staticmethod
    def service_reply(user_id: int, text: str, token: Optional[str] = None) -> Optional[str]:
        """
        Команды про веб-версию, которые в VK перехватывает main.py, а в вебе — этот метод: /web и /web_logout.
        Возвращает ответ или None, если сообщение — обычное. В отличие от VK, /web_logout в вебе оставляет текущий вход
        (token — cookie этого браузера) и закрывает остальные: иначе человек вылетел бы из чата, не увидев ответа.
        """
        low = (text or "").strip().lower()
        if linking.is_web_command(low):
            return (
                "Ты уже в веб-версии. Чтобы связать её с VK, нажми на кнопку с логином вверху (или «Войти») → «Привязать VK» "
                "и пришли показанный код боту в VK. Закрыть входы на всех других устройствах — /web_logout."
            )
        if low == "/web_logout":
            count = web_sessions.delete_other_sessions(user_id, token)
            if count:
                return f"Закрыл входы на других устройствах: {count}. Здесь ты остаёшься в системе."
            return "Других открытых входов нет."
        return None

    def submit(self, user_id: int, text: str, token: Optional[str] = None) -> str:
        """
        Принимает сообщение: 'ok' — принято (ответ появится в истории), 'limited' — слишком часто, сообщение отброшено.
        Обработка идёт в фоне: генерация программы занимает секунды, браузер просто опрашивает историю.
        token — cookie сессии этого браузера (нужна для /web_logout).
        """
        verdict = router.check_rate_limit(user_id)
        if verdict == "drop":
            return "limited"
        db.add_message(user_id, "in", text)
        service = self.service_reply(user_id, text, token) if verdict != "warn" else None
        if service is not None:
            db.add_message(user_id, "out", service)
            return "ok"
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
