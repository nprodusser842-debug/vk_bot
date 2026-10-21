"""
Тесты бота. Запуск из корня проекта:  python -m unittest discover -s tests -v
Сеть и ключи не нужны: VK и DeepSeek подменяются заглушками.
"""

import datetime
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _install_vk_stub_if_missing():
    """Если библиотека vk_api не установлена, подставляем минимальную заглушку (для тестов)."""
    try:
        import vk_api.keyboard  # noqa: F401
        import vk_api.longpoll  # noqa: F401
        return
    except ImportError:
        pass

    class VkKeyboardColor:
        PRIMARY, SECONDARY, POSITIVE, NEGATIVE = "primary", "secondary", "positive", "negative"

    class VkKeyboard:
        def __init__(self, one_time=False):
            self.rows = [[]]

        def add_line(self):
            self.rows.append([])

        def add_button(self, label, color=None):
            self.rows[-1].append(label)

        def get_keyboard(self):
            return str(self.rows)

    vk_api = types.ModuleType("vk_api")
    vk_api.VkApi = object
    class ApiError(Exception):
        def __init__(self, vk, method, values, raw, error):
            super().__init__(error.get("error_msg", ""))
            self.code = error.get("error_code")

    vk_api.exceptions = types.SimpleNamespace(ApiError=ApiError)
    keyboard = types.ModuleType("vk_api.keyboard")
    keyboard.VkKeyboard, keyboard.VkKeyboardColor = VkKeyboard, VkKeyboardColor
    longpoll = types.ModuleType("vk_api.longpoll")
    longpoll.VkLongPoll, longpoll.VkEventType = object, types.SimpleNamespace(MESSAGE_NEW=1)
    utils = types.ModuleType("vk_api.utils")
    utils.get_random_id = lambda: 1
    sys.modules.update({"vk_api": vk_api, "vk_api.keyboard": keyboard, "vk_api.longpoll": longpoll, "vk_api.utils": utils})


_install_vk_stub_if_missing()

from core import balance, coach, exercises_db, generator, llm, reminders, weights  # noqa: E402
from db import database as db  # noqa: E402
from handlers import onboarding, router  # noqa: E402

NOW = datetime.datetime(2026, 10, 12, 10, 0)  # понедельник
DAY2 = datetime.datetime(2026, 10, 13, 10, 0)

PROGRAM = {
    "title": "Тест",
    "days": [
        {"day_name": "День 1", "exercises": [
            {"exercise_id": "bench_press_barbell", "exercise_name": "Жим лёжа", "sets": 3, "reps": "8", "target_weight": 80.0, "rir": 2, "rest_seconds": 120},
            {"exercise_id": None, "exercise_name": "Подтягивания", "sets": 3, "reps": "8", "target_weight": 0.0, "rir": 2, "rest_seconds": 90},
        ]},
        {"day_name": "День 2", "exercises": [
            {"exercise_id": None, "exercise_name": "Присед", "sets": 3, "reps": "5", "target_weight": 100.0, "rir": 2, "rest_seconds": 180},
            {"exercise_id": "bench_press_barbell", "exercise_name": "Жим лёжа", "sets": 3, "reps": "10", "target_weight": 75.0, "rir": 2, "rest_seconds": 120},
        ]},
    ],
}


class DbTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        patcher = mock.patch.object(db, "DB_FILE", os.path.join(self.tmp.name, "test.db"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)
        db.init_db()
        router._usage.clear()
        router._rate_hits.clear()
        router._rate_warned.clear()

    def make_user_with_program(self, uid=1, **profile):
        db.get_or_create_user(uid)
        db.finish_onboarding(uid, {"goal": "hypertrophy", "age": 30, "height": 180, "weight": 80, "sex": "male", **profile},
                             ["bodyweight", "barbell"])
        db.save_program(uid, PROGRAM["title"], "custom", PROGRAM["days"])


class ParsersTest(unittest.TestCase):
    def test_stats(self):
        self.assertEqual(onboarding.parse_stats("Мужской, 27 лет, 182 см, 84 кг"),
                         {"age": 27, "height": 182.0, "weight": 84.0, "sex": "male"})
        self.assertEqual(onboarding.parse_stats("женский 25 лет 165,5 см 58 кг")["height"], 165.5)
        self.assertIsNone(onboarding.parse_stats("привет"))
        self.assertIsNone(onboarding.parse_stats("мужской, 5 лет, 182 см, 84 кг"))

    def test_equipment(self):
        self.assertEqual(onboarding.parse_equipment("нет"), set())
        self.assertEqual(onboarding.parse_equipment("все"), onboarding.ALL_EQUIPMENT_TAGS)
        self.assertNotIn("dip_bars", onboarding.parse_equipment("Все, кроме 7, 9"))
        self.assertEqual(onboarding.parse_equipment("1-3"), {"barbell", "squat_rack", "flat_bench"})
        self.assertIsNone(onboarding.parse_equipment("не знаю"))

    def test_goal(self):
        self.assertEqual(onboarding.parse_goal("Набор массы (гипертрофия)"), "hypertrophy")
        self.assertEqual(onboarding.parse_goal("Сила (пауэрлифтинг)"), "strength")
        self.assertEqual(onboarding.parse_goal("Сброс веса / Рельеф"), "fat_loss")
        self.assertEqual(onboarding.parse_goal("Поддержание формы / ОФП"), "recomp")
        self.assertIsNone(onboarding.parse_goal("абракадабра"))

    def test_experience(self):
        self.assertEqual(onboarding.parse_experience("Новичок (до 6 месяцев)"), "beginner")
        self.assertEqual(onboarding.parse_experience("Средний (от 6 месяцев до 2 лет)"), "intermediate")
        self.assertEqual(onboarding.parse_experience("Опытный (больше 2 лет)"), "advanced")
        self.assertEqual(onboarding.parse_experience("я начинающий"), "beginner")
        self.assertIsNone(onboarding.parse_experience("не знаю"))

    def test_all_keyboards_build(self):
        for state in (
            "STEP_GOAL", "STEP_EXPERIENCE", "STEP_INJURIES", "STEP_LOCATION",
            "STEP_SCHEDULE", "EDIT_SCHEDULE", "STEP_WEIGHTS_RANGE", "STEP_SPLIT", "STEP_PROGRAM_CHOICE",
        ):
            self.assertTrue(onboarding.get_step_keyboard(state, {}))

    def test_frequency(self):
        self.assertEqual(onboarding.parse_frequency("3 дня в неделю"), 3)
        self.assertEqual(onboarding.parse_frequency("пять раз в неделю"), 5)
        self.assertIsNone(onboarding.parse_frequency("не знаю"))

    def test_duration(self):
        self.assertEqual(onboarding.parse_duration("60"), 60)
        self.assertEqual(onboarding.parse_duration("45-60 минут"), 52)
        self.assertEqual(onboarding.parse_duration("1.5 часа"), 90)
        self.assertIsNone(onboarding.parse_duration("не знаю"))
        self.assertIsNone(onboarding.parse_duration("5"))  # меньше 15 минут — нереалистично

    def test_schedule(self):
        parse = onboarding.parse_schedule
        self.assertEqual(parse("Пн 60, Ср 45, Пт 90"), {"days": [0, 2, 4], "minutes_by_day": {0: 60, 2: 45, 4: 90}})
        # запятые не обязательны, время берётся из куска после каждого дня
        self.assertEqual(parse("пн 60 ср 45 пт 90")["minutes_by_day"], {0: 60, 2: 45, 4: 90})
        # одно время на все дни, названное в конце или в начале
        self.assertEqual(parse("Пн, Ср, Пт по 60 минут")["minutes_by_day"], {0: 60, 2: 60, 4: 60})
        self.assertEqual(parse("по 45 минут: вт, чт")["minutes_by_day"], {1: 45, 3: 45})
        self.assertEqual(parse("Пн 90, Ср, Пт по 45")["minutes_by_day"], {0: 90, 2: 45, 4: 45})
        self.assertEqual(parse("Пн-Пт — 45 мин")["days"], [0, 1, 2, 3, 4])
        self.assertEqual(parse("в среду и субботу")["days"], [2, 5])
        self.assertEqual(parse("Пн, Ср")["minutes_by_day"], {0: 60, 2: 60})  # время не названо -> 60
        # только количество: цифры «дней» не должны смешиваться с минутами
        self.assertEqual(parse("3 дня в неделю, 60 минут"), {"days": [0, 2, 4], "minutes_by_day": {0: 60, 2: 60, 4: 60}})
        self.assertEqual(parse("5 дней в неделю по 45")["minutes_by_day"][0], 45)
        self.assertIsNone(parse("привет"))
        self.assertIsNone(parse("60"))

    def test_weights_range(self):
        parse = onboarding.parse_weights_range
        self.assertEqual(parse("Гантели 4-32 кг, шаг 2, блины от 1,25 кг"),
                         {"dumbbell_min": 4.0, "dumbbell_max": 32.0, "dumbbell_step": 2.0, "plate_min_kg": 1.25})
        self.assertEqual(parse("гантели от 2 до 40")["dumbbell_max"], 40.0)
        self.assertEqual(parse("Стандартный набор ✅"), {})
        self.assertEqual(parse("не знаю"), {})
        self.assertIsNone(parse("что-то непонятное"))
        # спрашивали про один снаряд — ключевое слово не нужно
        self.assertEqual(parse("2.5-30 шаг 2.5", need_dumbbells=True, need_barbell=False)["dumbbell_step"], 2.5)
        self.assertEqual(parse("1.25", need_dumbbells=False, need_barbell=True), {"plate_min_kg": 1.25})

    def test_split(self):
        self.assertEqual(onboarding.parse_split("Фулбоди (все группы мышц за тренировку)"), "full_body")
        self.assertEqual(onboarding.parse_split("Push/Pull/Legs (жим/тяга/ноги)"), "ppl")
        self.assertEqual(onboarding.parse_split("Верх/Низ"), "upper_lower")
        self.assertEqual(onboarding.parse_split("Классический сплит по группам мышц"), "bro_split")
        self.assertIsNone(onboarding.parse_split("не знаю"))

    def test_base_lifts(self):
        lifts = onboarding.parse_base_lifts("Жим 80, присед 100, становая 120, подтягивания 10")
        self.assertEqual(lifts["bench_press"], 80.0)
        self.assertEqual(lifts["squat"], 100.0)
        self.assertEqual(lifts["deadlift"], 120.0)
        self.assertEqual(lifts["pullups"], 10.0)
        self.assertNotIn("overhead_press", lifts)
        overhead = onboarding.parse_base_lifts("Жим стоя 50, жим лежа 80")
        self.assertEqual(overhead["overhead_press"], 50.0)
        self.assertEqual(overhead["bench_press"], 80.0)
        self.assertTrue(onboarding.is_base_lifts_skip("Не знаю"))
        self.assertFalse(onboarding.is_base_lifts_skip("Жим 80"))


class NormalizeProgramTest(unittest.TestCase):
    def test_messy_model_output(self):
        raw = {"title": "  ", "days": [
            {"day_name": "A", "exercises": [
                {"exercise_name": "Присед", "sets": "3-4", "reps": 8, "target_weight": "Свой вес", "rir": "1", "rest_seconds": 9999},
                {"exercise_name": ""},
                "мусор",
            ]},
            {"day_name": "A", "exercises": [{"exercise_name": "Тяга", "target_weight": "82,5 кг"}]},
        ]}
        prog = generator.normalize_program(raw)
        self.assertEqual(prog["title"], "Моя программа")
        ex = prog["days"][0]["exercises"][0]
        self.assertEqual((ex["sets"], ex["reps"], ex["target_weight"], ex["rir"], ex["rest_seconds"]), (3, "8", 0.0, 1, 600))
        self.assertEqual(prog["days"][1]["day_name"], "A (2)")
        self.assertEqual(prog["days"][1]["exercises"][0]["target_weight"], 82.5)

    def test_rejects_empty(self):
        for bad in (None, {}, {"days": []}, {"days": [{"day_name": "A", "exercises": []}]}):
            with self.assertRaises(ValueError):
                generator.normalize_program(bad)


class LlmJsonTest(unittest.TestCase):
    def test_extract_json(self):
        self.assertEqual(llm.extract_json('```json\n{"a": 1}\n```'), {"a": 1})
        self.assertEqual(llm.extract_json('Вот ответ: {"a": 1} Спасибо'), {"a": 1})
        for bad in ("", "нет json", "[1, 2]", "{broken"):
            with self.assertRaises(llm.LLMError):
                llm.extract_json(bad)


class CoachTest(DbTestCase):
    def report(self, text, result, now=NOW, uid=1):
        with mock.patch.object(llm, "chat_json", return_value=result) as m:
            reply = coach.process_workout_report(uid, text, now)
        return reply, m

    def weights(self, uid=1):
        prog = db.get_active_program(uid)
        return {(d["day_name"], e["exercise_name"]): e["target_weight"] for d in prog["days"] for e in d["exercises"]}

    def ok(self, day, updates, message="Молодец!"):
        return {"status": "ok", "day_name": day, "message": message, "updates": updates}

    def test_no_program(self):
        db.get_or_create_user(5)
        self.assertEqual(coach.process_workout_report(5, "жим 80", NOW), coach.NO_PROGRAM_TEXT)

    def test_ok_updates_and_spreads_shared_exercise(self):
        self.make_user_with_program()
        reply, _ = self.report("жим 80 3х8, подтягивания 8", self.ok("День 1", [
            {"exercise_name": "Жим лёжа", "new_weight": 82.5}, {"exercise_name": "Подтягивания", "new_weight": 0}]))
        w = self.weights()
        self.assertEqual(w[("День 1", "Жим лёжа")], 82.5)
        self.assertEqual(w[("День 2", "Жим лёжа")], 82.5)   # сквозной вес в другом дне
        self.assertEqual(w[("День 2", "Присед")], 100.0)
        self.assertIn("План на следующую тренировку — День 2", reply)
        self.assertIn("Присед | 100 кг", reply)
        self.assertIn("Жим лёжа | 82.5 кг", reply)

    def test_weight_jump_is_capped_and_zero_is_ignored(self):
        self.make_user_with_program(training_exp="intermediate")   # у новичка прибавка мягче (см. test_progression)
        self.report("жим", self.ok("День 1", [{"exercise_name": "Жим лёжа", "new_weight": 200}]))
        self.assertEqual(self.weights()[("День 1", "Жим лёжа")], 85.0)

        db.get_or_create_user(2)
        self.make_user_with_program(2)
        self.report("жим", self.ok("День 1", [{"exercise_name": "Жим лёжа", "new_weight": 0}]), uid=2)
        self.assertEqual(self.weights(2)[("День 1", "Жим лёжа")], 80.0)

    def test_garbage_updates_do_not_crash(self):
        self.make_user_with_program()
        reply, _ = self.report("жим", self.ok("День 1", [
            "строка", {"exercise_name": "Неизвестное", "new_weight": 10}, {"exercise_name": "Жим лёжа", "new_weight": "много"},
            {"exercise_name": "Жим лёжа", "new_weight": True}]))
        self.assertEqual(self.weights()[("День 1", "Жим лёжа")], 80.0)
        self.assertIn("План на следующую", reply)

    def test_second_report_same_day_is_rejected_without_llm(self):
        self.make_user_with_program()
        self.report("жим", self.ok("День 1", []))
        reply, m = self.report("ещё раз", self.ok("День 1", []))
        self.assertIn("уже принят", reply)
        m.assert_not_called()

    def test_day_cycle(self):
        self.make_user_with_program()
        self.report("жим", self.ok("День 1", []))
        _, m = self.report("присед", self.ok("День 2", []), now=DAY2)
        self.assertIn("[ОЖИДАЕМЫЙ ДЕНЬ]\nДень 2", m.call_args[0][0][1]["content"])

    def test_incomplete_and_need_day_save_nothing(self):
        self.make_user_with_program()
        reply, _ = self.report("жим", {"status": "incomplete", "message": "⚠️ Не хватает: Подтягивания", "updates": []})
        self.assertIn("Не хватает", reply)
        self.assertIsNone(db.get_last_log(1))
        reply, _ = self.report("всё", {"status": "need_day", "message": "За какой день?"})
        self.assertEqual(reply, "За какой день?")
        self.assertFalse(db.has_submitted_on(1, "2026-10-12"))

    def test_skipped_is_not_logged_but_moves_the_cycle_on(self):
        self.make_user_with_program()
        reply, _ = self.report("заболел, пропустил", {"status": "skipped", "message": "Выздоравливай!", "updates": []})
        self.assertIn("Выздоравливай", reply)
        self.assertIn("План на следующую тренировку — День 2", reply)   # пропущенный День 1 пройден, дальше День 2
        self.assertIsNone(db.get_last_log(1))                           # отчёта нет, веса не трогались

    def test_llm_failure_and_bad_status(self):
        self.make_user_with_program()
        with mock.patch.object(llm, "chat_json", side_effect=llm.LLMError("boom")):
            self.assertEqual(coach.process_workout_report(1, "жим 80", NOW), coach.LLM_FAIL_TEXT)
        reply, _ = self.report("жим", {"status": "???"})
        self.assertEqual(reply, coach.LLM_FAIL_TEXT)
        reply, _ = self.report("жим", self.ok("Несуществующий день", []))
        self.assertIn("Не смог понять", reply)
        self.assertIsNone(db.get_last_log(1))

    def test_correction_restores_weights_and_recalculates(self):
        self.make_user_with_program()
        self.report("жим 80", self.ok("День 1", [{"exercise_name": "Жим лёжа", "new_weight": 82.5}]))
        self.assertEqual(self.weights()[("День 1", "Жим лёжа")], 82.5)
        reply, m = self.report("Исправление: жим был 77.5, отказ", self.ok("День 1", [{"exercise_name": "Жим лёжа", "new_weight": 80}]))
        content = m.call_args[0][0][1]["content"]
        self.assertIn("[ПРИНЯТЫЙ РАНЕЕ ОТЧЁТ]", content)
        self.assertIn("Жим лёжа: вес 80 кг", content)  # веса показаны ДО исходного отчёта
        self.assertEqual(self.weights()[("День 1", "Жим лёжа")], 80.0)
        self.assertEqual(len(db.get_recent_logs(1, limit=10)), 1)  # запись перезаписана, а не добавлена

    def test_correction_without_reports(self):
        self.make_user_with_program()
        self.assertIn("нечего", coach.process_workout_report(1, "Исправление: жим 80", NOW))

    def test_long_and_empty_reports(self):
        self.make_user_with_program()
        self.assertIn("слишком длинный", coach.process_workout_report(1, "я" * 4000, NOW))
        self.assertIn("Пришли отчёт", coach.process_workout_report(1, "   ", NOW))

    def test_unset_weight_label(self):
        ex = {"exercise_id": "bench_press_barbell", "exercise_name": "Жим", "sets": 3, "reps": "8", "target_weight": 0, "rir": 2, "rest_seconds": 120}
        self.assertIn("вес подбери сам", coach.fmt_exercise_line(ex))
        self.assertIn("свой вес", coach.fmt_exercise_line({**ex, "exercise_id": None}))
        self.assertIn("120 с" if False else "2 мин", coach.fmt_exercise_line(ex))


class WeightsTest(DbTestCase):
    DUMBBELL = {"dumbbell_min": 4.0, "dumbbell_max": 32.0, "dumbbell_step": 2.0}
    BARBELL = {"plate_min_kg": 2.5}  # шаг штанги 5 кг (блины с двух сторон)

    def test_snap(self):
        self.assertEqual(weights.snap_weight(17, "dumbbell", self.DUMBBELL), 16)  # нет 17 — ближайший ряд
        self.assertEqual(weights.snap_weight(50, "dumbbell", self.DUMBBELL), 32)   # выше максимума нельзя
        self.assertEqual(weights.snap_weight(82.5, "barbell", {"plate_min_kg": 1.25}), 82.5)
        self.assertEqual(weights.snap_weight(82.5, "barbell", self.BARBELL), 80)   # 20 + k*5
        self.assertEqual(weights.snap_weight(82.5, "barbell", {}), 82.5)           # нет данных — как есть
        self.assertEqual(weights.snap_weight(0, "dumbbell", self.DUMBBELL), 0)

    def test_progression_never_stalls_on_coarse_step_and_stops_at_max(self):
        bar = {"exercise_id": "bench_press_barbell", "exercise_name": "Жим"}
        db_ex = {"exercise_id": "bench_press_dumbbells", "exercise_name": "Жим гантелей"}
        # +2.5 кг при шаге 5 кг: вес должен вырасти до следующего реального, а не «застрять»
        self.assertEqual(weights.fit_progression(bar, 82.5, 80, self.BARBELL), 85)
        self.assertEqual(weights.fit_progression(db_ex, 30.5, 28, self.DUMBBELL), 30)
        # упёрлись в самые тяжёлые гантели — вес не растёт
        self.assertEqual(weights.fit_progression(db_ex, 34, 32, self.DUMBBELL), 32)
        # упражнение без снаряда (подтягивания) не трогаем
        self.assertEqual(weights.fit_progression({"exercise_id": None, "exercise_name": "Подтягивания"}, 7.5, 5, self.DUMBBELL), 7.5)
        # названия из своей программы атлета определяются по тексту
        self.assertEqual(weights.exercise_kind({"exercise_id": None, "exercise_name": "Сгибания гантелей"}), "dumbbell")

    def test_generated_program_is_snapped(self):
        raw = {"title": "P", "days": [{"day_name": "Д1", "exercises": [
            {"exercise_id": "bench_press_dumbbells", "exercise_name": "Жим гантелей лёжа на скамье", "sets": 3, "reps": "8", "target_weight": 27, "rir": 2, "rest_seconds": 90},
            {"exercise_id": "bench_press_barbell", "exercise_name": "Жим штанги лёжа на горизонтальной скамье", "sets": 3, "reps": "8", "target_weight": 62, "rir": 2, "rest_seconds": 90},
        ]}]}
        prog = generator.normalize_program(raw, {**self.DUMBBELL, **self.BARBELL})
        self.assertEqual([e["target_weight"] for e in prog["days"][0]["exercises"]], [28.0, 60.0])
        self.assertEqual(generator.normalize_program(raw)["days"][0]["exercises"][0]["target_weight"], 27.0)

    def test_coach_fits_model_weights_to_athlete_equipment(self):
        db.get_or_create_user(40)
        db.finish_onboarding(40, {"goal": "hypertrophy", "weights_range": self.DUMBBELL}, ["bodyweight", "dumbbells"])
        days = [{"day_name": "День 1", "exercises": [
            {"exercise_id": "bench_press_dumbbells", "exercise_name": "Жим гантелей", "sets": 3, "reps": "8", "target_weight": 30.0, "rir": 2, "rest_seconds": 90},
        ]}]
        db.save_program(40, "Д", "custom", days)
        result = {"status": "ok", "day_name": "День 1", "message": "ок", "updates": [{"exercise_name": "Жим гантелей", "new_weight": 34}]}
        with mock.patch.object(llm, "chat_json", return_value=result) as m:
            reply = coach.process_workout_report(40, "жим 30 3х8", NOW)
        self.assertIn("32 кг", reply)  # 34 кг гантелей у атлета нет — максимум 32
        self.assertNotIn("34 кг", reply)
        self.assertIn("[ДОСТУПНЫЕ ВЕСА]", m.call_args[0][0][1]["content"])  # модель знает ограничение

    def test_generation_prompt_mentions_schedule_and_weights(self):
        from core import prompt
        profile = {"training_exp": "intermediate", "training_days": [0, 2, 4], "session_minutes_by_day": {0: 90, 2: 60, 4: 45},
                   "weights_range": {**self.DUMBBELL, **self.BARBELL}}
        text = prompt.build_generation_prompt(profile, ["dumbbells", "barbell"], "—")
        self.assertIn("День 1 программы ↔ Пн, ~90 мин", text)
        self.assertIn("День 3 программы ↔ Пт, ~45 мин", text)
        self.assertIn("4–32 кг", text)
        self.assertIn("2.5 кг", text)


class RemindersTest(DbTestCase):
    MON, SUN = datetime.datetime(2026, 10, 12, 8, 0), datetime.datetime(2026, 10, 11, 20, 0)  # тренировки: Пн, Ср, Пт

    def make(self, uid=50, days=(0, 2, 4)):
        db.get_or_create_user(uid)
        db.finish_onboarding(uid, {"goal": "hypertrophy", "training_days": list(days), "days_per_week": len(days),
                                   "session_minutes": 60, "session_minutes_by_day": {0: 90, 2: 60, 4: 45}}, ["bodyweight"])
        db.save_program(uid, PROGRAM["title"], "custom", PROGRAM["days"])

    def run_kind(self, fn, when):
        sent = []
        count = fn(when, lambda uid, text: sent.append((uid, text)))
        return count, sent

    def test_morning_and_evening(self):
        self.make()
        count, sent = self.run_kind(reminders.send_morning_reminders, self.MON)
        self.assertEqual(count, 1)
        self.assertIn("Сегодня тренировка: День 1, около 90 мин", sent[0][1])
        count, sent = self.run_kind(reminders.send_evening_reminders, self.SUN)  # накануне понедельника
        self.assertEqual(count, 1)
        self.assertIn("Завтра тренировка: День 1, около 90 мин", sent[0][1])

    def test_only_on_training_days_and_no_duplicates(self):
        self.make()
        tue_morning = datetime.datetime(2026, 10, 13, 8, 0)
        self.assertEqual(self.run_kind(reminders.send_morning_reminders, tue_morning)[0], 0)  # вторник — не тренировочный
        self.assertEqual(self.run_kind(reminders.send_morning_reminders, self.MON)[0], 1)
        self.assertEqual(self.run_kind(reminders.send_morning_reminders, self.MON)[0], 0)     # повторная проверка в тот же день
        # вечер вторника: завтра среда — тренировка
        self.assertEqual(self.run_kind(reminders.send_evening_reminders, datetime.datetime(2026, 10, 13, 20, 0))[0], 1)

    def test_morning_skipped_if_already_reported_and_evening_does_not_guess_day(self):
        self.make()
        with db.get_connection() as conn:
            conn.execute("UPDATE users SET last_submission_date = '2026-10-12' WHERE user_id = 50")
        self.assertEqual(self.run_kind(reminders.send_morning_reminders, self.MON)[0], 0)
        # вечер понедельника без отчёта за сегодня, сегодня и завтра тренировки (Пн, Вт) -> без названия дня
        self.make(51, days=(0, 1))
        _, sent = self.run_kind(reminders.send_evening_reminders, datetime.datetime(2026, 10, 12, 20, 0))
        text = next(t for uid, t in sent if uid == 51)
        self.assertNotIn("День", text)

    def test_reminders_off_and_no_schedule_and_no_program(self):
        self.make(52)
        self.make(53)
        db.set_reminders_enabled(53, False)
        db.get_or_create_user(54)
        db.finish_onboarding(54, {"goal": "recomp"}, ["bodyweight"])  # старый профиль без расписания
        db.save_program(54, "x", "custom", PROGRAM["days"])
        db.get_or_create_user(55)
        db.finish_onboarding(55, {"goal": "recomp", "training_days": [0]}, ["bodyweight"])  # расписание есть, программы нет
        _, sent = self.run_kind(reminders.send_morning_reminders, self.MON)
        self.assertEqual([uid for uid, _ in sent], [52])

    def test_commands_schedule_and_reminders(self):
        self.make(56)
        sent = []
        send = lambda t, k=None: sent.append(t)
        router.handle_message(56, "/reminders_off", NOW, send)
        self.assertFalse(db.get_user_profile(56)["reminders_enabled"])
        router.handle_message(56, "/reminders_on", NOW, send)
        self.assertTrue(db.get_user_profile(56)["reminders_enabled"])
        router.handle_message(56, "/schedule", NOW, send)
        self.assertEqual(db.get_or_create_user(56)["fsm_state"], "EDIT_SCHEDULE")
        router.handle_message(56, "ерунда", NOW, send)                    # не поняли — остаёмся в шаге
        self.assertEqual(db.get_or_create_user(56)["fsm_state"], "EDIT_SCHEDULE")
        router.handle_message(56, "Вт 60, Чт 75", NOW, send)
        user, profile = db.get_or_create_user(56), db.get_user_profile(56)
        self.assertEqual(user["fsm_state"], "ACTIVE")
        self.assertEqual(profile["training_days"], [1, 3])
        self.assertEqual(profile["session_minutes_by_day"], {1: 60, 3: 75})
        self.assertIn("/generate да", sent[-1])  # было 3 дня, стало 2 — предлагаем пересобрать программу
        router.handle_message(56, "/schedule", NOW, send)
        router.handle_message(56, "отмена", NOW, send)
        self.assertEqual(db.get_or_create_user(56)["fsm_state"], "ACTIVE")
        self.assertEqual(db.get_user_profile(56)["training_days"], [1, 3])


class DbTest(DbTestCase):
    def test_single_active_program_and_cascade(self):
        self.make_user_with_program()
        first = db.get_active_program(1)["id"]
        second = db.save_program(1, "Новая", "ai_generated", PROGRAM["days"])
        self.assertNotEqual(first, second)
        self.assertEqual(db.get_active_program(1)["title"], "Новая")

    def test_save_program_validates(self):
        db.get_or_create_user(1)
        with self.assertRaises(ValueError):
            db.save_program(1, "x", "bad_type", PROGRAM["days"])
        with self.assertRaises(ValueError):
            db.save_program(1, "x", "custom", [{"day_name": "A", "exercises": []}])

    def test_negative_weight_rejected(self):
        self.make_user_with_program()
        with self.assertRaises(ValueError):
            db.apply_report(1, db.get_active_program(1)["id"], "2026-10-12", "День 1", "r", "a", {1: -5.0}, {})


class RouterTest(DbTestCase):
    def run_flow(self, uid, texts, llm_result=None):
        sent = []
        send = lambda text, keyboard=None: sent.append(text)
        patch = mock.patch.object(llm, "chat_json", return_value=llm_result or {"title": "AI", "days": PROGRAM["days"]})
        with patch:
            for t in texts:
                router.handle_message(uid, t, NOW, send)
        return sent

    def test_full_onboarding_to_generated_program(self):
        sent = self.run_flow(10, [
            "Привет", "Набор массы (гипертрофия)", "Мужской, 27 лет, 182 см, 84 кг", "Опытный (больше 2 лет)",
            "Жим 80, присед 100, становая 120, подтягивания 10",
            "Все суставы здоровы ✅",
            "Нет", "Тренажерный зал 🏋️", "Все",
            "Пн 90, Вт 60, Чт 60, Пт 45, Сб 60",
            "Гантели 4-32 кг, шаг 2, блины от 1.25 кг",
            "Push/Pull/Legs",
            "Составить мне с нуля 🤖",
            "Упор на спину и плечи, ноги не люблю",
        ])
        self.assertTrue(any("Программа готова" in m for m in sent))
        self.assertTrue(any("предпочтения по группам мышц" in m for m in sent))
        self.assertEqual(db.get_or_create_user(10)["fsm_state"], "ACTIVE")
        self.assertEqual(db.get_active_program(10)["source_type"], "ai_generated")
        self.assertIn("barbell", db.get_user_equipment(10))
        profile = db.get_user_profile(10)
        self.assertEqual(profile["training_exp"], "advanced")
        self.assertEqual(profile["days_per_week"], 5)
        self.assertEqual(profile["training_days"], [0, 1, 3, 4, 5])
        self.assertEqual(profile["session_minutes_by_day"], {0: 90, 1: 60, 3: 60, 4: 45, 5: 60})
        self.assertEqual(profile["weights_range"]["dumbbell_max"], 32.0)
        self.assertEqual(profile["weights_range"]["plate_min_kg"], 1.25)
        self.assertEqual(profile["split_preference"], "ppl")
        self.assertEqual(profile["base_lifts"]["bench_press"], 80.0)
        self.assertEqual(profile["muscle_focus"], ["back", "shoulders"])
        self.assertEqual(profile["muscle_skip"], ["legs"])
        self.assertEqual(profile["raw_muscle_prefs"], "Упор на спину и плечи, ноги не люблю")

    def test_custom_program_import(self):
        sent = self.run_flow(11, [
            "Привет", "Сила (пауэрлифтинг)", "27 лет 182 см 84 кг", "Новичок (до 6 месяцев)", "Все суставы здоровы ✅", "Нет",
            "Дома 🏠", "Нет", "3 дня в неделю, 60 минут", "У меня есть своя программа 📋",
            "День 1:\n- Жим штанги лёжа: 3х8 (80 кг)\n- Присед: 3х8 (90 кг)",
        ])
        self.assertTrue(any("Программа импортирована" in m for m in sent))
        self.assertEqual(db.get_active_program(11)["source_type"], "custom")
        profile = db.get_user_profile(11)
        self.assertEqual(profile["training_exp"], "beginner")
        self.assertEqual(profile["days_per_week"], 3)
        self.assertEqual(profile["training_days"], [0, 2, 4])
        self.assertEqual(profile["session_minutes"], 60)
        self.assertEqual(profile["weights_range"], {})  # инвентаря нет — вопрос про гантели/блины не задавался

    def test_generation_failure_then_text_program(self):
        self.make_user_with_program(12)
        db.save_program(12, "tmp", "custom", PROGRAM["days"])
        with db.get_connection() as conn:
            conn.execute("UPDATE programs SET is_active = 0 WHERE user_id = 12")
        with mock.patch.object(llm, "chat_json", side_effect=llm.LLMError("down")):
            sent = []
            router.handle_message(12, "/generate", NOW, lambda t, k=None: sent.append(t))
        self.assertIn(router.GENERATION_FAIL_TEXT, sent)
        sent = []
        router.handle_message(12, "привет", NOW, lambda t, k=None: sent.append(t))
        self.assertEqual(sent, [coach.NO_PROGRAM_TEXT])

    def test_generate_requires_confirmation_when_program_exists(self):
        self.make_user_with_program(13)
        sent = self.run_flow(13, ["/generate"])
        self.assertIn("/generate да", sent[0])
        self.assertEqual(db.get_active_program(13)["title"], "Тест")
        sent = self.run_flow(13, ["/generate да"])
        self.assertEqual(db.get_active_program(13)["title"], "AI")

    def test_commands(self):
        self.make_user_with_program(14)
        sent = self.run_flow(14, ["/my_program", "/help", "/что-то"])
        self.assertIn("Жим лёжа", sent[0])
        self.assertEqual(sent[1], router.HELP_TEXT)
        self.assertEqual(sent[2], router.HELP_TEXT)

    def test_reset_restarts_questionnaire(self):
        self.make_user_with_program(15)
        sent = self.run_flow(15, ["/reset"])
        self.assertIn("Анкета сброшена", sent[0])
        self.assertEqual(db.get_or_create_user(15)["fsm_state"], "STEP_GOAL")
        self.assertIsNotNone(db.get_active_program(15))  # программа не потеряна

    def test_non_report_text_does_not_call_llm(self):
        self.make_user_with_program(16)
        with mock.patch.object(llm, "chat_json") as m:
            sent = []
            router.handle_message(16, "Привет, как дела?", NOW, lambda t, k=None: sent.append(t))
        m.assert_not_called()
        self.assertEqual(sent, [router.REPORT_HINT])

    def test_report_markdown_is_cleaned(self):
        self.make_user_with_program(17)
        sent = self.run_flow(17, ["жим 80 3х8"], {"status": "ok", "day_name": "День 1", "message": "**Отлично**", "updates": []})
        self.assertNotIn("**", sent[0])

    def test_daily_llm_limit(self):
        self.make_user_with_program(18)
        with mock.patch.object(router, "MAX_LLM_CALLS_PER_DAY", 1):
            sent = self.run_flow(18, ["жим 80", "жим 85"], {"status": "need_day", "message": "?"})
        self.assertEqual(sent, ["?", router.DAILY_LIMIT_TEXT])

    def test_rate_limit(self):
        results = [router.check_rate_limit(1, now=100.0) for _ in range(router.RATE_LIMIT_MESSAGES + 2)]
        self.assertEqual(results[:router.RATE_LIMIT_MESSAGES], ["ok"] * router.RATE_LIMIT_MESSAGES)
        self.assertEqual(results[-2:], ["warn", "drop"])
        self.assertEqual(router.check_rate_limit(1, now=100.0 + router.RATE_LIMIT_WINDOW + 1), "ok")

    def test_helpers(self):
        self.assertEqual(router.clean_markdown("## Заголовок\n**жир** `код`"), "Заголовок\nжир код")
        self.assertTrue(router.looks_like_report("жим 80"))
        self.assertTrue(router.looks_like_report("Всё по плану"))
        self.assertTrue(router.looks_like_report("Пропустил тренировку"))
        self.assertFalse(router.looks_like_report("привет"))


class MainTest(DbTestCase):
    def test_split_message(self):
        import main
        long_text = "\n".join(f"строка {i}" for i in range(2000))
        parts = main.split_message(long_text, limit=1000)
        self.assertTrue(all(len(p) <= 1000 for p in parts))
        self.assertEqual("\n".join(parts).replace("\n\n", "\n"), long_text)
        self.assertEqual(main.split_message("   "), ["…"])

    def test_bot_handles_message_and_errors(self):
        import main
        bot = main.Bot.__new__(main.Bot)
        import threading
        from collections import defaultdict
        bot._user_locks, bot._user_locks_guard = defaultdict(threading.Lock), threading.Lock()
        sent = []
        bot.send = lambda uid, text, keyboard=None: sent.append((uid, text))
        bot.process(20, "Привет<br>")           # новый пользователь -> приветствие анкеты
        self.assertIn("персональный AI-тренер", sent[0][1])
        with mock.patch.object(router, "handle_message", side_effect=RuntimeError("bug")):
            bot.process(20, "x")                # исключение не должно ронять бота
        self.assertEqual(sent[-1][1], router.GENERIC_ERROR_TEXT)


    def test_parse_incoming_accepts_any_private_user(self):
        import main
        # обычные пользователи — не только владелец: отвечаем любому, кто пишет в личку сообществу
        self.assertEqual(main.parse_incoming({"from_id": 111, "peer_id": 111, "text": "Привет"}), (111, "Привет"))
        self.assertEqual(main.parse_incoming({"from_id": 222, "peer_id": 222, "text": None}), (222, ""))
        self.assertEqual(main.parse_incoming({"from_id": 333, "text": "без peer_id"}), (333, "без peer_id"))
        # а это игнорируем: беседы, сообщения от сообществ, исходящие, мусор
        self.assertIsNone(main.parse_incoming({"from_id": 111, "peer_id": 2000000001, "text": "в беседе"}))
        self.assertIsNone(main.parse_incoming({"from_id": -5, "peer_id": -5, "text": "от сообщества"}))
        self.assertIsNone(main.parse_incoming({"from_id": 111, "peer_id": 111, "out": 1, "text": "наше"}))
        self.assertIsNone(main.parse_incoming(None))

    def test_send_retries_without_keyboard_and_does_not_hide_errors(self):
        import main
        import threading

        class FakeApiError(Exception):
            def __init__(self, code):
                super().__init__(f"[{code}] fake")
                self.code = code

        bot = main.Bot.__new__(main.Bot)
        bot._send_lock = threading.Lock()
        calls = []

        class Messages:
            def send(self, **kw):
                calls.append(kw)
                if "keyboard" in kw:
                    raise FakeApiError(912)

        bot.vk = types.SimpleNamespace(messages=Messages())
        with mock.patch.object(main.vk_api.exceptions, "ApiError", FakeApiError):
            bot.send(7, "Привет", keyboard="{}")
        # клавиатуру VK отклонил (912) — текст всё равно дошёл вторым вызовом
        self.assertEqual(len(calls), 2)
        self.assertIn("keyboard", calls[0])
        self.assertNotIn("keyboard", calls[1])

        # другая ошибка (901 — нет разрешения): не падаем, логируем на уровне ERROR
        class Denied:
            def send(self, **kw):
                raise FakeApiError(901)

        bot.vk = types.SimpleNamespace(messages=Denied())
        with mock.patch.object(main.vk_api.exceptions, "ApiError", FakeApiError):
            with self.assertLogs("trainer-bot", level="ERROR") as logs:
                bot.send(7, "Привет")
        self.assertIn("901", logs.output[0])


class DocsTest(DbTestCase):
    def read_docx(self, data):
        import io
        from docx import Document
        return Document(io.BytesIO(data))

    def test_build_docx_roundtrip(self):
        from core import docs
        data = docs.build_docx("План — День 1", [("День 1", [("Жим лёжа", "82.5 кг", "3×8", "2 мин", "2")])], "Подпись")
        doc = self.read_docx(data)
        cells = [c.text for c in doc.tables[0].rows[1].cells]
        self.assertEqual(cells, ["1", "Жим лёжа", "82.5 кг", "3×8", "2 мин", "2"])
        self.assertEqual([c.text for c in doc.tables[0].rows[0].cells][1], "Упражнение")
        self.assertEqual(docs.safe_filename('День 1: "A/B"?'), "День 1 A B")
        self.assertEqual(docs.safe_filename("///"), "plan")

    def test_report_produces_plan_document(self):
        self.make_user_with_program()
        out = []
        result = {"status": "ok", "day_name": "День 1", "message": "ок", "updates": [{"exercise_name": "Жим лёжа", "new_weight": 82.5}]}
        with mock.patch.object(llm, "chat_json", return_value=result):
            coach.process_workout_report(1, "жим 80", NOW, doc_out=out)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["sections"][0][0], "День 2")
        self.assertIn("82.5 кг", [row[1] for row in out[0]["sections"][0][1]])

    def test_no_document_when_report_rejected(self):
        self.make_user_with_program()
        out = []
        with mock.patch.object(llm, "chat_json", return_value={"status": "incomplete", "message": "?", "updates": []}):
            coach.process_workout_report(1, "жим", NOW, doc_out=out)
        self.assertEqual(out, [])

    def test_router_sends_files(self):
        self.make_user_with_program(30)
        files, texts = [], []
        send, send_file = (lambda t, k=None: texts.append(t)), (lambda name, data: files.append((name, data)))
        result = {"status": "ok", "day_name": "День 1", "message": "ок", "updates": []}
        with mock.patch.object(llm, "chat_json", return_value=result):
            router.handle_message(30, "жим 80 3х8", NOW, send, send_file)
        router.handle_message(30, "/my_program", NOW, send, send_file)
        self.assertEqual([n for n, _ in files], ["День 2.docx", "Тест.docx"])
        self.assertTrue(all(d[:2] == b"PK" for _, d in files))  # .docx — это zip-архив

    def test_file_failure_does_not_break_reply(self):
        self.make_user_with_program(31)
        texts = []
        def broken(name, data):
            raise RuntimeError("VK недоступен")
        router.handle_message(31, "/my_program", NOW, lambda t, k=None: texts.append(t), broken)
        self.assertIn("Жим лёжа", texts[0])

    def test_generate_without_file_support_sends_full_text(self):
        """Без send_file программа не должна теряться — целиком уходит текстом (пункт про Word-файл)."""
        db.get_or_create_user(32)
        db.finish_onboarding(32, {"goal": "hypertrophy", "age": 25, "height": 180, "weight": 80, "sex": "male"}, ["bodyweight"])
        texts = []
        result = {"title": "AI", "days": PROGRAM["days"]}
        with mock.patch.object(llm, "chat_json", return_value=result):
            router.handle_message(32, "/generate", NOW, lambda t, k=None: texts.append(t), None)
        self.assertTrue(any("Программа готова" in t for t in texts))
        self.assertFalse(any("Жим лёжа" in t for t in texts[:1]))  # короткое подтверждение без таблицы
        self.assertTrue(any("Жим лёжа" in t for t in texts))  # но полный текст программы всё же пришёл (fallback)

    def test_generate_with_file_support_keeps_message_short(self):
        """С send_file сообщение короткое — сама программа уходит только файлом."""
        db.get_or_create_user(33)
        db.finish_onboarding(33, {"goal": "hypertrophy", "age": 25, "height": 180, "weight": 80, "sex": "male"}, ["bodyweight"])
        texts, files = [], []
        result = {"title": "AI", "days": PROGRAM["days"]}
        with mock.patch.object(llm, "chat_json", return_value=result):
            router.handle_message(
                33, "/generate", NOW,
                lambda t, k=None: texts.append(t),
                lambda name, data: files.append((name, data)),
            )
        self.assertTrue(any("Программа готова" in t for t in texts))
        self.assertFalse(any("Жим лёжа" in t for t in texts))  # текст программы в чат не прописываем
        self.assertEqual(len(files), 1)

    def test_vk_document_upload(self):
        import main
        bot = main.Bot.__new__(main.Bot)
        import threading
        bot._send_lock = threading.Lock()
        calls = {}
        class Upload:
            def document_message(self, path, title=None, peer_id=None):
                with open(path, "rb") as f:
                    calls["upload"] = (f.read(), title, peer_id)
                return {"type": "doc", "doc": {"owner_id": -5, "id": 77, "access_key": "abc"}}
        class Messages:
            def send(self, **kw):
                calls["send"] = kw
        bot.upload, bot.vk = Upload(), types.SimpleNamespace(messages=Messages())
        bot.send_document(42, "План.docx", b"PKdata")
        self.assertEqual(calls["upload"], (b"PKdata", "План.docx", 42))
        self.assertEqual(calls["send"]["attachment"], "doc-5_77_abc")

    def _bot_with_upload_error(self, error):
        import main, threading
        bot = main.Bot.__new__(main.Bot)
        bot._send_lock = threading.Lock()
        sent = []
        class Upload:
            calls = 0
            def document_message(self, path, title=None, peer_id=None):
                Upload.calls += 1
                raise error
        class Messages:
            def send(self, **kw):
                sent.append(kw)
        bot.upload, bot.vk = Upload(), types.SimpleNamespace(messages=Messages())
        return bot, sent, Upload

    def test_docs_access_denied_falls_back_and_stops_retrying(self):
        import vk_api
        err = vk_api.exceptions.ApiError(None, "docs.getMessagesUploadServer", {}, {}, {"error_code": 15, "error_msg": "Access denied"})
        bot, sent, Upload = self._bot_with_upload_error(err)
        bot.send_document(42, "План.docx", b"PK")
        self.assertTrue(bot._docs_denied)
        self.assertEqual(Upload.calls, 1)
        self.assertIn("Word-файл", sent[0]["message"])
        bot.send_document(42, "План.docx", b"PK")  # повторно к VK за загрузкой не ходим
        self.assertEqual(Upload.calls, 1)
        self.assertEqual(len(sent), 2)

    def test_network_error_on_upload_is_retried_then_reported(self):
        import requests, time
        bot, sent, Upload = self._bot_with_upload_error(requests.exceptions.ConnectionError("net"))
        with mock.patch.object(time, "sleep"):
            bot.send_document(42, "План.docx", b"PK")
        self.assertEqual(Upload.calls, 3)
        self.assertFalse(bot._docs_denied)
        self.assertIn("Word-файл", sent[0]["message"])

    def _bot_for_gif(self):
        import main, threading
        bot = main.Bot.__new__(main.Bot)
        bot._send_lock, bot._gif_cache_lock = threading.Lock(), threading.Lock()
        bot._gif_attachment_cache, bot._docs_denied = {}, False
        sent = []
        class Messages:
            def send(self, **kw):
                sent.append(kw)
        bot.vk = types.SimpleNamespace(messages=Messages())
        return bot, sent

    def test_send_gif_downloads_and_attaches_without_bare_link_in_message(self):
        import main
        bot, sent = self._bot_for_gif()
        calls = {}
        class Upload:
            def document_message(self, path, title=None, peer_id=None):
                with open(path, "rb") as f:
                    calls["upload"] = (f.read(), title, peer_id)
                return {"type": "doc", "doc": {"owner_id": -5, "id": 1, "access_key": "k"}}
        bot.upload = Upload()
        with mock.patch.object(main.requests, "get", return_value=types.SimpleNamespace(
                content=b"GIF89a...", raise_for_status=lambda: None)) as get:
            bot.send_gif(42, "https://example.com/plank.gif", "plank.gif")
        get.assert_called_once_with("https://example.com/plank.gif", timeout=20)
        self.assertEqual(calls["upload"], (b"GIF89a...", "plank.gif", 42))
        self.assertEqual(sent[0]["attachment"], "doc-5_1_k")
        self.assertEqual(sent[0]["message"], "")  # ссылки в тексте нет — она ушла вложением

    def test_send_gif_reuses_cached_attachment_without_redownloading(self):
        import main
        bot, sent = self._bot_for_gif()
        bot._gif_attachment_cache["https://example.com/plank.gif"] = "doc-5_1_k"
        with mock.patch.object(main.requests, "get") as get:
            bot.send_gif(42, "https://example.com/plank.gif", "plank.gif")
        get.assert_not_called()
        self.assertEqual(sent[0]["attachment"], "doc-5_1_k")

    def test_send_gif_falls_back_to_link_when_documents_denied(self):
        import main, vk_api
        bot, sent = self._bot_for_gif()
        err = vk_api.exceptions.ApiError(None, "docs.getMessagesUploadServer", {}, {}, {"error_code": 15, "error_msg": "Access denied"})
        class Upload:
            def document_message(self, path, title=None, peer_id=None):
                raise err
        bot.upload = Upload()
        with mock.patch.object(main.requests, "get", return_value=types.SimpleNamespace(
                content=b"x", raise_for_status=lambda: None)):
            bot.send_gif(42, "https://example.com/plank.gif", "plank.gif")
        self.assertTrue(bot._docs_denied)
        self.assertIn("https://example.com/plank.gif", sent[0]["message"])
        sent.clear()
        bot.send_gif(42, "https://example.com/other.gif", "other.gif")  # повторно к VK не ходим
        self.assertIn("https://example.com/other.gif", sent[0]["message"])


