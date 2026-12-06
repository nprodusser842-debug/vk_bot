"""Время тренировки диапазоном («90-120 мин») воспринимается как диапазон, а не как среднее число."""

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tests.test_bot import NOW, DbTestCase  # noqa: E402  (заодно ставит заглушку vk_api)
from tests.test_mixed_locations import program  # noqa: E402
from core import llm, prompt, reminders  # noqa: E402
from db import database as db  # noqa: E402
from handlers import changes, onboarding, router  # noqa: E402

UID = 55
HEAD = ["Привет", "Набор массы (гипертрофия)", "Мужской, 27 лет, 182 см, 84 кг", "Новичок (до 6 месяцев)",
        "Все суставы здоровы ✅", "Нет", "Тренажерный зал 🏋️", "Все"]


class ParseRangeTest(unittest.TestCase):
    def test_range_forms(self):
        for text, expected in {
            "90-120 мин": (90, 120), "90–120 минут": (90, 120), "90 — 120": (90, 120), "от 90 до 120 минут": (90, 120),
            "1-1,5 часа": (60, 90), "1,5-2 часа": (90, 120), "45-60": (45, 60),
        }.items():
            with self.subTest(text=text):
                self.assertEqual(onboarding.parse_duration_range(text), expected)

    def test_not_a_range(self):
        for text in ("60 минут", "по часу", "3-4 дня в неделю", "пн 18-20", "120-90", "5-10 минут", "до 120 минут", ""):
            with self.subTest(text=text):
                self.assertIsNone(onboarding.parse_duration_range(text))

    def test_info_keeps_range_and_a_midpoint_for_calculations(self):
        self.assertEqual(onboarding.parse_duration_info("90-120 мин"), (105, (90, 120)))
        self.assertEqual(onboarding.parse_duration_info("60 минут"), (60, None))
        self.assertIsNone(onboarding.parse_duration_info("как получится"))


class ParseScheduleTest(unittest.TestCase):
    def test_range_for_all_days(self):
        r = onboarding.parse_schedule("Пн, Ср, Пт по 90-120 минут")
        self.assertEqual(r["days"], [0, 2, 4])
        self.assertEqual(r["ranges_by_day"], {0: (90, 120), 2: (90, 120), 4: (90, 120)})
        self.assertEqual(r["minutes_by_day"], {0: 105, 2: 105, 4: 105})
        self.assertEqual(onboarding.format_schedule_short(r), "Пн, Ср, Пт (90–120 мин)")

    def test_range_for_one_day_only(self):
        r = onboarding.parse_schedule("Пн 90-120, Ср 60, Пт 45")
        self.assertEqual(r["ranges_by_day"], {0: (90, 120)})
        self.assertEqual(r["minutes_by_day"], {0: 105, 2: 60, 4: 45})
        self.assertEqual(onboarding.format_schedule_short(r), "Пн 90–120 мин, Ср 60 мин, Пт 45 мин")

    def test_weekday_span_and_count_only(self):
        r = onboarding.parse_schedule("Пн-Пт 45-60 мин")
        self.assertEqual((r["days"], r["ranges_by_day"][0]), ([0, 1, 2, 3, 4], (45, 60)))
        r = onboarding.parse_schedule("3 дня в неделю, 90–120 минут")
        self.assertEqual((r["days"], r["ranges_by_day"][2]), ([0, 2, 4], (90, 120)))
        r = onboarding.parse_schedule("3-4 раза в неделю по 90-120 минут")
        self.assertEqual((r["days"], r["ranges_by_day"][0]), ([0, 2, 4], (90, 120)))

    def test_mixed_places(self):
        r = onboarding.parse_mixed_schedule("2 дня зал, 1 день улица по 90-120 минут", ["gym", "street"])
        self.assertEqual(r["ranges_by_day"], {d: (90, 120) for d in r["days"]})

    def test_old_forms_have_no_ranges(self):
        for text in ("Пн, Ср, Пт по 60 минут", "Пн 90, Ср 60, Пт 45", "3 дня в неделю, 60 минут", "3-4 дня в неделю, 60 минут"):
            with self.subTest(text=text):
                self.assertNotIn("ranges_by_day", onboarding.parse_schedule(text))
        self.assertEqual(onboarding.parse_schedule("3-4 дня в неделю, 60 минут")["minutes_by_day"][0], 60)
        self.assertEqual(onboarding.format_schedule_short(onboarding.parse_schedule("Пн, Ср по 60 минут")), "Пн, Ср (~60 мин)")


