"""Анкета: вопросы про планируемые дни и кнопка «Назад» (возврат к предыдущему шагу)."""

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tests.test_bot import NOW, DbTestCase  # noqa: E402  (заодно ставит заглушку vk_api)
from tests.test_mixed_locations import program  # noqa: E402
from core import llm  # noqa: E402
from db import database as db  # noqa: E402
from handlers import onboarding, router  # noqa: E402

UID = 77
BACK = onboarding.BACK_LABEL
HEAD = ["Привет", "Набор массы (гипертрофия)", "Мужской, 27 лет, 182 см, 84 кг"]


class WordingTest(unittest.TestCase):
    def test_schedule_question_asks_about_wanted_days(self):
        self.assertIn("хочешь или планируешь тренироваться", onboarding.SCHEDULE_PROMPT)
        self.assertNotIn("ты тренируешься", onboarding.SCHEDULE_PROMPT)

    def test_place_questions_ask_about_plans_too(self):
        self.assertIn("хочешь или планируешь тренироваться", onboarding.LOCATION_PROMPT)
        prompt = onboarding.day_locations_prompt([0, 2, 4], ["gym", "street"])
        self.assertIn("Где ты хочешь тренироваться в каждый из этих дней", prompt)
        self.assertNotIn("ты тренируешься", onboarding.schedule_prompt(["gym", "street"]))


