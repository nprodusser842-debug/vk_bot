"""
Тесты «жизни» программы: смена условий свободным текстом, пересборка с переносом весов и ротацией, плановое
предложение обновить программу, откат, исключённые упражнения, вопрос о дне отчёта вне расписания.
Запуск из корня проекта:  python -m unittest discover -s tests -v   (сеть и ключи не нужны: модель подменяется)
"""

import copy
import datetime
import unittest
from unittest import mock

import test_bot  # noqa: F401  (подставляет заглушку vk_api и общий каркас тестов)
from test_bot import ALL_EQUIPMENT, BALANCED_DAYS, DbTestCase, _ex

from core import coach, exercises_db, generator, llm, progress, prompt, refresh, reminders
from db import database as db
from handlers import changes, lifecycle, onboarding, router

UID = 70
MON = datetime.datetime(2026, 10, 12, 10, 0)   # тренировочный день (Пн) по расписанию Пн/Ср/Пт
TUE = datetime.datetime(2026, 10, 13, 10, 0)   # НЕ тренировочный день
TRAIN_DAYS = [0, 2, 4]


def ok(day, updates=(), message="Молодец!"):
    return {"status": "ok", "day_name": day, "message": message, "updates": list(updates)}


def change(**changes_):
    return {"status": "change", "message": "", "changes": changes_}


def rebuilt(days=None, **extra):
    return {"title": "Новая версия", "message": "Перестроил программу.", "overview": "Новый обзор",
            "days": copy.deepcopy(days or BALANCED_DAYS), **extra}


class LifecycleCase(DbTestCase):
    """Атлет с программой из трёх дней (Пн/Ср/Пт). Модель по умолчанию вызывать нельзя — результаты задаёт тест."""

    def setUp(self):
        super().setUp()
        db.get_or_create_user(UID)
        db.finish_onboarding(UID, {
            "goal": "hypertrophy", "age": 28, "height": 180, "weight": 80, "sex": "male", "training_exp": "intermediate",
            "training_days": TRAIN_DAYS, "session_minutes_by_day": {d: 60 for d in TRAIN_DAYS},
            "days_per_week": 3, "session_minutes": 60,
        }, ALL_EQUIPMENT)
        db.save_program(UID, "Моя", "ai_generated", copy.deepcopy(BALANCED_DAYS), overview="Обзор")
        # «первая программа» создана по настоящим часам, а тесты живут в октябре 2026 — не отсекаем слоты по этой дате
        patcher = mock.patch.object(db, "first_program_date", return_value="2026-01-01")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.files = []

    def say(self, text, now=MON, *results, always=None):
        """Сообщение атлета. results — ответы модели по порядку; always — один и тот же ответ на любое число вызовов."""
        texts, keyboards = [], []

        def send(t, keyboard=None):
            texts.append(t)
            keyboards.append(keyboard)

        if always is not None:
            effect = lambda *a, **k: always  # noqa: E731
        elif results:
            effect = list(results)
        else:
            effect = AssertionError("модель здесь вызываться не должна")
        with mock.patch.object(llm, "chat_json", side_effect=effect) as m:
            router.handle_message(UID, text, now, send, lambda name, data: self.files.append(name))
        return texts, keyboards, m

    def state(self):
        return db.get_or_create_user(UID)["fsm_state"]

    def prog(self):
        return db.get_active_program(UID)

    def exercises(self, prog=None, ex_id=None):
        prog = prog or self.prog()
        return [e for d in prog["days"] for e in d["exercises"] if ex_id is None or e["exercise_id"] == ex_id]


# ======================================================================
# Вопрос о дне, если отчёт пришёл не в тренировочный день
# ======================================================================