class StorageTest(DbTestCase):
    def say(self, text, uid=UID):
        out = []
        with mock.patch.object(llm, "chat_json", return_value=program()):
            router.handle_message(uid, text, NOW, lambda t, keyboard=None: out.append(t))
        return out

    def test_onboarding_saves_and_shows_the_range(self):
        for t in HEAD:
            self.say(t)
        out = self.say("Пн, Ср, Пт по 90-120 минут")
        self.assertIn("Пн, Ср, Пт (90–120 мин)", out[-1])
        self.assertNotIn("105", out[-1])
        for t in ("Стандартный набор ✅", "Составить мне с нуля 🤖"):
            self.say(t)
        profile = db.get_user_profile(UID)
        self.assertEqual(profile["session_ranges_by_day"], {0: (90, 120), 2: (90, 120), 4: (90, 120)})
        self.assertEqual(profile["session_minutes_by_day"], {0: 105, 2: 105, 4: 105})

    def test_schedule_command_saves_the_range(self):
        self.make_user_with_program(UID)
        self.say("/schedule")
        out = self.say("Вт, Чт 90-120 минут")
        self.assertIn("Вт, Чт (90–120 мин)", out[-1])
        self.assertEqual(db.get_user_profile(UID)["session_ranges_by_day"], {1: (90, 120), 3: (90, 120)})
        self.say("/schedule")
        self.say("Вт, Чт по 60 минут")
        self.assertEqual(db.get_user_profile(UID)["session_ranges_by_day"], {})

    def test_save_schedule_keeps_a_range_only_while_minutes_are_unchanged(self):
        self.make_user_with_program(UID)
        db.save_schedule(UID, [0, 2], {0: 105, 2: 105}, ranges_by_day={0: (90, 120), 2: (90, 120)})
        db.save_schedule(UID, [0, 2, 4], {0: 105, 2: 105, 4: 60})                     # диапазоны прежних дней сохраняются
        self.assertEqual(db.get_user_profile(UID)["session_ranges_by_day"], {0: (90, 120), 2: (90, 120)})
        db.save_schedule(UID, [0, 2, 4], {0: 75, 2: 105, 4: 60})                      # у Пн время другое — диапазон снят
        self.assertEqual(db.get_user_profile(UID)["session_ranges_by_day"], {2: (90, 120)})
        db.save_schedule(UID, [0, 2], {0: 75, 2: 105}, ranges_by_day={})              # явно: диапазонов нет
        self.assertEqual(db.get_user_profile(UID)["session_ranges_by_day"], {})

    def test_old_profiles_without_ranges_still_load(self):
        self.make_user_with_program(UID)
        with db.get_connection() as conn:
            conn.execute("UPDATE profiles SET session_ranges_by_day = NULL WHERE user_id = ?", (UID,))
        self.assertEqual(db.get_user_profile(UID)["session_ranges_by_day"], {})


class OutputTest(DbTestCase):
    def test_program_prompt_gets_the_range_not_an_approximation(self):
        profile = {"training_days": [0, 2], "session_minutes_by_day": {0: 105, 2: 60}, "session_minutes": 83,
                   "session_ranges_by_day": {0: (90, 120)}}
        text = prompt._format_schedule(profile)
        self.assertIn("Пн, 90–120 мин (диапазон: уложись в него)", text)
        self.assertIn("Ср, ~60 мин", text)
        same = prompt._format_schedule({"training_days": [0, 2], "session_minutes_by_day": {0: 105, 2: 105},
                                        "session_minutes": 105, "session_ranges_by_day": {0: (90, 120), 2: (90, 120)}})
        self.assertIn("90–120 мин (диапазон: уложись в него) каждая", same)
        self.assertNotIn("105", same)

    def test_reminder_names_the_range(self):
        self.make_user_with_program(UID)
        db.save_schedule(UID, [0, 2], {0: 105, 2: 60}, ranges_by_day={0: (90, 120)})
        self.assertEqual(reminders._minutes_hint(UID, 0), ", около 90–120 мин")
        self.assertEqual(reminders._minutes_hint(UID, 2), ", около 60 мин")

    def test_change_of_conditions_understands_a_range(self):
        profile = {"training_days": [0, 2, 4], "session_minutes_by_day": {0: 60, 2: 60, 4: 60}, "session_minutes": 60,
                   "session_ranges_by_day": {}}
        result = changes.validate_changes({"session_minutes": 90, "session_minutes_max": 120}, profile)
        sch = result["schedule"]
        self.assertEqual(sch["minutes_by_day"], {0: 105, 2: 105, 4: 105})
        self.assertEqual(sch["ranges_by_day"], {0: (90, 120), 2: (90, 120), 4: (90, 120)})
        self.assertIn("Пн, Ср, Пт (90–120 мин)", "\n".join(changes.describe_changes(result, profile)))
        plain = changes.validate_changes({"session_minutes": 75}, profile)["schedule"]
        self.assertEqual((plain["minutes_by_day"][0], plain["ranges_by_day"]), (75, {}))
        days_only = changes.validate_changes({"training_days": [1, 3]}, profile)["schedule"]
        self.assertNotIn("ranges_by_day", days_only)

    def test_applying_a_range_from_conditions(self):
        self.make_user_with_program(UID)
        result = {"schedule": {"days": [0, 2], "minutes_by_day": {0: 105, 2: 105}, "ranges_by_day": {0: (90, 120), 2: (90, 120)}}}
        changes.apply_changes(UID, result)
        self.assertEqual(db.get_user_profile(UID)["session_ranges_by_day"], {0: (90, 120), 2: (90, 120)})


if __name__ == "__main__":
    unittest.main()