# ======================================================================
# Правки: приоритеты мышц, баланс, обзор, «Правка:», план только в файле
# ======================================================================

ALL_EQUIPMENT = ["bodyweight", *sorted(onboarding.ALL_EQUIPMENT_TAGS)]


def _ex(ex_id, sets=3, weight=0.0):
    lib = exercises_db.EXERCISES_BY_ID[ex_id]
    return {"exercise_id": ex_id, "exercise_name": lib["name"], "sets": sets, "reps": "8-12",
            "target_weight": weight, "rir": 2, "rest_seconds": 90}


BALANCED_DAYS = [
    {"day_name": "День 1", "exercises": [
        _ex("bench_press_barbell", 3, 60), _ex("barbell_row", 3, 50), _ex("back_squat", 3, 70),
        _ex("lateral_raises_dumbbells"), _ex("biceps_curl_dumbbells"), _ex("plank")]},
    {"day_name": "День 2", "exercises": [
        _ex("overhead_press_barbell", 3, 40), _ex("lat_pulldown", 3, 50), _ex("romanian_deadlift_barbell", 3, 60),
        _ex("incline_dumbbell_press"), _ex("rear_delt_dumbbell_fly"), _ex("triceps_pushdown_cable")]},
    {"day_name": "День 3", "exercises": [
        _ex("incline_barbell_press", 3, 50), _ex("seated_cable_row", 3, 50), _ex("leg_press", 3, 100),
        _ex("leg_curl_machine"), _ex("pullups"), _ex("hammer_curls_dumbbells")]},
]
NO_LEGS_DAYS = [
    {"day_name": "День 1", "exercises": [_ex("bench_press_barbell", 4), _ex("overhead_press_barbell", 4), _ex("dips_chest", 4)]},
    {"day_name": "День 2", "exercises": [_ex("incline_dumbbell_press", 4), _ex("lateral_raises_dumbbells", 4), _ex("lat_pulldown", 3)]},
]