class OffScheduleReportTest(LifecycleCase):
    REPORT = "Жим 60 3х8, присед 70 3х8"

    def test_report_on_off_day_asks_which_day_and_model_is_not_called(self):
        texts, keyboards, _ = self.say(self.REPORT, TUE)
        self.assertEqual(self.state(), "ASK_REPORT_DAY")
        self.assertIn("за какую тренировку", texts[-1])
        self.assertTrue(any("12.10" in label for label in keyboards[-1].labels()))                       # вчерашний слот предложен
        self.assertIsNone(db.get_last_log(UID))                     # пока ничего не принято, веса не тронуты

    def test_answer_binds_report_to_that_training_day(self):
        self.say(self.REPORT, TUE)
        texts, _, m = self.say("пн", TUE, ok("День 1"))
        self.assertEqual(self.state(), "ACTIVE")
        self.assertEqual(db.get_last_log(UID)["workout_date"], "2026-10-12")   # отчёт записан на день тренировки
        user_message = m.call_args[0][0][1]["content"]
        self.assertIn("отнёс отчёт к тренировке 2026-10-12", user_message)
        self.assertEqual(len(self.files), 1)                                    # план следующей тренировки — файлом

    def test_slot_cannot_be_used_twice_and_full_week_blocks_new_reports(self):
        prog_id = self.prog()["id"]
        for day in ("2026-10-12", "2026-10-09", "2026-10-07", "2026-10-14"):    # все слоты окна уже отчитаны
            db.apply_report(UID, prog_id, day, "День 1", "x", "y", {}, {})
        texts, _, _ = self.say(self.REPORT, TUE)
        self.assertIn("не засчитаю", texts[-1])
        self.assertEqual(self.state(), "ACTIVE")

    def test_unclear_answer_asks_again_and_cancel_drops_the_report(self):
        self.say(self.REPORT, TUE)
        texts, _, _ = self.say("не знаю", TUE)
        self.assertEqual(self.state(), "ASK_REPORT_DAY")
        self.assertIn("Не понял, за какой день", texts[-1])
        self.say("Отмена", TUE)
        self.assertEqual(self.state(), "ACTIVE")
        self.assertIsNone(db.get_last_log(UID))

    def test_training_day_report_needs_no_question(self):
        _, _, m = self.say(self.REPORT, MON, ok("День 1"))
        m.assert_called_once()
        self.assertEqual(db.get_last_log(UID)["workout_date"], "2026-10-12")

    def test_skip_is_not_questioned(self):
        _, _, m = self.say("Пропустил тренировку, болел", TUE,
                           {"status": "skipped", "day_name": None, "message": "Бывает.", "updates": []})
        m.assert_called_once()
        self.assertEqual(self.state(), "ACTIVE")

    def test_correction_is_not_questioned(self):
        db.apply_report(UID, self.prog()["id"], "2026-10-12", "День 1", "жим 60", "ок", {}, {})
        _, _, m = self.say("Исправление: жим лёжа был 62", TUE, ok("День 1"))
        m.assert_called_once()
        self.assertEqual(self.state(), "ACTIVE")

    def test_report_that_slips_past_the_question_is_caught_by_the_coach(self):
        with mock.patch.object(llm, "chat_json", return_value=ok("День 1")):
            with self.assertRaises(coach.DayClarificationNeeded) as ctx:
                coach.process_workout_report(UID, self.REPORT, TUE)
        self.assertIn(datetime.date(2026, 10, 12), ctx.exception.options)

    def test_old_question_expires_and_message_is_handled_normally(self):
        db.set_fsm(UID, "ASK_REPORT_DAY", {"_ts": (TUE - datetime.timedelta(days=2)).isoformat(), "report": self.REPORT})
        texts, _, _ = self.say("ок", TUE)
        self.assertEqual(self.state(), "ACTIVE")
        self.assertEqual(texts[-1], router.REPORT_HINT)

    def test_parse_report_day(self):
        options = [datetime.date(2026, 10, 7), datetime.date(2026, 10, 12), datetime.date(2026, 10, 14)]
        parse = lambda text: coach.parse_report_day(text, options, TUE)  # noqa: E731
        self.assertEqual(parse("вчера"), datetime.date(2026, 10, 12))
        self.assertEqual(parse("Пн 12.10"), datetime.date(2026, 10, 12))
        self.assertEqual(parse("понедельник"), datetime.date(2026, 10, 12))
        self.assertEqual(parse("завтра"), datetime.date(2026, 10, 14))
        self.assertEqual(parse("ср 14.10"), datetime.date(2026, 10, 14))
        self.assertIsNone(parse("ср"))            # два вторых-сред в окне — неоднозначно
        self.assertIsNone(parse("вторник"))       # не слот расписания
        self.assertIsNone(parse("13.10"))
        self.assertIsNone(parse("не знаю"))


# ======================================================================
# Смена условий свободным текстом
# ======================================================================

