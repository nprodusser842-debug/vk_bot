"""
Аккаунты и внешние идентификаторы: внутренний ID аккаунта отделён от VK ID, чтобы один человек
мог пользоваться и VK-ботом, и вебом. Запуск из корня проекта:  python -m unittest discover -s tests -v
"""

import threading
import unittest
from unittest import mock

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


class KeyboardTest(unittest.TestCase):
    def test_neutral_keyboard_to_dict_and_labels(self):
        from handlers import onboarding
        kb = onboarding.get_step_keyboard("STEP_GOAL", {})
        self.assertIn("Набор массы (гипертрофия)", kb.labels())
        data = kb.to_dict()
        self.assertTrue(data["one_time"])
        self.assertEqual(data["rows"][0][0], {"label": "Набор массы (гипертрофия)", "style": "primary"})
        import json
        json.dumps(data, ensure_ascii=False)  # сериализуется для веба и БД

    def test_vk_json_contains_all_buttons(self):
        from core.ui import Color, Keyboard
        kb = Keyboard.build([[("Да", Color.POSITIVE), ("Нет", Color.NEGATIVE)]])
        out = kb.to_vk_json()
        self.assertIn("Да", out)
        self.assertIn("Нет", out)


class MessageHistoryTest(DbTestCase):
    def test_history_order_limit_and_incremental_read(self):
        uid = db.create_account()
        ids = [db.add_message(uid, "out" if i % 2 else "in", f"m{i}") for i in range(5)]
        self.assertEqual([m["text"] for m in db.get_messages(uid)], ["m0", "m1", "m2", "m3", "m4"])
        self.assertEqual([m["text"] for m in db.get_messages(uid, limit=2)], ["m3", "m4"])  # последние, по порядку
        self.assertEqual([m["text"] for m in db.get_messages(uid, after_id=ids[2])], ["m3", "m4"])
        self.assertEqual(db.get_messages(uid, after_id=ids[-1]), [])

    def test_history_is_per_account_and_validates_direction(self):
        a, b = db.create_account(), db.create_account()
        db.add_message(a, "in", "секрет")
        self.assertEqual(db.get_messages(b), [])
        with self.assertRaises(ValueError):
            db.add_message(a, "sideways", "x")

    def test_file_is_returned_only_to_owner(self):
        a, b = db.create_account(), db.create_account()
        mid = db.add_message(a, "out", "📎", file_name="План.docx", file_data=b"PKdata")
        msg = db.get_messages(a)[0]
        self.assertTrue(msg["has_file"])
        self.assertNotIn("file_data", msg)
        self.assertEqual(db.get_message_file(a, mid), {"name": "План.docx", "data": b"PKdata"})
        self.assertIsNone(db.get_message_file(b, mid))


class BotHistoryTest(BotSendRoutingTest):
    def test_send_stores_message_with_keyboard_and_delivers_to_vk(self):
        from core.ui import Color, Keyboard
        bot, sent = self.make_bot()
        web = db.create_account()
        db.link_identity(web, "vk", "777")
        bot.send(web, "Выбери", Keyboard.build([[("Да", Color.POSITIVE)]]))
        msg = db.get_messages(web)[0]
        self.assertEqual((msg["direction"], msg["text"]), ("out", "Выбери"))
        self.assertEqual(msg["keyboard"]["rows"][0][0]["label"], "Да")
        self.assertIn("Да", sent[0]["keyboard"])

    def test_web_only_account_gets_history_but_no_vk_call(self):
        bot, sent = self.make_bot()
        web = db.create_account()
        bot.send(web, "Напоминание")
        self.assertEqual(sent, [])
        self.assertEqual([m["text"] for m in db.get_messages(web)], ["Напоминание"])

    def test_document_is_stored_for_download(self):
        bot, _ = self.make_bot()
        web = db.create_account()
        bot.send_document(web, "План.docx", b"PK")
        msg = db.get_messages(web)[0]
        self.assertTrue(msg["has_file"])
        self.assertEqual(db.get_message_file(web, msg["id"])["data"], b"PK")

    def test_history_failure_does_not_block_vk_delivery(self):
        bot, sent = self.make_bot()
        with mock.patch.object(db, "add_message", side_effect=RuntimeError("disk")):
            bot.send(555, "привет")
        self.assertEqual([m["user_id"] for m in sent], [555])

    def test_incoming_vk_message_is_stored_under_account(self):
        bot, _ = self.make_bot()
        bot.executor = mock.Mock()
        bot.on_message(321, "Привет<br>тренер")
        self.assertEqual([(m["direction"], m["text"]) for m in db.get_messages(321)], [("in", "Привет\nтренер")])
        bot.executor.submit.assert_called_once()


if __name__ == "__main__":
    unittest.main()