class MusclePrefsParserTest(unittest.TestCase):
    def test_focus_and_skip(self):
        parse = onboarding.parse_muscle_prefs
        self.assertEqual(parse("Упор на спину и плечи, ноги не люблю"), {"focus": ["back", "shoulders"], "skip": ["legs"]})
        self.assertEqual(parse("упор на спину и ноги не хочу"), {"focus": ["back"], "skip": ["legs"]})
        self.assertEqual(parse("руки и пресс, но без ног"), {"focus": ["arms", "core"], "skip": ["legs"]})
        self.assertEqual(parse("бицепс бедра отстаёт"), {"focus": ["legs"], "skip": []})  # это ноги, не руки

    def test_no_preferences_and_garbage(self):
        parse = onboarding.parse_muscle_prefs
        self.assertEqual(parse(onboarding.NO_MUSCLE_PREFS_LABEL), {"focus": [], "skip": []})
        self.assertEqual(parse("не знаю"), {"focus": [], "skip": []})
        self.assertIsNone(parse("привет как дела"))

    def test_keyboard_builds(self):
        self.assertTrue(onboarding.get_step_keyboard("STEP_MUSCLE_PREFS", {}))


class MusclePrefsFlowTest(DbTestCase):
    COMMON = ["Привет", "Набор массы (гипертрофия)", "Мужской, 27 лет, 182 см, 84 кг"]

    def run_flow(self, uid, texts):
        sent = []
        with mock.patch.object(llm, "chat_json", return_value={"title": "AI", "days": BALANCED_DAYS}):
            for t in texts:
                router.handle_message(uid, t, NOW, lambda text, keyboard=None: sent.append(text))
        return sent

    def test_beginner_is_not_asked(self):
        sent = self.run_flow(40, self.COMMON + [
            "Новичок (до 6 месяцев)", "Все суставы здоровы ✅", "Нет", "Тренажерный зал 🏋️", "Нет",
            "3 дня в неделю, 60 минут", "Составить мне с нуля 🤖"])
        self.assertFalse(any("предпочтения по группам мышц" in m for m in sent))
        self.assertTrue(any("Программа готова" in m for m in sent))
        self.assertEqual(db.get_user_profile(40)["muscle_focus"], [])

    def test_intermediate_is_asked_and_can_decline(self):
        sent = self.run_flow(41, self.COMMON + [
            "Средний (от 6 месяцев до 2 лет)", "Жим 60", "Все суставы здоровы ✅", "Нет", "Тренажерный зал 🏋️", "Нет",
            "3 дня в неделю, 60 минут", "Составить мне с нуля 🤖"])
        self.assertTrue(sent[-1].startswith("💪 Есть ли предпочтения"))
        self.assertEqual(db.get_or_create_user(41)["fsm_state"], "STEP_MUSCLE_PREFS")
        self.assertIsNone(db.get_active_program(41))  # до ответа программа не генерируется
        sent = self.run_flow(41, ["непонятно что", onboarding.NO_MUSCLE_PREFS_LABEL])
        self.assertIn("Не понял", sent[0])
        self.assertTrue(any("Программа готова" in m for m in sent))
        profile = db.get_user_profile(41)
        self.assertEqual((profile["muscle_focus"], profile["muscle_skip"], profile["raw_muscle_prefs"]), ([], [], None))

    def test_prompt_contains_preferences_balance_and_overview_rules(self):
        from core import prompt
        profile = {"training_exp": "advanced", "muscle_focus": ["back"], "muscle_skip": ["legs"], "raw_muscle_prefs": "упор на спину"}
        text = prompt.build_generation_prompt(profile, ["barbell"], "—")
        self.assertIn("Приоритетные группы мышц (сделать упор): спина", text)
        self.assertIn("качать не хочет: ноги и ягодицы", text)
        self.assertIn("БАЛАНС ПРОГРАММЫ", text)
        self.assertIn('"overview"', text)
        plain = prompt.build_generation_prompt({"training_exp": "beginner"}, ["barbell"], "—")
        self.assertNotIn("Приоритетные группы", plain)
        self.assertIn("БАЛАНС ПРОГРАММЫ", plain)


