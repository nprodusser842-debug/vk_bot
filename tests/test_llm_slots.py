"""
Дневной лимит обращений к модели: если запрос не состоялся (нет денег, нет связи), обращение возвращается, а человек
при сбое «на нашей стороне» получает честный текст. Запуск из корня проекта:  python -m unittest discover -s tests
"""

import unittest
from unittest import mock

from test_bot import NOW, DbTestCase

from core import generator, llm
from handlers import router


class RefundTests(DbTestCase):
    TODAY = NOW.date().isoformat()

    def used(self, uid=1):
        return router._usage.get(uid, (self.TODAY, 0))[1]

    def test_refund_only_for_requests_that_did_not_happen(self):
        for kind, refunded in (("balance", True), ("network", True), ("timeout", True), ("auth", True), ("server", True),
                               ("rate_limit", True), ("no_key", True), ("bad_response", False), ("unknown", False)):
            with self.subTest(kind=kind):
                router._usage.clear()
                router._take_llm_slot(1, self.TODAY)
                router._refund_llm_slot(1, self.TODAY, llm.LLMError("x", kind=kind))
                self.assertEqual(self.used(), 0 if refunded else 1)

    def test_no_refund_for_other_errors_and_never_below_zero(self):
        router._take_llm_slot(1, self.TODAY)
        router._refund_llm_slot(1, self.TODAY, ValueError("плохой JSON"))
        self.assertEqual(self.used(), 1)
        router._refund_llm_slot(1, self.TODAY, llm.LLMError("x", kind="balance"))
        router._refund_llm_slot(1, self.TODAY, llm.LLMError("x", kind="balance"))
        self.assertEqual(self.used(), 0)

    def test_failed_generation_returns_the_slot_and_tells_the_truth(self):
        self.make_user_with_program(1)
        sent = []
        with mock.patch.object(generator, "generate_program_for_user", side_effect=llm.LLMError("нет денег", kind="balance")):
            router._generate_program(1, NOW, lambda text, kb=None: sent.append(text))
        self.assertEqual(self.used(), 0)
        self.assertEqual(sent[-1], router.OWNER_SIDE_FAIL_TEXT)
        self.assertNotIn("через минуту", sent[-1])

    def test_other_failures_keep_the_usual_text(self):
        self.make_user_with_program(1)
        sent = []
        with mock.patch.object(generator, "generate_program_for_user", side_effect=llm.LLMError("таймаут", kind="timeout")):
            router._generate_program(1, NOW, lambda text, kb=None: sent.append(text))
        self.assertEqual(sent[-1], router.GENERATION_FAIL_TEXT)
        self.assertEqual(self.used(), 0)            # но слот всё равно вернулся: запрос не состоялся


if __name__ == "__main__":
    unittest.main()
