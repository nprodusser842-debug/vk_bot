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
        web_app._login_throttle.clear()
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

    def test_csp_allows_only_gif_hosts_for_images(self):
        resp = self.client.get("/")
        csp = resp.headers["Content-Security-Policy"]
        resp.close()
        self.assertIn("img-src 'self' data: https://cdn.jsdelivr.net https://raw.githubusercontent.com", csp)
        self.assertNotIn("script-src", csp)                  # скрипты по-прежнему только свои (default-src 'self')
        self.assertNotIn("unsafe-inline", csp)
        from core import exercise_videos
        self.assertTrue(exercise_videos.BASE_URL.startswith(("https://cdn.jsdelivr.net/", "https://raw.githubusercontent.com/")))
        for name in ("richtext.js", "app.js"):
            static = self.client.get("/static/" + name)
            self.assertEqual(static.status_code, 200, name)
            static.close()

    def test_me_creates_guest_account_with_httponly_cookie(self):
        resp = self.client.get("/api/me")
        info = resp.get_json()
        self.assertTrue(info["authenticated"] and info["guest"])
        self.assertEqual((info["login"], info["vk_linked"]), (None, False))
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


class AuthTest(WebCase):
    GOOD = {"login": "Ivan_K", "password": "correct horse"}

    def register(self, client, **over):
        return client.post("/api/auth/register", json={**self.GOOD, **over})

    def login(self, client, **over):
        return client.post("/api/auth/login", json={**self.GOOD, **over})

    def test_guest_registration_keeps_history_and_account(self):
        self.post(self.client, "Привет")
        guest_id = self.user_of(self.client)
        old_cookie = self.client.get_cookie("session").value
        resp = self.register(self.client)
        self.assertEqual(resp.status_code, 201)
        info = resp.get_json()
        self.assertEqual((info["login"], info["guest"]), ("Ivan_K", False))
        self.assertEqual(self.user_of(self.client), guest_id)          # тот же аккаунт, данные на месте
        self.assertTrue(any(m["direction"] == "in" for m in self.messages(self.client)))
        self.assertNotEqual(self.client.get_cookie("session").value, old_cookie)  # токен обновлён
        self.assertIsNone(db.get_session_user(old_cookie))

    def test_login_from_another_browser_sees_same_conversation(self):
        self.post(self.client, "Привет")
        self.register(self.client)
        second = self.app.test_client()
        self.assertEqual(self.login(second).status_code, 200)
        self.assertEqual(self.user_of(second), self.user_of(self.client))
        self.assertEqual([m["id"] for m in self.messages(second)], [m["id"] for m in self.messages(self.client)])

    def test_register_without_session_creates_new_account(self):
        fresh = self.app.test_client()
        self.assertEqual(self.register(fresh).status_code, 201)
        self.assertGreaterEqual(self.user_of(fresh), db.WEB_ID_START)

    def test_login_is_case_insensitive_and_unique(self):
        self.register(self.client)
        self.assertEqual(self.register(self.app.test_client(), login="ivan_k").status_code, 409)
        self.assertEqual(self.login(self.app.test_client(), login="IVAN_K").status_code, 200)

    def test_failed_duplicate_registration_leaves_no_orphan_account(self):
        self.register(self.client)
        with db.get_connection() as conn:
            before = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        self.assertEqual(self.register(self.app.test_client()).status_code, 409)
        with db.get_connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], before)

    def test_registered_user_cannot_register_again(self):
        self.register(self.client)
        self.assertEqual(self.register(self.client, login="other_name").status_code, 409)

    def test_input_validation(self):
        for over in ({"login": "ab"}, {"login": "bad login!"}, {"login": "я" * 5}, {"login": None},
                     {"password": "short"}, {"password": "x" * 129}, {"password": 12345678}, {"login": "ivan_kuz", "password": "IVAN_KUZ"}):
            self.assertEqual(self.register(self.app.test_client(), **over).status_code, 400, over)

    def test_password_is_stored_hashed(self):
        self.register(self.client)
        stored = db.get_credentials_by_login("ivan_k")["password_hash"]
        self.assertNotIn(self.GOOD["password"], stored)
        self.assertTrue(stored.startswith("scrypt$"))

    def test_wrong_credentials_do_not_reveal_which_part_is_wrong(self):
        self.register(self.client)
        wrong_pw = self.login(self.app.test_client(), password="wrong password")
        no_user = self.login(self.app.test_client(), login="nobody_here")
        self.assertEqual((wrong_pw.status_code, no_user.status_code), (401, 401))
        self.assertEqual(wrong_pw.get_json(), no_user.get_json())

    def test_login_throttle_blocks_after_repeated_failures(self):
        self.register(self.client)
        codes = [self.login(self.app.test_client(), password="wrong password").status_code for _ in range(6)]
        self.assertEqual(codes, [401] * 5 + [429])
        self.assertEqual(self.login(self.app.test_client()).status_code, 429)   # даже верный пароль, пока блок
        self.assertEqual(self.login(self.app.test_client(), login="someone_else").status_code, 401)  # другой логин не затронут

    def test_logout_invalidates_session(self):
        self.register(self.client)
        token = self.client.get_cookie("session").value
        self.assertEqual(self.client.post("/api/auth/logout").status_code, 200)
        self.assertIsNone(db.get_session_user(token))
        self.assertEqual(self.messages(self.client), [])

    def test_auth_endpoints_reject_foreign_origin_and_non_json(self):
        evil = {"Origin": "https://evil.example"}
        self.assertEqual(self.client.post("/api/auth/login", json=self.GOOD, headers=evil).status_code, 403)
        self.assertEqual(self.client.post("/api/auth/register", json=self.GOOD, headers=evil).status_code, 403)
        self.assertEqual(self.client.post("/api/auth/logout", headers=evil).status_code, 403)
        self.assertEqual(self.client.post("/api/auth/login", data="x", content_type="text/plain").status_code, 415)

    def test_password_reset_command_changes_password_and_closes_sessions(self):
        from web import auth
        self.register(self.client)
        self.assertTrue(db.set_password_hash("ivan_k", auth.hash_password("brand new pass")))
        self.assertEqual(self.messages(self.client), [])               # старый вход закрыт
        self.assertEqual(self.login(self.app.test_client()).status_code, 401)
        self.assertEqual(self.login(self.app.test_client(), password="brand new pass").status_code, 200)
        self.assertFalse(db.set_password_hash("no_such_login", "x"))


