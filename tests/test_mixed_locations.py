"""
Тесты смешанных программ (зал + улица + дом): места по дням, инвентарь по местам, генерация, сохранение.
Запуск из корня проекта:  python -m unittest discover -s tests -v   (сеть и ключи не нужны: модель подменяется)
"""

import copy
import datetime
import unittest
from unittest import mock

import test_bot  # noqa: F401  (подставляет заглушку vk_api и общий каркас тестов)
from test_bot import ALL_EQUIPMENT, DbTestCase, _ex

from core import coach, generator, llm, locations, prompt, reminders
from db import database as db
from handlers import onboarding, router

UID = 90
STREET_EQUIPMENT = ["bodyweight", "pullup_bar", "dip_bars"]
MON = datetime.datetime(2026, 10, 12, 10, 0)  # Пн — зал; Ср — улица; Пт — зал


def mixed_profile(**extra):
    return {
        "goal": "hypertrophy", "age": 27, "height": 180, "weight": 80, "sex": "male", "training_exp": "intermediate",
        "training_days": [0, 2, 4], "session_minutes_by_day": {0: 60, 2: 60, 4: 60},
        "locations_by_day": {0: "gym", 2: "street", 4: "gym"}, "location_type": "mixed",
        "location_equipment": {"gym": ALL_EQUIPMENT, "street": STREET_EQUIPMENT},
        **extra,
    }


GYM_DAY_A = [_ex("bench_press_barbell", 3, 60), _ex("barbell_row", 3, 50), _ex("back_squat", 3, 70),
             _ex("lateral_raises_dumbbells"), _ex("biceps_curl_dumbbells"), _ex("plank")]
STREET_DAY = [_ex("pushups_floor", 4), _ex("pullups", 4), _ex("dips_chest", 3)]
GYM_DAY_B = [_ex("overhead_press_barbell", 3, 40), _ex("lat_pulldown", 3, 50), _ex("romanian_deadlift_barbell", 3, 60),
             _ex("incline_dumbbell_press"), _ex("rear_delt_dumbbell_fly"), _ex("leg_curl_machine")]


def program(street_day=STREET_DAY):
    return {"title": "Микс", "overview": "Зал + улица", "days": copy.deepcopy([
        {"day_name": "День 1", "exercises": GYM_DAY_A},
        {"day_name": "День 2", "exercises": street_day},
        {"day_name": "День 3", "exercises": GYM_DAY_B},
    ])}


class LocationsModuleTest(unittest.TestCase):
    def test_by_day_and_mixed_flags(self):
        profile = mixed_profile()
        self.assertEqual(locations.locations_by_day(profile), {0: "gym", 2: "street", 4: "gym"})
        self.assertEqual(locations.day_locations(profile), ["gym", "street", "gym"])
        self.assertTrue(locations.is_mixed(profile))
        self.assertEqual(locations.location_type_for(locations.locations_by_day(profile)), "mixed")
        self.assertEqual(locations.primary_location({0: "gym", 2: "street", 4: "gym"}), "gym")

    def test_old_profile_without_places_is_single_location(self):
        old = {"training_days": [0, 3], "location_type": "home"}
        self.assertEqual(locations.day_locations(old), ["home", "home"])
        self.assertFalse(locations.is_mixed(old))

    def test_next_slot_location_and_date(self):
        profile = mixed_profile()
        self.assertEqual(locations.location_of_date(profile, MON.date()), "gym")
        self.assertEqual(locations.location_of_date(profile, datetime.date(2026, 10, 14)), "street")
        self.assertIsNone(locations.location_of_date(profile, datetime.date(2026, 10, 13)))
        self.assertEqual(locations.next_slot_location(profile, datetime.date(2026, 10, 13)), "street")

    def test_all_three_places_are_supported(self):
        profile = {"training_days": [0, 2, 4], "locations_by_day": {0: "gym", 2: "home", 4: "street"}}
        self.assertEqual(locations.location_type_for(locations.locations_by_day(profile)), "mixed")
        self.assertEqual(locations.ordered(locations.day_locations(profile)), ["gym", "home", "street"])


