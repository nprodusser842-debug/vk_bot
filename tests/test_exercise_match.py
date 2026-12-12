"""Узнавание упражнений из библиотеки по названиям, написанным человеком (core/exercise_match.py)."""

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tests.test_bot import NOW, DbTestCase  # noqa: E402  (заодно ставит заглушку vk_api)
from core import balance, coach, exercise_match, exercise_videos, exercises_db, technique  # noqa: E402
from handlers import router  # noqa: E402


def match_id(name):
    lib = exercise_match.match_name(name)
    return lib["id"] if lib else None


class MatchNamesTest(unittest.TestCase):
    def test_every_library_name_and_alias_finds_its_own_exercise(self):
        for lib in exercises_db.EXERCISE_LIBRARY:
            self.assertEqual(match_id(lib["name"]), lib["id"], lib["name"])
            for alias in exercise_match.COLLOQUIAL.get(lib["id"], []):
                self.assertEqual(match_id(alias), lib["id"], f"{lib['id']}: {alias}")

    def test_how_people_write_exercises(self):
        cases = {
            "Жим лёжа": "bench_press_barbell", "жим лежа 3х8": "bench_press_barbell", "Жим штанги лёжа": "bench_press_barbell",
            "Жим гантелей лёжа": "bench_press_dumbbells", "Жим гантелей на наклонной скамье": "incline_dumbbell_press",
            "Присед со штангой": "back_squat", "Приседания": "back_squat", "Присед": "back_squat", "Приседаний 4х10": "back_squat",
            "Подтягивания": "pullups", "Подтягивания на турнике": "pullups", "Отжимания на брусьях": "dips_chest", "Брусья": "dips_chest",
            "Тяга верхнего блока": "lat_pulldown", "Верхний блок": "lat_pulldown", "Тяга нижнего блока": "seated_cable_row",
            "Румынская тяга": "romanian_deadlift_barbell", "РДЛ": "romanian_deadlift_barbell", "Румынка с гантелями": "romanian_deadlift_dumbbells",
            "Подъём штанги на бицепс": "biceps_curl_barbell", "Сгибание рук с гантелями": "biceps_curl_dumbbells", "Молотки": "hammer_curls_dumbbells",
            "Французский жим": "overhead_triceps_dumbbell", "Разгибание рук на блоке": "triceps_pushdown_cable", "Разгибание с канатом": "triceps_pushdown_rope",
            "Жим ногами": "leg_press", "Сгибание ног": "leg_curl_machine", "Разгибание ног в тренажёре": "leg_extension",
            "Махи гантелями в стороны": "lateral_raises_dumbbells", "Армейский жим": "overhead_press_barbell", "Жим стоя": "overhead_press_barbell",
            "Тяга штанги в наклоне": "barbell_row", "Тяга гантели одной рукой": "dumbbell_row_bench", "Планка": "plank", "Скручивания": "floor_crunches",
            "Подъём ног в висе": "hanging_leg_raises", "Ягодичный мостик": "glute_bridge", "Болгарские выпады": "bulgarian_split_squat",
            "Face pull": "face_pull_cable", "Отжимания": "pushups_floor", "Жим гантелей сидя": "seated_dumbbell_press", "Тяга Т-грифа": "t_bar_row_supported",
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(match_id(name), expected)

    def test_endings_case_and_noise_do_not_matter(self):
        for name in ("ЖИМ ЛЁЖА", "  жим   лежа  ", "Жим лёжа (штанга), 3 подхода по 8 повторений", "жима лёжа", "жим штанги лёжа 80 кг"):
            with self.subTest(name=name):
                self.assertEqual(match_id(name), "bench_press_barbell")

    def test_equipment_is_respected(self):
        self.assertEqual(match_id("Сгибание рук со штангой"), "biceps_curl_barbell")
        self.assertEqual(match_id("Сгибание рук с гантелями"), "biceps_curl_dumbbells")
        self.assertEqual(match_id("Сгибание рук со штангой Z-гриф"), "biceps_curl_ez_bar")
        self.assertEqual(match_id("Присед сумо с гантелью"), "sumo_squat_dumbbell")
        self.assertEqual(match_id("Жим гантелей лёжа"), "bench_press_dumbbells")
        self.assertEqual(match_id("Румынская тяга с гантелями"), "romanian_deadlift_dumbbells")

    def test_unsure_means_no_match(self):
        # лучше без ссылки, чем со ссылкой на чужую технику
        for name in ("Становая тяга", "Выпады с гантелями", "Жим лёжа узким хватом", "Тяга штанги к подбородку", "Шраги",
                     "Подъём на носки", "Жим", "Тяга", "Бицепс", "Разминка", "Бег на дорожке", "", "   ", "3х10"):
            with self.subTest(name=name):
                self.assertIsNone(match_id(name))


class UsedByTheBotTest(DbTestCase):
    PROGRAM = {"title": "Моя", "overview": "", "days": [{"day_name": "День 1", "exercises": [
        {"id": 1, "exercise_id": None, "exercise_name": "Жим лёжа", "sets": 3, "reps": "8", "target_weight": 80, "rest_seconds": 90, "rir": 2},
        {"id": 2, "exercise_id": None, "exercise_name": "Присед со штангой", "sets": 3, "reps": "8", "target_weight": 90, "rest_seconds": 90, "rir": 2},
        {"id": 3, "exercise_id": None, "exercise_name": "Шраги", "sets": 3, "reps": "12", "target_weight": 40, "rest_seconds": 60, "rir": 2},
    ]}]}

    def test_library_exercise_uses_the_names_people_write(self):
        self.assertEqual(balance.library_exercise({"exercise_name": "Жим лёжа"})["id"], "bench_press_barbell")
        self.assertIsNone(balance.library_exercise({"exercise_name": "Шраги"}))
        self.assertEqual(balance.library_exercise({"exercise_id": "plank", "exercise_name": "что угодно"})["id"], "plank")

    def test_custom_program_gets_technique_links_and_numbering(self):
        urls = {"bench_press_barbell": "https://cdn.jsdelivr.net/gh/x/y@main/gifs/bench.gif",
                "back_squat": "https://cdn.jsdelivr.net/gh/x/y@main/gifs/squat.gif"}
        with mock.patch.object(exercise_videos, "VIDEO_URLS", urls):
            lines = [coach.fmt_exercise_line(ex) for ex in self.PROGRAM["days"][0]["exercises"]]
            listing = technique.program_exercises(self.PROGRAM)
        self.assertTrue(lines[0].endswith("▶️ " + urls["bench_press_barbell"]))
        self.assertTrue(lines[1].endswith("▶️ " + urls["back_squat"]))
        self.assertNotIn("▶️", lines[2])                                   # «Шраги» нет в библиотеке — без ссылки
        self.assertEqual([lib["id"] for lib in listing], ["bench_press_barbell", "back_squat"])
        self.assertIn("Жим штанги лёжа", technique.technique_reply("1", self.PROGRAM))   # /technique 1 работает и для своей программы

    def test_balance_counts_custom_exercises(self):
        sets = balance.analyze(self.PROGRAM)["sets"]
        self.assertEqual((sets["chest"], sets["quads"]), (3, 3))   # «Жим лёжа» — грудь, «Присед со штангой» — квадрицепсы

    def test_technique_command_understands_natural_names(self):
        for query, title in (("присед со штангой", "Присед со штангой на спине"), ("румынка", "Румынская тяга со штангой"),
                             ("жима лёжа", "Жим штанги лёжа")):
            with self.subTest(query=query):
                self.assertIn(title, technique.technique_reply(query, None))

    def test_free_form_technique_request_for_custom_program(self):
        self.make_user_with_program()
        out = []
        router.handle_message(1, "покажи технику подъёма штанги на бицепс", NOW, lambda t, keyboard=None: out.append(t), None)
        self.assertIn("Сгибание рук на бицепс со штангой", out[0])


if __name__ == "__main__":
    unittest.main()
