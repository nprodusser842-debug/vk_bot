"""
Вход через VK и привязка VK к веб-аккаунту: коды, слияние аккаунтов, конфликт данных, защита.
Запуск из корня проекта:  python -m unittest discover -s tests -v   (сеть и ключи не нужны)
"""

import threading
import unittest
from unittest import mock

from test_bot import DbTestCase
from test_web import WebCase

import main
from db import database as db
from handlers import linking
from web import app as web_app

VK = 555


class LinkCase(WebCase):
    def start(self, client):
        resp = client.post("/api/auth/vk/start", json={})
        self.assertEqual(resp.status_code, 200)
        return resp.get_json()

    def status(self, client, started):
        return client.post("/api/auth/vk/status", json={"poll_token": started["poll_token"]}).get_json()

    def resolve(self, client, started, keep):
        return client.post("/api/auth/vk/resolve", json={"poll_token": started["poll_token"], "keep": keep})

    def guest_with_login(self, client, login="ivan_k"):
        client.get("/api/me")
        client.post("/api/auth/register", json={"login": login, "password": "correct horse"})
        return self.user_of(client)

    def vk_account_with_data(self, vk_id=VK):
        uid = db.resolve_vk_account(vk_id)
        self.make_user_with_program(uid)
        return uid


class DbMergeTest(DbTestCase):
    def test_merge_moves_identity_login_sessions_and_drops_data(self):
        keep, drop = db.create_account(), db.resolve_vk_account(VK)
        db.create_credentials(keep, "ivan_k", "hash")
        token = db.create_session(keep)
        self.make_user_with_program(drop)
        self.assertEqual(db.merge_accounts(drop, keep), "ok")           # оставляем VK-аккаунт с данными
        self.assertEqual(db.get_login(drop), "ivan_k")
        self.assertEqual(db.get_session_user(token), drop)
        self.assertTrue(db.account_has_data(drop))
        with db.get_connection() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM users WHERE user_id = ?", (keep,)).fetchone())

    def test_merge_discards_dropped_accounts_data_but_keeps_vk_link(self):
        keep, drop = db.create_account(), db.resolve_vk_account(VK)
        self.make_user_with_program(drop)
        db.add_message(drop, "in", "старая переписка")
        self.assertEqual(db.merge_accounts(keep, drop), "ok")
        self.assertEqual(db.get_external_id(keep, "vk"), str(VK))
        self.assertFalse(db.account_has_data(keep))
        self.assertEqual(db.get_messages(keep), [])
        self.assertEqual(db.resolve_vk_account(VK), keep)

    def test_merge_refusals(self):
        a, b = db.create_account(), db.create_account()
        self.assertEqual(db.merge_accounts(a, a), "same")
        self.assertEqual(db.merge_accounts(a, 424242), "no_user")
        db.link_identity(a, "vk", "1"); db.link_identity(b, "vk", "2")
        self.assertEqual(db.merge_accounts(a, b), "both_vk")
        c, d = db.create_account(), db.create_account()
        db.create_credentials(c, "one_login", "h"); db.create_credentials(d, "two_login", "h")
        self.assertEqual(db.merge_accounts(c, d), "both_login")
        with db.get_connection() as conn:   # при отказе ничего не удалено
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], 4)

    def test_account_has_data(self):
        empty = db.create_account()
        self.assertFalse(db.account_has_data(empty))
        db.update_fsm_state(empty, "STEP_GOAL")          # начатая анкета — ещё не данные
        self.assertFalse(db.account_has_data(empty))
        self.make_user_with_program(db.create_account())
        full = db.create_account()
        self.make_user_with_program(full)
        self.assertTrue(db.account_has_data(full))