class BackTest(DbTestCase):
    def say(self, text, uid=UID):
        out = []
        with mock.patch.object(llm, "chat_json", return_value=program()):
            router.handle_message(uid, text, NOW, lambda t, keyboard=None: out.append((t, keyboard)))
        return out

    def flow(self, texts, uid=UID):
        last = []
        for t in texts:
            last = self.say(t, uid)
        return last

    def state(self, uid=UID):
        return db.get_or_create_user(uid)["fsm_state"]

    def draft(self, uid=UID):
        return db.get_or_create_user(uid)["fsm_draft"]

    @staticmethod
    def labels(kb):
        return kb.labels() if kb else []

    # ------------------------------------------------------------------ кнопка и запросы «назад»
    def test_back_button_is_on_every_question_except_the_first(self):
        out = self.flow(["Привет"])
        self.assertEqual(self.state(), "STEP_GOAL")
        self.assertNotIn(BACK, self.labels(out[-1][1]))
        for text, state in [
            ("Набор массы (гипертрофия)", "STEP_STATS"),
            ("Мужской, 27 лет, 182 см, 84 кг", "STEP_EXPERIENCE"),
            ("Новичок (до 6 месяцев)", "STEP_INJURIES"),
            ("Все суставы здоровы ✅", "STEP_OTHER_SPORTS"),
            ("Нет", "STEP_LOCATION"),
            ("Тренажерный зал 🏋️", "STEP_EQUIPMENT"),
            ("Все", "STEP_SCHEDULE"),
        ]:
            out = self.say(text)
            self.assertEqual(self.state(), state)
            self.assertIn(BACK, self.labels(out[-1][1]), state)

    def test_back_at_first_question_explains(self):
        self.flow(["Привет"])
        out = self.say(BACK)
        self.assertEqual(self.state(), "STEP_GOAL")
        self.assertIn("первый вопрос", out[-1][0])

    def test_back_goes_to_previous_question_and_asks_it_again(self):
        self.flow(HEAD)
        self.assertEqual(self.state(), "STEP_EXPERIENCE")
        out = self.say(BACK)
        self.assertEqual(self.state(), "STEP_STATS")
        self.assertIn(onboarding.BACK_NOTE, out[-1][0])
        self.assertIn("Пол, Возраст, Рост", out[-1][0])
        out = self.say(BACK)
        self.assertEqual(self.state(), "STEP_GOAL")
        self.assertIn("Выбери свою главную цель", out[-1][0])
        self.assertNotIn(BACK, self.labels(out[-1][1]))
        self.assertNotIn("goal", self.draft())

    def test_all_ways_to_ask_for_back(self):
        for phrase in ("назад", "Назад!", "⬅️ Назад", "/back", "/назад", "Вернуться", "на шаг назад"):
            with self.subTest(phrase=phrase):
                self.flow(["/reset"] + HEAD)
                self.say(phrase)
                self.assertEqual(self.state(), "STEP_STATS")

    def test_answering_again_replaces_the_old_answer(self):
        self.flow(HEAD)
        self.say(BACK)
        self.say("Женский, 30 лет, 165 см, 58 кг")
        self.assertEqual(self.state(), "STEP_EXPERIENCE")
        self.assertEqual((self.draft()["sex"], self.draft()["weight"]), ("female", 58.0))

    # ------------------------------------------------------------------ ветвления анкеты
    def test_changing_experience_drops_answers_of_the_abandoned_branch(self):
        self.flow(HEAD + ["Опытный (больше 2 лет)", "Жим 100, присед 120"])
        self.assertEqual(self.state(), "STEP_INJURIES")
        self.assertTrue(self.draft()["base_lifts"])
        self.say(BACK)
        self.assertEqual(self.state(), "STEP_BASE_LIFTS")
        self.say(BACK)
        self.assertEqual(self.state(), "STEP_EXPERIENCE")
        self.say("Новичок (до 6 месяцев)")
        self.assertEqual(self.state(), "STEP_INJURIES")
        self.assertNotIn("base_lifts", self.draft())
        self.assertNotIn("raw_base_lifts", self.draft())

    def test_selected_joints_are_cleared_when_returning(self):
        self.flow(HEAD + ["Новичок (до 6 месяцев)", "Колени"])
        self.assertEqual(self.draft()["injuries"], ["knees"])
        self.say(BACK)
        self.assertEqual(self.state(), "STEP_EXPERIENCE")
        self.say("Новичок (до 6 месяцев)")
        self.assertEqual(self.draft()["injuries"], [])

    def test_back_between_several_places_goes_place_by_place(self):
        self.flow(HEAD + ["Новичок (до 6 месяцев)", "Все суставы здоровы ✅", "Нет", "Зал + улица", "Все"])
        self.assertEqual(self.draft()["equipment_index"], 1)
        out = self.say(BACK)
        self.assertEqual((self.state(), self.draft()["equipment_index"]), ("STEP_EQUIPMENT", 0))
        self.assertIn("место 1 из 2", out[-1][0])
        self.say(BACK)
        self.assertEqual(self.state(), "STEP_LOCATION")

    def test_back_from_schedule_returns_to_the_last_place(self):
        self.flow(HEAD + ["Новичок (до 6 месяцев)", "Все суставы здоровы ✅", "Нет", "Зал + улица", "Все", "Нет"])
        self.assertEqual(self.state(), "STEP_SCHEDULE")
        out = self.say(BACK)
        self.assertEqual((self.state(), self.draft()["equipment_index"]), ("STEP_EQUIPMENT", 1))
        self.assertIn("место 2 из 2", out[-1][0])

    def test_back_from_day_locations_returns_to_schedule(self):
        self.flow(HEAD + ["Новичок (до 6 месяцев)", "Все суставы здоровы ✅", "Нет", "Зал + улица", "Все", "Нет",
                          "Пн, Ср, Пт по 60 минут"])
        self.assertEqual(self.state(), "STEP_DAY_LOCATIONS")
        out = self.say(BACK)
        self.assertEqual(self.state(), "STEP_SCHEDULE")
        self.assertIn("хочешь или планируешь тренироваться", out[-1][0])
        self.assertNotIn("training_days", self.draft())

    # ------------------------------------------------------------------ полный путь с возвратами
    def test_full_flow_with_back_steps_still_builds_a_program(self):
        self.flow(HEAD + ["Новичок (до 6 месяцев)", "Все суставы здоровы ✅", "Нет", "Тренажерный зал 🏋️", "Все"])
        self.say("Пн, Ср, Пт по 60 минут")
        self.say(BACK)                       # к расписанию
        self.say(BACK)                       # к инвентарю
        self.assertEqual(self.state(), "STEP_EQUIPMENT")
        self.say("Все")
        self.say("Вт, Чт по 45 минут")
        out = self.flow(["Стандартный набор ✅", "Составить мне с нуля 🤖"])
        self.assertEqual(self.state(), "ACTIVE")
        self.assertTrue(any("Программа готова" in t for t, _ in out))
        self.assertEqual(db.get_user_profile(UID)["training_days"], [1, 3])

    def test_history_does_not_stay_after_the_questionnaire(self):
        self.flow(HEAD + ["Новичок (до 6 месяцев)", "Все суставы здоровы ✅", "Нет", "Тренажерный зал 🏋️", "Все",
                          "Пн, Ср, Пт по 60 минут", "Стандартный набор ✅", "Составить мне с нуля 🤖"])
        self.assertEqual(self.state(), "ACTIVE")
        self.assertNotIn(onboarding.HISTORY_KEY, self.draft())

    def test_back_is_just_text_for_active_users(self):
        self.make_user_with_program(UID)
        with mock.patch.object(llm, "chat_json", side_effect=AssertionError("модель не нужна")):
            out = self.say("назад")
        self.assertNotIn(onboarding.BACK_NOTE, out[-1][0])
        self.assertEqual(self.state(), "ACTIVE")

    # ------------------------------------------------------------------ анкеты, начатые до «Назад»
    def test_questionnaire_started_before_the_update(self):
        db.get_or_create_user(UID)
        db.set_fsm(UID, "STEP_SCHEDULE", {"locations": ["gym"], "equipment": ["bodyweight", "barbell"],
                                         "location_equipment": {"gym": ["bodyweight", "barbell"]}, "equipment_index": 0})
        self.say(BACK)
        self.assertEqual(self.state(), "STEP_EQUIPMENT")
        db.set_fsm(UID, "STEP_SPLIT", {"training_exp": "advanced"})
        out = self.say(BACK)
        self.assertEqual(self.state(), "STEP_SPLIT")
        self.assertIn("не получится", out[-1][0])

    def test_history_is_limited(self):
        draft = {onboarding.HISTORY_KEY: [{"state": "STEP_STATS", "draft": {}}] * onboarding.HISTORY_LIMIT}
        db.get_or_create_user(UID)
        db.set_fsm(UID, "STEP_EXPERIENCE", draft)
        self.say("Новичок (до 6 месяцев)")
        self.assertEqual(len(self.draft()[onboarding.HISTORY_KEY]), onboarding.HISTORY_LIMIT)


if __name__ == "__main__":
    unittest.main()
