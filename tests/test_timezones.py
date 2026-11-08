"""
Часовой пояс у каждого человека: ввод, хранение, команда /timezone, рассылка напоминаний по поясам, веб.
Запуск из корня проекта:  python -m unittest discover -s tests -v
"""

import datetime
import threading
import types
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

from test_bot import PROGRAM, DbTestCase

import main
from core import tzutil
from db import database as db
from handlers import router
from web import app as web_app
from web.service import WebChat


class ParseTimezoneTest(unittest.TestCase):
    def test_accepted_forms(self):
        cases = {
            "Asia/Yekaterinburg": "Asia/Yekaterinburg", "  москва ": "Europe/Moscow", "Екатеринбург": "Asia/Yekaterinburg",
            "+5": "Etc/GMT-5", "UTC+5": "Etc/GMT-5", "utc+5:00": "Etc/GMT-5", "UTC-3": "Etc/GMT+3", "GMT+0": "UTC",
            "мск+2": "Etc/GMT-5", "МСК-1": "Etc/GMT-2",
        }
        for raw, expected in cases.items():
            self.assertEqual(tzutil.parse_timezone(raw), expected, raw)

    def test_rejected_forms(self):
        for raw in ("", "Mars/Base", "+15", "-13", "мск+12", "../etc/passwd", "я" * 100, None):
            self.assertIsNone(tzutil.parse_timezone(raw), raw)

    def test_offsets_really_mean_what_they_say(self):
        now = datetime.datetime(2026, 10, 11, 12, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(now.astimezone(ZoneInfo(tzutil.parse_timezone("+5"))).hour, 17)
        self.assertEqual(now.astimezone(ZoneInfo(tzutil.parse_timezone("мск+2"))).hour, 17)
        self.assertEqual(now.astimezone(ZoneInfo(tzutil.parse_timezone("UTC-3"))).hour, 9)


class StorageTest(DbTestCase):
    def test_default_and_explicit_zone(self):
        db.get_or_create_user(1)
        default = ZoneInfo("Europe/Moscow")
        self.assertIsNone(db.get_user_timezone(1))
        self.assertEqual(tzutil.zone_for(1, default), default)
        self.assertTrue(db.set_user_timezone(1, "Asia/Omsk"))
        self.assertEqual(tzutil.zone_for(1, default).key, "Asia/Omsk")
        self.assertEqual(tzutil.now_for(1, default).utcoffset(), datetime.timedelta(hours=6))
        self.assertFalse(db.set_user_timezone(999, "Asia/Omsk"))

    def test_corrupted_value_falls_back_to_default(self):
        db.get_or_create_user(1)
        db.set_user_timezone(1, "Not/AZone")
        default = ZoneInfo("Europe/Moscow")
        self.assertEqual(tzutil.zone_for(1, default), default)

    def test_groups_by_zone_with_default_including_unset(self):
        for uid in (1, 2, 3):
            db.get_or_create_user(uid)
        db.set_user_timezone(2, "Asia/Omsk")
        db.set_user_timezone(3, "Europe/Moscow")
        self.assertEqual(db.get_user_ids_in_timezone("Europe/Moscow", "Europe/Moscow"), {1, 3})
        self.assertEqual(db.get_user_ids_in_timezone("Asia/Omsk", "Europe/Moscow"), {2})
        self.assertEqual(set(db.get_used_timezones()), {"Asia/Omsk", "Europe/Moscow"})


class TimezoneCommandTest(DbTestCase):
    NOW = datetime.datetime(2026, 10, 11, 12, 30, tzinfo=ZoneInfo("Europe/Moscow"))

    def run_cmd(self, text, uid=5):
        out = []
        router.handle_message(uid, text, self.NOW, lambda msg, keyboard=None: out.append(msg))
        return out

    def test_show_current(self):
        reply = self.run_cmd("/timezone")[0]
        self.assertIn("Europe/Moscow", reply)
        self.assertIn("12:30", reply)
        self.assertIn("20:00", reply)

    def test_set_by_city_offset_and_iana(self):
        for text, expected in (("/timezone Екатеринбург", "Asia/Yekaterinburg"), ("/timezone +7", "Etc/GMT-7"),
                               ("/timezone Asia/Omsk", "Asia/Omsk")):
            self.assertIn("Готово", self.run_cmd(text)[0])
            self.assertEqual(db.get_user_timezone(5), expected)

    def test_unrecognized_keeps_old_value(self):
        self.run_cmd("/timezone Омск")
        self.assertIn("Не понял", self.run_cmd("/timezone Атлантида")[0])
        self.assertEqual(db.get_user_timezone(5), "Asia/Omsk")

    def test_works_during_onboarding_and_is_not_swallowed_by_questionnaire(self):
        self.assertEqual(db.get_or_create_user(6)["fsm_state"], "NEW")
        self.assertIn("Готово", self.run_cmd("/timezone +3", uid=6)[0])
        self.assertEqual(db.get_user_timezone(6), "Etc/GMT-3")


class RemindersByZoneTest(DbTestCase):
    """Один и тот же момент по-разному выглядит в разных поясах: вечернее напоминание уходит тем, у кого уже 20:00."""

    def make(self, uid, tz=None):
        db.get_or_create_user(uid)
        db.finish_onboarding(uid, {"goal": "hypertrophy", "training_days": [0, 2, 4], "days_per_week": 3,
                                   "session_minutes": 60}, ["bodyweight"])
        db.save_program(uid, PROGRAM["title"], "custom", PROGRAM["days"])
        if tz:
            db.set_user_timezone(uid, tz)

    def make_bot(self, instant):
        class FakeDateTime(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return instant.astimezone(tz)

        bot = main.Bot.__new__(main.Bot)
        bot.sent = []
        bot.send = lambda uid, text, keyboard=None: bot.sent.append(uid)
        bot.send_document = lambda *a: None
        patcher = mock.patch.object(main, "datetime", types.SimpleNamespace(datetime=FakeDateTime, date=datetime.date))
        patcher.start()
        self.addCleanup(patcher.stop)
        return bot

    def evening_recipients(self, instant, state):
        bot = self.make_bot(instant)
        bot.sent.clear()
        bot._reminder_round(state)
        return sorted(set(bot.sent))

    def test_each_person_gets_reminder_at_their_own_evening(self):
        self.make(1)                                  # пояс бота — Москва
        self.make(2, "Asia/Yekaterinburg")            # Москва + 2 часа
        utc = datetime.timezone.utc
        state = {}
        # 15:00 UTC (воскресенье): в Москве 18:00, в Екатеринбурге 20:00 — вечер только у второго
        self.assertEqual(self.evening_recipients(datetime.datetime(2026, 10, 11, 15, 0, tzinfo=utc), state), [2])
        # 17:00 UTC: в Москве 20:00 — вечер у первого; второму в 22:00 повторно не пишем
        self.assertEqual(self.evening_recipients(datetime.datetime(2026, 10, 11, 17, 0, tzinfo=utc), state), [1])
        # ещё через проход в тот же час — дублей нет
        self.assertEqual(self.evening_recipients(datetime.datetime(2026, 10, 11, 17, 30, tzinfo=utc), state), [])

    def test_restart_does_not_duplicate_thanks_to_db_dedup(self):
        self.make(2, "Asia/Yekaterinburg")
        instant = datetime.datetime(2026, 10, 11, 15, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(self.evening_recipients(instant, {}), [2])
        self.assertEqual(self.evening_recipients(instant, {}), [])   # «перезапуск»: память пуста, БД помнит

    def test_user_filter_limits_recipients(self):
        from core import reminders
        self.make(1)
        self.make(2)
        sent = []
        now = datetime.datetime(2026, 10, 11, 20, 0)
        reminders.send_evening_reminders(now, lambda uid, text: sent.append(uid), users={2})
        self.assertEqual(sent, [2])

    def test_broken_stored_zone_is_treated_as_bot_zone(self):
        self.make(1)
        db.set_user_timezone(1, "Not/AZone")
        # 17:00 UTC — в Москве (пояс бота) 20:00: человек с повреждённым поясом не остаётся без напоминаний
        instant = datetime.datetime(2026, 10, 11, 17, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(self.evening_recipients(instant, {}), [1])


class MessageHandlingUsesPersonalTimeTest(DbTestCase):
    def test_vk_and_web_pass_users_local_time(self):
        db.get_or_create_user(1)
        db.set_user_timezone(1, "Asia/Yekaterinburg")
        seen = []
        with mock.patch.object(router, "handle_message", lambda uid, text, now, *a, **k: seen.append(now)):
            bot = main.Bot.__new__(main.Bot)
            bot.process(1, "привет")
            WebChat(ZoneInfo("Europe/Moscow"), executor=mock.Mock())._process(1, "привет")
        self.assertEqual([n.tzinfo.key for n in seen], ["Asia/Yekaterinburg"] * 2)


class WebTimezoneTest(DbTestCase):
    def setUp(self):
        super().setUp()
        web_app._new_account_hits.clear()
        self.chat = WebChat(ZoneInfo("Europe/Moscow"), executor=mock.Mock())
        self.client = web_app.create_app(self.chat).test_client()

    def test_default_then_explicit(self):
        info = self.client.get("/api/me").get_json()
        self.assertEqual((info["timezone"], info["timezone_set"]), ("Europe/Moscow", False))
        resp = self.client.post("/api/timezone", json={"timezone": "Asia/Yekaterinburg"})
        self.assertEqual((resp.get_json()["timezone"], resp.get_json()["timezone_set"]), ("Asia/Yekaterinburg", True))
        self.assertEqual(self.client.get("/api/me").get_json()["timezone"], "Asia/Yekaterinburg")

    def test_aliases_validation_and_auth(self):
        self.client.get("/api/me")
        self.assertEqual(self.client.post("/api/timezone", json={"timezone": "омск"}).get_json()["timezone"], "Asia/Omsk")
        for bad in ({"timezone": "Atlantis"}, {"timezone": 5}, {}):
            self.assertEqual(self.client.post("/api/timezone", json=bad).status_code, 400)
        self.assertEqual(self.client.post("/api/timezone", json={"timezone": "Asia/Omsk"},
                                          headers={"Origin": "https://evil.example"}).status_code, 403)
        stranger = web_app.create_app(self.chat, allow_guests=False).test_client()
        self.assertEqual(stranger.post("/api/timezone", json={"timezone": "Asia/Omsk"}).status_code, 401)

    def test_zone_set_in_web_applies_to_vk_reminders_of_linked_account(self):
        self.client.get("/api/me")
        uid = db.get_session_user(self.client.get_cookie("session").value)
        db.link_identity(uid, "vk", "321")
        self.client.post("/api/timezone", json={"timezone": "Asia/Omsk"})
        self.assertEqual(db.get_user_ids_in_timezone("Asia/Omsk", "Europe/Moscow"), {uid})


class PruneMessagesTest(DbTestCase):
    def test_old_messages_and_files_are_removed(self):
        uid = db.create_account()
        old = db.add_message(uid, "out", "старое", file_name="a.docx", file_data=b"x")
        new = db.add_message(uid, "out", "новое")
        with db.get_connection() as conn:
            conn.execute("UPDATE messages SET created_at = datetime('now', '-200 days') WHERE id = ?", (old,))
        self.assertEqual(db.prune_messages(180), 1)
        self.assertEqual([m["id"] for m in db.get_messages(uid)], [new])
        self.assertIsNone(db.get_message_file(uid, old))


if __name__ == "__main__":
    unittest.main()
