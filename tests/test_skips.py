"""
Пропуск тренировки. Пропущенный день программы считается пройденным, на ближайшую тренировку по расписанию приходит
следующий день с прежними весами (прогрессии после пропуска нет).
  • Атлет явно написал «пропустил» — план приходит сразу.
  • Атлет промолчал — на следующее утро бот спрашивает, где отчёт; к вечеру без ответа тренировка считается пропущенной.
Запуск из корня проекта:  python -m unittest discover -s tests -v   (сеть и ключи не нужны: модель подменяется)
"""

import datetime
import unittest
from unittest import mock

import test_bot  # noqa: F401  (подставляет заглушку vk_api и общий каркас тестов)
from test_lifecycle import MON, TUE, UID, LifecycleCase, ok

from core import coach, reminders
from db import database as db
from handlers import lifecycle

WED = datetime.datetime(2026, 10, 14, 10, 0)
TUE_MORNING = datetime.datetime(2026, 10, 13, 8, 0)
TUE_EVENING = datetime.datetime(2026, 10, 13, 20, 0)
SKIPPED = {"status": "skipped", "day_name": None, "message": "Бывает.", "updates": []}


class SkipCase(LifecycleCase):
    def setUp(self):
        super().setUp()
        # программа появилась в воскресенье перед понедельником: раньше тренировок по ней не было
        patcher = mock.patch.object(db, "first_program_date", return_value="2026-10-11")
        patcher.start()
        self.addCleanup(patcher.stop)

    def weights(self):
        return {e["id"]: e["target_weight"] for e in self.exercises()}

    def expected(self):
        prog = self.prog()
        return coach.expected_day_name(prog, db.get_cycle_log(UID, prog))

    def log(self, date, day):
        db.apply_report(UID, self.prog()["id"], date, day, "x", "y", {}, {})

    def morning(self, now=TUE_MORNING):
        sent = []
        lifecycle.send_missed_checks(now, lambda uid, text: sent.append(text))
        return sent

    def evening(self, now=TUE_EVENING):
        sent, files = [], []
        lifecycle.resolve_missed_workouts(now, lambda uid, text: sent.append(text), lambda uid, name, data: files.append(name))
        return sent, files


class ExplicitSkipTest(SkipCase):
    def test_skip_on_training_day_sends_next_day_plan_right_away(self):
        before = self.weights()
        texts, _, _ = self.say("Пропустил тренировку, болел", MON, SKIPPED)
        self.assertIn("Бывает.", texts[-1])
        self.assertIn("«День 1» засчитываю как пропущенную", texts[-1])
        self.assertIn("Ср 14.10: День 2", texts[-1])               # следующая тренировка по расписанию — среда
        self.assertEqual(self.files, ["День 2.docx"])                # план следующего дня файлом
        self.assertIsNone(db.get_last_log(UID))                      # отчёт не пишется
        self.assertEqual(self.expected(), "День 2")                  # цикл пошёл дальше
        self.assertEqual(self.weights(), before)                     # прогрессии нет: веса не изменились

    def test_plan_keeps_current_weights(self):
        texts, _, _ = self.say("Пропустил тренировку", MON, SKIPPED)
        doc_title = self.files[0]
        self.assertEqual(doc_title, "День 2.docx")
        self.assertIn("Веса в плане прежние", texts[-1])

    def test_skip_on_off_day_closes_yesterdays_unreported_slot(self):
        texts, _, _ = self.say("Пропустил", TUE, SKIPPED)            # вторник — не тренировочный, речь о понедельнике
        self.assertTrue(db.has_skipped_on(UID, "2026-10-12"))
        self.assertFalse(db.has_skipped_on(UID, "2026-10-13"))
        self.assertIn("Ср 14.10: День 2", texts[-1])
        self.assertEqual(self.state(), "ACTIVE")

    def test_skip_announced_on_a_training_day_means_that_day(self):
        self.log("2026-10-12", "День 1")
        texts, _, _ = self.say("Сегодня пропускаю", WED, SKIPPED)
        self.assertTrue(db.has_skipped_on(UID, "2026-10-14"))
        self.assertIn("«День 2» засчитываю как пропущенную", texts[-1])
        self.assertIn("Пт 16.10: День 3", texts[-1])

    def test_repeated_skip_message_does_not_skip_twice(self):
        self.say("Пропустил", MON, SKIPPED)
        texts, _, _ = self.say("Да, пропустил", MON, SKIPPED)
        self.assertEqual(self.expected(), "День 2")                  # второй раз цикл не двигается
        self.assertIn("Ср 14.10: День 2", texts[-1])                 # но план приходит снова

    def test_skip_with_nothing_to_skip_still_sends_the_plan(self):
        self.log("2026-10-12", "День 1")
        texts, _, _ = self.say("Пропустил", TUE, SKIPPED)             # Пн уже отчитан, Вт не тренировочный
        self.assertEqual(self.expected(), "День 2")
        self.assertFalse(db.has_skipped_on(UID, "2026-10-13"))
        self.assertIn("Программа идёт дальше", texts[-1])
        self.assertIn("Ср 14.10: День 2", texts[-1])

    def test_next_workout_command_follows_the_skip(self):
        self.say("Пропустил", MON, SKIPPED)
        self.files.clear()
        self.say("/next_workout", MON)
        self.assertEqual(self.files, ["День 2.docx"])


