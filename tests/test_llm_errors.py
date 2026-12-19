"""
Тесты классификации ошибок модели (core/llm.py): по логу и по команде check-llm видно точную причину сбоя.
Сеть и ключи не нужны.  Запуск из корня проекта:  python -m unittest discover -s tests
"""

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core import llm  # noqa: E402

try:
    import httpx
    import openai
except ImportError:  # без библиотек классифицировать нечего
    openai = None


def _status_error(cls, code):
    request = httpx.Request("POST", "https://api.deepseek.com/chat/completions")
    response = httpx.Response(code, request=request)
    return cls("ошибка", response=response, body=None)


@unittest.skipIf(openai is None, "библиотека openai не установлена")
class ClassifyErrorTests(unittest.TestCase):
    def test_status_codes(self):
        cases = [
            (openai.AuthenticationError, 401, "auth"),
            (openai.PermissionDeniedError, 403, "auth"),
            (openai.APIStatusError, 402, "balance"),
            (openai.RateLimitError, 429, "rate_limit"),
            (openai.InternalServerError, 503, "server"),
        ]
        for cls, code, kind in cases:
            with self.subTest(code=code):
                self.assertEqual(llm.classify_error(_status_error(cls, code)), kind)

    def test_network_and_timeout(self):
        request = httpx.Request("POST", "https://api.deepseek.com/chat/completions")
        self.assertEqual(llm.classify_error(openai.APIConnectionError(request=request)), "network")
        self.assertEqual(llm.classify_error(openai.APITimeoutError(request=request)), "timeout")

    def test_other_exception_is_unknown(self):
        self.assertEqual(llm.classify_error(ValueError("что-то")), "unknown")


class ChatJsonErrorTests(unittest.TestCase):
    def _client_raising(self, exc):
        client = mock.Mock()
        client.chat.completions.create.side_effect = exc
        return client

    @unittest.skipIf(openai is None, "библиотека openai не установлена")
    def test_balance_error_carries_kind_and_hint(self):
        client = self._client_raising(_status_error(openai.APIStatusError, 402))
        with mock.patch.object(llm, "get_client", return_value=client):
            with self.assertRaises(llm.LLMError) as ctx:
                llm.chat_json([{"role": "user", "content": "x"}])
        self.assertEqual(ctx.exception.kind, "balance")
        self.assertIn("402", str(ctx.exception))

    def test_missing_key_is_not_retried(self):
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}):
            with mock.patch.object(llm, "_client", None):
                with self.assertRaises(llm.LLMError) as ctx:
                    llm.chat_json([{"role": "user", "content": "x"}])
        self.assertEqual(ctx.exception.kind, "no_key")

    def test_unparsable_answer_is_bad_response_after_two_attempts(self):
        reply = mock.Mock()
        reply.choices = [mock.Mock(message=mock.Mock(content="не json"))]
        client = mock.Mock()
        client.chat.completions.create.return_value = reply
        with mock.patch.object(llm, "get_client", return_value=client):
            with self.assertRaises(llm.LLMError) as ctx:
                llm.chat_json([{"role": "user", "content": "x"}])
        self.assertEqual(ctx.exception.kind, "bad_response")
        self.assertEqual(client.chat.completions.create.call_count, 2)


if __name__ == "__main__":
    unittest.main()
