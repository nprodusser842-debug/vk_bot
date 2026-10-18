"""
Мягкая прогрессия: новички, большие веса, застой (с предложением сменить упражнение) и возврат упражнения.
Запуск из корня проекта:  python -m unittest discover -s tests -v   (сеть и ключи не нужны: модель подменяется)
"""

import datetime
import unittest
from unittest import mock

import test_bot  # noqa: F401  (подставляет заглушку vk_api и общий каркас тестов)
from test_bot import DbTestCase, NOW

from core import coach, generator, llm, progress, prompt, weights
from db import database as db

BENCH = {"exercise_id": "bench_press_barbell", "exercise_name": "Жим лёжа"}
DUMBBELL = {"exercise_id": "bench_press_dumbbells", "exercise_name": "Жим гантелей лёжа"}
FINE_PLATES = {"plate_min_kg": 0.5, "dumbbell_min": 4, "dumbbell_max": 40, "dumbbell_step": 2}


def pts(*weights_):
    return [{"weight": w, "name": "x", "date": f"2026-10-{i + 1:02d}", "exercise_id": None, "log_id": i} for i, w in enumerate(weights_)]


class PlateauHelpersTest(unittest.TestCase):
    def test_flat_streak(self):
        self.assertEqual(progress.flat_streak([]), 0)
        self.assertEqual(progress.flat_streak(pts(80)), 1)
        self.assertEqual(progress.flat_streak(pts(70, 75, 80, 80, 80)), 3)
        self.assertEqual(progress.flat_streak(pts(80, 80, 80, 80, 80)), 5)
        self.assertEqual(progress.flat_streak(pts(80, 82.5)), 1)

    def test_plateau_and_offer_cadence(self):
        self.assertFalse(progress.in_plateau(pts(80, 80, 80)))
        self.assertTrue(progress.in_plateau(pts(80, 80, 80, 80)))
        due = [n for n in range(1, 14) if progress.plateau_offer_due(pts(*[80] * n))]
        self.assertEqual(due, [4, 7, 10, 13])   # при появлении застоя и затем раз в 3 отчёта, а не каждый раз

    def test_raised_last_time(self):
        self.assertTrue(progress.raised_last_time(pts(80, 82.5)))
        self.assertFalse(progress.raised_last_time(pts(80, 80)))
        self.assertFalse(progress.raised_last_time(pts(80)))


class LimitProgressionTest(unittest.TestCase):
    def test_experienced_normal_weight_is_untouched(self):
        self.assertEqual(weights.limit_progression(BENCH, 82.5, 80, None), 82.5)

    def test_beginner_gets_one_minimal_step_and_rests_after_raise(self):
        self.assertEqual(weights.limit_progression(BENCH, 85, 40, None, beginner=True), 42.5)
        self.assertEqual(weights.limit_progression(BENCH, 42.5, 40, None, beginner=True, raised_last_time=True), 40)
        # снижение веса новичку не мешаем
        self.assertEqual(weights.limit_progression(BENCH, 36, 40, None, beginner=True, raised_last_time=True), 36)

    def test_heavy_barbell_uses_the_smallest_step_of_the_athlete(self):
        self.assertEqual(weights.limit_progression(BENCH, 105, 100, FINE_PLATES), 101)   # блины 0.5 -> шаг 1 кг
        self.assertEqual(weights.limit_progression(BENCH, 105, 100, None), 102.5)        # без данных — стандартные 2.5 кг
        self.assertEqual(weights.limit_progression(BENCH, 102.5, 100, None, raised_last_time=True), 100)

    def test_heavy_dumbbell(self):
        self.assertEqual(weights.limit_progression(DUMBBELL, 30, 26, FINE_PLATES), 28)
        self.assertEqual(weights.limit_progression(DUMBBELL, 30, 26, FINE_PLATES, raised_last_time=True), 26)
        self.assertEqual(weights.limit_progression(DUMBBELL, 22, 18, FINE_PLATES), 22)   # лёгкая гантель — как раньше

    def test_plateau_shrinks_step_but_does_not_block_it(self):
        self.assertEqual(weights.limit_progression(BENCH, 85, 60, FINE_PLATES, plateau=True), 61)
        self.assertEqual(weights.limit_progression(BENCH, 85, 60, FINE_PLATES, plateau=True, raised_last_time=True), 61)

    def test_returning_weight(self):
        self.assertEqual(weights.returning_weight(100, BENCH, FINE_PLATES), 95)
        self.assertEqual(weights.returning_weight(100, BENCH, None), 95)
        self.assertLessEqual(weights.returning_weight(20, BENCH, None), 20)
        self.assertEqual(weights.returning_weight(0, BENCH, None), 0)