class LocationParsersTest(unittest.TestCase):
    P2 = ["gym", "street"]
    P3 = ["gym", "home", "street"]
    DAYS = [0, 2, 4]

    def test_places_from_free_text(self):
        parse = onboarding.parse_locations
        self.assertEqual(parse("Зал + улица"), ["gym", "street"])
        self.assertEqual(parse("дома и в зале"), ["gym", "home"])
        self.assertEqual(parse("зал, дом и улица"), ["gym", "home", "street"])
        self.assertEqual(parse("все три места"), ["gym", "home", "street"])
        self.assertEqual(parse("улица"), ["street"])
        self.assertEqual(parse("не знаю"), [])

    def test_day_places_by_weekday_count_and_wishes(self):
        parse = lambda text, places=None: onboarding.parse_day_locations(text, self.DAYS, places or self.P2)
        self.assertEqual(parse("Пн зал, Ср улица, Пт зал"), {0: "gym", 2: "street", 4: "gym"})
        self.assertEqual(parse("зал пн, пт; улица ср"), {0: "gym", 2: "street", 4: "gym"})
        self.assertEqual(parse("Пн, Ср — зал, остальные улица"), {0: "gym", 2: "gym", 4: "street"})
        self.assertEqual(parse("2 дня зал, 1 день улица"), {0: "gym", 2: "street", 4: "gym"})
        self.assertEqual(parse("зал 2 раза, улица 1 раз по ср"), {0: "gym", 2: "street", 4: "gym"})
        self.assertEqual(parse("Пн зал, Ср дом, Пт улица", self.P3), {0: "gym", 2: "home", 4: "street"})
        self.assertEqual(parse("1 зал, 1 дом, 1 улица", self.P3), {0: "gym", 2: "home", 4: "street"})
        self.assertEqual(parse("Распредели сам ✅"), {0: "gym", 2: "street", 4: "gym"})

    def test_number_before_place_without_word_days(self):
        # раньше «1 в зале, 2 на улице» молча превращалось в «2 зал, 1 улица»
        by_day = onboarding.parse_day_locations("1 в зале, 2 на улице", self.DAYS, self.P2)
        self.assertEqual(sorted(by_day.values()), ["gym", "street", "street"])

    def test_wrong_input_is_rejected_not_guessed(self):
        parse = lambda text: onboarding.parse_day_locations(text, self.DAYS, self.P2)
        self.assertIsNone(parse("Вт улица"))            # такого дня нет в расписании
        self.assertIsNone(parse("зал 1 улица 1"))       # 2 дня вместо 3
        self.assertIsNone(parse("дом 3"))               # дом — не среди выбранных мест
        self.assertIsNone(parse("как-нибудь"))

    def test_schedule_with_places_in_one_message(self):
        parse = onboarding.parse_mixed_schedule
        r = parse("Пн зал 60, Ср улица 45, Пт дом 60", self.P3)
        self.assertEqual((r["days"], r["minutes_by_day"], r["locations_by_day"]),
                         ([0, 2, 4], {0: 60, 2: 45, 4: 60}, {0: "gym", 2: "street", 4: "home"}))
        r = parse("2 дня зал, 1 день улица, по 60 минут", self.P2)
        self.assertEqual((r["days"], r["locations_by_day"]), ([0, 2, 4], {0: "gym", 2: "street", 4: "gym"}))
        r = parse("зал 2 дня в будни, улица 1 день в выходные по 60 минут", self.P2)
        self.assertEqual(r["locations_by_day"], {0: "gym", 4: "gym", 6: "street"})
        # места называть не обязательно — их спросят отдельным шагом
        r = parse("Пн, Ср, Пт по 60 минут", self.P2)
        self.assertIsNone(r["locations_by_day"])

    def test_total_days_do_not_corrupt_minutes(self):
        # раньше «4 дня» усреднялось с 75 и получалось 40 минут
        r = onboarding.parse_mixed_schedule("4 дня: 2 дня зал и 2 дня улица, 75 минут", self.P2)
        self.assertEqual(set(r["minutes_by_day"].values()), {75})
        self.assertEqual(sorted(r["locations_by_day"].values()), ["gym", "gym", "street", "street"])

    def test_bare_numbers_before_places_are_counts(self):
        # раньше «2 зал 2 улица» читалось как «2 дня в неделю», и улица пропадала
        r = onboarding.parse_mixed_schedule("2 зал 2 улица, по 75 минут", self.P2)
        self.assertEqual(len(r["days"]), 4)
        self.assertEqual(set(r["minutes_by_day"].values()), {75})
        self.assertEqual(sorted(r["locations_by_day"].values()), ["gym", "gym", "street", "street"])

    def test_minutes_next_to_place_are_not_counts(self):
        r = onboarding.parse_mixed_schedule("Пн зал 90, Ср улица 60, Сб улица 45", self.P2)
        self.assertEqual(r["minutes_by_day"], {0: 90, 2: 60, 5: 45})