class ValidateChangesTest(unittest.TestCase):
    PROFILE = {"goal": "hypertrophy", "weight": 80, "training_days": TRAIN_DAYS, "session_minutes": 60,
               "session_minutes_by_day": {d: 60 for d in TRAIN_DAYS}, "split_preference": None, "sports_load": [],
               "injuries": [], "base_lifts": {}, "other_sports": "Нет"}

    def test_garbage_from_model_is_dropped(self):
        ch = changes.validate_changes({
            "goal": "bulk", "weight": 900, "days_per_week": 9, "split_preference": "x", "injuries_add": ["neck", "knees"],
            "base_lifts": {"bench_press": "100 кг", "squat": -5, "foo": 3},
            "sports_add": [{"name": "бокс", "days": [1, 3, 9], "intensity": "extreme"}],
        }, self.PROFILE)
        for key in ("goal", "weight", "schedule", "split_preference"):
            self.assertNotIn(key, ch)
        self.assertEqual(ch["injuries"], ["knees"])
        self.assertEqual(ch["base_lifts"], {"bench_press": 100.0})
        self.assertEqual(ch["sports_add"][0]["days"], [1, 3])
        self.assertIsNone(ch["sports_add"][0]["intensity"])    # нагрузка не распознана — позже спросим

    def test_days_per_week_becomes_a_schedule(self):
        ch = changes.validate_changes({"days_per_week": 4}, self.PROFILE)
        self.assertEqual(ch["schedule"]["days"], onboarding.AUTO_SCHEDULE_DAYS[4])
        self.assertEqual(set(ch["schedule"]["minutes_by_day"].values()), {60})

    def test_unchanged_values_are_not_changes(self):
        self.assertEqual(changes.validate_changes({"goal": "hypertrophy", "weight": 80}, self.PROFILE), {})

    def test_intent_detection_does_not_swallow_reports(self):
        for text in ("хочу сушку", "теперь тренируюсь 4 раза в неделю", "начал ходить на бокс", "набрал нужную массу"):
            self.assertTrue(lifecycle.looks_like_profile_change(text), text)
        for text in ("Жим 80 3х8, присед 90 3х6", "всё по плану", "сделал присед 100 на 5, жим 80 на 8"):
            self.assertFalse(lifecycle.looks_like_profile_change(text), text)


