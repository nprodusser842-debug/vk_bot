"""Чередование вариантов (прямой/Z-гриф, прямая/канатная рукоять) по неделям: core.variants."""

import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bot import DbTestCase  # noqa: E402  (подменяет vk_api и БД так же, как остальные тесты)

from core import exercises_db, variants  # noqa: E402
from db import database as db  # noqa: E402

BARBELL, EZ = "biceps_curl_barbell", "biceps_curl_ez_bar"
STRAIGHT, ROPE = "triceps_pushdown_cable", "triceps_pushdown_rope"
ALL_IDS = {BARBELL, EZ, STRAIGHT, ROPE}
START = datetime.date(2026, 10, 12)


def _ex(ex_id, weight, **extra):
    return {"exercise_id": ex_id, "exercise_name": exercises_db.EXERCISES_BY_ID[ex_id]["name"], "sets": 3,
            "reps": "10", "target_weight": weight, "rir": 2, "rest_seconds": 90, **extra}


class AlternatesTest(unittest.TestCase):
    def test_alt_variant_depends_on_availability(self):
        self.assertEqual(variants.alt_variant_id(BARBELL, ALL_IDS), EZ)
        self.assertEqual(variants.alt_variant_id(EZ, ALL_IDS), BARBELL)
        self.assertEqual(variants.alt_variant_id(STRAIGHT, ALL_IDS), ROPE)
        self.assertIsNone(variants.alt_variant_id(BARBELL, {BARBELL, STRAIGHT}))   # нет Z-грифа
        self.assertIsNone(variants.alt_variant_id("bench_press_barbell", ALL_IDS))  # не вариант
        self.assertIsNone(variants.alt_variant_id(None, ALL_IDS))

    def test_attach_sets_alt_with_estimated_weight(self):
        days = [{"day_name": "Д1", "exercises": [_ex(BARBELL, 40.0), _ex(ROPE, 20.0), _ex("bench_press_barbell", 80.0)]}]
        variants.attach_alternates(days, ALL_IDS)
        biceps, triceps, bench = days[0]["exercises"]
        self.assertEqual((biceps["alt_exercise_id"], biceps["alt_target_weight"]), (EZ, 34.0))      # 40 × 0.85
        self.assertEqual((triceps["alt_exercise_id"], triceps["alt_target_weight"]), (STRAIGHT, 22.0))  # 20 × 1.1
        self.assertNotIn("alt_exercise_id", bench)

    def test_one_variant_per_week_for_all_days(self):
        days = [{"day_name": "Д1", "exercises": [_ex(BARBELL, 40.0)]},
                {"day_name": "Д2", "exercises": [_ex(EZ, 30.0)]}]
        variants.attach_alternates(days, ALL_IDS)
        first, second = days[0]["exercises"][0], days[1]["exercises"][0]
        self.assertEqual((first["exercise_id"], second["exercise_id"]), (BARBELL, BARBELL))
        self.assertEqual(second["target_weight"], 40.0)
        self.assertEqual((first["alt_exercise_id"], first["alt_target_weight"]), (EZ, 30.0))  # вес из программы, не оценка
        self.assertEqual((second["alt_exercise_id"], second["alt_target_weight"]), (EZ, 30.0))

    def test_no_alternation_without_second_variant(self):
        days = [{"day_name": "Д1", "exercises": [_ex(BARBELL, 40.0)]}]
        variants.attach_alternates(days, {BARBELL, STRAIGHT})
        ex = days[0]["exercises"][0]
        self.assertEqual(ex["exercise_id"], BARBELL)
        self.assertIsNone(ex["alt_exercise_id"])