class BalanceTest(unittest.TestCase):
    def test_balanced_program_has_no_issues(self):
        stats = balance.analyze({"days": BALANCED_DAYS})
        self.assertEqual(stats["issues"], [])
        self.assertTrue(all(stats["sets"][b] > 0 for b in balance.BUCKET_LABELS))
        self.assertEqual(stats["days"]["chest"], 3)

    def test_missing_legs_and_push_pull_skew_are_found(self):
        issues = " | ".join(balance.analyze({"days": NO_LEGS_DAYS})["issues"])
        self.assertIn("Квадрицепсы", issues)
        self.assertIn("Бицепс бедра", issues)
        self.assertIn("перекос в жимы", issues)

    def test_skipped_group_is_not_required(self):
        issues = balance.analyze({"days": NO_LEGS_DAYS}, skip=["legs"])["issues"]
        self.assertFalse(any("Квадрицепсы" in i or "Бицепс бедра" in i for i in issues))

    def test_unavailable_group_is_not_required(self):
        avail = balance.available_buckets_for(["bodyweight", "barbell", "flat_bench"], [], True)
        self.assertIn("chest", avail)
        self.assertIn("core", avail)  # планка / скручивания — с собственным весом
        issues = balance.analyze({"days": BALANCED_DAYS}, available_buckets={"chest", "back"})["issues"]
        self.assertEqual(issues, [])

    def test_report_lines(self):
        lines = balance.report_lines({"days": BALANCED_DAYS})
        self.assertTrue(any(l.startswith("Грудь — 9 подх., 3 дня") for l in lines))
        self.assertEqual(len(lines), len(balance.BUCKET_LABELS))