class NextWorkoutOnNewProgramTest(SkipCase):
    """Новая программа без отчётов: /next даёт день на ближайшую тренировку по календарю, а не первый день."""
    THU = datetime.datetime(2026, 10, 15, 10, 0)   # расписание Пн/Ср/Пт: ближайшая тренировка — завтра, пятница

    def next_file(self, now):
        self.files.clear()
        self.say("/next", now)
        return self.files

    def test_thursday_gives_friday_day(self):
        self.assertEqual(self.next_file(self.THU), ["День 3.docx"])

    def test_training_day_without_report_gives_todays_day(self):
        self.assertEqual(self.next_file(MON), ["День 1.docx"])
        self.assertEqual(self.next_file(WED), ["День 2.docx"])

    def test_after_report_the_cycle_still_rules(self):
        self.log("2026-10-12", "День 1")
        self.assertEqual(self.next_file(TUE), ["День 2.docx"])

    def test_without_matching_schedule_falls_back_to_first_day(self):
        profile = {**db.get_user_profile(UID), "training_days": [0, 4]}   # 2 дня расписания при 3 днях программы
        with mock.patch.object(db, "get_user_profile", return_value=profile):
            self.assertEqual(self.next_file(self.THU), ["День 1.docx"])


class NewProgramDayEverywhereTest(SkipCase):
    """Новая программа без отчётов: напоминания, подсказка модели и пропуск тоже берут день по дате, а не «День 1»."""
    THU = datetime.datetime(2026, 10, 15, 10, 0)   # расписание Пн/Ср/Пт: ближайшая тренировка — пятница, день 3

    def setUp(self):
        super().setUp()
        # программа создана в среду 14.10: Пн и Ср до неё не «пропущены», разбирать нечего
        patcher = mock.patch.object(db, "first_program_date", return_value="2026-10-14")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_evening_reminder_names_the_day_of_tomorrow(self):
        self.assertIn("Завтра тренировка: День 3", reminders.build_evening_text(UID, 4, "2026-10-15"))

    def test_morning_reminder_names_the_day_of_today(self):
        friday = datetime.date(2026, 10, 16)
        self.assertIn("Сегодня тренировка: День 3", reminders.build_morning_text(UID, 4, friday))

    def test_report_hint_uses_the_report_date(self):
        friday = datetime.datetime(2026, 10, 16, 19, 0)
        with mock.patch.object(coach.llm, "chat_json", return_value=ok("День 3")) as m:
            coach.process_workout_report(UID, "жим 60х10", friday)
        self.assertIn("[ОЖИДАЕМЫЙ ДЕНЬ]\nДень 3", m.call_args.args[0][1]["content"])

    def test_skip_before_any_report_closes_the_day_of_that_slot(self):
        wed = datetime.datetime(2026, 10, 14, 19, 0)
        self.say("Сегодня пропускаю", wed, SKIPPED)
        self.assertEqual(self.expected(), "День 3")                    # пропущена среда = день 2, дальше день 3


