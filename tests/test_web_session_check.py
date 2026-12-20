"""
Проверка, на которую опирается веб-клиент после входа (reloadIfSessionKept в app.js): перед обновлением страницы он
спрашивает /api/me. Есть сохранённая cookie сессии — там вошедший пользователь (login задан); cookie потерялась
(сайт открыт по http, cookie заблокированы) — там гость без логина, и клиент объясняет причину вместо «просто обновляется».
Запуск из корня проекта:  python -m unittest discover -s tests
"""

import unittest

from test_web import WebCase


class SessionKeptCheckTests(WebCase):
    CREDENTIALS = {"login": "sessiontest", "password": "хорошийпароль-12345"}

    def setUp(self):
        super().setUp()
        self.assertEqual(self.client.post("/api/auth/register", json=self.CREDENTIALS).status_code, 201)
        self.client.post("/api/auth/logout", json={})

    def test_kept_session_reports_login(self):
        self.assertEqual(self.client.post("/api/auth/login", json=self.CREDENTIALS).status_code, 200)
        me = self.client.get("/api/me").get_json()
        self.assertTrue(me["authenticated"])
        self.assertEqual(me["login"], "sessiontest")

    def test_lost_cookie_looks_like_guest_not_logged_in(self):
        self.assertEqual(self.client.post("/api/auth/login", json=self.CREDENTIALS).status_code, 200)
        self.client.delete_cookie("session")            # браузер не сохранил или не прислал cookie
        me = self.client.get("/api/me").get_json()
        self.assertIsNone(me["login"])                  # именно по этому признаку клиент понимает, что вход «потерялся»
        self.assertFalse(me["vk_linked"])


if __name__ == "__main__":
    unittest.main()