class GenerationReviewTest(DbTestCase):
    def setUp(self):
        super().setUp()
        db.get_or_create_user(50)
        db.finish_onboarding(50, {"goal": "hypertrophy", "age": 25, "height": 180, "weight": 80, "sex": "male",
                                  "training_exp": "intermediate", "muscle_focus": ["back"]}, ALL_EQUIPMENT)

    def test_unbalanced_program_is_sent_back_once_and_better_version_wins(self):
        first = {"title": "Перекос", "days": NO_LEGS_DAYS}
        fixed = {"title": "Баланс", "overview": "Три дня фулбоди.", "days": BALANCED_DAYS}
        with mock.patch.object(llm, "chat_json", side_effect=[first, fixed]) as m:
            prog = generator.generate_program_for_user(50)
        self.assertEqual(m.call_count, 2)
        self.assertEqual(prog["title"], "Баланс")
        retry_messages = m.call_args_list[1].args[0]
        self.assertIn("перекос", retry_messages[-1]["content"])
        self.assertEqual(retry_messages[-2]["role"], "assistant")

    def test_balanced_program_is_not_retried(self):
        with mock.patch.object(llm, "chat_json", return_value={"title": "Ок", "overview": "x", "days": BALANCED_DAYS}) as m:
            generator.generate_program_for_user(50)
        self.assertEqual(m.call_count, 1)

    def test_failed_or_worse_retry_keeps_first_version(self):
        first = {"title": "Перекос", "days": NO_LEGS_DAYS}
        with mock.patch.object(llm, "chat_json", side_effect=[first, llm.LLMError("down")]):
            self.assertEqual(generator.generate_program_for_user(50)["title"], "Перекос")
        with mock.patch.object(llm, "chat_json", side_effect=[first, {"title": "Хуже", "days": NO_LEGS_DAYS[:1]}]):
            self.assertEqual(generator.generate_program_for_user(50)["title"], "Перекос")

    def test_overview_is_cleaned_saved_and_shown(self):
        raw = {"title": "AI", "overview": "**Фулбоди** на 3 дня.\n## Почему так", "days": BALANCED_DAYS}
        texts, files = [], []
        with mock.patch.object(llm, "chat_json", return_value=raw):
            router.handle_message(50, "/generate", NOW, lambda t, k=None: texts.append(t), lambda n, d: files.append((n, d)))
        saved = db.get_active_program(50)
        self.assertEqual(saved["overview"], "Фулбоди на 3 дня.\nПочему так")
        first = texts[1] if texts[0].startswith("⏳") else texts[0]
        self.assertIn("Почему такая программа", first)
        self.assertIn("Фулбоди на 3 дня", first)
        self.assertIn("Грудь — 9 подх., 3 дня в неделю", first)  # цифры посчитал код
        self.assertIn("Правка:", first)
        self.assertEqual(len(files), 1)
        from docx import Document
        import io
        headings = [p.text for p in Document(io.BytesIO(files[0][1])).paragraphs]
        self.assertIn("Обзор программы", headings)
        self.assertIn("Охват мышц за неделю", headings)