class ProfileChangeFlowTest(LifecycleCase):
    def test_sport_needs_load_then_confirmation_then_rebuild_with_sport_in_prompt(self):
        # 1. спорт без нагрузки — переспрашиваем, ничего не меняем
        texts, _, _ = self.say("Условия: набрал массу, хочу сушку и начал бокс", MON,
                               change(goal="fat_loss", sports_add=[{"name": "бокс", "days": [], "intensity": None}]))
        self.assertEqual(self.state(), "CLARIFY_CHANGE")
        self.assertIn("насколько это тяжело", texts[-1])
        self.assertEqual(db.get_user_profile(UID)["goal"], "hypertrophy")

        # 2. уточнение — просим подтвердить; профиль всё ещё не тронут
        texts, keyboards, _ = self.say("по вторникам и четвергам, тяжёлые спарринги", MON, change(
            goal="fat_loss", sports_add=[{"name": "бокс", "days": [1, 3], "intensity": "high", "minutes": 60}]))
        self.assertEqual(self.state(), "CONFIRM_CHANGE")
        self.assertIn("Цель", texts[-1])
        self.assertIn("бокс", texts[-1])
        self.assertIn("пересоберу", texts[-1])
        self.assertEqual(db.get_user_profile(UID)["goal"], "hypertrophy")

        # 3. «да» — профиль обновлён, программа пересобрана новой версией, спорт и цель дошли до модели
        old_id = self.prog()["id"]
        _, _, m = self.say("да", MON, rebuilt())
        profile = db.get_user_profile(UID)
        self.assertEqual(profile["goal"], "fat_loss")
        self.assertEqual([(s["name"], s["days"], s["intensity"]) for s in profile["sports_load"]], [("бокс", [1, 3], "high")])
        new = self.prog()
        self.assertNotEqual(new["id"], old_id)
        self.assertEqual(new["parent_program_id"], old_id)
        self.assertIn("Цель", new["change_reason"])
        system = m.call_args[0][0][0]["content"]
        self.assertIn("бокс", system)
        self.assertIn("высокая", system)
        self.assertIn("Вт, Чт", system)
        self.assertEqual(self.state(), "ACTIVE")
        self.assertEqual(len(self.files), 1)

    def test_no_changes_nothing(self):
        self.say("Условия: хочу сушку", MON, change(goal="fat_loss"))
        old_id = self.prog()["id"]
        self.say("нет", MON)
        self.assertEqual(db.get_user_profile(UID)["goal"], "hypertrophy")
        self.assertEqual(self.prog()["id"], old_id)
        self.assertEqual(self.state(), "ACTIVE")

    def test_correcting_the_understanding_reparses_with_the_correction(self):
        self.say("Условия: хочу сушку", MON, change(goal="fat_loss"))
        texts, _, m = self.say("нет, сила, а не сушка", MON, change(goal="strength"))
        self.assertEqual(self.state(), "CONFIRM_CHANGE")
        self.assertIn("максимальная сила", texts[-1])
        self.assertIn("Уточнение атлета", m.call_args[0][0][0]["content"])

    def test_weight_only_change_updates_profile_without_rebuild(self):
        old_id = self.prog()["id"]
        self.say("Условия: теперь вешу 86", MON, change(weight=86))
        texts, _, _ = self.say("да", MON)                  # модель не вызывается: программа не пересобирается
        self.assertEqual(db.get_user_profile(UID)["weight"], 86)
        self.assertEqual(self.prog()["id"], old_id)
        self.assertIn("Записал", texts[-1])

    def test_new_lifts_named_by_athlete_beat_carried_weights(self):
        self.say("Условия: хочу сушку, жим лёжа теперь 100", MON, change(goal="fat_loss", base_lifts={"bench_press": 100}))
        self.say("да", MON, rebuilt())
        self.assertTrue(all(e["target_weight"] == 100 for e in self.exercises(ex_id="bench_press_barbell")))
        self.assertEqual(db.get_user_profile(UID)["base_lifts"]["bench_press"], 100)

    def test_changing_days_per_week_rebuilds_for_the_new_number_of_days(self):
        four = copy.deepcopy(BALANCED_DAYS) + [dict(copy.deepcopy(BALANCED_DAYS[0]), day_name="День 4")]
        self.say("Условия: теперь 4 раза в неделю", MON, change(days_per_week=4))
        self.say("да", MON, always=rebuilt(four))
        self.assertEqual(len(self.prog()["days"]), 4)
        profile = db.get_user_profile(UID)
        self.assertEqual(profile["training_days"], onboarding.AUTO_SCHEDULE_DAYS[4])
        self.assertEqual(profile["days_per_week"], 4)

    def test_failed_rebuild_keeps_program_but_keeps_new_conditions(self):
        old_id = self.prog()["id"]
        self.say("Условия: теперь 4 раза в неделю", MON, change(days_per_week=4))
        texts, _, _ = self.say("да", MON, always=rebuilt())   # модель вернула 3 дня вместо 4
        self.assertEqual(self.prog()["id"], old_id)
        self.assertIn("/refresh", texts[-1])
        self.assertEqual(db.get_user_profile(UID)["days_per_week"], 4)

    def test_not_a_change_falls_through_to_normal_handling(self):
        texts, _, _ = self.say("Подсушиться бы…", MON, {"status": "not_change"})
        self.assertEqual(texts[-1], router.REPORT_HINT)
        texts, _, _ = self.say("Условия:", MON)
        self.assertEqual(texts[-1], changes.NOT_CHANGE_HINT)

    def test_stale_confirmation_and_commands_drop_the_pending_question(self):
        db.set_fsm(UID, "CONFIRM_CHANGE", {"_ts": (MON - datetime.timedelta(days=2)).isoformat(),
                                           "changes": {"goal": "fat_loss"}, "text": "сушка"})
        texts, _, _ = self.say("да", MON)
        self.assertEqual(db.get_user_profile(UID)["goal"], "hypertrophy")   # устаревший вопрос не применяется
        db.set_fsm(UID, "CONFIRM_CHANGE", {"_ts": MON.isoformat(), "changes": {"goal": "fat_loss"}, "text": "сушка"})
        self.say("/my_program", MON)
        self.assertEqual(self.state(), "ACTIVE")
        self.assertEqual(db.get_user_profile(UID)["goal"], "hypertrophy")

    def test_sports_reach_generation_prompt(self):
        profile = {"goal": "fat_loss", "training_days": TRAIN_DAYS, "days_per_week": 3,
                   "sports_load": [{"name": "бокс", "days": [1, 3], "intensity": "high", "minutes": 60}]}
        text = prompt.build_generation_prompt(profile, ["barbell"], "список")
        self.assertIn("бокс", text)
        self.assertIn("ДРУГИЕ НАГРУЗКИ", text)
        self.assertNotIn("ДРУГИЕ НАГРУЗКИ", prompt.build_generation_prompt({**profile, "sports_load": []}, ["barbell"], "список"))


# ======================================================================
# Пересборка: прогресс из отчётов, перенос весов, ротация, исключения
# ======================================================================

