"""
Аккаунты и внешние идентификаторы: внутренний ID аккаунта отделён от VK ID, чтобы один человек
мог пользоваться и VK-ботом, и вебом. Запуск из корня проекта:  python -m unittest discover -s tests -v
"""

import threading
import unittest

from test_bot import DbTestCase

import main
from db import database as db


class AccountsTest(DbTestCase):
    def test_vk_account_keeps_vk_id_and_is_idempotent(self):
        self.assertEqual(db.resolve_vk_account(12345), 12345)
        self.assertEqual(db.resolve_vk_account(12345), 12345)
        self.assertEqual(db.get_external_id(12345, "vk"), "12345")
        self.assertEqual(db.get_or_create_user(12345)["fsm_state"], "NEW")

    def test_web_accounts_get_ids_above_vk_range(self):
        first, second = db.create_account(), db.create_account()
        self.assertEqual(first, db.WEB_ID_START)
        self.assertEqual(second, db.WEB_ID_START + 1)
        self.assertIsNone(db.get_external_id(first, "vk"))

    def test_concurrent_account_creation_gives_unique_ids(self):
        ids, lock = [], threading.Lock()

        def make():
            new_id = db.create_account()
            with lock:
                ids.append(new_id)

        threads = [threading.Thread(target=make) for _ in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(len(set(ids)), 8)

    def test_link_identity_rules(self):
        web = db.create_account()
        self.assertTrue(db.link_identity(web, "vk", "777"))
        self.assertTrue(db.link_identity(web, "vk", "777"))      # повтор того же — не ошибка
        self.assertEqual(db.get_external_id(web, "vk"), "777")
        other = db.create_account()
        self.assertFalse(db.link_identity(other, "vk", "777"))    # этот VK уже занят другим аккаунтом
        self.assertFalse(db.link_identity(web, "vk", "888"))      # у аккаунта уже есть другой VK
        self.assertFalse(db.link_identity(999999999999, "vk", "5"))  # аккаунта не существует
        self.assertEqual(db.resolve_vk_account(777), web)         # VK 777 теперь открывает веб-аккаунт

    def test_migration_adds_identities_for_existing_users(self):
        db.get_or_create_user(42)
        with db.get_connection() as conn:
            conn.execute("DELETE FROM identities")
        self.assertIsNone(db.get_external_id(42, "vk"))
        db.init_db()
        self.assertEqual(db.get_external_id(42, "vk"), "42")

    def test_deleting_account_removes_identities(self):
        db.resolve_vk_account(50)
        with db.get_connection() as conn:
            conn.execute("DELETE FROM users WHERE user_id = 50")
        self.assertIsNone(db.get_external_id(50, "vk"))


class BotSendRoutingTest(DbTestCase):
    def make_bot(self):
        bot = main.Bot.__new__(main.Bot)
        bot._send_lock = threading.Lock()
        sent = []

        class Messages:
            def send(self, **kw):
                sent.append(kw)

        class Vk:
            messages = Messages()

        bot.vk = Vk()
        return bot, sent

    def test_send_goes_to_linked_vk_id(self):
        bot, sent = self.make_bot()
        web = db.create_account()
        db.link_identity(web, "vk", "777")
        bot.send(web, "привет")
        self.assertEqual([m["user_id"] for m in sent], [777])

    def test_send_skips_account_without_vk(self):
        bot, sent = self.make_bot()
        bot.send(db.create_account(), "привет")
        self.assertEqual(sent, [])

    def test_legacy_vk_user_without_identity_row_still_gets_messages(self):
        bot, sent = self.make_bot()
        bot.send(555, "привет")
        self.assertEqual([m["user_id"] for m in sent], [555])


if __name__ == "__main__":
    unittest.main()
