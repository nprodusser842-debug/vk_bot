"""
Веб-чат: гостевые сессии, API сообщений, изоляция пользователей, защита запросов.
Запуск из корня проекта:  python -m unittest discover -s tests -v   (сеть и ключи не нужны)
"""

import datetime
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

from test_bot import DbTestCase

from db import database as db
from handlers import router
from web import app as web_app
from web.service import WebChat


class SyncExecutor:
    """Выполняет задачи сразу, чтобы тест видел ответ бота без ожидания потоков."""
    def submit(self, fn, *args):
        fn(*args)


class WebCase(DbTestCase):
    def setUp(self):
        super().setUp()
        web_app._new_account_hits.clear()
        self.chat = WebChat(ZoneInfo("Europe/Moscow"), executor=SyncExecutor())
        self.app = web_app.create_app(self.chat)
        self.client = self.app.test_client()

    def post(self, client, text, **kw):
        return client.post("/api/message", json={"text": text}, **kw)

    def messages(self, client, after=0):
        return client.get(f"/api/messages?after={after}").get_json()["messages"]

    def user_of(self, client):
        return db.get_session_user(client.get_cookie("session").value)


class SessionTest(WebCase):
    def test_index_and_security_headers(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("AI-тренер", resp.get_data(as_text=True))
        self.assertEqual(resp.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("default-src 'self'", resp.headers["Content-Security-Policy"])
        static = self.client.get("/static/app.js")
        self.assertEqual(static.status_code, 200)
        static.close()
        resp.close()

    def test_me_creates_guest_account_with_httponly_cookie(self):
        resp = self.client.get("/api/me")
        self.assertEqual(resp.get_json(), {"guest": True, "vk_linked": False})
        cookie = resp.headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        first = self.user_of(self.client)
        self.assertGreaterEqual(first, db.WEB_ID_START)
        self.client.get("/api/me")
        self.assertEqual(self.user_of(self.client), first)  # та же сессия — тот же аккаунт

    def test_token_is_stored_only_as_hash(self):
        self.client.get("/api/me")
        token = self.client.get_cookie("session").value
        with db.get_connection() as conn:
            stored = [r[0] for r in conn.execute("SELECT token_hash FROM web_sessions")]
        self.assertNotIn(token, stored)

    def test_bad_cookie_reads_nothing_and_creates_nothing(self):
        self.client.set_cookie("session", "forged-token")
        self.assertEqual(self.messages(self.client), [])
        self.assertEqual(self.client.get("/api/files/1").status_code, 404)
        with db.get_connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], 0)

    def test_session_expires_and_can_be_deleted(self):
        uid = db.create_account()
        token = db.create_session(uid)
        self.assertEqual(db.get_session_user(token), uid)
        with db.get_connection() as conn:
            conn.execute("UPDATE web_sessions SET last_seen = datetime('now', '-91 days')")
        self.assertIsNone(db.get_session_user(token))
        token2 = db.create_session(uid)
        db.delete_session(token2)
        self.assertIsNone(db.get_session_user(token2))

    def test_new_account_rate_limit_per_ip(self):
        with mock.patch.object(web_app, "NEW_ACCOUNTS_PER_HOUR", 2):
            codes = [self.app.test_client().get("/api/me").status_code for _ in range(3)]
        self.assertEqual(codes, [200, 200, 429])


class MessageApiTest(WebCase):
    def test_first_message_starts_onboarding_and_reply_has_buttons(self):
        resp = self.post(self.client, "Привет")
        self.assertEqual(resp.status_code, 202)
        msgs = self.messages(self.client)
        self.assertEqual([m["direction"] for m in msgs][:2], ["in", "out"])
        self.assertIn("персональный AI-тренер", msgs[1]["text"])
        # дальше анкета: у какого-то из ответов бота есть кнопки в нейтральном виде
        self.post(self.client, "Привет")
        with_kb = [m for m in self.messages(self.client) if m["keyboard"]]
        for m in with_kb:
            self.assertTrue(m["keyboard"]["rows"][0][0]["label"])

    def test_incremental_polling(self):
        self.post(self.client, "Привет")
        msgs = self.messages(self.client)
        self.assertEqual(self.messages(self.client, after=msgs[-1]["id"]), [])
        self.post(self.client, "Привет")
        self.assertTrue(self.messages(self.client, after=msgs[-1]["id"]))

    def test_users_are_isolated(self):
        other = self.app.test_client()
        self.post(self.client, "секретное сообщение")
        self.post(other, "Привет")
        self.assertFalse(any("секретное" in m["text"] for m in self.messages(other)))
        self.assertNotEqual(self.user_of(self.client), self.user_of(other))

    def test_validation(self):
        self.assertEqual(self.client.post("/api/message", json={"text": "   "}).status_code, 400)
        self.assertEqual(self.client.post("/api/message", json={"text": 5}).status_code, 400)
        self.assertEqual(self.client.post("/api/message", json=[1]).status_code, 400)
        self.assertEqual(self.client.post("/api/message", data="x", content_type="text/plain").status_code, 415)
        self.assertEqual(self.post(self.client, "я" * 4001).status_code, 413)

    def test_foreign_origin_is_rejected(self):
        resp = self.post(self.client, "Привет", headers={"Origin": "https://evil.example"})
        self.assertEqual(resp.status_code, 403)
        ok = self.post(self.client, "Привет", headers={"Origin": "http://localhost"})
        self.assertEqual(ok.status_code, 202)

    def test_rate_limit(self):
        codes = [self.post(self.client, "привет").status_code for _ in range(12)]
        self.assertEqual(codes[:11], [202] * 11)   # 10 обработано, 11-е — с предупреждением
        self.assertEqual(codes[11], 429)           # дальше молча отбрасываем
        self.assertTrue(any("Слишком много" in m["text"] for m in self.messages(self.client)))

    def test_handler_error_is_reported_to_user(self):
        with mock.patch.object(router, "handle_message", side_effect=RuntimeError("bug")):
            self.post(self.client, "Привет")
        self.assertEqual(self.messages(self.client)[-1]["text"], router.GENERIC_ERROR_TEXT)

    def test_vk_messages_visible_in_web_after_linking(self):
        self.client.get("/api/me")
        uid = self.user_of(self.client)
        self.assertTrue(db.link_identity(uid, "vk", "555"))
        db.add_message(uid, "out", "Напоминание из бота")
        self.assertEqual(self.messages(self.client)[-1]["text"], "Напоминание из бота")
        self.assertTrue(self.client.get("/api/me").get_json()["vk_linked"])


class FileDownloadTest(WebCase):
    def test_owner_downloads_docx_others_cannot(self):
        self.client.get("/api/me")
        uid = self.user_of(self.client)
        mid = db.add_message(uid, "out", "📎", file_name="План тренировок.docx", file_data=b"PKdata")
        resp = self.client.get(f"/api/files/{mid}")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, b"PKdata")
        self.assertIn("wordprocessingml", resp.mimetype)
        self.assertIn("filename*=UTF-8''", resp.headers["Content-Disposition"])
        stranger = self.app.test_client()
        stranger.get("/api/me")
        self.assertEqual(stranger.get(f"/api/files/{mid}").status_code, 404)
        self.assertEqual(self.app.test_client().get(f"/api/files/{mid}").status_code, 404)


class SharedLockTest(unittest.TestCase):
    def test_vk_and_web_share_the_account_lock(self):
        import main
        bot = main.Bot.__new__(main.Bot)
        self.assertIs(bot._user_lock(77), router.user_lock(77))


if __name__ == "__main__":
    unittest.main()