class InviteAndGuestModeTest(WebCase):
    def test_invite_code_required_for_registration(self):
        app = web_app.create_app(self.chat, invite_code="club-2026")
        c = app.test_client()
        body = {"login": "newuser", "password": "correct horse"}
        self.assertEqual(c.post("/api/auth/register", json=body).status_code, 403)
        self.assertEqual(c.post("/api/auth/register", json={**body, "invite": "wrong"}).status_code, 403)
        self.assertEqual(c.post("/api/auth/register", json={**body, "invite": " club-2026 "}).status_code, 201)
        self.assertTrue(c.get("/api/me").get_json()["invite_required"])

    def test_guests_disabled_requires_login_before_chat(self):
        app = web_app.create_app(self.chat, allow_guests=False)
        c = app.test_client()
        info = c.get("/api/me").get_json()
        self.assertEqual((info["authenticated"], info["allow_guests"]), (False, False))
        self.assertEqual(c.post("/api/message", json={"text": "Привет"}).status_code, 401)
        self.assertEqual(c.get("/api/messages").get_json(), {"messages": []})
        c.post("/api/auth/register", json={"login": "member", "password": "correct horse"})
        self.assertEqual(c.post("/api/message", json={"text": "Привет"}).status_code, 202)


class SharedLockTest(unittest.TestCase):
    def test_vk_and_web_share_the_account_lock(self):
        import main
        bot = main.Bot.__new__(main.Bot)
        self.assertIs(bot._user_lock(77), router.user_lock(77))


if __name__ == "__main__":
    unittest.main()


