"""Чёткое распознавание «исправь программу» (а не отчёт) и понятный конец анкеты."""

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tests.test_bot import NOW, PROGRAM, DbTestCase  # noqa: E402  (заодно ставит заглушку vk_api)
from core import coach, llm  # noqa: E402
from db import database as db  # noqa: E402
from handlers import intents, onboarding, router  # noqa: E402

I = intents.Intent
UID = 66
CUSTOM_FLOW = ["Привет", "Сила (пауэрлифтинг)", "27 лет 182 см 84 кг", "Новичок (до 6 месяцев)", "Все суставы здоровы ✅", "Нет",
               "Дома 🏠", "Нет", "Пн, Ср, Пт по 90-120 минут", "У меня есть своя программа 📋",
               "День 1:\n- Жим штанги лёжа: 3х8 (80 кг)\n- Присед: 3х8 (90 кг)"]
GENERATED_FLOW = ["Привет", "Набор массы (гипертрофия)", "Мужской, 27 лет, 182 см, 84 кг", "Новичок (до 6 месяцев)", "Колени", "Готово",
                  "Нет", "Тренажерный зал 🏋️", "Все", "Пн, Ср, Пт по 90-120 минут", "Стандартный набор ✅", "Составить мне с нуля 🤖"]


class EditVersusReportTest(unittest.TestCase):
    def kind(self, text):
        found = intents.detect(text)
        return found.kind if found else None

    def test_edit_requests_with_numbers_are_not_reports(self):
        for text in (
            "Исправь: в день 1 жим лёжа 80 кг, а не 70",
            "Замени в первый день присед 4х10 на жим ногами 3х12",
            "Поставь во второй день жим гантелей 3х10 вместо тяги",
            "Измени программу: в день 2 добавь пресс 3х15",
            "в программе ошибка: день 3 неверный вес 60",
            "в день 2 должен быть присед 4х8",
            "увеличь вес жима до 85 кг",
            "Поправь, пожалуйста, подходы в жиме: нужно 4х6",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.kind(text), "/adjust")
                self.assertEqual(intents.detect(text).arg, text)

    def test_vague_edit_asks_what_to_change(self):
        for text in ("исправь программу", "Исправь мою программу", "замени упражнение", "поменяй тренировку"):
            with self.subTest(text=text):
                self.assertEqual(self.kind(text), intents.CLARIFY)

    def test_whole_program_refresh_is_still_refresh(self):
        for text in ("обнови программу", "измени программу", "замени программу", "поменяй программу"):
            with self.subTest(text=text):
                self.assertEqual(self.kind(text), "/refresh")

    def test_reports_stay_reports(self):
        for text in ("Жим 80 3х8, присед 90 3х6", "Заменил жим на гантели 30 кг 3х10", "Поставил жим 80 на 3х8", "Исправление: жим был 85",
                     "Сделал жим 80 3х8, а не 85", "Всё по плану", "Пропустил тренировку", "Жим лёжа 80 кг 3х8, присед 100 кг 3х6, тяга 70 кг 3х10"):
            with self.subTest(text=text):
                self.assertIsNone(intents.detect(text))

    def test_profile_changes_are_not_taken_for_program_edits(self):
        for text in ("поменяй мой вес на 80", "смени цель на силу", "измени расписание", "поменяй часовой пояс на +5"):
            with self.subTest(text=text):
                self.assertNotEqual(self.kind(text), "/adjust")


