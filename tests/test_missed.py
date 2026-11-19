"""Недобор нормы: первый раз вес без прибавки, повторно — снижение до фактического (core.weights.missed_progression)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bot import DbTestCase  # noqa: E402  (подменяет vk_api и БД так же, как остальные тесты)

from core import coach, weights  # noqa: E402
from db import database as db  # noqa: E402

BENCH = {"id": 1, "exercise_id": "bench_press_barbell", "exercise_name": "Жим лёжа", "target_weight": 90.0}
DAY = {"day_name": "День 1", "exercises": [BENCH]}


def match(raw, history=None, notes=None, missed=None):
    return coach._match_updates(DAY, [raw], {1: 90.0}, None, history=history, notes=notes, missed_ids=missed)


class MissedProgressionTest(unittest.TestCase):
    def test_first_miss_holds_weight_even_if_model_raises(self):
        notes, missed = [], set()
        got = match({"exercise_name": "Жим лёжа", "new_weight": 92.5, "missed": True, "actual_weight": 80}, notes=notes, missed=missed)
        self.assertEqual(got, {1: 90.0})
        self.assertEqual(missed, {1})
        self.assertIn("остаётся 90 кг", notes[0])

    def test_second_miss_drops_to_actual(self):
        hist = {"bench_press_barbell": [{"weight": 90.0, "missed": True, "name": "Жим лёжа"}]}
        notes = []
        got = match({"exercise_name": "Жим лёжа", "new_weight": 90, "missed": True, "actual_weight": 80}, history=hist, notes=notes)
        self.assertEqual(got, {1: 80.0})
        self.assertIn("снижаю вес до 80 кг", notes[0])

    def test_second_miss_without_fact_drops_one_step(self):
        hist = {"bench_press_barbell": [{"weight": 90.0, "missed": True, "name": "Жим лёжа"}]}
        got = match({"exercise_name": "Жим лёжа", "new_weight": 90, "missed": True}, history=hist)
        self.assertEqual(got, {1: 87.5})

    def test_second_miss_at_same_weight_drops_one_step(self):
        hist = {"bench_press_barbell": [{"weight": 90.0, "missed": True, "name": "Жим лёжа"}]}
        got = match({"exercise_name": "Жим лёжа", "new_weight": 90, "missed": True, "actual_weight": 90}, history=hist)
        self.assertEqual(got, {1: 87.5})

    def test_previous_success_means_first_miss(self):
        hist = {"bench_press_barbell": [{"weight": 90.0, "missed": False, "name": "Жим лёжа"}]}
        got = match({"exercise_name": "Жим лёжа", "new_weight": 90, "missed": True, "actual_weight": 80}, history=hist)
        self.assertEqual(got, {1: 90.0})

    def test_pain_reduction_from_model_is_kept(self):
        got = match({"exercise_name": "Жим лёжа", "new_weight": 75, "missed": True, "actual_weight": 80})
        self.assertEqual(got, {1: 75.0})

    def test_no_miss_progresses_as_before(self):
        got = match({"exercise_name": "Жим лёжа", "new_weight": 92.5, "missed": False})
        self.assertEqual(got, {1: 92.5})

    def test_string_flag_is_understood(self):
        got = match({"exercise_name": "Жим лёжа", "new_weight": 92.5, "missed": "true"})
        self.assertEqual(got, {1: 90.0})

    def test_helper_with_zero_weight(self):
        self.assertEqual(weights.missed_progression(BENCH, 0, 0, None, True), (0, "hold"))


class MissedHistoryTest(DbTestCase):
    UID = 97

    def test_flag_is_stored_in_weight_history(self):
        db.get_or_create_user(self.UID)
        db.finish_onboarding(self.UID, {"goal": "hypertrophy"}, ["barbell"])
        db.save_program(self.UID, "Т", "custom", [{"day_name": "День 1", "exercises": [
            {"exercise_id": "bench_press_barbell", "exercise_name": "Жим лёжа", "sets": 3, "reps": "8", "target_weight": 90}]}])
        prog = db.get_active_program(self.UID)
        row = prog["days"][0]["exercises"][0]["id"]
        db.apply_report(self.UID, prog["id"], "2026-10-12", "День 1", "r", "a", {row: 90.0}, {row: 90.0},
                        day_weights={row: 90.0}, missed_ids={row})
        point = next(iter(db.get_weight_history(self.UID).values()))[-1]
        self.assertTrue(point["missed"])


if __name__ == "__main__":
    unittest.main()
