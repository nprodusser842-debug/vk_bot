"""Тесты свободных формулировок команд (handlers/intents.py и их выполнение в роутере)."""

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tests.test_bot import NOW, PROGRAM, DbTestCase  # noqa: E402  (заодно ставит заглушку vk_api)
from core import llm  # noqa: E402
from handlers import intents, router  # noqa: E402

I = intents.Intent


class DetectTest(unittest.TestCase):
    def kind(self, text):
        found = intents.detect(text)
        return found.kind if found else None

    def test_technique(self):
        self.assertEqual(intents.detect("покажи технику жима"), I("/technique", "жима"))
        self.assertEqual(intents.detect("Покажи технику жима лёжа!"), I("/technique", "жима лежа"))
        self.assertEqual(intents.detect("как правильно делать приседания?"), I("/technique", "приседания"))
        self.assertEqual(intents.detect("расскажи про технику румынской тяги"), I("/technique", "румынской тяги"))
        self.assertEqual(intents.detect("техника"), I("/technique", ""))
        self.assertEqual(intents.detect("привет, покажи технику жима"), I("/technique", "жима"))

    def test_replace_and_adjust(self):
        self.assertEqual(self.kind("замени упражнение"), intents.CLARIFY)
        self.assertEqual(self.kind("смени тренировку"), intents.CLARIFY)
        self.assertEqual(intents.detect("Замени жим лёжа на жим гантелей"), I("/adjust", "Замени жим лёжа на жим гантелей"))
        self.assertEqual(self.kind("убери становую тягу, болит спина"), "/adjust")
        self.assertEqual(self.kind("добавь упражнения на плечи"), "/adjust")
        self.assertEqual(self.kind("болит колено"), "/adjust")
        # мягкие пожелания без глагола-команды правила не берут: до первой тренировки их ловит роутер, дальше — модель
        self.assertIsNone(intents.detect("хочу больше упражнений на плечи"))
        self.assertIsNone(intents.detect("сделай тренировки короче"))

    def test_other_commands(self):
        cases = {
            "что у меня завтра": "/next_workout", "какая следующая тренировка": "/next_workout", "что делать сегодня": "/next_workout",
            "покажи мою программу": "/my_program", "пришли программу": "/my_program", "что в моей программе": "/my_program",
            "составь мне новую программу": "/generate", "обнови программу": "/refresh", "надоела программа": "/refresh",
            "верни прошлую программу": "/rollback", "какие упражнения ты исключил": "/exclusions",
            "выключи напоминания": "/reminders_off", "не напоминай мне": "/reminders_off", "включи напоминания": "/reminders_on",
            "измени расписание": "/schedule", "хочу сменить дни тренировок": "/schedule",
            "что ты умеешь": "/help", "помощь": "/help", "привет": intents.GREET,
        }
        for text, kind in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.kind(text), kind)

    def test_timezone(self):
        self.assertEqual(intents.detect("какой у меня часовой пояс"), I("/timezone", ""))
        self.assertEqual(intents.detect("смени часовой пояс на Омск"), I("/timezone", "омск"))
        self.assertEqual(intents.detect("поменяй часовой пояс на +5"), I("/timezone", "+5"))

    def test_reports_and_other_flows_untouched(self):
        for text in (
            "Жим 80 3х8, присед 90 3х6", "Всё по плану", "пропустил тренировку", "Исправление: жим был 85",
            "хочу сушку", "теперь 4 раза в неделю", "спасибо", "как дела", "заменил жим на гантели 30 кг 3х10",
            "Условия: набрал массу", "Правка: больше плеч", "", "   ",
        ):
            with self.subTest(text=text):
                self.assertIsNone(intents.detect(text))

    def test_smalltalk(self):
        for text in ("Привет, как дела?", "спасибо!", "ок", "Привет"):
            self.assertTrue(intents.is_smalltalk(text), text)
        for text in ("ну и что там у меня впереди", "колено ноет"):
            self.assertFalse(intents.is_smalltalk(text), text)

    def test_long_text_is_not_a_command(self):
        self.assertIsNone(intents.detect("покажи " + "слово " * 40))


class ResolveExerciseTest(unittest.TestCase):
    def test_inflections(self):
        names = lambda q: [lib["name"] for lib in intents.resolve_exercises(q, None)]
        self.assertTrue(any("Жим штанги лёжа" in n for n in names("жима лежа")))
        self.assertTrue(any("Румын" in n for n in names("румынской тяги")))
        self.assertTrue(names("приседаний"))
        self.assertEqual(names("абракадабра"), [])

    def test_program_exercise_goes_first(self):
        answer = intents.technique_answer("жима лежа", PROGRAM)
        self.assertTrue(answer.startswith("🎯 Жим штанги лёжа"))
        self.assertIsNone(intents.technique_answer("абракадабра", PROGRAM))