class MixedOnboardingFlowTest(DbTestCase):
    HEAD = ["Привет", "Набор массы (гипертрофия)", "Мужской, 27 лет, 182 см, 84 кг",
            "Новичок (до 6 месяцев)", "Все суставы здоровы ✅", "Нет"]

    def run_flow(self, uid, texts):
        sent = []
        with mock.patch.object(llm, "chat_json", return_value=program()):
            for t in texts:
                router.handle_message(uid, t, MON, lambda text, keyboard=None: sent.append(text))
        return sent

    def test_places_then_days_by_count_then_program(self):
        sent = self.run_flow(UID, self.HEAD + [
            "Зал + улица", "Все", "Нет", "Пн, Ср, Пт по 60 минут", "2 дня зал, 1 день улица",
            "Стандартный набор ✅", "Составить мне с нуля 🤖"])
        self.assertTrue(any("где ты хочешь тренироваться в каждый из этих дней" in m.lower() for m in sent))
        self.assertTrue(any("Программа готова" in m for m in sent))
        profile = db.get_user_profile(UID)
        self.assertEqual(profile["location_type"], "mixed")
        self.assertEqual(profile["locations_by_day"], {0: "gym", 2: "street", 4: "gym"})
        equipment = db.get_location_equipment(UID)
        self.assertGreater(len(equipment["gym"]), len(equipment["street"]))
        saved = db.get_active_program(UID)
        self.assertEqual([d["location"] for d in saved["days"]], ["gym", "street", "gym"])
        self.assertNotIn("barbell", [e["exercise_id"] for e in saved["days"][1]["exercises"]])

    def test_places_named_in_schedule_message_skip_extra_question(self):
        sent = self.run_flow(UID, self.HEAD + [
            "Зал + улица", "Все", "Нет", "Пн зал 60, Ср улица 45, Пт зал 60"])
        self.assertTrue(any("Пн — 🏋️ Зал, Ср — 🌳 Улица, Пт — 🏋️ Зал" in m for m in sent))
        self.assertFalse(any("Места: зал, улица" in m for m in sent))   # отдельный вопрос про места по дням не задавался
        self.assertEqual(db.get_or_create_user(UID)["fsm_state"], "STEP_WEIGHTS_RANGE")

    def test_unclear_answer_is_asked_again_and_auto_split_works(self):
        sent = self.run_flow(UID, self.HEAD + ["Зал + улица", "Все", "Нет", "Пн, Ср, Пт по 60 минут", "как получится"])
        self.assertIn("Не получилось разобрать места", sent[-1])
        self.assertEqual(db.get_or_create_user(UID)["fsm_state"], "STEP_DAY_LOCATIONS")
        sent = self.run_flow(UID, [onboarding.AUTO_LOCATIONS_LABEL])
        self.assertIn("Зал — 2 дня", sent[0])
        self.assertEqual(db.get_or_create_user(UID)["fsm_state"], "STEP_WEIGHTS_RANGE")

    def test_three_places(self):
        self.run_flow(UID, self.HEAD + [
            "Зал, дом и улица", "Все", "Нет", "Нет", "Пн зал, Ср дом, Пт улица", "Стандартный набор ✅",
            "Составить мне с нуля 🤖"])
        self.assertEqual(db.get_user_profile(UID)["locations_by_day"], {0: "gym", 2: "home", 4: "street"})
        self.assertEqual(set(db.get_location_equipment(UID)), {"gym", "home", "street"})