class SilentSkipTest(SkipCase):
    def test_next_morning_bot_asks_where_the_report_is(self):
        sent = self.morning()
        self.assertEqual(len(sent), 1)
        self.assertIn("Вчера (Пн 12.10)", sent[0])
        self.assertIn("отчёта нет", sent[0])
        self.assertIn("пришли отчёт", sent[0])
        self.assertEqual(self.morning(), [])                          # повторная проверка не дублирует вопрос

    def test_no_question_if_reported_or_already_skipped_or_not_a_training_day(self):
        self.log("2026-10-12", "День 1")
        self.assertEqual(self.morning(), [])                          # отчёт есть
        self.assertEqual(self.morning(datetime.datetime(2026, 10, 14, 8, 0)), [])   # Ср: вчера был вторник — не тренировочный
        self.assertEqual(len(self.morning(datetime.datetime(2026, 10, 15, 8, 0))), 1)   # Чт: вчера (Ср) тренировка без отчёта

    def test_no_question_when_skip_is_already_recorded(self):
        self.say("Пропустил", TUE, SKIPPED)
        self.assertEqual(self.morning(), [])

    def test_silence_until_evening_counts_as_skip_and_plan_comes(self):
        before = self.weights()
        sent, files = self.evening()
        self.assertEqual(len(sent), 1)
        self.assertIn("За Пн 12.10 отчёта так и нет", sent[0])
        self.assertIn("«День 1» засчитываю как пропущенную", sent[0])
        self.assertIn("Ср 14.10: День 2", sent[0])
        self.assertEqual(files, ["День 2.docx"])
        self.assertTrue(db.has_skipped_on(UID, "2026-10-12"))
        self.assertEqual(self.expected(), "День 2")
        self.assertEqual(self.weights(), before)                      # без прогрессии
        self.assertEqual(self.evening(), ([], []))                    # повторно ничего не шлём

    def test_evening_reminder_after_auto_skip_names_the_shifted_day(self):
        self.evening()
        sent = []
        reminders.send_evening_reminders(TUE_EVENING, lambda uid, text: sent.append(text))   # завтра (Ср) тренировка
        self.assertIn("Завтра тренировка: День 2", sent[0])

    def test_answering_with_a_report_cancels_the_skip(self):
        self.morning()
        self.say("Жим лёжа 60 3х8, присед 70 3х8", TUE)                    # вторник — спросит, за какой день
        self.say("пн", TUE, ok("День 1"))
        self.assertEqual(db.get_last_log(UID)["workout_date"], "2026-10-12")
        self.assertEqual(self.evening(), ([], []))                    # к вечеру отчёт есть — пропуска нет
        self.assertFalse(db.has_skipped_on(UID, "2026-10-12"))

    def test_answering_skip_in_the_morning_means_no_second_plan_in_the_evening(self):
        self.morning()
        self.say("Пропустил", TUE, SKIPPED)
        self.assertEqual(self.evening(), ([], []))

    def test_late_report_after_auto_skip_replaces_the_skip(self):
        self.evening()
        self.say("Жим лёжа 60 3х8, присед 70 3х8", TUE)
        self.say("пн", TUE, ok("День 1"))
        self.assertFalse(db.has_skipped_on(UID, "2026-10-12"))
        self.assertEqual(self.expected(), "День 2")

    def test_later_report_means_earlier_slot_is_not_skipped(self):
        self.log("2026-10-14", "День 1")                              # тренировку Пн сделал в среду и отчитался
        self.assertEqual(self.evening(datetime.datetime(2026, 10, 15, 20, 0)), ([], []))
        self.assertEqual(self.expected(), "День 2")

    def test_morning_reminder_does_not_guess_the_day_while_yesterday_is_open(self):
        sent = []
        reminders.send_morning_reminders(datetime.datetime(2026, 10, 14, 8, 0), lambda uid, text: sent.append(text))
        self.assertNotIn("День", sent[0])                             # Пн без отчёта и без пропуска: день неясен
        self.evening(datetime.datetime(2026, 10, 14, 20, 0))
        self.assertEqual(self.expected(), "День 2")

    def test_no_schedule_means_nothing_to_ask(self):
        with db.get_connection() as conn:
            conn.execute("UPDATE profiles SET training_days = '[]' WHERE user_id = ?", (UID,))
        self.assertEqual(self.morning(), [])
        self.assertEqual(self.evening(), ([], []))


class CycleWithSkipsTest(SkipCase):
    def test_skip_is_newer_than_report_only_by_slot_date(self):
        self.log("2026-10-12", "День 1")
        db.add_skip(UID, self.prog()["id"], "2026-10-14", "День 2", "2026-10-14")
        self.assertEqual(self.expected(), "День 3")
        db.add_skip(UID, self.prog()["id"], "2026-10-10", "День 3", "2026-10-10")   # старый пропуск ничего не меняет
        self.assertEqual(self.expected(), "День 3")

    def test_unresolved_slots_window_and_closed_slots(self):
        cycle = db.get_cycle_log(UID, self.prog())
        today = datetime.date(2026, 10, 15)                           # Чт
        self.assertEqual(coach.unresolved_slots(UID, today, cycle), [datetime.date(2026, 10, 12), datetime.date(2026, 10, 14)])
        self.log("2026-10-12", "День 1")
        self.assertEqual(coach.unresolved_slots(UID, today, db.get_cycle_log(UID, self.prog())), [datetime.date(2026, 10, 14)])

    def test_skips_are_ignored_by_history_and_log_counts(self):
        db.add_skip(UID, self.prog()["id"], "2026-10-12", "День 1", "2026-10-12")
        self.assertEqual(db.count_logs(UID), 0)
        self.assertIsNone(db.get_last_log(UID))


if __name__ == "__main__":
    unittest.main()