class ProgressTest(LifecycleCase):
    def log_session(self, date, bench, squat):
        rows = {e["exercise_id"]: e["id"] for e in self.exercises()}
        updates = {rows["bench_press_barbell"]: bench, rows["back_squat"]: squat}
        db.apply_report(UID, self.prog()["id"], date, "День 1", "r", "c", updates, {}, day_weights=updates)

    def test_stagnation_and_lifts_come_from_report_history(self):
        for i, squat in enumerate((70, 72.5, 75, 77.5)):
            self.log_session(f"2026-09-0{i + 1}", 60, squat)             # жим стоит, присед растёт
        history = db.get_weight_history(UID)
        self.assertEqual([s["name"] for s in progress.stagnant_exercises(history)],
                         [exercises_db.EXERCISES_BY_ID["bench_press_barbell"]["name"]])
        summary = progress.summary_for_model(UID, self.prog(), datetime.date(2026, 10, 12))
        self.assertIn("застой", summary.lower())
        self.assertIn("70 → 77.5", summary)
        self.assertEqual(progress.derive_base_lifts(self.prog(), history), {"bench_press": 60, "squat": 77.5})

    def test_rebuild_uses_history_for_lifts_and_tells_model_about_stagnation(self):
        for i, squat in enumerate((70, 72.5, 75, 77.5)):
            self.log_session(f"2026-09-0{i + 1}", 60, squat)
        self.say("Условия: хочу сушку", MON, change(goal="fat_loss"))
        _, _, m = self.say("да", MON, rebuilt())
        self.assertEqual(db.get_user_profile(UID)["base_lifts"]["squat"], 77.5)     # силовые взяты из истории отчётов
        self.assertIn("ВЕС НЕ РАСТЁТ", m.call_args[0][0][0]["content"])


class RebuildTest(LifecycleCase):
    def rebuild(self, *results, always=None, reason="Плановое обновление", kind="refresh"):
        effect = (lambda *a, **k: always) if always is not None else list(results)
        with mock.patch.object(llm, "chat_json", side_effect=effect) as m:
            return generator.rebuild_program(UID, reason, kind=kind, today=datetime.date(2026, 10, 12)), m

    def test_weights_carried_by_code_base_split_between_variants_and_new_weights_estimated(self):
        days = copy.deepcopy(BALANCED_DAYS)
        day1 = days[0]["exercises"]
        day1[0] = _ex("bench_press_barbell", 2, 1.0)                  # модель «забыла» рабочий вес
        day1.insert(1, _ex("bench_press_dumbbells", 2, 0.0))          # 4 подхода жима → 2 штанга + 2 гантели
        day1[3] = _ex("back_squat", 2, 5.0)                           # присед → 2 классических + 2 сумо
        day1.insert(4, _ex("sumo_squat_barbell", 2, 0.0))
        result, _ = self.rebuild(always=rebuilt(days))
        got = {e["exercise_id"]: e for e in self.exercises(result["program"])}
        self.assertEqual(got["bench_press_barbell"]["target_weight"], 60.0)      # перенесено кодом
        self.assertEqual(got["back_squat"]["target_weight"], 70.0)
        self.assertEqual(got["bench_press_dumbbells"]["target_weight"], 23.0)    # 38% от 60 кг = 22.8 → шаг 0.5, на одну гантель
        self.assertEqual(got["sumo_squat_barbell"]["target_weight"], 56.0)       # ≈80% от классического приседа
        self.assertEqual(got["bench_press_barbell"]["sets"] + got["bench_press_dumbbells"]["sets"], 4)
        self.assertIn(exercises_db.EXERCISES_BY_ID["sumo_squat_barbell"]["name"], result["added"])

    def test_refresh_rotates_accessories_via_prompt_and_keeps_base(self):
        _, m = self.rebuild(always=rebuilt())
        system = m.call_args[0][0][0]["content"]
        self.assertIn("РОТАЦИЯ", system)
        self.assertIn("30–40%", system)
        self.assertIn("БАЗА ОСТАЁТСЯ", system)
        self.assertIn("2 классических + 2 сумо", system)
        self.assertIn("2 подхода жима штанги + 2 подхода жима гантелей", system)

    def test_excluded_exercise_triggers_retry_and_never_survives(self):
        db.add_exclusions(UID, [{"exercise_id": "face_pull_cable", "exercise_name": "Тяга к лицу", "reason": "плечо", "expires_on": None}])
        bad = copy.deepcopy(BALANCED_DAYS)
        bad[0]["exercises"].append(_ex("face_pull_cable"))
        result, m = self.rebuild(rebuilt(bad), rebuilt())
        self.assertEqual(m.call_count, 2)
        self.assertNotIn("face_pull_cable", [e["exercise_id"] for e in self.exercises(result["program"])])
        self.assertIn("ИСКЛЮЧЁННЫЕ УПРАЖНЕНИЯ", m.call_args_list[0][0][0][0]["content"])
        # модель упорствует — код всё равно убирает исключённое
        result, _ = self.rebuild(always=rebuilt(bad))
        self.assertNotIn("face_pull_cable", [e["exercise_id"] for e in self.exercises(result["program"])])

    def test_library_for_model_hides_excluded(self):
        full = exercises_db.format_library_summary_for_prompt(ALL_EQUIPMENT)
        cut = exercises_db.format_library_summary_for_prompt(ALL_EQUIPMENT, exclude_ids={"face_pull_cable"})
        self.assertIn("face_pull_cable", full)
        self.assertNotIn("face_pull_cable", cut)

    def test_wrong_number_of_days_is_an_error_not_a_silent_change(self):
        two = copy.deepcopy(BALANCED_DAYS)[:2]
        with self.assertRaises(ValueError):
            self.rebuild(always=rebuilt(two))