class MixedScheduleCommandTest(DbTestCase):
    def setUp(self):
        super().setUp()
        db.get_or_create_user(UID)
        db.finish_onboarding(UID, mixed_profile(), ALL_EQUIPMENT)
        prog = program()
        db.save_program(UID, prog["title"], "ai_generated", prog["days"])

    def run_flow(self, texts):
        sent = []
        for t in texts:
            router.handle_message(UID, t, MON, lambda text, keyboard=None: sent.append(text))
        return sent

    def test_schedule_command_mentions_places(self):
        sent = self.run_flow(["/schedule"])
        self.assertIn("несколько мест", sent[0])

    def test_change_places_and_get_rebuild_hint(self):
        sent = self.run_flow(["/schedule", "Пн зал 60, Ср зал 60, Пт улица 60"])
        profile = db.get_user_profile(UID)
        self.assertEqual(profile["locations_by_day"], {0: "gym", 2: "gym", 4: "street"})
        self.assertIn("/generate да", sent[-1])

    def test_change_days_keeps_places_question(self):
        sent = self.run_flow(["/schedule", "Пн, Вт, Чт, Сб по 60 минут"])
        self.assertIn("Где ты хочешь тренироваться в каждый из этих дней", sent[-1])
        sent = self.run_flow(["зал 2, улица 2"])
        profile = db.get_user_profile(UID)
        self.assertEqual(sorted(profile["locations_by_day"].values()), ["gym", "gym", "street", "street"])
        self.assertIn("Расписание обновлено", sent[-1])


class MixedStorageTest(DbTestCase):
    def setUp(self):
        super().setUp()
        db.get_or_create_user(UID)
        db.finish_onboarding(UID, mixed_profile(), ALL_EQUIPMENT)

    def test_profile_roundtrip(self):
        profile = db.get_user_profile(UID)
        self.assertEqual(profile["location_type"], "mixed")
        self.assertEqual(profile["locations_by_day"], {0: "gym", 2: "street", 4: "gym"})
        self.assertEqual(db.get_location_equipment(UID)["street"], sorted(STREET_EQUIPMENT))

    def test_program_days_keep_location(self):
        prog = program()
        for day, loc in zip(prog["days"], ["gym", "street", "gym"]):
            day["location"] = loc
        db.save_program(UID, prog["title"], "ai_generated", prog["days"])
        saved = db.get_active_program(UID)
        self.assertEqual([d["location"] for d in saved["days"]], ["gym", "street", "gym"])

    def test_save_schedule_keeps_places_of_existing_days(self):
        db.save_schedule(UID, [0, 2, 5], {0: 60, 2: 60, 5: 45})
        profile = db.get_user_profile(UID)
        self.assertEqual(profile["locations_by_day"][0], "gym")
        self.assertEqual(profile["locations_by_day"][2], "street")
        self.assertIn(5, profile["locations_by_day"])

    def test_save_schedule_with_single_place_resets_type(self):
        db.save_schedule(UID, [0, 2], {0: 60, 2: 60}, {0: "home", 2: "home"})
        self.assertEqual(db.get_user_profile(UID)["location_type"], "home")