class AdjustmentTest(DbTestCase):
    def setUp(self):
        super().setUp()
        db.get_or_create_user(60)
        db.finish_onboarding(60, {"goal": "hypertrophy", "age": 25, "height": 180, "weight": 80, "sex": "male",
                                  "training_exp": "intermediate"}, ALL_EQUIPMENT)
        db.save_program(60, "Моя", "ai_generated", BALANCED_DAYS, overview="Старый обзор")

    def send(self, text, result, files=None):
        texts = []
        with mock.patch.object(llm, "chat_json", return_value=result) as m:
            router.handle_message(60, text, NOW, lambda t, k=None: texts.append(t), (lambda n, d: files.append(n)) if files is not None else None)
        return texts, m

    def changed_days(self):
        days = [dict(d, exercises=[dict(e) for e in d["exercises"]]) for d in BALANCED_DAYS]
        days[0]["exercises"].append(_ex("face_pull_cable", 3, 99))   # новое упражнение
        days[0]["exercises"][0]["target_weight"] = 1.0                # модель «забыла» текущий вес — код вернёт свой
        days[1]["day_name"] = "Другое имя"                            # и испортила имя дня — код вернёт прежнее
        return days

    def test_explicit_adjustment_keeps_weights_and_day_names_and_history(self):
        db.apply_report(60, db.get_active_program(60)["id"], "2026-10-10", "День 1", "жим 60", "ок", {}, {})
        files = []
        result = {"status": "applied", "message": "Добавил заднюю дельту.", "overview": "Новый обзор", "days": self.changed_days()}
        texts, _ = self.send("Правка: больше на заднюю дельту", result, files)
        prog = db.get_active_program(60)
        self.assertEqual([d["day_name"] for d in prog["days"]], ["День 1", "День 2", "День 3"])
        self.assertEqual(prog["days"][0]["exercises"][0]["target_weight"], 60.0)
        self.assertEqual(prog["days"][0]["exercises"][-1]["exercise_name"], exercises_db.EXERCISES_BY_ID["face_pull_cable"]["name"])
        self.assertEqual(prog["overview"], "Новый обзор")
        self.assertIn("Добавил заднюю дельту.", texts[-1])
        self.assertEqual(files, ["Моя.docx"])
        self.assertIsNotNone(db.get_last_log(60, program_id=prog["id"]))  # история и цикл дней сохранены
        self.assertFalse(any("Жим" in t for t in texts))  # программа в чат не пишется — только файл

    def test_declined_and_unclear_change_nothing(self):
        for status in ("declined", "unclear"):
            texts, _ = self.send("Правка: убери все ноги", {"status": status, "message": "Ноги убирать нельзя.", "days": []})
            self.assertEqual(texts[-1], "Ноги убирать нельзя.")
        self.assertEqual(len(db.get_active_program(60)["days"][0]["exercises"]), 6)

    def test_changing_number_of_days_is_refused(self):
        texts, _ = self.send("Правка: сделай 2 дня", {"status": "applied", "message": "ок", "days": BALANCED_DAYS[:2]})
        self.assertIn("/schedule", texts[-1])
        self.assertEqual(len(db.get_active_program(60)["days"]), 3)

    def test_llm_failure_and_garbage_keep_program(self):
        with mock.patch.object(llm, "chat_json", side_effect=llm.LLMError("down")):
            texts = []
            router.handle_message(60, "Правка: добавь плечи", NOW, lambda t, k=None: texts.append(t))
        self.assertEqual(texts[-1], router.ADJUST_FAIL_TEXT)
        texts, _ = self.send("/adjust добавь плечи", {"status": "что-то", "message": "?"})
        self.assertEqual(texts[-1], router.ADJUST_FAIL_TEXT)
        self.assertEqual(db.get_active_program(60)["overview"], "Старый обзор")

    def test_adjust_without_text_shows_hint_without_llm(self):
        with mock.patch.object(llm, "chat_json") as m:
            texts = []
            router.handle_message(60, "/adjust", NOW, lambda t, k=None: texts.append(t))
            router.handle_message(60, "Правка:", NOW, lambda t, k=None: texts.append(t))
        m.assert_not_called()
        self.assertEqual(texts, [router.ADJUST_HINT, router.ADJUST_HINT])

    def test_wish_without_prefix_is_adjustment_only_before_first_report(self):
        result = {"status": "declined", "message": "Нельзя.", "days": []}
        texts, m = self.send("Хочу больше упражнений на плечи", result)
        self.assertEqual(texts[-1], "Нельзя.")
        self.assertTrue(m.called)
        db.apply_report(60, db.get_active_program(60)["id"], "2026-10-10", "День 1", "жим 60", "ок", {}, {})
        texts, m = self.send("Хочу больше упражнений на плечи", result)
        self.assertEqual(texts, [router.REPORT_HINT])
        m.assert_not_called()

    def test_report_is_not_mistaken_for_wish(self):
        for text in ("Жим 80 3х8, хочу больше вес", "Всё по плану, хочу ещё", "Жим 80, присед 100"):
            self.assertFalse(router.looks_like_adjustment(text), text)
        self.assertTrue(router.looks_like_adjustment("Добавь больше упражнений на плечи"))
        self.assertEqual(router.extract_adjustment("Правка: убери жим"), "убери жим")
        self.assertIsNone(router.extract_adjustment("Исправление: присед был 95"))

    def test_prompt_demands_common_sense(self):
        from core import prompt
        text = prompt.build_adjustment_prompt({"training_exp": "advanced"}, ["barbell"], "—", "{}", "убери ноги")
        for part in ("Здравый смысл", "/schedule", "БЕЗ ИЗМЕНЕНИЙ", "partial"):
            self.assertIn(part, text)


class PlanOnlyInFileTest(DbTestCase):
    OK = {"status": "ok", "day_name": "День 1", "message": "Отлично!", "updates": [{"exercise_name": "Жим лёжа", "new_weight": 82.5}]}

    def test_reply_has_no_plan_when_file_is_sent(self):
        self.make_user_with_program(70)
        texts, files = [], []
        with mock.patch.object(llm, "chat_json", return_value=self.OK):
            router.handle_message(70, "жим 80 3х8", NOW, lambda t, k=None: texts.append(t), lambda n, d: files.append(n))
        self.assertEqual(len(texts), 1)
        self.assertIn("Отлично!", texts[0])
        self.assertIn("в файле", texts[0])
        self.assertNotIn("Присед", texts[0])
        self.assertNotIn("82.5", texts[0])
        self.assertEqual(files, ["День 2.docx"])
        self.assertNotIn("Присед", db.get_last_log(70)["coach_reply"])

    def test_plan_falls_back_to_text_when_file_cannot_be_sent(self):
        self.make_user_with_program(71)
        for send_file in (None, mock.Mock(side_effect=RuntimeError("VK"))):
            db.update_fsm_state(71, "ACTIVE", {})
            with db.get_connection() as conn:
                conn.execute("DELETE FROM workout_logs WHERE user_id = 71")
                conn.execute("UPDATE users SET last_submission_date = NULL WHERE user_id = 71")
            texts = []
            with mock.patch.object(llm, "chat_json", return_value=self.OK):
                router.handle_message(71, "жим 80 3х8", NOW, lambda t, k=None: texts.append(t), send_file)
            self.assertEqual(len(texts), 2, texts)
            self.assertIn("Присед", texts[1])  # без файла план не теряется

    def test_skipped_workout_also_uses_file(self):
        self.make_user_with_program(72)
        out = []
        with mock.patch.object(llm, "chat_json", return_value={"status": "skipped", "message": "Бывает.", "updates": []}):
            reply = coach.process_workout_report(72, "пропустил", NOW, doc_out=out)
        self.assertNotIn("Жим лёжа", reply)
        self.assertIn("Жим лёжа", out[0]["fallback_text"])

    def test_without_doc_out_plan_stays_in_text(self):
        self.make_user_with_program(73)
        with mock.patch.object(llm, "chat_json", return_value=self.OK):
            reply = coach.process_workout_report(73, "жим 80 3х8", NOW)
        self.assertIn("Присед", reply)

    def test_my_program_is_a_file_with_text_only_as_fallback(self):
        self.make_user_with_program(74)
        texts, files = [], []
        router.handle_message(74, "/my_program", NOW, lambda t, k=None: texts.append(t), lambda n, d: files.append(n))
        self.assertEqual((texts, files), ([], ["Тест.docx"]))

    def test_next_workout_is_only_the_upcoming_day(self):
        self.make_user_with_program(75)
        texts, files = [], []
        router.handle_message(75, "/next_workout", NOW, lambda t, k=None: texts.append(t), lambda n, d: files.append(n))
        self.assertEqual((texts, files), ([], ["День 1.docx"]))  # отчётов нет — ближайший день первый
        doc = coach.next_workout_document(75, db.get_active_program(75))
        self.assertIn("Жим лёжа", doc["fallback_text"])
        self.assertNotIn("Присед", doc["fallback_text"])

    def test_next_workout_follows_cycle_and_falls_back_to_text(self):
        self.make_user_with_program(76)
        with mock.patch.object(llm, "chat_json", return_value={
            "status": "ok", "day_name": "День 1", "message": "Ок", "updates": []}):
            router.handle_message(76, "жим 80 3х8", NOW, lambda t, k=None: None, lambda n, d: None)
        texts = []
        router.handle_message(76, "/next", DAY2, lambda t, k=None: texts.append(t))  # файла нет — план текстом
        self.assertEqual(len(texts), 1)
        self.assertIn("Присед", texts[0])
        self.assertNotIn("Подтягивания", texts[0])

    def test_next_workout_without_program(self):
        db.get_or_create_user(77)
        db.finish_onboarding(77, {"goal": "hypertrophy", "age": 30, "height": 180, "weight": 80, "sex": "male"}, ["bodyweight"])
        texts = []
        router.handle_message(77, "/next_workout", NOW, lambda t, k=None: texts.append(t))
        self.assertEqual(texts, [coach.NO_PROGRAM_TEXT])


class LibraryTest(unittest.TestCase):
    def test_library_valid_and_prompt_built(self):
        exercises_db.validate_library()
        text = exercises_db.format_library_summary_for_prompt(["bodyweight", "barbell", "flat_bench"], ["knees"], False)
        self.assertIn("bench_press_barbell", text)

    def test_every_exercise_is_reachable_from_questionnaire(self):
        """Любое оборудование из библиотеки должно быть в анкете — иначе упражнение никогда не предложат."""
        known = onboarding.ALL_EQUIPMENT_TAGS | {"bodyweight"}
        for ex in exercises_db.EXERCISE_LIBRARY:
            self.assertLessEqual(set(ex["equipment"]), known, ex["id"])
        reachable = {e["id"] for e in exercises_db.get_available_exercises(known)}
        self.assertEqual(reachable, {e["id"] for e in exercises_db.EXERCISE_LIBRARY})

    def test_new_equipment_numbers_parse(self):
        self.assertEqual(onboarding.parse_equipment("16-19"),
                         {"shoulder_press_machine", "t_bar_machine", "hack_squat_machine", "ez_bar"})
        self.assertIn("ez_bar", onboarding.parse_equipment("все"))
        self.assertNotIn("ez_bar", onboarding.parse_equipment("все, кроме 19"))