class RollbackTest(LifecycleCase):
    def test_rollback_restores_previous_version_and_keeps_new_weights(self):
        old = self.prog()
        self.say("Условия: хочу сушку", MON, change(goal="fat_loss"))
        self.say("да", MON, rebuilt())
        new = self.prog()
        self.assertEqual(new["parent_program_id"], old["id"])
        with db.get_connection() as conn:       # после обновления жим вырос
            conn.execute("UPDATE program_exercises SET target_weight = 67.5 WHERE program_id = ? AND exercise_id = 'bench_press_barbell'",
                         (new["id"],))

        texts, _, _ = self.say("/rollback", MON)
        self.assertIn("/rollback да", texts[-1])
        self.assertEqual(self.prog()["id"], new["id"])               # без подтверждения ничего не меняется

        self.files.clear()
        self.say("/rollback да", MON)
        self.assertEqual(self.prog()["id"], old["id"])
        self.assertTrue(all(e["target_weight"] == 67.5 for e in self.exercises(ex_id="bench_press_barbell")))
        self.assertEqual(len(self.files), 1)
        texts, _, _ = self.say("/rollback да", MON)
        self.assertIn("Откатывать нечего", texts[-1])

    def test_new_version_continues_the_training_cycle(self):
        db.apply_report(UID, self.prog()["id"], "2026-10-09", "День 1", "жим 60", "ок", {}, {})
        self.say("Условия: хочу сушку", MON, change(goal="fat_loss"))
        self.say("да", MON, rebuilt())
        new = self.prog()
        self.assertEqual(coach.expected_day_name(new, db.get_cycle_log(UID, new)), "День 2")


class ExclusionsAndAdjustTest(LifecycleCase):
    def swapped_days(self):
        days = copy.deepcopy(BALANCED_DAYS)
        days[0]["exercises"][3] = _ex("lateral_raises_cable")
        return days

    def test_adjust_remembers_exclusion_lists_it_and_include_returns_it(self):
        result = {"status": "applied", "message": "Заменил махи.", "overview": "о", "days": self.swapped_days(),
                  "exclude": [{"exercise_id": "lateral_raises_dumbbells", "exercise_name": "x", "reason": "болит плечо", "weeks": 8}]}
        texts, _, _ = self.say("Правка: убери махи гантелями, болит плечо", MON, result)
        self.assertIn("Запомнил", texts[-1])
        items = db.get_exclusions(UID, "2026-10-12")
        self.assertEqual([(i["exercise_id"], i["expires_on"]) for i in items], [("lateral_raises_dumbbells", "2026-12-07")])
        texts, _, _ = self.say("/exclusions", MON)
        self.assertIn("болит плечо", texts[-1])
        self.assertIn("до 2026-12-07", texts[-1])
        self.say("/include 1", MON)
        self.assertEqual(db.get_exclusions(UID, "2026-10-12"), [])

    def test_expired_exclusion_stops_applying(self):
        db.add_exclusions(UID, [{"exercise_id": "face_pull_cable", "exercise_name": "Тяга к лицу", "reason": "", "expires_on": "2026-01-01"}])
        self.assertEqual(db.get_exclusions(UID, "2026-10-12"), [])

    def test_adjust_cannot_bring_an_excluded_exercise_back(self):
        db.add_exclusions(UID, [{"exercise_id": "lateral_raises_dumbbells", "exercise_name": "Махи", "reason": "", "expires_on": None}])
        result = {"status": "applied", "message": "ок", "overview": "о", "days": copy.deepcopy(BALANCED_DAYS)}
        self.say("Правка: добавь что-нибудь на плечи", MON, result)
        self.assertEqual(self.exercises(ex_id="lateral_raises_dumbbells"), [])

    def test_adjust_that_breaks_balance_is_declined_after_one_retry(self):
        legs = {"back_squat", "leg_press", "romanian_deadlift_barbell", "leg_curl_machine"}
        no_legs = [dict(d, exercises=[e for e in d["exercises"] if e["exercise_id"] not in legs]) for d in copy.deepcopy(BALANCED_DAYS)]
        before = len(self.exercises())
        result = {"status": "applied", "message": "Убрал ноги.", "overview": "о", "days": no_legs}
        texts, _, m = self.say("Правка: убери все ноги", MON, always=result)
        self.assertEqual(m.call_count, 2)
        self.assertIn("баланс", texts[-1])
        self.assertEqual(len(self.exercises()), before)

    def test_adjust_that_breaks_balance_but_is_fixed_on_retry_is_applied(self):
        legs = {"back_squat", "leg_press", "romanian_deadlift_barbell", "leg_curl_machine"}
        no_legs = [dict(d, exercises=[e for e in d["exercises"] if e["exercise_id"] not in legs]) for d in copy.deepcopy(BALANCED_DAYS)]
        first = {"status": "applied", "message": "Убрал ноги.", "overview": "о", "days": no_legs}
        second = {"status": "partial", "message": "Оставил минимум ног.", "overview": "о", "days": self.swapped_days()}
        texts, _, m = self.say("Правка: убери все ноги", MON, first, second)
        self.assertEqual(m.call_count, 2)
        self.assertIn("Оставил минимум ног.", texts[-1])
        self.assertTrue(self.exercises(ex_id="back_squat"))