class CodesTest(DbTestCase):
    def test_code_format_lookup_and_single_use(self):
        issued = db.create_vk_code("link", None)
        code = issued["code"]
        self.assertRegex(code, r"^[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}$")
        self.assertIsNotNone(db.find_pending_code(code.lower()))
        self.assertIsNotNone(db.find_pending_code(code.replace("-", "")))
        row = db.find_pending_code(code)
        db.set_vk_code_status(row["id"], "done")
        self.assertIsNone(db.find_pending_code(code))

    def test_code_expires_and_is_stored_hashed(self):
        issued = db.create_vk_code("link", None, now=1000.0)
        self.assertIsNone(db.find_pending_code(issued["code"], now=1000.0 + db.CODE_TTL_SECONDS + 1))
        with db.get_connection() as conn:
            row = conn.execute("SELECT code_hash, poll_hash FROM vk_codes").fetchone()
        self.assertNotIn(issued["code"].replace("-", ""), row["code_hash"])
        self.assertNotIn(issued["poll_token"], row["poll_hash"])

    def test_new_code_replaces_old_pending_one_of_same_account(self):
        uid = db.create_account()
        first = db.create_vk_code("link", uid)
        second = db.create_vk_code("link", uid)
        self.assertIsNone(db.find_pending_code(first["code"]))
        self.assertIsNotNone(db.find_pending_code(second["code"]))


class LinkFlowTest(LinkCase):
    def test_both_empty_keeps_web_account_and_links_vk(self):
        web = self.guest_with_login(self.client)
        started = self.start(self.client)
        self.assertEqual(started["kind"], "link")
        self.assertEqual(self.status(self.client, started)["status"], "pending")
        self.assertIn("привязан", linking.confirm_code(started["code"], VK))
        self.assertEqual(self.status(self.client, started)["status"], "done")
        self.assertEqual(db.get_external_id(web, "vk"), str(VK))
        self.assertEqual(db.resolve_vk_account(VK), web)
        me = self.client.get("/api/me").get_json()
        self.assertEqual((me["login"], me["vk_linked"]), ("ivan_k", True))

    def test_vk_has_data_web_empty_browser_moves_to_vk_account(self):
        web = self.guest_with_login(self.client)
        vk_acc = self.vk_account_with_data()
        started = self.start(self.client)
        linking.confirm_code(started["code"], VK)
        self.assertEqual(self.status(self.client, started)["status"], "done")
        self.assertEqual(self.user_of(self.client), vk_acc)       # тот же cookie, теперь аккаунт с данными VK
        me = self.client.get("/api/me").get_json()
        self.assertEqual((me["login"], me["vk_linked"]), ("ivan_k", True))
        self.assertNotEqual(vk_acc, web)

    def test_web_has_data_vk_empty_keeps_web_data(self):
        web = self.guest_with_login(self.client)
        self.make_user_with_program(web)
        started = self.start(self.client)
        linking.confirm_code(started["code"], VK)
        self.assertEqual(self.user_of(self.client), web)
        self.assertTrue(db.account_has_data(web))
        self.assertEqual(db.resolve_vk_account(VK), web)

    def test_conflict_keep_vk(self):
        web = self.guest_with_login(self.client)
        self.make_user_with_program(web)
        vk_acc = self.vk_account_with_data()
        started = self.start(self.client)
        self.assertIn("выбери", linking.confirm_code(started["code"], VK))
        self.assertEqual(self.status(self.client, started)["status"], "conflict")
        self.assertEqual(self.resolve(self.client, started, "vk").status_code, 200)
        self.assertEqual(self.user_of(self.client), vk_acc)
        self.assertEqual(db.get_login(vk_acc), "ivan_k")
        with db.get_connection() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM users WHERE user_id = ?", (web,)).fetchone())

    def test_conflict_keep_web(self):
        web = self.guest_with_login(self.client)
        self.make_user_with_program(web)
        vk_acc = self.vk_account_with_data()
        started = self.start(self.client)
        linking.confirm_code(started["code"], VK)
        self.assertEqual(self.resolve(self.client, started, "web").status_code, 200)
        self.assertEqual(self.user_of(self.client), web)
        self.assertEqual(db.resolve_vk_account(VK), web)
        with db.get_connection() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM users WHERE user_id = ?", (vk_acc,)).fetchone())

    def test_resolve_requires_same_account_and_valid_choice(self):
        web = self.guest_with_login(self.client)
        self.make_user_with_program(web)
        self.vk_account_with_data()
        started = self.start(self.client)
        linking.confirm_code(started["code"], VK)
        stranger = self.app.test_client()
        stranger.get("/api/me")
        self.assertEqual(self.resolve(stranger, started, "vk").status_code, 403)   # чужой браузер
        self.assertEqual(self.resolve(self.client, started, "both").status_code, 400)
        self.assertEqual(self.status(self.client, started)["status"], "conflict")  # ничего не удалено
        self.assertTrue(db.account_has_data(web))

    def test_resolve_after_expiry_or_without_conflict_is_rejected(self):
        web = self.guest_with_login(self.client)
        started = self.start(self.client)
        self.assertEqual(self.resolve(self.client, started, "vk").status_code, 400)   # конфликта нет
        self.make_user_with_program(web); self.vk_account_with_data()
        linking.confirm_code(started["code"], VK)
        with db.get_connection() as conn:
            conn.execute("UPDATE vk_codes SET expires_at = 1")
        self.assertEqual(self.resolve(self.client, started, "vk").status_code, 400)
        self.assertEqual(self.status(self.client, started)["status"], "expired")

    def test_vk_already_tied_to_another_web_login_is_refused(self):
        self.guest_with_login(self.client, "first_user")
        other = self.app.test_client()
        self.guest_with_login(other, "second_user")
        started_other = self.start(other)
        linking.confirm_code(started_other["code"], VK)               # VK теперь у second_user
        started = self.start(self.client)
        reply = linking.confirm_code(started["code"], VK)
        self.assertIn("second_user", reply)
        status = self.status(self.client, started)
        self.assertEqual((status["status"], status["reason"]), ("failed", "vk_has_other_web"))
        self.assertEqual(db.get_external_id(self.user_of(self.client), "vk"), None)

    def test_web_account_with_other_vk_is_refused(self):
        web = self.guest_with_login(self.client)
        first = self.start(self.client)
        linking.confirm_code(first["code"], VK)
        second = self.start(self.client)
        linking.confirm_code(second["code"], 777)
        self.assertEqual(self.status(self.client, second)["reason"], "web_has_other_vk")
        self.assertEqual(db.get_external_id(web, "vk"), str(VK))

    def test_code_is_single_use_and_expires(self):
        self.guest_with_login(self.client)
        started = self.start(self.client)
        linking.confirm_code(started["code"], VK)
        self.assertEqual(linking.confirm_code(started["code"], 777), linking.TEXT_CODE_UNKNOWN)
        fresh = self.start(self.client)
        self.assertEqual(linking.confirm_code(fresh["code"], 777, now=9e12), linking.TEXT_CODE_UNKNOWN)

    def test_status_needs_the_browsers_own_poll_token(self):
        started = self.start(self.client)
        self.assertEqual(self.client.post("/api/auth/vk/status", json={"poll_token": started["code"]}).get_json()["status"], "expired")
        self.assertEqual(self.client.post("/api/auth/vk/status", json={}).get_json()["status"], "expired")


