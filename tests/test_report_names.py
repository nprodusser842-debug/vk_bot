"""Свободные названия упражнений в отчёте и уточнение при неоднозначности (core/report_names.py)."""

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tests.test_bot import NOW, DbTestCase  # noqa: E402  (заодно ставит заглушку vk_api)
from core import coach, llm, report_names  # noqa: E402
from db import database as db  # noqa: E402
from handlers import router  # noqa: E402

UID = 21


def ex(i, name, lib=None, weight=50.0):
    return {"id": i, "exercise_id": lib, "exercise_name": name, "sets": 3, "reps": "8", "target_weight": weight, "rir": 2, "rest_seconds": 90}


BENCH = "Жим штанги лёжа на горизонтальной скамье"
SEATED = "Жим гантелей сидя с упором в скамью"
SQUAT = "Присед со штангой на спине"
DAY = [ex(1, BENCH, "bench_press_barbell"), ex(2, SEATED, "seated_dumbbell_press"), ex(3, SQUAT, "back_squat"),
       ex(4, "Подтягивания", "pullups"), ex(5, "Тяга штанги в наклоне", "barbell_row"), ex(6, "Тяга верхнего блока", "lat_pulldown")]


def names(text, day=DAY):
    return {q["text"]: q["options"] for q in report_names.find_ambiguities(text, day)}


class FreeNamesTest(unittest.TestCase):
    def test_free_names_are_understood(self):
        for text in ("жим лёжа 80 3х8", "Жима лежа 80 3х8", "жим штанги 80", "жим гантелей 30", "жим сидя 30", "присед 100 3х5",
                     "приседания 100", "Подтягивания 10, 8, 7", "тяга штанги 60", "верхний блок 50", "тяга верхнего блока 50"):
            with self.subTest(text=text):
                self.assertEqual(names(text), {})

    def test_ambiguous_names_are_asked_about(self):
        self.assertEqual(names("Жим 80 3х8, присед 100 3х5"), {"Жим": [BENCH, SEATED]})
        self.assertEqual(names("тяга 60 3х10"), {"тяга": ["Тяга штанги в наклоне", "Тяга верхнего блока"]})
        self.assertEqual(set(names("жим 80, тяга 60")), {"жим", "тяга"})

    def test_filler_words_and_formats(self):
        self.assertEqual(set(names("жим был 85, а не 80")), {"жим"})
        self.assertEqual(set(names("Потом жим 80 3х8")), {"жим"})
        self.assertEqual(set(names("• Жим — 80 кг 3х8\n• присед: 100")), {"Жим"})
        for text in ("всё по плану", "Самочувствие отличное", "", "пропустил тренировку"):
            self.assertEqual(names(text), {})

    def test_only_one_such_exercise_in_the_day_means_no_question(self):
        self.assertEqual(names("жим 80", DAY[:1]), {})
        self.assertEqual(names("жим 80", DAY[:1] + DAY[2:]), {})

    def test_picking_and_applying_the_answer(self):
        q = report_names.find_ambiguities("Жим 80 3х8, присед 100", DAY)
        options = q[0]["options"]
        self.assertEqual([report_names.pick_option(a, options) for a in ("2", "2. Жим гантелей сидя", "гантелей", "штанги лежа", SEATED)],
                         [1, 1, 1, 0, 1])
        self.assertIsNone(report_names.pick_option("жим", options))
        self.assertIsNone(report_names.pick_option("3", options))
        self.assertEqual(report_names.apply_choices("Жим 80 3х8, присед 100", q, [SEATED]), f"{SEATED} 80 3х8, присед 100")
        self.assertEqual(report_names.apply_choices("жим был 85", report_names.find_ambiguities("жим был 85", DAY), [BENCH]), f"{BENCH} был 85")

    def test_button_labels_fit_vk(self):
        for name in (BENCH, SEATED, "Очень длинное название упражнения с кучей уточнений и подробностей"):
            self.assertLessEqual(len(f"1. {report_names.short_label(name, 34)}"), 40)


class ModelNamesTest(unittest.TestCase):
    def test_short_names_from_the_model_still_update_weights(self):
        day = {"day_name": "День 1", "exercises": DAY[:3]}
        updates = coach._match_updates(day, [{"exercise_name": "Жим лёжа", "new_weight": 52.5}, {"exercise_name": "присед", "new_weight": 55},
                                             {"exercise_name": "Жим", "new_weight": 60}, {"exercise_name": "Выдумка", "new_weight": 60}],
                                       {1: 50.0, 2: 50.0, 3: 50.0})
        self.assertEqual(set(updates), {1, 3})        # «Жим» без уточнения не угадываем, неизвестное упражнение пропускаем


