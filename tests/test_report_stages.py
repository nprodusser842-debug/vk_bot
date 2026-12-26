"""
Разбор отчёта о тренировке: process_workout_report теперь тонкая цепочка этапов (раньше одна функция на 165 строк).
Тесты проверяют этапы по отдельности и то, что цепочка не разрослась. Запуск из корня проекта:  python -m unittest discover -s tests
"""

import ast
import datetime
import inspect
import unittest
from unittest import mock

from test_bot import NOW, DbTestCase

from core import coach, llm


class ReportTextTests(unittest.TestCase):
    def test_empty_and_too_long(self):
        self.assertIn("Пришли отчёт текстом", coach._check_report_text(""))
        self.assertIn("слишком длинный", coach._check_report_text("x" * (coach.MAX_REPORT_CHARS + 1)))

    def test_normal_text_passes(self):
        self.assertIsNone(coach._check_report_text("жим 80 3х8"))


class PlanReportTests(DbTestCase):
    def setUp(self):
        super().setUp()
        self.make_user_with_program(1)
        self.prog = coach.db.get_active_program(1)

    def plan(self, text, report_date=None):
        return coach._plan_report(1, self.prog, text, NOW, report_date)

    def test_new_report_gets_a_plan_for_today(self):
        plan = self.plan("жим 80 3х8")
        self.assertIsInstance(plan, coach._ReportPlan)
        self.assertFalse(plan.is_correction)
        self.assertEqual(plan.today, NOW.date().isoformat())
        self.assertEqual(plan.report_text, "жим 80 3х8")
        self.assertEqual(plan.expected, coach.cycle_day_name(1, self.prog, NOW.date()))

    def test_report_date_overrides_today(self):
        day = NOW.date() - datetime.timedelta(days=2)
        self.assertEqual(self.plan("жим", report_date=day).today, day.isoformat())

    def test_correction_without_reports_has_nothing_to_fix(self):
        reply = self.plan("Исправление: жим 85")
        self.assertIsInstance(reply, str)
        self.assertIn("Исправлять пока нечего", reply)

    def test_second_report_for_the_same_day_is_refused(self):
        with mock.patch.object(llm, "chat_json", return_value={"status": "ok", "day_name": self.prog["days"][0]["day_name"],
                                                               "message": "ок", "updates": []}):
            coach.process_workout_report(1, "жим 80", NOW)
        reply = self.plan("ещё раз")
        self.assertIsInstance(reply, str)
        self.assertIn("Отчёт за сегодня уже принят", reply)

    def test_correction_strips_the_prefix_and_keeps_the_old_report(self):
        with mock.patch.object(llm, "chat_json", return_value={"status": "ok", "day_name": self.prog["days"][0]["day_name"],
                                                               "message": "ок", "updates": []}):
            coach.process_workout_report(1, "жим 80", NOW)
        plan = self.plan("Исправление: жим 85")
        self.assertIsInstance(plan, coach._ReportPlan)
        self.assertTrue(plan.is_correction)
        self.assertEqual(plan.report_text, "жим 85")
        self.assertIsNotNone(plan.previous_log)


class ChainTests(unittest.TestCase):
    def test_stages_exist_and_the_entry_point_stays_short(self):
        tree = ast.parse(inspect.getsource(coach))
        sizes = {n.name: n.end_lineno - n.lineno + 1 for n in tree.body if isinstance(n, ast.FunctionDef)}
        for name in ("_check_report_text", "_plan_report", "_build_coach_request", "_score_report", "_save_report"):
            self.assertIn(name, sizes)
            self.assertLessEqual(sizes[name], 70, f"{name} снова разрослась")
        self.assertLessEqual(sizes["process_workout_report"], 70)


if __name__ == "__main__":
    unittest.main()