class CoachProgressionTest(DbTestCase):
    def setUp(self):
        super().setUp()
        self.day = 0

    def set_level(self, level, **profile):
        self.make_user_with_program(training_exp=level, **profile)

    def report(self, updates, message="Молодец!"):
        self.day += 1
        now = NOW + datetime.timedelta(days=self.day)
        result = {"status": "ok", "day_name": "День 1", "message": message, "updates": updates}
        with mock.patch.object(llm, "chat_json", return_value=result) as m:
            reply = coach.process_workout_report(1, "жим", now)
        return reply, m

    def bench(self):
        prog = db.get_active_program(1)
        return {e["exercise_name"]: e["target_weight"] for d in prog["days"][:1] for e in d["exercises"]}["Жим лёжа"]

    def bench_update(self, w):
        return [{"exercise_name": "Жим лёжа", "new_weight": w}, {"exercise_name": "Подтягивания", "new_weight": 0}]

    def test_beginner_does_not_get_a_big_jump(self):
        self.set_level("beginner")
        self.report(self.bench_update(85))
        self.assertEqual(self.bench(), 82.5)

    def test_beginner_waits_a_session_after_a_raise_and_gets_a_hint(self):
        self.set_level("beginner")
        self.report(self.bench_update(82.5))
        self.assertEqual(self.bench(), 82.5)
        reply, _ = self.report(self.bench_update(85))
        self.assertEqual(self.bench(), 82.5)               # после повышения — тренировка на том же весе
        self.assertIn("Если вес не идёт", reply)           # и объяснение, что делать, если вес не идёт
        self.assertIn("возьми", coach.BEGINNER_HINT.lower())
        reply, _ = self.report(self.bench_update(85))
        self.assertEqual(self.bench(), 85.0)               # на следующий раз повышение снова возможно
        self.assertNotIn("Если вес не идёт", reply)

    def test_hint_is_not_repeated_in_every_reply(self):
        self.set_level("beginner")
        first, _ = self.report(self.bench_update(80))
        second, _ = self.report(self.bench_update(80))
        third, _ = self.report(self.bench_update(80))
        self.assertIn("Если вес не идёт", first)
        self.assertNotIn("Если вес не идёт", second)
        self.assertIn("Если вес не идёт", third)

    def test_experienced_keeps_old_pace(self):
        self.set_level("intermediate")
        self.report(self.bench_update(82.5))
        self.report(self.bench_update(85))
        self.assertEqual(self.bench(), 85.0)
        reply, _ = self.report(self.bench_update(85))
        self.assertNotIn("Если вес не идёт", reply)         # подсказка нужна только новичкам

    def test_plateau_offers_swap_and_return(self):
        self.set_level("intermediate")
        for _ in range(4):
            reply, _ = self.report(self.bench_update(80))
            self.assertNotIn("Правка: замени", reply)
        # в истории 4 отчёта без роста -> пятый приносит предложение сменить упражнение
        reply, m = self.report(self.bench_update(80))
        self.assertIn("Правка: замени Жим лёжа", reply)
        self.assertIn("Правка: верни Жим лёжа", reply)
        self.assertIn("5 тренировок", reply)
        self.assertIn("ЗАСТОЙ", m.call_args.args[0][1]["content"])   # модель знает про застой и не повышает шаг

    def test_plateau_offer_is_not_repeated_every_time(self):
        self.set_level("intermediate")
        replies = [self.report(self.bench_update(80))[0] for _ in range(8)]
        with_offer = [i + 1 for i, r in enumerate(replies) if "Правка: замени" in r]
        self.assertEqual(with_offer, [5, 8])

    def test_plateau_step_is_minimal(self):
        self.set_level("intermediate", weights_range={"plate_min_kg": 0.5})
        for _ in range(4):
            self.report(self.bench_update(80))
        self.report(self.bench_update(85))
        self.assertEqual(self.bench(), 81.0)

    def test_heavy_weight_gets_smaller_and_rarer_steps(self):
        self.set_level("intermediate", weights_range={"plate_min_kg": 0.5})
        with db.get_connection() as conn:
            conn.execute("UPDATE program_exercises SET target_weight = 100 WHERE exercise_name = 'Жим лёжа'")
        self.report(self.bench_update(105))
        self.assertEqual(self.bench(), 101.0)
        self.report(self.bench_update(105))
        self.assertEqual(self.bench(), 101.0)               # раз в две тренировки
        self.report(self.bench_update(105))
        self.assertEqual(self.bench(), 102.0)

    def test_correction_does_not_block_its_own_raise(self):
        self.set_level("beginner")
        self.report(self.bench_update(82.5))
        self.assertEqual(self.bench(), 82.5)
        self.day += 0
        with mock.patch.object(llm, "chat_json", return_value={
                "status": "ok", "day_name": "День 1", "message": "ок", "updates": self.bench_update(82.5)}):
            coach.process_workout_report(1, "Исправление: жим 80 3х8", NOW + datetime.timedelta(days=self.day))
        self.assertEqual(self.bench(), 82.5)

    def test_prompt_gets_level_and_notes(self):
        self.set_level("beginner")
        self.report(self.bench_update(82.5))
        _, m = self.report(self.bench_update(85))
        user_msg = m.call_args.args[0][1]["content"]
        self.assertIn("[УРОВЕНЬ АТЛЕТА]\nновичок", user_msg)
        self.assertIn("[ПРОГРЕСС ПО УПРАЖНЕНИЯМ]", user_msg)
        self.assertIn("оставь прежним", user_msg)

    def test_prompt_rules_describe_soft_progression(self):
        text = prompt.COACH_SYSTEM_PROMPT
        for needle in ("МЯГКАЯ ПРОГРЕССИЯ", "НОВИЧОК", "БОЛЬШИЕ ВЕСА", "ЗАСТОЙ", "[ПРОГРЕСС ПО УПРАЖНЕНИЯМ]"):
            self.assertIn(needle, text)


class ReturnedExerciseTest(DbTestCase):
    def test_returned_exercise_gets_weight_from_history(self):
        prog = {"days": [{"day_name": "A", "exercises": [
            {"exercise_id": "bench_press_barbell", "exercise_name": "Жим лёжа", "target_weight": 20.0}]}]}
        new = prog["days"][0]["exercises"]
        history = {"bench_press_barbell": pts(90, 95, 100, 100)}
        generator._fix_new_weights(prog, new, {"plate_min_kg": 1.25}, history)
        self.assertEqual(new[0]["target_weight"], 95.0)

    def test_new_exercise_without_history_keeps_old_behavior(self):
        prog = {"days": [{"day_name": "A", "exercises": [
            {"exercise_id": "bench_press_dumbbells", "exercise_name": "Жим гантелей лёжа", "target_weight": 30.0},
            {"exercise_id": "bench_press_barbell", "exercise_name": "Жим лёжа", "target_weight": 80.0}]}]}
        new = [prog["days"][0]["exercises"][0]]
        generator._fix_new_weights(prog, new, None, {})
        self.assertEqual(new[0]["target_weight"], 30.0)


if __name__ == "__main__":
    unittest.main()