# ======================================================================
# Плановое предложение обновить программу
# ======================================================================

class RefreshTest(LifecycleCase):
    TODAY = datetime.date(2026, 10, 12)
    EVENING = datetime.datetime(2026, 10, 12, 19, 5)

    def age_program(self, weeks=9, logs=14):
        created = (self.TODAY - datetime.timedelta(weeks=weeks)).isoformat() + " 10:00:00"
        with db.get_connection() as conn:
            conn.execute("UPDATE programs SET created_at = ? WHERE user_id = ?", (created, UID))
            for i in range(logs):
                conn.execute(
                    "INSERT INTO workout_logs (user_id, workout_date, day_name, user_report, coach_reply, program_id) "
                    "VALUES (?, ?, 'День 1', 'r', 'c', ?)",
                    (UID, (self.TODAY - datetime.timedelta(days=i + 1)).isoformat(), self.prog()["id"]))

    def offer(self):
        sent = []
        count = refresh.send_refresh_offers(self.EVENING, lambda uid, text, kb=None: sent.append((uid, text, kb)), "KB")
        return count, sent

    def test_too_early_or_too_few_reports_means_no_offer(self):
        self.assertIsNone(refresh.refresh_status(UID, self.TODAY))
        self.age_program(weeks=9, logs=5)
        self.assertIsNone(refresh.refresh_status(UID, self.TODAY))
        self.assertEqual(self.offer()[0], 0)

    def test_offer_explains_why_is_sent_once_and_waits_for_answer(self):
        self.age_program()
        count, sent = self.offer()
        self.assertEqual(count, 1)
        uid, text, keyboard = sent[0]
        self.assertEqual((uid, keyboard), (UID, "KB"))
        for part in ("Зачем обновлять программу", "жим штанги и жим гантелей", "классический присед и сумо", "/rollback", "9 нед."):
            self.assertIn(part, text)
        self.assertEqual(self.state(), "CONFIRM_REFRESH")
        db.set_fsm(UID, "ACTIVE", {})
        self.assertEqual(self.offer()[0], 0)                    # повторно в тот же день / ближайшие две недели — нет

    def test_ignored_offer_repeats_weekly_not_daily(self):
        self.assertEqual(refresh.REMIND_EVERY_DAYS, 7)
        self.age_program()
        days_sent = []
        for offset in range(30):                             # атлет предложения игнорирует
            now = self.EVENING + datetime.timedelta(days=offset)
            if refresh.send_refresh_offers(now, lambda uid, text, kb=None: None, "KB"):
                days_sent.append(offset)
            db.set_fsm(UID, "ACTIVE", {})
        self.assertEqual(days_sent, [0, 7, 14, 21, 28])
        self.assertIn("через неделю", refresh.offer_text(None))

    def test_athlete_in_another_dialog_is_not_interrupted(self):
        self.age_program()
        db.set_fsm(UID, "EDIT_SCHEDULE", {})
        self.assertEqual(self.offer()[0], 0)

    def test_yes_rebuilds_with_rotation_and_restarts_the_clock(self):
        self.age_program()
        self.offer()
        old_id = self.prog()["id"]
        _, _, m = self.say("Да, обновить", MON, rebuilt())
        new = self.prog()
        self.assertEqual(new["parent_program_id"], old_id)
        self.assertTrue(new["change_reason"].startswith("Плановое обновление"))
        self.assertIn("РОТАЦИЯ", m.call_args[0][0][0]["content"])
        self.assertIsNone(db.get_user_profile(UID)["refresh_next_offer"])
        self.assertIsNone(refresh.refresh_status(UID, self.TODAY))     # новая версия — отсчёт заново
        self.assertEqual(self.state(), "ACTIVE")

    def test_later_and_no_postpone_the_offer_without_rebuilding(self):
        for answer, days in (("Позже", refresh.SNOOZE_LATER_DAYS), ("Нет", refresh.SNOOZE_DECLINED_DAYS)):
            self.age_program()
            db.set_fsm(UID, "CONFIRM_REFRESH", {"_ts": MON.isoformat()})
            old_id = self.prog()["id"]
            self.say(answer, MON)
            self.assertEqual(self.prog()["id"], old_id)
            self.assertEqual(self.state(), "ACTIVE")
            self.assertEqual(db.get_user_profile(UID)["refresh_next_offer"],
                             (self.TODAY + datetime.timedelta(days=days)).isoformat())

    def test_report_while_waiting_is_processed_normally(self):
        db.set_fsm(UID, "CONFIRM_REFRESH", {"_ts": MON.isoformat()})
        self.say("Жим 60 3х8", MON, ok("День 1"))
        self.assertEqual(self.state(), "ACTIVE")
        self.assertEqual(db.get_last_log(UID)["workout_date"], "2026-10-12")

    def test_refresh_command_asks_for_confirmation_first(self):
        old_id = self.prog()["id"]
        texts, _, _ = self.say("/refresh", MON)
        self.assertEqual(self.state(), "CONFIRM_REFRESH")
        self.assertIn("Зачем обновлять программу", texts[-1])
        self.assertEqual(self.prog()["id"], old_id)

    def test_bot_loop_sends_offers_at_offer_hour_once_per_day(self):
        import main
        bot = main.Bot.__new__(main.Bot)
        bot.send = lambda *a, **k: None
        hours = set()
        now = datetime.datetime(2026, 10, 12, refresh.OFFER_HOUR, 5)
        with mock.patch.object(refresh, "send_refresh_offers", return_value=2) as offers, \
                mock.patch.object(reminders, "send_evening_reminders", return_value=0), \
                mock.patch.object(reminders, "send_morning_reminders", return_value=0):
            bot._reminder_tick(now, hours)
            bot._reminder_tick(now, hours)
        offers.assert_called_once()
        self.assertEqual(offers.call_args[0][2], lifecycle.refresh_offer_keyboard())