class SyncWeekTest(DbTestCase):
    UID = 90

    def setUp(self):
        super().setUp()
        db.get_or_create_user(self.UID)
        db.finish_onboarding(self.UID, {"goal": "hypertrophy"}, ["bodyweight", "barbell", "ez_bar", "cable_crossover"])
        days = [{"day_name": "День 1", "exercises": [_ex(BARBELL, 40.0), _ex(ROPE, 20.0), _ex("bench_press_barbell", 80.0)]},
                {"day_name": "День 2", "exercises": [_ex(BARBELL, 40.0)]}]
        variants.attach_alternates(days, ALL_IDS)
        db.save_program(self.UID, "Тест", "custom", days)
        with db.get_connection(immediate=True) as conn:
            conn.execute("UPDATE programs SET created_at = ? WHERE user_id = ?", (f"{START} 09:00:00", self.UID))

    def state(self):
        prog = db.get_active_program(self.UID)
        return {(d["day_name"], e["exercise_id"] if e["exercise_id"] in ALL_IDS else "other"):
                (e["target_weight"], e["alt_exercise_id"], e["alt_target_weight"]) for d in prog["days"] for e in d["exercises"]}

    def test_alt_is_saved_with_program(self):
        got = self.state()
        self.assertEqual(got[("День 1", BARBELL)], (40.0, EZ, 34.0))
        self.assertEqual(got[("День 1", ROPE)], (20.0, STRAIGHT, 22.0))
        self.assertEqual(got[("День 1", "other")], (80.0, None, None))

    def test_first_week_changes_nothing(self):
        self.assertFalse(variants.sync_week(self.UID, START + datetime.timedelta(days=6)))
        self.assertEqual(self.state()[("День 1", BARBELL)][0], 40.0)

    def test_second_week_swaps_variants_in_every_day_and_keeps_weights(self):
        self.assertTrue(variants.sync_week(self.UID, START + datetime.timedelta(days=7)))
        got = self.state()
        self.assertEqual(got[("День 1", EZ)], (34.0, BARBELL, 40.0))
        self.assertEqual(got[("День 2", EZ)], (34.0, BARBELL, 40.0))
        self.assertEqual(got[("День 1", STRAIGHT)], (22.0, ROPE, 20.0))
        self.assertEqual(got[("День 1", "other")], (80.0, None, None))   # обычные упражнения не трогаем
        names = [e["exercise_name"] for e in db.get_active_program(self.UID)["days"][0]["exercises"]]
        self.assertIn(exercises_db.EXERCISES_BY_ID[EZ]["name"], names)
        # в ту же неделю повторный вызов ничего не меняет
        self.assertFalse(variants.sync_week(self.UID, START + datetime.timedelta(days=10)))

    def test_third_week_returns_first_variant_with_progress_made_meanwhile(self):
        variants.sync_week(self.UID, START + datetime.timedelta(days=7))
        prog = db.get_active_program(self.UID)
        row = next(e for e in prog["days"][0]["exercises"] if e["exercise_id"] == EZ)
        with db.get_connection(immediate=True) as conn:      # на неделе Z-грифа вес вырос (как после отчёта)
            conn.execute("UPDATE program_exercises SET target_weight = 36 WHERE exercise_id = ?", (EZ,))
        self.assertTrue(variants.sync_week(self.UID, START + datetime.timedelta(days=14)))
        got = self.state()
        self.assertEqual(got[("День 1", BARBELL)], (40.0, EZ, 36.0))     # прямой гриф со своим весом, Z-гриф запомнен
        self.assertEqual(row["exercise_id"], EZ)

    def test_skipped_weeks_keep_parity(self):
        # заглянули впервые только на 3-й неделе (индекс 2): чётная разница — вариант тот же, что в начале
        self.assertFalse(variants.sync_week(self.UID, START + datetime.timedelta(days=14)))
        self.assertEqual(db.get_active_program(self.UID)["variant_week"], 2)
        self.assertEqual(self.state()[("День 1", BARBELL)][0], 40.0)
        # индекс 3 — нечётная разница с записанной неделей: меняем
        self.assertTrue(variants.sync_week(self.UID, START + datetime.timedelta(days=21)))
        self.assertIn(("День 1", EZ), self.state())

    def test_no_program_is_fine(self):
        db.get_or_create_user(91)
        self.assertFalse(variants.sync_week(91, START))


if __name__ == "__main__":
    unittest.main()
