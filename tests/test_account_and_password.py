"""
/аккаунт (одинаково в VK и в вебе), смена пароля в вебе (по старому паролю или после входа через VK — «забыл пароль»),
флаг ready для быстрых кнопок. Запуск из корня проекта:  python -m unittest discover -s tests
"""

import time
import unittest
from unittest import mock

from test_bot import NOW, DbTestCase
from test_web import WebCase

from db import database as db, web_sessions
from handlers import menu, router


class AccountCommandTests(DbTestCase):
    def ask(self, text, uid=1):
        sent = []
        router.handle_message(uid, text, NOW, lambda m, kb=None: sent.append(m))
        return "\n".join(sent)

    def test_account_with_program_and_defaults(self):
        self.make_user_with_program(1)
        text = self.ask("/аккаунт")
        self.assertIn("👤 Твой аккаунт", text)
        self.assertIn("логин и пароль не заданы", text)
        self.assertIn("VK: не привязан", text)
        self.assertIn("Напоминания: включены", text)
        self.assertIn("тренировок в цикле:", text)

    def test_account_shows_login_vk_timezone_and_reminders_off(self):
        self.make_user_with_program(1)
        db.create_credentials(1, "ivan_k", "hash")
        self.assertTrue(db.link_identity(1, "vk", "555"))
        db.set_user_timezone(1, "Asia/Yekaterinburg")
        db.set_reminders_enabled(1, False)
        text = self.ask("/account")
        self.assertIn("логин «ivan_k»", text)
        self.assertIn("VK: привязан ✓", text)
        self.assertIn("Часовой пояс: Asia/Yekaterinburg", text)
        self.assertIn("Напоминания: выключены", text)

    def test_account_without_program(self):
        db.get_or_create_user(2)
        db.finish_onboarding(2, {"goal": "hypertrophy"}, ["bodyweight"])
        self.assertIn("Программа: ещё нет", self.ask("/аккаунт", uid=2))

    def test_menu_button_and_label_work(self):
        self.assertEqual(menu.normalize_label("👤 Аккаунт"), "/account")
        self.assertEqual(menu.normalize_command("/аккаунт"), "/account")
        self.assertIn("👤 Аккаунт", menu.MENU_KEYBOARD.labels())


class PasswordTests(WebCase):
    CREDENTIALS = {"login": "pwuser", "password": "старый-пароль-123"}
    NEW = "новый-пароль-456"

    def setUp(self):
        super().setUp()
        self.assertEqual(self.client.post("/api/auth/register", json=self.CREDENTIALS).status_code, 201)

    def change(self, client, **body):
        return client.post("/api/auth/password", json=body)

    def token(self, client):
        return client.get_cookie("session").value

    def test_requires_login(self):
        self.assertEqual(self.change(self.app.test_client(), new_password=self.NEW).status_code, 401)

    def test_guest_without_login_cannot(self):
        guest = self.app.test_client()
        guest.get("/api/me")
        self.assertEqual(self.change(guest, new_password=self.NEW, old_password="x").status_code, 409)

    def test_change_with_old_password_closes_other_devices_but_keeps_this_one(self):
        other = self.app.test_client()
        self.assertEqual(other.post("/api/auth/login", json=self.CREDENTIALS).status_code, 200)
        other_token = self.token(other)
        resp = self.change(self.client, old_password=self.CREDENTIALS["password"], new_password=self.NEW)
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(db.get_session_user(other_token))                       # чужой вход закрыт
        self.assertIsNotNone(db.get_session_user(self.token(self.client)))        # этот браузер остался в системе
        self.assertEqual(self.app.test_client().post("/api/auth/login", json=self.CREDENTIALS).status_code, 401)
        self.assertEqual(self.app.test_client().post(
            "/api/auth/login", json={"login": "pwuser", "password": self.NEW}).status_code, 200)

    def test_wrong_old_password_is_rejected(self):
        resp = self.change(self.client, old_password="не тот", new_password=self.NEW)
        self.assertEqual((resp.status_code, resp.get_json()["error"]), (401, "bad_credentials"))
        self.assertEqual(self.change(self.client, new_password=self.NEW).status_code, 401)   # без старого — тоже нет

    def test_weak_new_password_is_rejected(self):
        resp = self.change(self.client, old_password=self.CREDENTIALS["password"], new_password="123")
        self.assertEqual((resp.status_code, resp.get_json()["error"]), (400, "bad_password"))
        resp = self.change(self.client, old_password=self.CREDENTIALS["password"], new_password="pwuser")   # как логин
        self.assertEqual(resp.status_code, 400)

    def test_old_password_attempts_are_throttled(self):
        statuses = [self.change(self.client, old_password=f"неверный-{i}", new_password=self.NEW).status_code for i in range(12)]
        self.assertEqual(statuses[0], 401)
        self.assertIn(429, statuses)

    def test_forgotten_password_after_recent_vk_login(self):
        web_sessions.mark_vk_login(self.token(self.client))
        self.assertTrue(self.client.get("/api/me").get_json()["recent_vk_login"])
        resp = self.change(self.client, new_password=self.NEW)                   # старого пароля нет
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.app.test_client().post(
            "/api/auth/login", json={"login": "pwuser", "password": self.NEW}).status_code, 200)

    def test_vk_login_mark_expires(self):
        token = self.token(self.client)
        web_sessions.mark_vk_login(token)
        with mock.patch.object(web_sessions.time, "time", return_value=time.time() + web_sessions.VK_LOGIN_FRESH_SECONDS + 5):
            self.assertFalse(web_sessions.is_recent_vk_login(token))
            self.assertEqual(self.change(self.client, new_password=self.NEW).status_code, 401)

    def test_ordinary_session_is_not_recent_vk_login(self):
        self.assertFalse(self.client.get("/api/me").get_json()["recent_vk_login"])


class ReadyFlagTests(WebCase):
    def test_ready_only_after_questionnaire(self):
        self.assertFalse(self.client.get("/api/me").get_json()["ready"])
        user_id = db.get_session_user(self.client.get_cookie("session").value)
        db.finish_onboarding(user_id, {"goal": "hypertrophy"}, ["bodyweight"])
        self.assertTrue(self.client.get("/api/me").get_json()["ready"])


if __name__ == "__main__":
    unittest.main()
