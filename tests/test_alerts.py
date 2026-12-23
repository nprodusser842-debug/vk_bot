"""
Оповещения владельца о сбоях модели (core/alerts.py): когда пишем, как не спамим и что делаем после восстановления.
Запуск из корня проекта:  python -m unittest discover -s tests
"""

import os
import unittest
from unittest import mock

from test_bot import DbTestCase

from core import alerts, llm

try:
    import httpx
    import openai
except ImportError:
    openai = None

OWNER = 424242


class AlertsTests(DbTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {"ADMIN_VK_ID": str(OWNER)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sent = []
        self.clock = [1_000_000.0]
        clock = mock.patch.object(alerts.time, "time", lambda: self.clock[0])
        clock.start()
        self.addCleanup(clock.stop)

    def send_ok(self, owner, text):
        self.sent.append((owner, text))
        return True

    def test_disabled_without_admin_id(self):
        with mock.patch.dict(os.environ, {"ADMIN_VK_ID": ""}):
            alerts.record_failure("balance")
            self.assertEqual(alerts.flush(self.send_ok), 0)
        self.assertEqual(alerts.status(), [])

    def test_balance_is_reported_immediately_once(self):
        alerts.record_failure("balance")
        self.assertEqual(alerts.flush(self.send_ok), 1)
        self.assertIn("закончились деньги", self.sent[0][1])
        self.assertEqual(self.sent[0][0], OWNER)
        alerts.record_failure("balance")                     # сразу же ещё сбой — не спамим
        self.assertEqual(alerts.flush(self.send_ok), 0)

    def test_reminds_again_after_cooldown(self):
        alerts.record_failure("balance")
        alerts.flush(self.send_ok)
        self.clock[0] += alerts.COOLDOWN_SECONDS + 1
        alerts.record_failure("balance")
        self.assertEqual(alerts.flush(self.send_ok), 1)

    def test_network_needs_three_failures_in_a_row(self):
        alerts.record_failure("network")
        alerts.record_failure("network")
        self.assertEqual(alerts.flush(self.send_ok), 0)
        alerts.record_failure("network")
        self.assertEqual(alerts.flush(self.send_ok), 1)
        self.assertIn("3 сбоя подряд", self.sent[0][1])

    def test_success_resets_streak(self):
        alerts.record_failure("network")
        alerts.record_failure("network")
        alerts.record_success()
        alerts.record_failure("network")
        self.assertEqual(alerts.flush(self.send_ok), 0)

    def test_recovery_message_only_if_owner_was_told(self):
        alerts.record_failure("balance")
        alerts.flush(self.send_ok)
        alerts.record_success()
        self.assertEqual(alerts.flush(self.send_ok), 1)
        self.assertEqual(self.sent[-1][1], alerts.RECOVERED_TEXT)
        self.sent.clear()
        alerts.record_success()                              # дальше тишина
        self.assertEqual(alerts.flush(self.send_ok), 0)

    def test_no_recovery_message_if_alert_never_delivered(self):
        alerts.record_failure("balance")                     # в очереди, но не отправлено
        alerts.record_success()
        self.assertEqual(alerts.flush(self.send_ok), 0)

    def test_failed_delivery_is_not_retried_forever(self):
        alerts.record_failure("auth")
        calls = []
        self.assertEqual(alerts.flush(lambda owner, text: calls.append(text) or False), 0)
        self.assertEqual(alerts.flush(lambda owner, text: calls.append(text) or False), 0)
        self.assertEqual(len(calls), 1)

    def test_unknown_kind_is_ignored(self):
        alerts.record_failure("bad_response")
        self.assertEqual(alerts.status(), [])

    @unittest.skipIf(openai is None, "библиотека openai не установлена")
    def test_llm_client_reports_failure_and_success(self):
        request = httpx.Request("POST", "https://api.deepseek.com/chat/completions")
        broke = mock.Mock()
        broke.chat.completions.create.side_effect = openai.APIStatusError(
            "Insufficient Balance", response=httpx.Response(402, request=request), body=None)
        with mock.patch.object(llm, "get_client", return_value=broke):
            with self.assertRaises(llm.LLMError):
                llm.chat_json([{"role": "user", "content": "x"}])
        self.assertEqual(alerts.flush(self.send_ok), 1)
        fine = mock.Mock()
        fine.chat.completions.create.return_value = mock.Mock(choices=[mock.Mock(message=mock.Mock(content='{"ok": true}'))])
        with mock.patch.object(llm, "get_client", return_value=fine):
            self.assertEqual(llm.chat_json([{"role": "user", "content": "x"}]), {"ok": True})
        self.assertEqual(alerts.flush(self.send_ok), 1)
        self.assertEqual(self.sent[-1][1], alerts.RECOVERED_TEXT)


if __name__ == "__main__":
    unittest.main()
