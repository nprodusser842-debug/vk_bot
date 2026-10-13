"""
Единая точка работы с DeepSeek (OpenAI-совместимый API).
Ключ берётся ТОЛЬКО из переменной окружения DEEPSEEK_API_KEY (файл .env), в коде его быть не должно.
"""

import json
import logging
import os
import re
from typing import Any, Dict, List

log = logging.getLogger("trainer-bot.llm")

MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")

_client = None


class LLMError(Exception):
    """Любая проблема при обращении к модели (сеть, ключ, неразборчивый ответ)."""


def get_client():
    global _client
    if _client is None:
        api_key = os.getenv("DEEPSEEK_API_KEY")
        if not api_key:
            raise LLMError("Не задан DEEPSEEK_API_KEY (см. файл .env)")
        from openai import OpenAI  # импорт здесь, чтобы модуль грузился и без библиотеки (тесты)

        _client = OpenAI(api_key=api_key, base_url=BASE_URL, timeout=60, max_retries=2)
    return _client


def extract_json(text: str) -> Dict[str, Any]:
    """Достаёт JSON-объект из ответа модели (учитывает ```json ...``` и лишний текст вокруг)."""
    if not text or not text.strip():
        raise LLMError("Модель вернула пустой ответ")
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.IGNORECASE)
    try:
        data = json.loads(cleaned)
    except ValueError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start == -1 or end <= start:
            raise LLMError("В ответе модели нет JSON") from None
        try:
            data = json.loads(cleaned[start:end + 1])
        except ValueError as exc:
            raise LLMError(f"Ответ модели — невалидный JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise LLMError("Ответ модели — не JSON-объект")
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
            return extract_json(response.choices[0].message.content)
        except LLMError as exc:
            last_error = exc
            if "DEEPSEEK_API_KEY" in str(exc):
                raise
            log.warning("Попытка %s: %s", attempt, exc)
        except Exception as exc:  # сеть, лимиты, 5xx
            raise LLMError(f"Ошибка запроса к модели: {exc}") from exc
    raise last_error
