"""
Веб: ошибки сервера отдаются JSON-ом (клиент по нему отличает ответ сервера от обрыва связи), попадают в журнал,
а медленные запросы к API видны в логе. Запуск из корня проекта:  python -m unittest discover -s tests
"""

import unittest
from unittest import mock

from test_web import WebCase

from web import app as web_app


class ServerErrorTests(WebCase):
    def test_crash_in_api_returns_json_500_and_is_logged(self):
        with mock.patch.object(web_app.db, "get_messages", side_effect=RuntimeError("база недоступна")):
            self.client.get("/api/me")                                  # заводим гостя
            with self.assertLogs("trainer-bot.web", level="ERROR") as logs:
                resp = self.client.get("/api/messages")
        self.assertEqual(resp.status_code, 500)
        self.assertEqual(resp.get_json(), {"error": "server_error"})
        self.assertTrue(any("/api/messages" in line for line in logs.output))

    def test_http_errors_in_api_are_json(self):
        resp = self.client.post("/api/message", data="x", content_type="text/plain")
        self.assertEqual(resp.status_code, 415)
        self.assertIn("error", resp.get_json())
        self.assertEqual(self.client.get("/api/files/999").status_code, 404)

    def test_unknown_page_keeps_default_404(self):
        resp = self.client.get("/нет-такой-страницы")
        self.assertEqual(resp.status_code, 404)
        self.assertFalse(resp.is_json)

    def test_slow_api_request_is_logged(self):
        with mock.patch.object(web_app, "SLOW_API_SECONDS", -1):        # любой запрос «медленный»
            with self.assertLogs("trainer-bot.web", level="WARNING") as logs:
                self.client.get("/api/me")
        self.assertTrue(any("/api/me" in line for line in logs.output))

    def test_fast_requests_are_not_logged(self):
        with self.assertNoLogs("trainer-bot.web", level="WARNING"):
            self.client.get("/api/me")


if __name__ == "__main__":
    unittest.main()
