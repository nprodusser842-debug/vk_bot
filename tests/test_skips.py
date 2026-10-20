"""
Пропуск тренировки: пропущенный день программы переезжает на ближайшую тренировку (цикл идёт от последнего отчёта),
после пропуска прогрессия мягче (не больше минимального шага, после долгого перерыва — веса прежние).
Запуск из корня проекта:  python -m unittest discover -s tests -v   (сеть и ключи не нужны: модель подменяется)
"""

import datetime
import unittest

import test_bot  # noqa: F401  (подставляет заглушку vk_api и общий каркас тестов)
from test_lifecycle import MON, UID, LifecycleCase, ok

from core import coach, reminders, weights
from db import database as db

WED = datetime.datetime(2026, 10, 14, 10, 0)
FRI = datetime.datetime(2026, 10, 16, 10, 0)
OHP = {"exercise_id": "overhead_press_barbell", "exercise_name": "Жим штанги стоя"}   # День 2, рабочий вес 40


class LimitProgressionAfterSkipTest(unittest.TestCase):
    def test_after_skip_gives_only_minimal_step(self):
        self.assertEqual(weights.limit_progression(OHP, 45, 40, None), 45)
        self.assertEqual(weights.limit_progression(OHP, 45, 40, None, after_skip=True), 42.5)
        self.assertEqual(weights.limit_progression(OHP, 41, 40, None, after_skip=True), 41)   # меньше шага — как есть

    def test_after_skip_never_touches_decreases_and_holds(self):
        self.assertEqual(weights.limit_progression(OHP, 40, 40, None, after_skip=True), 40)
        self.assertEqual(weights.limit_progression(OHP, 35, 40, None, after_skip=True), 35)

    def test_long_break_keeps_previous_weight_but_allows_decrease(self):
        self.assertEqual(weights.limit_progression(OHP, 45, 40, None, long_break=True), 40)
        self.assertEqual(weights.limit_progression(OHP, 35, 40, None, long_break=True), 35)


class SkipFlowTest(LifecycleCase):
    def log(self, date, day):
        db.apply_report(UID, self.prog()["id"], date, day, "x", "y", {}, {})

    def update(self, new_weight):
        name = next(e["exercise_name"] for e in self.exercises() if e["exercise_id"] == OHP["exercise_id"])
        return [{"exercise_name": name, "new_weight": new_weight}]

    def ohp_weight(self):
        return next(e["target_weight"] for e in self.exercises() if e["exercise_id"] == OHP["exercise_id"])

    def expected(self):
        prog = self.prog()
        return coach.expected_day_name(prog, db.get_cycle_log(UID, prog))

    # ---------- сдвиг программы ----------

    def test_skip_reply_says_the_day_moves_and_writes_nothing(self):
        texts, _, _ = self.say("Пропустил тренировку, болел", MON,
                               {"status": "skipped", "day_name": None, "message": "Бывает.", "updates": []})
        self.assertIn("Бывает.", texts[-1])
        self.assertIn("не пропадает", texts[-1])
        self.assertIn("День 1", texts[-1])                      # переехал именно пропущенный день
        self.assertIsNone(db.get_last_log(UID))                 # отчёт не пишется
        self.assertEqual(self.expected(), "День 1")             # цикл не двинулся

    def test_skipped_day_is_done_next_and_the_rest_follows(self):
        self.log("2026-10-12", "День 1")                        # Пн сделан
        self.assertEqual(self.expected(), "День 2")
        self.say("Пропустил тренировку", WED, {"status": "skipped", "day_name": None, "message": "Ок.", "updates": []})
        self.assertEqual(self.expected(), "День 2")             # Ср пропущена — День 2 переехал на Пт
        self.say("Жим стоя 40 3х8", FRI, ok("День 2"))
        self.assertEqual(self.expected(), "День 3")             # дальше цикл идёт как обычно

    # ---------- напоминания ----------

    def test_reminders_show_shifted_day_and_mention_the_miss(self):
        self.log("2026-10-12", "День 1")
        sent = []
        reminders.send_evening_reminders(datetime.datetime(2026, 10, 15, 20, 0), lambda u, t: sent.append(t))   # Чт вечер, Ср пропущена
        self.assertIn("Завтра тренировка: День 2", sent[0])
        self.assertIn("пропустил", sent[0])
        sent.clear()
        reminders.send_morning_reminders(FRI, lambda u, t: sent.append(t))
        self.assertIn("Сегодня тренировка: День 2", sent[0])
        self.assertIn("пропустил", sent[0])

    def test_no_miss_note_when_everything_was_done(self):
        self.log("2026-10-12", "День 1")
        self.log("2026-10-14", "День 2")
        sent = []
        reminders.send_morning_reminders(FRI, lambda u, t: sent.append(t))
        self.assertIn("День 3", sent[0])
        self.assertNotIn("пропустил", sent[0])

    def test_missed_slots_counts_only_unreported_training_days_after_last_report(self):
        last = {"workout_date": "2026-10-09"}                   # Пт
        self.assertEqual(coach.missed_slots(UID, last, datetime.date(2026, 10, 16)),
                         [datetime.date(2026, 10, 12), datetime.date(2026, 10, 14)])
        self.log("2026-10-12", "День 1")
        self.assertEqual(coach.missed_slots(UID, last, datetime.date(2026, 10, 16)), [datetime.date(2026, 10, 14)])
        self.assertEqual(coach.missed_slots(UID, None, datetime.date(2026, 10, 16)), [])        # ещё не начинал

    # ---------- прогрессия после пропуска ----------

    def test_no_miss_progression_is_normal(self):
        self.log("2026-10-14", "День 1")                        # Ср сделана, Пт — следующая
        self.say("Жим стоя 40 3х8", FRI, ok("День 2", self.update(45)))
        self.assertEqual(self.ohp_weight(), 45)

    def test_progression_after_a_skip_is_minimal(self):
        self.log("2026-10-12", "День 1")                        # Ср пропущена, на Пт переехал День 2
        _, _, m = self.say("Жим стоя 40 3х8", FRI, ok("День 2", self.update(45)))
        self.assertEqual(self.ohp_weight(), 42.5)               # вместо +5 — один минимальный шаг
        self.assertIn("ПРОПУСК", m.call_args[0][0][1]["content"])   # и модель предупреждена

    def test_long_break_keeps_previous_weights(self):
        self.log("2026-09-21", "День 1")                        # дальше три недели без отчётов
        _, _, m = self.say("Жим стоя 40 3х8", FRI, ok("День 2", self.update(45)))
        self.assertEqual(self.ohp_weight(), 40)
        self.assertIn("долгий перерыв", m.call_args[0][0][1]["content"])

    def test_skip_does_not_block_a_decrease_for_pain(self):
        self.log("2026-10-12", "День 1")
        self.say("Жим стоя 40 3х8, болит плечо", FRI, ok("День 2", self.update(35)))
        self.assertEqual(self.ohp_weight(), 35)


if __name__ == "__main__":
    unittest.main()
