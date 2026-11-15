"""Чередование вариантов (прямой/Z-гриф, прямая/канатная рукоять) по неделям: core.variants."""

import datetime
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bot import DbTestCase  # noqa: E402  (подменяет vk_api и БД так же, как остальные тесты)

from core import coach, exercises_db, generator, llm, prompt, reminders, variants  # noqa: E402
from db import database as db  # noqa: E402
from handlers import router  # noqa: E402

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


class Stage2Test(DbTestCase):
    UID = 95
    WEEK2 = datetime.datetime(2026, 10, 19, 10, 0)   # понедельник, 2-я неделя программы

    def setUp(self):
        super().setUp()
        db.get_or_create_user(self.UID)
        db.finish_onboarding(self.UID, {"goal": "hypertrophy", "training_days": [0], "days_per_week": 1},
                             ["bodyweight", "barbell", "ez_bar", "cable_crossover"])
        days = [{"day_name": "День 1", "exercises": [_ex(BARBELL, 40.0), _ex("bench_press_barbell", 80.0)]}]
        variants.attach_alternates(days, ALL_IDS)
        db.save_program(self.UID, "Тест", "custom", days)
        with db.get_connection(immediate=True) as conn:
            conn.execute("UPDATE programs SET created_at = ? WHERE user_id = ?", (f"{START} 09:00:00", self.UID))

    def test_program_view_shows_both_variants_and_current_one(self):
        text = coach.format_program_for_view(db.get_active_program(self.UID))
        self.assertIn("(прямой гриф / Z-гриф) — на этой неделе: прямой гриф", text)
        self.assertIn("чередуются по неделям", text)
        self.assertIn("Жим", text)
        variants.sync_week(self.UID, START + datetime.timedelta(days=7))
        text = coach.format_program_for_view(db.get_active_program(self.UID))
        self.assertIn("(прямой гриф / Z-гриф) — на этой неделе: Z-гриф", text)

    def test_word_file_and_plain_lines_differ_only_by_both_variants_flag(self):
        prog = db.get_active_program(self.UID)
        ex = prog["days"][0]["exercises"][0]
        self.assertEqual(coach.exercise_cells(ex)[0], exercises_db.EXERCISES_BY_ID[BARBELL]["name"])   # план тренировки — как раньше
        self.assertIn("/ Z-гриф", coach.exercise_cells(ex, both_variants=True)[0])
        doc = coach.program_document(prog)
        first_cell = doc["sections"][0][1][0][0]
        first_cell = first_cell[0] if isinstance(first_cell, tuple) else first_cell
        self.assertIn("прямой гриф / Z-гриф", first_cell)
        self.assertIn("чередуются по неделям", doc["footer"])

    def test_message_on_new_week_switches_variant(self):
        sent = []
        router.handle_message(self.UID, "/my_program", self.WEEK2, lambda t, k=None: sent.append(t))
        self.assertIn("на этой неделе: Z-гриф", "\n".join(sent))
        self.assertEqual(db.get_active_program(self.UID)["days"][0]["exercises"][0]["exercise_id"], EZ)

    def test_morning_reminder_switches_variant(self):
        sent = []
        reminders.send_morning_reminders(self.WEEK2, lambda uid, text: sent.append(uid))
        self.assertEqual(sent, [self.UID])
        self.assertEqual(db.get_active_program(self.UID)["days"][0]["exercises"][0]["exercise_id"], EZ)

    def test_custom_program_gets_alt_only_when_second_variant_is_available(self):
        raw = {"title": "Моя", "days": [{"day_name": "Д1", "exercises": [
            {"exercise_id": BARBELL, "exercise_name": "Бицепс", "sets": 3, "reps": "10", "target_weight": 30}]}]}
        with mock.patch.object(llm, "chat_json", return_value=raw):
            prog = generator.parse_custom_program(self.UID, "бицепс 3х10 30")
        ex = prog["days"][0]["exercises"][0]
        self.assertEqual((ex["alt_exercise_id"], ex["alt_target_weight"]), (EZ, 25.5))
        # без Z-грифа второго варианта нет — чередования не будет
        with mock.patch.object(llm, "chat_json", return_value=raw), \
                mock.patch.object(db, "get_user_equipment", return_value=["bodyweight", "barbell"]):
            prog = generator.parse_custom_program(self.UID, "бицепс 3х10 30")
        self.assertIsNone(prog["days"][0]["exercises"][0]["alt_exercise_id"])

    def test_rebuild_keeps_weight_of_the_other_variant(self):
        current = db.get_active_program(self.UID)
        current["days"][0]["exercises"][0]["alt_target_weight"] = 33.0   # атлет вырос на втором варианте
        new = {"days": [{"day_name": "День 1", "exercises": [_ex(EZ, 0.0)]}]}
        generator._carry_weights(new, current, keep_day_names=True)
        self.assertEqual(new["days"][0]["exercises"][0]["target_weight"], 33.0)