class RouterTest(DbTestCase):
    def say(self, text, uid=UID):
        out = []
        router.handle_message(uid, text, NOW, lambda t, keyboard=None: out.append((t, keyboard)), None)
        return out

    def test_fixing_an_imported_program_is_not_a_report(self):
        self.make_user_with_program(UID)
        with mock.patch.object(router, "_adjust_program") as adjust, \
                mock.patch.object(coach, "process_workout_report", side_effect=AssertionError("это не отчёт")):
            self.say("Исправь: в день 1 жим лёжа 80 кг, а не 70")
        self.assertEqual(adjust.call_args.args[1], "Исправь: в день 1 жим лёжа 80 кг, а не 70")

    def test_report_with_numbers_is_still_a_report(self):
        self.make_user_with_program(UID)
        with mock.patch.object(router, "_adjust_program") as adjust, \
                mock.patch.object(coach, "report_day_options", return_value=None), \
                mock.patch.object(coach, "process_workout_report", return_value="Отчёт принят") as report:
            out = self.say("Заменил жим на гантели 30 кг 3х10")
        adjust.assert_not_called()
        report.assert_called_once()
        self.assertEqual(out[-1][0], "Отчёт принят")

    def test_vague_request_is_clarified_not_reported(self):
        self.make_user_with_program(UID)
        with mock.patch.object(coach, "process_workout_report", side_effect=AssertionError("это не отчёт")):
            out = self.say("исправь программу")
        self.assertIn("Что именно поменять или исправить", out[-1][0])


class QuestionnaireEndingTest(DbTestCase):
    def flow(self, texts, uid=UID, result=None):
        out = []
        with mock.patch.object(llm, "chat_json", return_value=result or {"title": "AI", "days": PROGRAM["days"]}):
            for t in texts:
                router.handle_message(uid, t, NOW, lambda text, keyboard=None: out.append((text, keyboard)), None)
        return out

    def test_summary_text_lists_what_was_recorded(self):
        profile = {"goal": "hypertrophy", "sex": "male", "age": 27, "height": 182.0, "weight": 84.0, "training_exp": "beginner",
                   "injuries": ["knees"], "training_days": [0, 2, 4], "session_minutes_by_day": {0: 105, 2: 105, 4: 105},
                   "session_ranges_by_day": {0: (90, 120), 2: (90, 120), 4: (90, 120)}, "location_type": "gym"}
        text = onboarding.completion_summary(profile)
        for part in ("Анкета заполнена", "набор мышечной массы", "мужской, 27 лет, 182 см, 84 кг", "новичок", "колени",
                     "Пн, Ср, Пт (90–120 мин)", "Зал"):
            self.assertIn(part, text)
        self.assertIn("Проблемные суставы: нет", onboarding.completion_summary({**profile, "injuries": []}))
        self.assertTrue(onboarding.completion_summary(None).startswith("📋 Анкета заполнена"))

    def test_generated_program_ending(self):
        out = self.flow(GENERATED_FLOW)
        texts = [t for t, _ in out]
        first = next(t for t in texts if "Составляю программу" in t)
        for part in ("Анкета заполнена", "Пн, Ср, Пт (90–120 мин)", "колени"):
            self.assertIn(part, first)
        final = next(t for t in texts if "Программа готова" in t)
        for part in ("Анкета завершена", "Что дальше", "отчёт", "Правка:", "/help"):
            self.assertIn(part, final)
        self.assertLess(texts.index(first), texts.index(final))
        self.assertIsNotNone(next(k for t, k in out if "Программа готова" in t))   # под сообщением — кнопки меню
        self.assertEqual(db.get_or_create_user(UID)["fsm_state"], "ACTIVE")

    def test_custom_program_ending_explains_how_to_fix(self):
        out = self.flow(CUSTOM_FLOW)
        texts = [t for t, _ in out]
        self.assertIn("Анкета заполнена", next(t for t in texts if "Разбираю твою программу" in t))
        final = next(t for t in texts if "Программа импортирована" in t)
        for part in ("Анкета завершена", "Правка: в день 1 жим лёжа 80 кг, а не 70", "замени присед на жим ногами", "/reset", "Что дальше"):
            self.assertIn(part, final)
        self.assertIsNotNone(next(k for t, k in out if "Программа импортирована" in t))

    def test_regenerating_later_has_no_questionnaire_text(self):
        self.make_user_with_program(UID)
        out = self.flow(["/generate да"], uid=UID)
        texts = [t for t, _ in out]
        self.assertFalse(any("Анкета" in t for t in texts))
        self.assertTrue(any("Что дальше" in t for t in texts))


if __name__ == "__main__":
    unittest.main()
