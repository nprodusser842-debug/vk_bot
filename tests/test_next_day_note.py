"""
«План на завтра» / «что делать сегодня»: бот сначала говорит, есть ли тренировка именно в этот день, и только потом
присылает ближайшую. Запуск из корня проекта:  python -m unittest discover -s tests
"""

import datetime
import unittest

from test_bot import NOW, DbTestCase

from core import coach
from handlers import intents, router

DAY = datetime.timedelta(days=1)
MON, TUE, WED, THU, SAT, SUN = (NOW.date() + DAY * i for i in (0, 1, 2, 3, 5, 6))


class IntentArgTests(unittest.TestCase):
    def test_day_word_becomes_argument(self):
        for text, arg in (("План на завтра", "tomorrow"), ("что у меня завтра", "tomorrow"), ("завтрашняя тренировка", "tomorrow"),
                          ("план на сегодня", "today"), ("что делать сегодня", "today"),
                          ("следующая тренировка", ""), ("что дальше", "")):
            with self.subTest(text=text):
                intent = intents.detect(text)
                self.assertEqual((intent.kind, intent.arg), ("/next_workout", arg))


class NextWorkoutNoteTests(DbTestCase):
    def setUp(self):
        super().setUp()
        self.make_user_with_program(1, training_days=[0, 2, 4])      # пн, ср, пт

    def note(self, today, arg):
        return coach.next_workout_note(1, today, arg)

    def test_no_day_named_gives_no_note(self):
        self.assertEqual(self.note(MON, ""), "")

    def test_training_on_the_asked_day(self):
        self.assertEqual(self.note(MON, "today"), "Сегодня тренировка: понедельник, 12 октября.")
        self.assertEqual(self.note(TUE, "tomorrow"), "Завтра тренировка: среда, 14 октября.")

    def test_rest_day_tomorrow(self):
        self.assertEqual(self.note(THU, "tomorrow"), "Завтра тренировка: пятница, 16 октября.")   # у четверга завтра — пятница
        self.assertEqual(self.note(WED, "tomorrow"), "Завтра отдых. Ближайшая тренировка — сегодня, 14 октября.")
        self.assertEqual(self.note(SAT, "tomorrow"), "Завтра отдых. Ближайшая тренировка — послезавтра, 19 октября.")
        self.assertEqual(self.note(SUN, "tomorrow"), "Завтра тренировка: понедельник, 19 октября.")

    def test_rest_day_today(self):
        self.assertEqual(self.note(TUE, "today"), "Сегодня тренировки нет. Ближайшая тренировка — завтра, 14 октября.")
        self.assertEqual(self.note(THU, "today"), "Сегодня тренировки нет. Ближайшая тренировка — завтра, 16 октября.")
        self.assertEqual(self.note(SAT, "today"), "Сегодня тренировки нет. Ближайшая тренировка — послезавтра, 19 октября.")

    def test_far_workout_is_named_by_weekday(self):
        self.make_user_with_program(2, training_days=[0])             # только понедельник
        self.assertEqual(coach.next_workout_note(2, TUE, "tomorrow"), "Завтра отдых. Ближайшая тренировка — в понедельник, 19 октября.")

    def test_through_the_router_note_comes_first(self):
        sent = []
        tuesday = datetime.datetime.combine(TUE, datetime.time(10, 0))
        router.handle_message(1, "План на сегодня", tuesday, lambda text, kb=None: sent.append(text))
        self.assertEqual(sent[0], "Сегодня тренировки нет. Ближайшая тренировка — завтра, 14 октября.")
        self.assertGreater(len(sent), 1)                              # затем сам план (текстом, файлов в тесте нет)

    def test_plain_next_workout_has_no_note(self):
        sent = []
        router.handle_message(1, "/следующая", NOW, lambda text, kb=None: sent.append(text))
        self.assertFalse(any(t.startswith(("Сегодня", "Завтра")) for t in sent))


if __name__ == "__main__":
    unittest.main()