class NextWorkoutVariantTest(DbTestCase):
    """План следующей тренировки показывает вариант той недели, на которую она выпадает."""
    UID = 96
    SUNDAY = datetime.datetime(2026, 10, 18, 19, 0)   # последний день 1-й недели программы (она создана в понедельник 12.10)
    MONDAY = datetime.date(2026, 10, 19)

    def setUp(self):
        super().setUp()
        db.get_or_create_user(self.UID)
        db.finish_onboarding(self.UID, {"goal": "hypertrophy", "training_days": [0, 6], "days_per_week": 2},
                             ["bodyweight", "barbell", "ez_bar", "cable_crossover"])
        days = [{"day_name": "День 1", "exercises": [_ex(BARBELL, 40.0)]},
                {"day_name": "День 2", "exercises": [_ex(BARBELL, 40.0), _ex("bench_press_barbell", 80.0)]}]
        variants.attach_alternates(days, ALL_IDS)
        db.save_program(self.UID, "Тест", "custom", days)
        with db.get_connection(immediate=True) as conn:
            conn.execute("UPDATE programs SET created_at = ? WHERE user_id = ?", (f"{START} 09:00:00", self.UID))

    def report(self, now):
        result = {"status": "ok", "day_name": "День 1", "message": "Принято", "updates": []}
        with mock.patch.object(llm, "chat_json", return_value=result):
            return coach.process_workout_report(self.UID, "бицепс 40х10", now)

    def test_report_on_last_day_of_week_plans_next_weeks_variant(self):
        reply = self.report(self.SUNDAY)
        self.assertIn("Z-гриф", reply)                    # следующая тренировка — понедельник, уже новая неделя
        self.assertIn("34 кг", reply)                     # и вес именно Z-грифа, а не прямого
        self.assertNotIn("прямой гриф", reply)
        # в БД программа ещё на прежнем варианте и переключится при ближайшем сообщении
        self.assertEqual(db.get_active_program(self.UID)["days"][1]["exercises"][0]["exercise_id"], BARBELL)
        # /next_workout после этого отчёта тоже показывает вариант новой недели
        doc = coach.next_workout_document(self.UID, db.get_active_program(self.UID), self.SUNDAY.date())
        self.assertIn("Z-гриф", doc["fallback_text"])

    def test_report_within_the_same_week_keeps_current_variant(self):
        reply = self.report(datetime.datetime(2026, 10, 12, 19, 0))   # понедельник: следующая тренировка в воскресенье той же недели
        self.assertIn("прямой гриф", reply)
        self.assertNotIn("Z-гриф", reply)

    def test_next_workout_date_follows_schedule(self):
        mon, sun = datetime.date(2026, 10, 12), datetime.date(2026, 10, 18)
        self.assertEqual(coach.next_workout_date(self.UID, mon), mon)                          # сегодня тренировка, отчёта нет
        self.assertEqual(coach.next_workout_date(self.UID, mon, include_today=False), sun)
        self.assertEqual(coach.next_workout_date(self.UID, datetime.date(2026, 10, 14)), sun)  # среда: ближайшее — воскресенье
        self.assertEqual(coach.next_workout_date(self.UID, sun, include_today=False), self.MONDAY)

    def test_plan_view_does_not_touch_program(self):
        prog = db.get_active_program(self.UID)
        day = prog["days"][1]
        view, w = variants.plan_view(prog, day, {e["id"]: e["target_weight"] for e in day["exercises"]}, self.MONDAY)
        self.assertEqual(view["exercises"][0]["exercise_id"], EZ)
        self.assertEqual(w[day["exercises"][0]["id"]], 34.0)
        self.assertEqual(day["exercises"][0]["exercise_id"], BARBELL)
        self.assertEqual(view["exercises"][1]["exercise_id"], "bench_press_barbell")   # остальное без изменений


