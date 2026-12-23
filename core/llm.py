"""
Единая точка работы с DeepSeek (OpenAI-совместимый API).
Ключ берётся ТОЛЬКО из переменной окружения DEEPSEEK_API_KEY (файл .env), в коде его быть не должно.
"""

import json
import logging
import os
import re
from typing import Any, Dict, List

from core import alerts

log = logging.getLogger("trainer-bot.llm")

MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")

_client = None


class LLMError(Exception):
    """
    Любая проблема при обращении к модели (сеть, ключ, неразборчивый ответ).
    kind — причина для логов и диагностики: no_key, auth, balance, rate_limit, timeout, network, server,
    bad_response (модель ответила, но не JSON), unknown.
    """

    def __init__(self, message: str = "", kind: str = "unknown"):
        super().__init__(message)
        self.kind = kind


def classify_error(exc: Exception) -> str:
    """Определяет причину сбоя запроса к DeepSeek по типу исключения библиотеки openai."""
    try:
        import openai
    except ImportError:
        return "unknown"
    if isinstance(exc, openai.APITimeoutError):    # подкласс APIConnectionError, поэтому проверяем раньше
        return "timeout"
    if isinstance(exc, openai.APIConnectionError):
        return "network"
    if isinstance(exc, openai.APIStatusError):
        code = exc.status_code
        if code in (401, 403):
            return "auth"
        if code == 402:
            return "balance"
        if code == 429:
            return "rate_limit"
        if code >= 500:
            return "server"
    return "unknown"


# Запрос к модели не состоялся (деньги не списаны): дневной лимит человека при таком сбое возвращаем
UNBILLED_KINDS = {"no_key", "auth", "balance", "rate_limit", "timeout", "network", "server"}
# Сбой на нашей стороне (деньги, ключ): человеку честно говорим, что это не его вина и быстро не пройдёт
OWNER_SIDE_KINDS = {"no_key", "auth", "balance"}


def is_owner_side(exc: Exception) -> bool:
    return isinstance(exc, LLMError) and exc.kind in OWNER_SIDE_KINDS


KIND_HINTS = {
    "no_key": "не задан DEEPSEEK_API_KEY",
    "auth": "ключ DeepSeek не принят (проверьте DEEPSEEK_API_KEY)",
    "balance": "на счёте DeepSeek закончились деньги (платформа вернула 402)",
    "rate_limit": "превышен лимит запросов DeepSeek (429)",
    "timeout": "DeepSeek не ответил за отведённое время",
    "network": "нет соединения с api.deepseek.com (сеть или блокировка исходящих соединений на хостинге)",
    "server": "сервер DeepSeek вернул ошибку 5xx",
}


def get_client():
    global _client
    if _client is None:
        api_key = os.getenv("DEEPSEEK_API_KEY")
        if not api_key:
            raise LLMError("Не задан DEEPSEEK_API_KEY (см. файл .env)", kind="no_key")
        from openai import OpenAI  # импорт здесь, чтобы модуль грузился и без библиотеки (тесты)

        _client = OpenAI(api_key=api_key, base_url=BASE_URL, timeout=60, max_retries=2)
    return _client


def extract_json(text: str) -> Dict[str, Any]:
    """Достаёт JSON-объект из ответа модели (учитывает ```json ...``` и лишний текст вокруг)."""
    if not text or not text.strip():
        raise LLMError("Модель вернула пустой ответ", kind="bad_response")
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.IGNORECASE)
    try:
        data = json.loads(cleaned)
    except ValueError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start == -1 or end <= start:
            raise LLMError("В ответе модели нет JSON", kind="bad_response") from None
        try:
            data = json.loads(cleaned[start:end + 1])
        except ValueError as exc:
            raise LLMError(f"Ответ модели — невалидный JSON: {exc}", kind="bad_response") from exc
    if not isinstance(data, dict):
        raise LLMError("Ответ модели — не JSON-объект", kind="bad_response")
    return data


def chat_json(messages: List[Dict[str, str]], temperature: float = 0.3, max_tokens: int = 4000) -> Dict[str, Any]:
    """Запрос в JSON-режиме. Один повтор, если модель вернула неразборчивый ответ."""
    last_error: Exception = LLMError("неизвестная ошибка")
    for attempt in (1, 2):
        try:
            response = get_client().chat.completions.create(
                model=MODEL,
                messages=messages,
                response_format={"type": "json_object"},
                temperature=temperature,
                max_tokens=max_tokens,
            )
            data = extract_json(response.choices[0].message.content)
            alerts.record_success()
            return data
        except LLMError as exc:
            last_error = exc
            if exc.kind == "no_key":
                alerts.record_failure("no_key")
                raise
            log.warning("Попытка %s: %s", attempt, exc)
        except Exception as exc:  # сеть, лимиты, 5xx
            kind = classify_error(exc)
            hint = KIND_HINTS.get(kind)
            alerts.record_failure(kind)
            raise LLMError(
                f"Ошибка запроса к модели [{kind}]{': ' + hint if hint else ''}. Подробности: {exc}", kind=kind
            ) from exc
    raise last_error