# ======================================================================
# База данных: защита отчётов и история весов
# ======================================================================

class DbLifecycleTest(LifecycleCase):
    def test_same_date_cannot_be_reported_twice_and_backdated_report_keeps_last_date(self):
        pid = self.prog()["id"]
        self.assertTrue(db.apply_report(UID, pid, "2026-10-14", "День 1", "x", "y", {}, {}))
        self.assertFalse(db.apply_report(UID, pid, "2026-10-14", "День 1", "x", "y", {}, {}))
        self.assertTrue(db.apply_report(UID, pid, "2026-10-12", "День 2", "x", "y", {}, {}))
        self.assertFalse(db.apply_report(UID, pid, "2026-10-12", "День 2", "x", "y", {}, {}))
        with db.get_connection() as conn:
            last = conn.execute("SELECT last_submission_date FROM users WHERE user_id = ?", (UID,)).fetchone()[0]
        self.assertEqual(last, "2026-10-14")

    def test_correction_rewrites_weight_history_instead_of_duplicating_it(self):
        pid = self.prog()["id"]
        rows = {e["exercise_id"]: e["id"] for e in self.exercises()}
        bench = rows["bench_press_barbell"]
        db.apply_report(UID, pid, "2026-10-12", "День 1", "x", "y", {bench: 62.5}, {bench: 60.0}, day_weights={bench: 62.5})
        log_id = db.get_last_log(UID)["id"]
        db.apply_report(UID, pid, "2026-10-12", "День 1", "x2", "y2", {bench: 65.0}, {bench: 60.0},
                        replace_log_id=log_id, day_weights={bench: 65.0})
        history = db.get_weight_history(UID)["bench_press_barbell"]
        self.assertEqual([p["weight"] for p in history], [65.0])


if __name__ == "__main__":
    unittest.main()