class ProgressionAcrossWeeksTest(DbTestCase):
    """Чередование не смешивает веса: каждый вариант прогрессирует отдельно и возвращается со своим весом."""
    UID = 97
    MON1, MON2, MON3 = (datetime.datetime(2026, 10, d, 10, 0) for d in (12, 19, 26))

    def setUp(self):
        super().setUp()
        db.get_or_create_user(self.UID)
        db.finish_onboarding(self.UID, {"goal": "hypertrophy", "training_days": [0], "days_per_week": 1},
                             ["bodyweight", "barbell", "ez_bar", "cable_crossover"])
        days = [{"day_name": "День 1", "exercises": [_ex(BARBELL, 40.0)]}]
        variants.attach_alternates(days, ALL_IDS)
        db.save_program(self.UID, "Тест", "custom", days)
        with db.get_connection(immediate=True) as conn:
            conn.execute("UPDATE programs SET created_at = ? WHERE user_id = ?", (f"{START} 09:00:00", self.UID))

    def report(self, now, ex_id, new_weight):
        variants.sync_week(self.UID, now.date())      # как делает роутер перед обработкой сообщения
        name = exercises_db.EXERCISES_BY_ID[ex_id]["name"]
        result = {"status": "ok", "day_name": "День 1", "message": "Принято",
                  "updates": [{"exercise_name": name, "new_weight": new_weight}]}
        with mock.patch.object(llm, "chat_json", return_value=result) as m:
            coach.process_workout_report(self.UID, "бицепс", now)
        return m.call_args[0][0][1]["content"]

    def row(self):
        ex = db.get_active_program(self.UID)["days"][0]["exercises"][0]
        return ex["exercise_id"], ex["target_weight"], ex["alt_exercise_id"], ex["alt_target_weight"]

    def test_each_variant_progresses_on_its_own_week(self):
        self.report(self.MON1, BARBELL, 42.5)
        self.assertEqual(self.row(), (BARBELL, 42.5, EZ, 34.0))            # вырос только прямой гриф
        seen = self.report(self.MON2, EZ, 35.0)
        self.assertIn(exercises_db.EXERCISES_BY_ID[EZ]["name"], seen)       # модель видит в плане Z-гриф недели 2
        self.assertEqual(self.row(), (EZ, 35.0, BARBELL, 42.5))            # вес Z-грифа вырос, прямой гриф ждёт свою неделю
        variants.sync_week(self.UID, self.MON3.date())
        self.assertEqual(self.row(), (BARBELL, 42.5, EZ, 35.0))            # на 3-й неделе прямой гриф со своим весом

    def test_model_sees_only_current_week_variant(self):
        seen = self.report(self.MON1, BARBELL, 40.0)
        self.assertNotIn(exercises_db.EXERCISES_BY_ID[EZ]["name"], seen)

    def test_progress_history_is_kept_per_variant(self):
        self.report(self.MON1, BARBELL, 42.5)
        self.report(self.MON2, EZ, 35.0)
        history = db.get_weight_history(self.UID)
        self.assertIn(BARBELL, history)
        self.assertIn(EZ, history)
        self.assertEqual(history[BARBELL][-1]["weight"], 42.5)             # у каждого варианта своя линия веса
        self.assertEqual(history[EZ][-1]["weight"], 35.0)