class TrustProxyTest(WebCase):
    """За прокси посетители различаются по X-Forwarded-For; без доверия к прокси этот заголовок подделать нельзя."""

    def hit(self, client, ip, path="/api/me"):
        return client.get(path, headers={"X-Forwarded-For": ip}).status_code

    def test_trusted_proxy_gives_each_visitor_own_limit(self):
        app = web_app.create_app(self.chat, trust_proxy=True)
        with mock.patch.object(web_app, "NEW_ACCOUNTS_PER_HOUR", 1):
            self.assertEqual(self.hit(app.test_client(), "203.0.113.1"), 200)
            self.assertEqual(self.hit(app.test_client(), "203.0.113.1"), 429)   # тот же адрес — лимит исчерпан
            self.assertEqual(self.hit(app.test_client(), "203.0.113.2"), 200)   # другой посетитель — свой лимит

    def test_untrusted_forwarded_header_cannot_bypass_limit(self):
        app = web_app.create_app(self.chat)   # прямой доступ: заголовок игнорируется
        with mock.patch.object(web_app, "NEW_ACCOUNTS_PER_HOUR", 1):
            self.assertEqual(self.hit(app.test_client(), "203.0.113.1"), 200)
            self.assertEqual(self.hit(app.test_client(), "203.0.113.2"), 429)   # подмена адреса не помогает

    def test_login_throttle_is_per_visitor_behind_proxy(self):
        app = web_app.create_app(self.chat, trust_proxy=True)
        c = app.test_client()
        c.post("/api/auth/register", json={"login": "ivan_k", "password": "correct horse"})
        bad = {"login": "ivan_k", "password": "wrong password"}
        for _ in range(5):
            c.post("/api/auth/login", json=bad, headers={"X-Forwarded-For": "198.51.100.7"})
        self.assertEqual(c.post("/api/auth/login", json=bad, headers={"X-Forwarded-For": "198.51.100.7"}).status_code, 429)
        good = {"login": "ivan_k", "password": "correct horse"}
        self.assertEqual(c.post("/api/auth/login", json=good, headers={"X-Forwarded-For": "198.51.100.8"}).status_code, 200)


class PwaTest(WebCase):
    def test_manifest_is_valid_and_icons_exist(self):
        import json
        resp = self.client.get("/manifest.webmanifest")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.mimetype, "application/manifest+json")
        data = json.loads(resp.get_data(as_text=True))
        resp.close()
        self.assertEqual((data["display"], data["start_url"], data["scope"]), ("standalone", "/", "/"))
        purposes = {(i["sizes"], i["purpose"]) for i in data["icons"]}
        self.assertTrue({("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")} <= purposes)
        for icon in data["icons"]:
            r = self.client.get(icon["src"])
            self.assertEqual((r.status_code, r.mimetype), (200, "image/png"), icon["src"])
            r.close()

    def test_service_worker_served_from_root_and_never_cached_by_browser(self):
        resp = self.client.get("/sw.js")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("javascript", resp.mimetype)
        self.assertEqual(resp.headers["Cache-Control"], "no-cache")
        body = resp.get_data(as_text=True)
        resp.close()
        self.assertIn('indexOf("/api/") === 0', body)   # данные пользователя в кеш не попадают

    def test_manifest_does_not_lock_orientation(self):
        import json
        resp = self.client.get("/manifest.webmanifest")
        data = json.loads(resp.get_data(as_text=True))
        resp.close()
        self.assertNotIn("orientation", data)   # планшеты и компьютеры не должны быть привязаны к портрету

    def test_service_worker_caches_only_complete_same_origin_responses(self):
        resp = self.client.get("/sw.js")
        body = resp.get_data(as_text=True)
        resp.close()
        self.assertIn('res.status === 200 && res.type === "basic"', body)

    def test_page_links_manifest_and_apple_icon(self):
        html = self.client.get("/").get_data(as_text=True)
        for needle in ('rel="manifest"', 'rel="apple-touch-icon"', 'name="theme-color"'):
            self.assertIn(needle, html)
