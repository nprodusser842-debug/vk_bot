"""/reset и новая анкета: прежняя история отчётов не должна мешать отправить отчёт за сегодня."""

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tests.test_bot import NOW, PROGRAM, DbTestCase  # noqa: E402  (заодно ставит заглушку vk_api)
from core import coach, generator, llm  # noqa: E402
from db import database as db  # noqa: E402
from handlers import router  # noqa: E402

UID = 88
OTHER = 89
TODAY = NOW.date().isoformat()
GENERATED_FLOW = ["Привет", "Набор массы (гипертрофия)", "Мужской, 27 лет, 182 см, 84 кг", "Новичок (до 6 месяцев)", "Все суставы здоровы ✅",
                  "Нет", "Тренажерный зал 🏋️", "Все", "Пн, Ср, Пт по 60 минут", "Стандартный набор ✅", "Составить мне с нуля 🤖"]
CUSTOM_FLOW = ["Привет", "Сила (пауэрлифтинг)", "27 лет 182 см 84 кг", "Новичок (до 6 месяцев)", "Все суставы здоровы ✅", "Нет",
               "Дома 🏠", "Нет", "Пн, Ср, Пт по 60 минут", "У меня есть своя программа 📋",
               "День 1:\n- Жим штанги лёжа: 3х8 (80 кг)\n- Присед: 3х8 (90 кг)"]


class HistoryCase(DbTestCase):
    def give_history(self, uid=UID):
        """Пользователь с программой, отчётом за сегодня, пропуском и историей весов."""
        self.make_user_with_program(uid)
        prog = db.get_active_program(uid)
        ex_id = prog["days"][0]["exercises"][0]["id"]
        self.assertTrue(db.apply_report(uid, prog["id"], TODAY, "День 1", "жим 80 3х8", "ок", {ex_id: 82.5}, {ex_id: 80.0}, day_weights={ex_id: 82.5}))
        db.add_skip(uid, prog["id"], "2020-01-01", "День 2", TODAY)
        return prog

    def say(self, text, uid=UID):
        out = []
        router.handle_message(uid, text, NOW, lambda t, keyboard=None: out.append(t), None)
        return out

    def flow(self, texts, uid=UID):
        out = []
        with mock.patch.object(llm, "chat_json", return_value={"title": "Новая", "days": PROGRAM["days"]}):
            for t in texts:
                out += self.say(t, uid)
        return out

    def counts(self, uid=UID):
        with db.get_connection() as conn:
            return tuple(conn.execute(f"SELECT COUNT(*) FROM {t} WHERE user_id = ?", (uid,)).fetchone()[0]
                         for t in ("workout_logs", "skipped_workouts", "weight_history", "programs"))


class ClearHistoryTest(HistoryCase):
    def test_clears_history_and_keeps_only_the_new_program(self):
        self.give_history()
        self.give_history(OTHER)
        new_id = db.save_program(UID, "Новая", "ai_generated", PROGRAM["days"])
        self.assertTrue(db.has_submitted_on(UID, TODAY))
        db.add_exclusions(UID, [{"exercise_id": None, "exercise_name": "Шраги", "reason": "тест"}])
        db.clear_training_history(UID, new_id)
        self.assertEqual(self.counts(), (0, 0, 0, 1))
        self.assertFalse(db.has_submitted_on(UID, TODAY))
        self.assertEqual(db.get_active_program(UID)["id"], new_id)
        self.assertIsNone(db.get_active_program(UID).get("parent_program_id"))
        self.assertIsNotNone(db.get_user_profile(UID))                        # настройки атлета остались
        self.assertEqual(len(db.get_exclusions(UID)), 1)
        self.assertEqual(self.counts(OTHER), (1, 1, 1, 1))                    # чужие данные не тронуты


class ResetFlowTest(HistoryCase):
    def test_reset_then_new_program_lets_you_report_today(self):
        self.give_history()
        self.assertTrue(db.has_submitted_on(UID, TODAY))
        self.say("/reset")
        self.assertEqual(self.counts()[0], 1)                                 # пока анкета не закончена, прежнее на месте
        self.flow(GENERATED_FLOW[1:])
        self.assertEqual(db.get_or_create_user(UID)["fsm_state"], "ACTIVE")
        self.assertEqual(self.counts(), (0, 0, 0, 1))
        self.assertFalse(db.has_submitted_on(UID, TODAY))
        with mock.patch.object(llm, "chat_json", side_effect=llm.LLMError("нет сети")):
            reply = coach.process_workout_report(UID, "Жим 80 3х8", NOW)
        self.assertNotIn("уже принят", reply)

    def test_reset_message_explains_what_happens_to_history(self):
        self.give_history()
        out = self.say("/reset")
        self.assertIn("история отчётов и весов начнётся с нуля", out[0])

    def test_abandoned_questionnaire_keeps_history(self):
        self.give_history()
        self.say("/reset")
        self.say("Привет")
        self.assertEqual(self.counts(), (1, 1, 1, 1))
        self.assertTrue(db.has_submitted_on(UID, TODAY))

    def test_failed_generation_keeps_history(self):
        self.give_history()
        self.say("/reset")
        with mock.patch.object(generator, "generate_program_for_user", side_effect=llm.LLMError("сбой")):
            with mock.patch.object(llm, "chat_json", return_value={}):
                for t in GENERATED_FLOW[1:]:
                    self.say(t)
        self.assertEqual(self.counts(), (1, 1, 1, 1))

    def test_custom_program_after_reset_also_starts_fresh(self):
        self.give_history()
        self.say("/reset")
        self.flow(CUSTOM_FLOW[1:], uid=UID)
        self.assertEqual(self.counts(), (0, 0, 0, 1))
        self.assertFalse(db.has_submitted_on(UID, TODAY))

    def test_regenerating_later_keeps_history(self):
        self.give_history()
        self.flow(["/generate", "/generate да"])
        self.assertEqual(self.counts()[:3], (1, 1, 1))
        self.assertTrue(db.has_submitted_on(UID, TODAY))


if __name__ == "__main__":
    unittest.main()