class ReportFlowTest(DbTestCase):
    def setUp(self):
        super().setUp()
        db.get_or_create_user(UID)
        db.finish_onboarding(UID, {"goal": "hypertrophy", "age": 30, "height": 180, "weight": 80, "sex": "male"}, ["bodyweight", "barbell"])
        db.save_program(UID, "Тест", "custom", [{"day_name": "День 1", "exercises": [dict(e) for e in DAY]}])

    @staticmethod
    def ok(day="День 1"):
        return {"status": "ok", "day_name": day, "message": "Принял", "updates": []}

    def say(self, text, result=None):
        out = []
        with mock.patch.object(llm, "chat_json", return_value=result or self.ok()) as m:
            router.handle_message(UID, text, NOW, lambda t, keyboard=None: out.append((t, keyboard)), None)
        return out, m

    def state(self):
        return db.get_or_create_user(UID)["fsm_state"]

    def test_clear_report_goes_straight_to_the_coach(self):
        out, m = self.say("жим лёжа 80 3х8, присед 100 3х5")
        m.assert_called_once()
        self.assertEqual(self.state(), "ACTIVE")
        self.assertTrue(db.has_submitted_on(UID, NOW.date().isoformat()))

    def test_ambiguous_word_is_asked_then_report_is_accepted(self):
        out, m = self.say("Жим 80 3х8, присед 100 3х5")
        m.assert_not_called()                                                # до модели не дошли, лимит не тратим
        self.assertEqual(self.state(), "CLARIFY_REPORT_EXERCISE")
        self.assertIn("«Жим» в отчёте — это какое упражнение?", out[-1][0])
        self.assertIn(f"1. {BENCH}", out[-1][0])
        labels = out[-1][1].labels()
        self.assertEqual(labels[-1], "Отмена")
        self.assertTrue(labels[0].startswith("1. Жим штанги лёжа"))

        out, m = self.say(labels[1])                                         # нажали кнопку «2. Жим гантелей сидя…»
        m.assert_called_once()
        sent_to_model = m.call_args.args[0][1]["content"]
        self.assertIn(f"{SEATED} 80 3х8, присед 100 3х5", sent_to_model)      # в отчёте — точное название упражнения
        self.assertEqual(self.state(), "ACTIVE")
        self.assertTrue(db.has_submitted_on(UID, NOW.date().isoformat()))

    def test_two_questions_in_a_row(self):
        out, m = self.say("жим 80, тяга 60")
        self.assertEqual(self.state(), "CLARIFY_REPORT_EXERCISE")
        self.assertIn("(1 из 2)", out[-1][0])
        out, m = self.say("1")
        m.assert_not_called()
        self.assertIn("(2 из 2)", out[-1][0])
        out, m = self.say("2")
        m.assert_called_once()
        self.assertIn(f"{BENCH} 80, Тяга верхнего блока 60", m.call_args.args[0][1]["content"])

    def test_unclear_answer_asks_again_and_cancel_drops_the_report(self):
        self.say("Жим 80 3х8")
        out, m = self.say("не знаю")
        m.assert_not_called()
        self.assertIn("Не понял, какое именно", out[-1][0])
        self.assertEqual(self.state(), "CLARIFY_REPORT_EXERCISE")
        out, m = self.say("Отмена")
        m.assert_not_called()
        self.assertEqual(self.state(), "ACTIVE")
        self.assertIn("отчёт не принят", out[-1][0])
        self.assertFalse(db.has_submitted_on(UID, NOW.date().isoformat()))

    def test_command_during_the_question_is_not_swallowed(self):
        self.say("Жим 80 3х8")
        out, _ = self.say("/help")
        self.assertEqual(self.state(), "ACTIVE")
        self.assertIn("Команды", out[-1][0])

    def test_correction_with_ambiguous_word_is_asked_too(self):
        db.apply_report(UID, db.get_active_program(UID)["id"], "2026-10-01", "День 1", "жим лёжа 60", "ок", {}, {})
        out, m = self.say("Исправление: жим был 62")
        m.assert_not_called()
        self.assertEqual(self.state(), "CLARIFY_REPORT_EXERCISE")
        out, m = self.say("1")
        self.assertTrue(m.call_args.args[0][1]["content"].count(BENCH) >= 1)

    def test_already_reported_today_is_not_questioned(self):
        self.say("жим лёжа 80 3х8")
        out, m = self.say("Жим 80 3х8")
        m.assert_not_called()
        self.assertEqual(self.state(), "ACTIVE")
        self.assertIn("уже принят", out[-1][0])


if __name__ == "__main__":
    unittest.main()