class VkLoginTest(LinkCase):
    def setUp(self):
        super().setUp()
        self.strict = web_app.create_app(self.chat, allow_guests=False).test_client()

    def test_login_through_vk_creates_session_for_existing_vk_account(self):
        vk_acc = self.vk_account_with_data()
        started = self.start(self.strict)
        self.assertEqual(started["kind"], "login")
        self.assertEqual(self.status(self.strict, started)["status"], "pending")
        self.assertIn("подтверждён", linking.confirm_code(started["code"], VK))
        done = self.status(self.strict, started)
        self.assertEqual(done["status"], "done")
        self.assertEqual(self.user_of(self.strict), vk_acc)
        me = self.strict.get("/api/me").get_json()
        self.assertTrue(me["authenticated"] and me["vk_linked"] and me["login"] is None)

    def test_new_vk_person_gets_web_account_automatically(self):
        started = self.start(self.strict)
        linking.confirm_code(started["code"], 999)
        self.assertEqual(self.status(self.strict, started)["status"], "done")
        self.assertEqual(self.user_of(self.strict), db.resolve_vk_account(999))

    def test_login_code_cannot_be_replayed_for_second_session(self):
        started = self.start(self.strict)
        linking.confirm_code(started["code"], VK)
        self.status(self.strict, started)
        other = web_app.create_app(self.chat, allow_guests=False).test_client()
        self.assertEqual(self.status(other, started)["status"], "done")
        self.assertIsNone(other.get_cookie("session"))                   # второй браузер сессию не получил

    def test_vk_user_can_add_login_without_invite(self):
        app = web_app.create_app(self.chat, allow_guests=False, invite_code="club")
        c = app.test_client()
        started = c.post("/api/auth/vk/start", json={}).get_json()
        linking.confirm_code(started["code"], VK)
        c.post("/api/auth/vk/status", json={"poll_token": started["poll_token"]})
        resp = c.post("/api/auth/register", json={"login": "vk_person", "password": "correct horse"})
        self.assertEqual(resp.status_code, 201)
        outsider = app.test_client()
        self.assertEqual(outsider.post("/api/auth/register", json={"login": "stranger", "password": "correct horse"}).status_code, 403)

    def test_vk_login_can_be_disabled(self):
        c = web_app.create_app(self.chat, allow_vk_login=False).test_client()
        self.assertEqual(c.post("/api/auth/vk/start", json={}).status_code, 404)
        self.assertFalse(c.get("/api/me").get_json()["vk_login_enabled"])

    def test_start_is_rate_limited_and_checks_origin(self):
        self.assertEqual(self.client.post("/api/auth/vk/start", json={}, headers={"Origin": "https://evil.example"}).status_code, 403)
        with mock.patch.object(web_app, "VK_STARTS_PER_HOUR", 2):
            web_app._vk_start_hits.clear()
            codes = [self.client.post("/api/auth/vk/start", json={}).status_code for _ in range(3)]
        self.assertEqual(codes, [200, 200, 429])


