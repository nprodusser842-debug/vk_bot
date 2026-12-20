"""
«План на завтра» / «план на сегодня» — это ближайшая тренировка (/next_workout), а не общий план (/my_program).
Запуск из корня проекта:  python -m unittest discover -s tests
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from handlers import intents  # noqa: E402


def kind(text):
    intent = intents.detect(text)
    return intent.kind if intent else None


class PlanForTomorrowTests(unittest.TestCase):
    def test_plan_for_a_day_is_next_workout(self):
        for text in (
            "План на завтра", "план на сегодня", "мой план на завтра", "какой план на завтра?", "план тренировки на завтра",
            "план тренировок на сегодня", "план на завтрашний день", "что в плане на завтра", "дай план на завтра",
        ):
            with self.subTest(text=text):
                self.assertEqual(kind(text), "/next_workout")

    def test_general_plan_stays_my_program(self):
        for text in ("покажи мой план", "покажи план"):
            with self.subTest(text=text):
                self.assertEqual(kind(text), "/my_program")

    def test_other_plans_are_not_next_workout(self):
        for text in ("план питания на завтра", "в плане на завтра ошибка, замени жим на жим гантелей"):
            with self.subTest(text=text):
                self.assertNotEqual(kind(text), "/next_workout")


if __name__ == "__main__":
    unittest.main()
