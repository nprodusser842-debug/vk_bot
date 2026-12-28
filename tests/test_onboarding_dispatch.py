"""
Анкета: _handle_step — это диспетчер по таблице _STEP_HANDLERS (раньше одна функция на 367 строк). Тесты следят, чтобы
каждое состояние имело свой обработчик и общие правила (пустое сообщение, старые состояния, неизвестное состояние) работали.
Запуск из корня проекта:  python -m unittest discover -s tests
"""

import inspect
import unittest

from test_bot import DbTestCase

from db import database as db
from handlers import onboarding

EXPECTED_STATES = {
    "STEP_GOAL", "STEP_STATS", "STEP_EXPERIENCE", "STEP_BASE_LIFTS", "STEP_INJURIES", "STEP_OTHER_SPORTS", "STEP_SUPPLEMENTS",
    "STEP_LOCATION", "STEP_EQUIPMENT", "STEP_SCHEDULE", "STEP_DAY_LOCATIONS", "STEP_WEIGHTS_RANGE", "EDIT_SCHEDULE",
    "EDIT_DAY_LOCATIONS", "STEP_SPLIT", "STEP_PROGRAM_CHOICE", "STEP_MUSCLE_PREFS", "WAIT_CUSTOM_PROGRAM",
}


def as_plain(response):
    text, keyboard = response
    return text, keyboard.to_dict() if hasattr(keyboard, "to_dict") else keyboard


class DispatchTableTests(DbTestCase):
    def step(self, state, text, draft=None):
        db.get_or_create_user(1)
        db.set_fsm(1, state, draft or {})
        return onboarding._handle_step(1, text, db.get_or_create_user(1))

    def test_every_state_has_exactly_one_handler(self):
        self.assertEqual(set(onboarding._STEP_HANDLERS), EXPECTED_STATES)
        for state, handler in onboarding._STEP_HANDLERS.items():
            with self.subTest(state=state):
                self.assertEqual(list(inspect.signature(handler).parameters), ["user_id", "clean_text", "low", "draft", "state"])

    def test_empty_message_reprompts_on_every_step(self):
        for state in sorted(EXPECTED_STATES):
            with self.subTest(state=state):
                self.assertEqual(as_plain(self.step(state, "   ")), as_plain(onboarding._reprompt(state, {})))
                self.assertEqual(db.get_or_create_user(1)["fsm_state"], state)       # состояние не сдвинулось

    def test_new_user_is_greeted_and_moves_to_goal(self):
        text, keyboard = self.step("NEW", "привет")
        self.assertIn("Выбери свою главную цель", text)
        self.assertIsNotNone(keyboard)
        self.assertEqual(db.get_or_create_user(1)["fsm_state"], "STEP_GOAL")

    def test_old_questionnaire_states_jump_to_schedule(self):
        for old_state in ("STEP_FREQUENCY", "STEP_SESSION_DURATION"):
            with self.subTest(state=old_state):
                text, _ = self.step(old_state, "что угодно")
                self.assertEqual(text, onboarding.SCHEDULE_PROMPT)
                self.assertEqual(db.get_or_create_user(1)["fsm_state"], "STEP_SCHEDULE")

    def test_unknown_state_reprompts(self):
        for state in ("ACTIVE", "НЕИЗВЕСТНОЕ"):
            with self.subTest(state=state):
                self.assertEqual(as_plain(self.step(state, "привет")), as_plain(onboarding._reprompt(state, {})))

    def test_a_step_moves_the_questionnaire_forward(self):
        self.step("STEP_GOAL", "Набор массы")
        user = db.get_or_create_user(1)
        self.assertEqual(user["fsm_state"], "STEP_STATS")
        self.assertEqual(user["fsm_draft"]["goal"], "hypertrophy")

    def test_nonsense_answer_keeps_the_step(self):
        self.step("STEP_GOAL", "абракадабра")
        self.assertEqual(db.get_or_create_user(1)["fsm_state"], "STEP_GOAL")

    def test_handler_functions_stay_short(self):
        import ast
        tree = ast.parse(inspect.getsource(onboarding))
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and (node.name == "_handle_step" or node.name in {h.__name__ for h in onboarding._STEP_HANDLERS.values()}):
                with self.subTest(function=node.name):
                    self.assertLessEqual(node.end_lineno - node.lineno + 1, 70, "обработчик шага снова разросся: разбейте его")


if __name__ == "__main__":
    unittest.main()
