"""
python manage.py health: отчёт о состоянии (настройки, база, бот, VK, DeepSeek, бэкапы). Сеть и процессы подменяются.
Запуск из корня проекта:  python -m unittest discover -s tests
"""

import contextlib
import io
import os
import time
import unittest
from unittest import mock

from test_bot import DbTestCase

import manage

ENV = {"VK_TOKEN": "t", "DEEPSEEK_API_KEY": "k", "ADMIN_VK_ID": "42"}


class HealthTests(DbTestCase):
    def setUp(self):
        super().setUp()
        self.project = os.path.join(self.tmp.name, "project")
        os.makedirs(os.path.join(self.project, "backups"))
        patches = [
            mock.patch.object(manage, "PROJECT_DIR", self.project),
            mock.patch.dict(os.environ, ENV),
            mock.patch.object(manage, "_check_vk", return_value=""),
            mock.patch.object(manage, "_check_deepseek", return_value=(None, "")),
            mock.patch.object(manage, "_process_info", return_value=(True, "01:02:03")),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        with open(os.path.join(self.project, "bot.pid"), "w") as f:
            f.write("12345")
        self.backup = os.path.join(self.project, "backups", "fitness_bot-2026-12-21_000000.db")
        open(self.backup, "w").close()

    def report(self, **kw):
        return manage.collect_health(**kw)

    def has(self, results, level, fragment):
        return any(lv == level and fragment in text for lv, text in results)

    def test_everything_fine(self):
        results = self.report()
        self.assertEqual([r for r in results if r[0] != "ok"], [])
        self.assertTrue(self.has(results, "ok", "бот запущен (PID 12345, работает 01:02:03)"))
        self.assertTrue(self.has(results, "ok", "DeepSeek отвечает"))

    def test_missing_keys_fail(self):
        with mock.patch.dict(os.environ, {"VK_TOKEN": "", "DEEPSEEK_API_KEY": ""}):
            results = self.report()
        self.assertTrue(self.has(results, "fail", "VK_TOKEN НЕ ЗАДАН"))
        self.assertTrue(self.has(results, "fail", "DEEPSEEK_API_KEY НЕ ЗАДАН"))

    def test_deepseek_balance_is_shown_as_failure(self):
        with mock.patch.object(manage, "_check_deepseek", return_value=("balance", "402 Insufficient Balance")):
            results = self.report()
        self.assertTrue(self.has(results, "fail", "DeepSeek: balance"))

    def test_no_llm_flag_skips_the_request(self):
        with mock.patch.object(manage, "_check_deepseek") as probe:
            results = self.report(llm_check=False)
        probe.assert_not_called()
        self.assertTrue(self.has(results, "warn", "пропущен"))

    def test_bot_not_running(self):
        os.remove(os.path.join(self.project, "bot.pid"))
        self.assertTrue(self.has(self.report(), "fail", "бот не запущен"))
        with open(os.path.join(self.project, "bot.pid"), "w") as f:
            f.write("12345")
        with mock.patch.object(manage, "_process_info", return_value=(False, "")):
            self.assertTrue(self.has(self.report(), "fail", "бот не запущен"))

    def test_vk_failure(self):
        with mock.patch.object(manage, "_check_vk", return_value="ConnectionError: нет сети"):
            self.assertTrue(self.has(self.report(), "fail", "VK API не отвечает: ConnectionError"))

    def test_old_or_missing_backup_is_a_warning(self):
        old = time.time() - 5 * 86400
        os.utime(self.backup, (old, old))
        self.assertTrue(self.has(self.report(), "warn", "последняя копия базы"))
        os.remove(self.backup)
        self.assertTrue(self.has(self.report(), "warn", "резервных копий базы не найдено"))

    def test_alerts_disabled_is_a_warning(self):
        with mock.patch.dict(os.environ, {"ADMIN_VK_ID": ""}):
            self.assertTrue(self.has(self.report(), "warn", "оповещения о сбоях выключены"))

    def test_missing_database_fails(self):
        with mock.patch.object(manage.db, "DB_FILE", os.path.join(self.tmp.name, "нет.db")):
            self.assertTrue(self.has(self.report(), "fail", "база данных не найдена"))

    def test_exit_code(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(manage, "_load_env"):
            self.assertEqual(manage.health(), 0)
            with mock.patch.object(manage, "_check_deepseek", return_value=("auth", "401")):
                self.assertEqual(manage.health(), 1)
        self.assertIn("Итого", out.getvalue())


if __name__ == "__main__":
    unittest.main()