class RouterIntentsTest(DbTestCase):
    def say(self, text, uid=1):
        out = []
        router.handle_message(uid, text, NOW, lambda t, keyboard=None: out.append((t, keyboard)), None)
        return out

    def no_llm(self):
        return mock.patch.object(llm, "chat_json", side_effect=AssertionError("правила должны справиться без модели"))

    def test_technique_in_free_form(self):
        self.make_user_with_program()
        with self.no_llm():
            out = self.say("покажи технику жима лёжа")
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0][0].startswith("🎯 Жим штанги лёжа"))

    def test_unknown_exercise_gets_standard_answer(self):
        self.make_user_with_program()
        with self.no_llm():
            out = self.say("покажи технику абракадабры")
        self.assertIn("Не нашёл такое упражнение", out[0][0])

    def test_replace_without_details_asks_back(self):
        self.make_user_with_program()
        with self.no_llm():
            out = self.say("замени упражнение")
        self.assertIn("Что именно поменять", out[0][0])

    def test_replace_with_details_goes_to_adjust(self):
        self.make_user_with_program()
        with mock.patch.object(router, "_adjust_program") as adjust, self.no_llm():
            self.say("замени жим лёжа на жим гантелей")
        self.assertEqual(adjust.call_args.args[1], "замени жим лёжа на жим гантелей")

    def test_next_workout_and_program(self):
        self.make_user_with_program()
        with self.no_llm():
            for text in ("что у меня завтра", "покажи мою программу"):
                out = self.say(text)
                self.assertTrue(out)
                self.assertNotIn("Не похоже на отчёт", out[0][0])

    def test_reminders_toggle(self):
        self.make_user_with_program()
        with self.no_llm():
            self.assertIn("выключены", self.say("выключи напоминания")[0][0])
            self.assertIn("включены", self.say("включи напоминания")[0][0])

    def test_timezone_in_free_form(self):
        self.make_user_with_program()
        with self.no_llm():
            self.assertIn("Asia/", self.say("смени часовой пояс на Новосибирск")[0][0])

    def test_greeting_and_help(self):
        self.make_user_with_program()
        with self.no_llm():
            greet = self.say("привет")
            self.assertIn("AI-тренер", greet[0][0])
            self.assertIsNotNone(greet[0][1])
            self.assertIn("Команды", self.say("что ты умеешь")[0][0])

    def test_generate_in_free_form_asks_confirmation(self):
        self.make_user_with_program()
        with self.no_llm():
            out = self.say("составь мне новую программу")
        self.assertIn("/generate да", out[0][0])

    def test_report_is_not_hijacked(self):
        self.make_user_with_program()
        with mock.patch.object(router, "_run_intent") as run:
            self.say("Жим 80 3х8")
        run.assert_not_called()

    def test_llm_fallback_runs_command(self):
        self.make_user_with_program()
        with mock.patch.object(intents, "classify_with_llm", return_value=I("/next_workout")) as ask:
            out = self.say("ну и что там у меня впереди")
        ask.assert_called_once()
        self.assertTrue(out)
        self.assertNotIn("Не похоже на отчёт", out[0][0])

    def test_llm_fallback_none_or_error_gives_hint(self):
        self.make_user_with_program()
        with mock.patch.object(intents, "classify_with_llm", return_value=None):
            self.assertIn("Не похоже на отчёт", self.say("ну и что там у меня впереди")[0][0])
        with mock.patch.object(intents, "classify_with_llm", side_effect=llm.LLMError("нет сети")):
            self.assertIn("Не похоже на отчёт", self.say("ну и что там у меня впереди")[0][0])

    def test_llm_fallback_respects_daily_limit(self):
        self.make_user_with_program()
        with mock.patch.object(router, "MAX_LLM_CALLS_PER_DAY", 0), \
                mock.patch.object(intents, "classify_with_llm", side_effect=AssertionError("лимит исчерпан")):
            self.assertIn("Не похоже на отчёт", self.say("ну и что там у меня впереди")[0][0])


class AdjustRulesTest(DbTestCase):
    def say(self, text, uid=1):
        out = []
        router.handle_message(uid, text, NOW, lambda t, keyboard=None: out.append(t), None)
        return out

    def test_pain_inside_a_report_is_not_an_adjustment(self):
        self.assertIsNone(intents.detect("Всё по плану, но болит плечо"))

    def test_model_guess_to_adjust_needs_prefix_after_first_workout(self):
        self.make_user_with_program()
        prog = router.db.get_active_program(1)
        router.db.apply_report(1, prog["id"], "2026-10-10", "День 1", "жим 60", "ок", {}, {})
        with mock.patch.object(intents, "classify_with_llm", return_value=I("/adjust", "больше плеч")), \
                mock.patch.object(router, "_adjust_program") as adjust:
            out = self.say("ну было бы здорово чаще качать плечи")
        adjust.assert_not_called()
        self.assertIn("Правка: больше плеч", out[0])

    def test_model_guess_to_adjust_works_before_first_workout(self):
        self.make_user_with_program()
        with mock.patch.object(intents, "classify_with_llm", return_value=I("/adjust", "больше плеч")), \
                mock.patch.object(router, "_adjust_program") as adjust:
            self.say("ну было бы здорово чаще качать плечи")
        self.assertEqual(adjust.call_args.args[1], "больше плеч")

    def test_user_without_program_gets_old_answers(self):
        router.db.get_or_create_user(2)
        router.db.finish_onboarding(2, {"goal": "hypertrophy", "age": 30, "height": 180, "weight": 80, "sex": "male"}, ["bodyweight"])
        with mock.patch.object(llm, "chat_json", side_effect=llm.LLMError("нет сети")):
            self.assertIn("нет активной программы", self.say("привет", 2)[0])
            self.assertIn("нет активной программы", self.say("покажи мою программу", 2)[0])


class ClassifyWithLlmTest(unittest.TestCase):
    def test_parses_model_answer(self):
        with mock.patch.object(llm, "chat_json", return_value={"intent": "technique", "argument": " жим лёжа "}):
            self.assertEqual(intents.classify_with_llm("как жать"), I("/technique", "жим лёжа"))
        with mock.patch.object(llm, "chat_json", return_value={"intent": "adjust", "argument": ""}):
            self.assertEqual(intents.classify_with_llm("колено ноет"), I("/adjust", "колено ноет"))
        with mock.patch.object(llm, "chat_json", return_value={"intent": "none"}):
            self.assertIsNone(intents.classify_with_llm("как дела"))
        with mock.patch.object(llm, "chat_json", return_value={"intent": "rm -rf"}):
            self.assertIsNone(intents.classify_with_llm("что-то"))


if __name__ == "__main__":
    unittest.main()