class BotLinkingTest(LinkCase):
    def make_bot(self):
        bot = main.Bot.__new__(main.Bot)
        bot._send_lock = threading.Lock()
        sent = []
        bot.vk = mock.Mock()
        bot.vk.messages.send = lambda **kw: sent.append(kw)

        class Inline:
            def submit(self, fn, *args):
                fn(*args)
        bot.executor = Inline()
        bot.process = mock.Mock()
        return bot, sent

    def test_code_message_links_account_and_is_not_stored_or_sent_to_coach(self):
        bot, sent = self.make_bot()
        web = self.guest_with_login(self.client)
        started = self.start(self.client)
        bot.on_message(VK, started["code"])
        self.assertIn("привязан", sent[-1]["message"])
        self.assertEqual(sent[-1]["user_id"], VK)
        self.assertEqual(self.status(self.client, started)["status"], "done")
        self.assertEqual(db.get_external_id(web, "vk"), str(VK))
        bot.process.assert_not_called()
        self.assertFalse(any(started["code"] in m["text"] for m in db.get_messages(web)))
        # после привязки бот пишет на VK, а переписка веб-аккаунта общая
        bot.send(web, "Привет из бота")
        self.assertEqual(sent[-1]["user_id"], VK)

    def test_slash_web_forms_and_help(self):
        bot, sent = self.make_bot()
        self.guest_with_login(self.client)
        started = self.start(self.client)
        bot.on_message(VK, "/web " + started["code"].lower())
        self.assertEqual(self.status(self.client, started)["status"], "done")
        bot.on_message(VK, "/web")
        self.assertIn("Войти через VK", sent[-1]["message"])

    def test_unknown_code_gets_hint(self):
        bot, sent = self.make_bot()
        bot.on_message(VK, "ZZZZ-ZZZZ")
        self.assertEqual(sent[-1]["message"], linking.TEXT_CODE_UNKNOWN)

    def test_ordinary_messages_still_reach_coach(self):
        bot, sent = self.make_bot()
        bot.on_message(VK, "Жим 80 3х8")
        bot.on_message(VK, "workouts")
        self.assertEqual(bot.process.call_count, 2)
        self.assertEqual(sent, [])

    def test_web_logout_command_closes_all_web_sessions(self):
        bot, sent = self.make_bot()
        web = self.guest_with_login(self.client)
        started = self.start(self.client)
        bot.on_message(VK, started["code"])
        other = self.app.test_client()
        other.post("/api/auth/login", json={"login": "ivan_k", "password": "correct horse"})
        self.assertEqual(len(self.messages(other)) >= 0, True)
        bot.on_message(VK, "/web_logout")
        self.assertIn("закрыты", sent[-1]["message"])
        self.assertEqual(self.client.get("/api/me").get_json()["login"], None)   # сессии нет, создан новый гость
        self.assertIsNone(db.get_session_user(other.get_cookie("session").value))


if __name__ == "__main__":
    unittest.main()