class VariantsTest(DbTestCase):
    """Прямой/Z-гриф и прямая/канатная рукоять — разные упражнения с независимой прогрессией."""

    def test_variants_are_explicit_in_names_and_equipment(self):
        by_id = exercises_db.EXERCISES_BY_ID
        self.assertIn("прямой гриф", by_id["biceps_curl_barbell"]["name"])
        self.assertIn("Z-гриф", by_id["biceps_curl_ez_bar"]["name"])
        self.assertIn("прямая рукоять", by_id["triceps_pushdown_cable"]["name"])
        self.assertIn("канатная рукоять", by_id["triceps_pushdown_rope"]["name"])
        self.assertEqual(by_id["biceps_curl_barbell"]["variant_group"], by_id["biceps_curl_ez_bar"]["variant_group"])
        # Z-гриф предлагается только тем, у кого он есть
        ids = {e["id"] for e in exercises_db.get_available_exercises(["barbell"])}
        self.assertIn("biceps_curl_barbell", ids)
        self.assertNotIn("biceps_curl_ez_bar", ids)
        ids = {e["id"] for e in exercises_db.get_available_exercises(["ez_bar", "cable_crossover"])}
        self.assertTrue({"biceps_curl_ez_bar", "triceps_pushdown_rope", "triceps_pushdown_cable"} <= ids)

    def test_normalize_restores_variant_name_and_drops_same_day_duplicate(self):
        raw = {"days": [
            {"day_name": "Д1", "exercises": [
                {"exercise_id": "biceps_curl_ez_bar", "exercise_name": "Сгибание со штангой", "sets": 3, "reps": "8-12", "target_weight": 25},
                {"exercise_id": "biceps_curl_barbell", "exercise_name": "Сгибание со штангой", "sets": 3, "reps": "8-12", "target_weight": 30},
                {"exercise_id": "triceps_pushdown_rope", "exercise_name": "Разгибание на блоке", "sets": 3, "reps": "10-12", "target_weight": 20},
            ]},
            {"day_name": "Д2", "exercises": [
                {"exercise_id": "biceps_curl_barbell", "exercise_name": "Сгибание со штангой", "sets": 3, "reps": "8-12", "target_weight": 30},
            ]},
        ]}
        prog = generator.normalize_program(raw)
        names1 = [e["exercise_name"] for e in prog["days"][0]["exercises"]]
        self.assertEqual(names1, [exercises_db.EXERCISES_BY_ID["biceps_curl_ez_bar"]["name"],
                                  exercises_db.EXERCISES_BY_ID["triceps_pushdown_rope"]["name"]])
        # на другом дне можно поставить другой вариант — чередование допустимо
        self.assertIn("прямой гриф", prog["days"][1]["exercises"][0]["exercise_name"])

    def test_ez_bar_weights_are_not_snapped_to_olympic_bar_grid(self):
        from core import weights
        wr = {"plate_min_kg": 1.25}
        ez = {"exercise_id": "biceps_curl_ez_bar", "exercise_name": "x"}
        bar = {"exercise_id": "biceps_curl_barbell", "exercise_name": "x"}
        self.assertIsNone(weights.exercise_kind(ez))
        self.assertEqual(weights.exercise_kind(bar), "barbell")
        self.assertEqual(weights.exercise_kind({"exercise_name": "Сгибание с Z-грифом"}), None)

    def test_progression_is_independent_per_variant(self):
        db.get_or_create_user(80)
        db.finish_onboarding(80, {"goal": "hypertrophy"}, ["bodyweight", "barbell", "ez_bar"])
        straight, ez = (exercises_db.EXERCISES_BY_ID[i]["name"] for i in ("biceps_curl_barbell", "biceps_curl_ez_bar"))
        days = [
            {"day_name": "День 1", "exercises": [
                {"exercise_id": "biceps_curl_barbell", "exercise_name": straight, "sets": 3, "reps": "8-10", "target_weight": 30.0, "rir": 2, "rest_seconds": 90}]},
            {"day_name": "День 2", "exercises": [
                {"exercise_id": "biceps_curl_ez_bar", "exercise_name": ez, "sets": 3, "reps": "10-12", "target_weight": 20.0, "rir": 2, "rest_seconds": 90}]},
        ]
        db.save_program(80, "Д", "custom", days)
        result = {"status": "ok", "day_name": "День 1", "message": "ок", "updates": [{"exercise_name": straight, "new_weight": 32.5}]}
        with mock.patch.object(llm, "chat_json", return_value=result) as m:
            coach.process_workout_report(80, "бицепс 30х8", NOW)
        sent = m.call_args[0][0]
        self.assertIn(straight, sent[1]["content"])
        self.assertIn(ez, sent[1]["content"])           # модель видит оба варианта как разные упражнения
        self.assertIn("5b. ВАРИАНТЫ", sent[0]["content"])
        prog = db.get_active_program(80)
        w = {e["exercise_name"]: e["target_weight"] for d in prog["days"] for e in d["exercises"]}
        self.assertEqual((w[straight], w[ez]), (32.5, 20.0))  # вес Z-грифа не тронут

    def test_generation_prompt_has_variants_rule(self):
        from core import prompt
        text = prompt.build_generation_prompt({"training_exp": "intermediate"}, ["barbell"], "—")
        self.assertIn("ВАРИАНТЫ ОДНОГО ДВИЖЕНИЯ", text)


class TechniqueTest(DbTestCase):
    def test_every_exercise_has_cues_and_video_keys_are_valid(self):
        from core import exercise_videos, technique
        for ex in exercises_db.EXERCISE_LIBRARY:
            self.assertTrue(3 <= len(technique.CUES.get(ex["id"], [])) <= 4, ex["id"])
        self.assertLessEqual(set(technique.CUES), set(exercises_db.EXERCISES_BY_ID))
        self.assertLessEqual(set(technique.ALIASES), set(exercises_db.EXERCISES_BY_ID))
        for ex_id, url in exercise_videos.VIDEO_URLS.items():
            self.assertIn(ex_id, exercises_db.EXERCISES_BY_ID)
            self.assertTrue(url.startswith("https://"), ex_id)

    def test_gif_base_covers_exercises_and_notes_are_valid(self):
        from core import exercise_videos, technique
        # упражнения без гифки — список осознанный: новое упражнение в библиотеке заставит либо добавить гифку, либо дописать сюда
        no_gif = {"pike_pushups", "sumo_squat_barbell", "sumo_squat_dumbbell"}
        self.assertEqual(set(exercises_db.EXERCISES_BY_ID) - set(exercise_videos.VIDEO_URLS), no_gif)
        self.assertLessEqual(set(exercise_videos.VIDEO_URLS), set(exercises_db.EXERCISES_BY_ID))
        self.assertEqual(exercise_videos.VIDEO_URLS["plank"], f"{exercise_videos.BASE_URL}/plank.gif")
        self.assertLessEqual(set(exercise_videos.VIDEO_NOTES), set(exercise_videos.VIDEO_URLS))
        text, gif = technique.technique_reply("румынская тяга с гантелями", None)
        self.assertEqual(gif.filename, "romanian_deadlift_dumbbells.gif")
        self.assertIn("со штангой", text)  # пояснение, что на гифке близкий вариант
        self.assertIn("пока нет", technique.technique_reply("пайк", None)[0])

    def test_search_by_name_alias_and_number(self):
        from core import technique
        prog = {"days": [{"day_name": "Д1", "exercises": [_ex("romanian_deadlift_barbell"), _ex("face_pull_cable")]}]}
        self.assertEqual(technique.find_exercises("румынская тяга")[0]["id"], "romanian_deadlift_barbell")
        self.assertEqual(technique.find_exercises("румынка", prog)[0]["id"], "romanian_deadlift_barbell")
        self.assertEqual(technique.find_exercises("face pull")[0]["id"], "face_pull_cable")
        self.assertEqual(technique.find_exercises("абракадабра"), [])
        self.assertIn("Face pull", technique.technique_reply("2", prog)[0])
        self.assertIn("1. Румынская тяга", technique.technique_reply("", prog)[0])
        self.assertIn("Нет упражнения", technique.technique_reply("9", prog)[0])
        # неоднозначный запрос — просим уточнить
        self.assertIn("уточни", technique.technique_reply("сгибание рук", None)[0])

    def test_reply_has_no_gif_when_not_present_and_non_gif_link_stays_as_text(self):
        from core import exercise_videos, technique
        with mock.patch.object(exercise_videos, "VIDEO_URLS", {}):
            text, gif = technique.technique_reply("планка", None)
            self.assertIn("пока нет", text)
            self.assertIsNone(gif)
        # не .gif (например, ссылка на YouTube) — вложением не прикладываем, остаётся голой ссылкой в тексте
        with mock.patch.object(exercise_videos, "VIDEO_URLS", {"plank": "https://youtu.be/abc"}):
            text, gif = technique.technique_reply("планка", None)
            self.assertIsNone(gif)
            self.assertIn("https://youtu.be/abc", text)
            line = coach.fmt_exercise_line(_ex("plank"))
            self.assertIn("https://youtu.be/abc", line)

    def test_technique_command_sends_text_then_gif_attachment_separately(self):
        self.make_user_with_program(90)
        texts, gifs = [], []
        router.handle_message(90, "/technique", NOW, lambda t, k=None: texts.append(t),
                               send_gif=lambda url, filename: gifs.append((url, filename)))
        router.handle_message(90, "/technique жим лёжа", NOW, lambda t, k=None: texts.append(t),
                               send_gif=lambda url, filename: gifs.append((url, filename)))
        router.handle_message(90, "/help", NOW, lambda t, k=None: texts.append(t),
                               send_gif=lambda url, filename: gifs.append((url, filename)))
        self.assertIn("🎯", texts[1])
        self.assertNotIn("http", texts[1])  # ссылка не в тексте — ушла отдельным вложением
        self.assertIn("/technique", texts[2])
        self.assertEqual(gifs, [("https://cdn.jsdelivr.net/gh/nprodusser842-debug/vk_bot_gifs@main/gifs/bench_press_barbell.gif",
                                  "bench_press_barbell.gif")])

    def test_technique_without_send_gif_falls_back_to_link_in_text(self):
        """Старые вызовы без send_gif (например, не обновлённый код) не должны терять ссылку."""
        self.make_user_with_program(91)
        texts = []
        router.handle_message(91, "/technique жим лёжа", NOW, lambda t, k=None: texts.append(t))
        self.assertIn("🎞 https://", texts[0])

    def test_word_name_becomes_hyperlink_when_video_exists(self):
        import io
        from docx import Document
        from core import docs, exercise_videos
        with mock.patch.object(exercise_videos, "VIDEO_URLS", {"plank": "https://youtu.be/abc"}):
            rows = coach.doc_rows([{**_ex("plank"), "id": 1}, {**_ex("floor_crunches"), "id": 2}])
        data = docs.build_docx("T", [("Д", rows)])
        doc = Document(io.BytesIO(data))
        self.assertEqual([r.cells[1].text for r in doc.tables[0].rows[1:]],
                         [exercises_db.EXERCISES_BY_ID["plank"]["name"], exercises_db.EXERCISES_BY_ID["floor_crunches"]["name"]])
        links = [r for r in doc.part.rels.values() if r.reltype.endswith("/hyperlink")]
        self.assertEqual([r.target_ref for r in links], ["https://youtu.be/abc"])


if __name__ == "__main__":
    unittest.main()