class PromptRulesTest(unittest.TestCase):
    def test_generation_prompt_leaves_alternation_to_the_bot(self):
        text = prompt.build_generation_prompt({"training_exp": "intermediate"}, ["barbell", "ez_bar"], "—")
        self.assertIn("ВАРИАНТЫ ОДНОГО ДВИЖЕНИЯ", text)
        self.assertIn("чередование по неделям", text)
        self.assertIn("добавит сам бот", text)
        self.assertNotIn("Допустимо чередовать варианты по дням", text)

    def test_coach_prompt_knows_variants_rotate_weekly(self):
        self.assertIn("чередует варианты по неделям", prompt.COACH_SYSTEM_PROMPT)
        self.assertIn("5b. ВАРИАНТЫ", prompt.COACH_SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()


class CalendarWeekTest(DbTestCase):
    """Неделя варианта — календарная (пн–вс), а не «7 дней от создания»."""
    UID = 95
    WED = datetime.date(2026, 10, 14)      # среда

    def setUp(self):
        super().setUp()
        db.get_or_create_user(self.UID)
        db.finish_onboarding(self.UID, {"goal": "hypertrophy"}, ["bodyweight", "barbell", "ez_bar", "cable_crossover"])
        days = [{"day_name": "День 1", "exercises": [_ex(BARBELL, 40.0), _ex(ROPE, 20.0)]}]
        variants.attach_alternates(days, ALL_IDS)
        db.save_program(self.UID, "Тест", "custom", days)
        with db.get_connection(immediate=True) as conn:
            conn.execute("UPDATE programs SET created_at = ? WHERE user_id = ?", (f"{self.WED} 09:00:00", self.UID))

    def current(self):
        return {e["exercise_id"] for e in db.get_active_program(self.UID)["days"][0]["exercises"]}

    def test_week_index_is_monday_based(self):
        sun, mon = datetime.date(2026, 10, 18), datetime.date(2026, 10, 19)
        self.assertEqual(variants.week_index(self.WED, sun), 0)
        self.assertEqual(variants.week_index(self.WED, mon), 1)
        self.assertEqual(variants.week_index(self.WED, datetime.date(2026, 10, 26)), 2)

    def test_variant_changes_on_monday_not_after_seven_days(self):
        self.assertFalse(variants.sync_week(self.UID, datetime.date(2026, 10, 18)))       # воскресенье — ещё неделя 0
        self.assertEqual(self.current(), {BARBELL, ROPE})
        self.assertTrue(variants.sync_week(self.UID, datetime.date(2026, 10, 19)))        # понедельник — новый вариант
        self.assertEqual(self.current(), {EZ, STRAIGHT})
        self.assertFalse(variants.sync_week(self.UID, datetime.date(2026, 10, 25)))       # всё ещё эта неделя
        self.assertTrue(variants.sync_week(self.UID, datetime.date(2026, 10, 26)))
        self.assertEqual(self.current(), {BARBELL, ROPE})

    def test_weights_are_kept_per_exercise(self):
        variants.sync_week(self.UID, datetime.date(2026, 10, 19))
        with db.get_connection(immediate=True) as conn:
            conn.execute("UPDATE program_exercises SET target_weight = 38 WHERE exercise_id = ?", (EZ,))
        variants.sync_week(self.UID, datetime.date(2026, 10, 26))
        row = next(e for e in db.get_active_program(self.UID)["days"][0]["exercises"] if e["exercise_id"] == BARBELL)
        self.assertEqual((row["target_weight"], row["alt_exercise_id"], row["alt_target_weight"]), (40.0, EZ, 38.0))

    def test_plan_view_uses_calendar_week(self):
        prog = db.get_active_program(self.UID)
        day = prog["days"][0]
        w = {e["id"]: e["target_weight"] for e in day["exercises"]}
        same, _ = variants.plan_view(prog, day, w, datetime.date(2026, 10, 18))
        nxt, _ = variants.plan_view(prog, day, w, datetime.date(2026, 10, 19))
        self.assertEqual({e["exercise_id"] for e in same["exercises"]}, {BARBELL, ROPE})
        self.assertEqual({e["exercise_id"] for e in nxt["exercises"]}, {EZ, STRAIGHT})

    def test_legacy_program_keeps_its_current_variant(self):
        # старая схема: создана в среду, через 7 дней (в среду 21.10) вариант сменился, variant_week = 1, variant_cal = 0
        with db.get_connection(immediate=True) as conn:
            conn.execute("UPDATE programs SET variant_week = 1, variant_cal = 0 WHERE user_id = ?", (self.UID,))
            conn.execute("UPDATE program_exercises SET exercise_id = ?, alt_exercise_id = ? WHERE exercise_id = ?", (EZ, BARBELL, BARBELL))
        # в среду 21.10 ничего не меняется, а в понедельник 26.10 — смена на соседний вариант
        self.assertFalse(variants.sync_week(self.UID, datetime.date(2026, 10, 21)))
        self.assertFalse(variants.sync_week(self.UID, datetime.date(2026, 10, 25)))
        self.assertTrue(variants.sync_week(self.UID, datetime.date(2026, 10, 26)))
        self.assertIn(BARBELL, self.current())
