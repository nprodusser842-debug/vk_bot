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

from core import coach, exercises_db, generator, llm  # noqa: E402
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

    def make_user_with_program(self, uid=1):
        db.get_or_create_user(uid)
        db.finish_onboarding(uid, {"goal": "hypertrophy", "age": 30, "height": 180, "weight": 80, "sex": "male"}, ["bodyweight", "barbell"])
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
            "STEP_FREQUENCY", "STEP_SESSION_DURATION", "STEP_SPLIT", "STEP_PROGRAM_CHOICE",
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
        self.make_user_with_program()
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

    def test_skipped_does_not_log_or_shift_cycle(self):
        self.make_user_with_program()
        reply, _ = self.report("заболел, пропустил", {"status": "skipped", "message": "Выздоравливай!", "updates": []})
        self.assertIn("Выздоравливай", reply)
        self.assertIn("Ближайшая тренировка — День 1", reply)
        self.assertIsNone(db.get_last_log(1))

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
            "Нет", "Нет", "Тренажерный зал 🏋️", "Все",
            "5 дней в неделю", "60-90 минут", "Push/Pull/Legs",
            "Составить мне с нуля 🤖",
        ])
        self.assertTrue(any("Программа готова" in m for m in sent))
        self.assertEqual(db.get_or_create_user(10)["fsm_state"], "ACTIVE")
        self.assertEqual(db.get_active_program(10)["source_type"], "ai_generated")
        self.assertIn("barbell", db.get_user_equipment(10))
        profile = db.get_user_profile(10)
        self.assertEqual(profile["training_exp"], "advanced")
        self.assertEqual(profile["days_per_week"], 5)
        self.assertEqual(profile["split_preference"], "ppl")
        self.assertEqual(profile["base_lifts"]["bench_press"], 80.0)

    def test_custom_program_import(self):
        sent = self.run_flow(11, [
            "Привет", "Сила (пауэрлифтинг)", "27 лет 182 см 84 кг", "Новичок (до 6 месяцев)", "Все суставы здоровы ✅", "Нет", "Нет",
            "Дома 🏠", "Нет", "3 дня в неделю", "45-60 минут", "У меня есть своя программа 📋",
            "День 1:\n- Жим штанги лёжа: 3х8 (80 кг)\n- Присед: 3х8 (90 кг)",
        ])
        self.assertTrue(any("Программа импортирована" in m for m in sent))
        self.assertEqual(db.get_active_program(11)["source_type"], "custom")
        profile = db.get_user_profile(11)
        self.assertEqual(profile["training_exp"], "beginner")
        self.assertEqual(profile["days_per_week"], 3)
        self.assertEqual(profile["session_minutes"], 52)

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


class LibraryTest(unittest.TestCase):
    def test_library_valid_and_prompt_built(self):
        exercises_db.validate_library()
        text = exercises_db.format_library_summary_for_prompt(["bodyweight", "barbell", "flat_bench"], ["knees"], False)
        self.assertIn("bench_press_barbell", text)


if __name__ == "__main__":
    unittest.main()