class MixedGenerationTest(DbTestCase):
    def setUp(self):
        super().setUp()
        db.get_or_create_user(UID)
        db.finish_onboarding(UID, mixed_profile(), ALL_EQUIPMENT)

    def test_prompt_has_sections_per_place_and_day_locations(self):
        with mock.patch.object(llm, "chat_json", return_value=program()) as m:
            generator.generate_program_for_user(UID)
        system = m.call_args.args[0][0]["content"]
        self.assertIn("МЕСТО «gym»", system)
        self.assertIn("МЕСТО «street»", system)
        self.assertIn("место: Улица [street]", system)
        self.assertIn('"location"', system)

    def test_days_get_places_from_schedule(self):
        with mock.patch.object(llm, "chat_json", return_value=program()):
            prog = generator.generate_program_for_user(UID)
        self.assertEqual([d["location"] for d in prog["days"]], ["gym", "street", "gym"])

    def test_model_error_wrong_place_is_retried_then_stripped(self):
        bad_street = STREET_DAY + [_ex("barbell_row", 3, 50)]   # штанги на улице нет
        with mock.patch.object(llm, "chat_json", side_effect=[program(bad_street), program(bad_street)]) as m:
            prog = generator.generate_program_for_user(UID)
        self.assertEqual(m.call_count, 2)
        self.assertIn("проходит на улице", m.call_args_list[1].args[0][-1]["content"])
        street = prog["days"][1]
        self.assertEqual(street["location"], "street")
        self.assertNotIn("barbell_row", [e["exercise_id"] for e in street["exercises"]])

    def test_day_with_only_impossible_exercises_is_an_error(self):
        only_barbell = [_ex("barbell_row", 3, 50), _ex("back_squat", 3, 70)]
        with mock.patch.object(llm, "chat_json", return_value=program(only_barbell)):
            with self.assertRaises(ValueError):
                generator.generate_program_for_user(UID)

    def test_single_place_profile_is_unchanged(self):
        db.get_or_create_user(91)
        db.finish_onboarding(91, {"goal": "hypertrophy", "age": 25, "height": 180, "weight": 80, "sex": "male",
                                  "training_days": [0, 2, 4], "location_type": "gym"}, ALL_EQUIPMENT)
        with mock.patch.object(llm, "chat_json", return_value=program()) as m:
            prog = generator.generate_program_for_user(91)
        self.assertNotIn("МЕСТО «", m.call_args.args[0][0]["content"])
        self.assertTrue(all("location" not in d for d in prog["days"]))

    def test_adjust_keeps_places(self):
        prog = program()
        for day, loc in zip(prog["days"], ["gym", "street", "gym"]):
            day["location"] = loc
        db.save_program(UID, prog["title"], "ai_generated", prog["days"], overview="x")
        answer = {"status": "applied", "message": "Ок", "title": "Микс", "days": program()["days"]}
        with mock.patch.object(llm, "chat_json", return_value=answer):
            result = generator.adjust_program(UID, "больше плечам", MON.date())
        self.assertEqual([d["location"] for d in result["program"]["days"]], ["gym", "street", "gym"])


class MixedDisplayTest(DbTestCase):
    def setUp(self):
        super().setUp()
        db.get_or_create_user(UID)
        db.finish_onboarding(UID, mixed_profile(), ALL_EQUIPMENT)
        prog = program()
        for day, loc in zip(prog["days"], ["gym", "street", "gym"]):
            day["location"] = loc
        db.save_program(UID, prog["title"], "ai_generated", prog["days"], overview="x")
        self.prog = db.get_active_program(UID)

    def test_text_view_and_word_sections_show_place(self):
        text = coach.format_program_for_view(self.prog)
        self.assertIn("— День 1 · 🏋️ Зал —", text)
        self.assertIn("— День 2 · 🌳 Улица —", text)
        titles = [title for title, _ in coach.program_document(self.prog)["sections"]]
        self.assertEqual(titles, ["День 1 · Зал", "День 2 · Улица", "День 3 · Зал"])

    def test_next_workout_shows_place(self):
        doc = coach.next_workout_document(UID, self.prog)
        self.assertIn("День 1 · Зал", doc["title"])
        self.assertIn("🏋️ Зал", doc["fallback_text"])

    def test_reminders_name_the_place(self):
        self.assertIn("День 1 · 🏋️ Зал", reminders.build_morning_text(UID, 0))
        # завтра среда — второй день расписания Пн/Ср/Пт, у программы без отчётов это день 2
        self.assertIn("День 2 · 🌳 Улица", reminders.build_evening_text(UID, 2, "2026-10-13"))

    def test_single_place_program_looks_as_before(self):
        db.get_or_create_user(92)
        db.finish_onboarding(92, {"goal": "hypertrophy", "age": 25, "height": 180, "weight": 80, "sex": "male"}, ALL_EQUIPMENT)
        db.save_program(92, "Один зал", "custom", program()["days"])
        text = coach.format_program_for_view(db.get_active_program(92))
        self.assertIn("— День 2 —", text)
        self.assertNotIn("Зал", text)


class MixedPromptTest(unittest.TestCase):
    def test_single_place_prompt_has_no_mixed_rule(self):
        profile = {"training_days": [0, 2], "location_type": "gym", "injuries": [], "allow_axial": True,
                   "session_minutes": 60, "goal": "hypertrophy"}
        self.assertNotIn("СМЕШАННАЯ ПРОГРАММА", prompt.build_generation_prompt(profile, ["barbell"], "список"))


if __name__ == "__main__":
    unittest.main()
