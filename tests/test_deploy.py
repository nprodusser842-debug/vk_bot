"""
Файлы для запуска на виртуальном хостинге: keep_alive.sh (запуск и перезапуск бота) и deploy/passenger_wsgi.py (веб).
Запуск из корня проекта:  python -m unittest discover -s tests -v
"""

import functools
import importlib.util
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from test_bot import DbTestCase

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@unittest.skipUnless(shutil.which("bash"), "нужен bash (на хостинге он есть)")
class KeepAliveTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.home, "vk_bot"))
        os.makedirs(os.path.join(self.home, "botenv", "bin"))
        shutil.copy(os.path.join(ROOT, "keep_alive.sh"), os.path.join(self.home, "vk_bot", "keep_alive.sh"))
        open(os.path.join(self.home, "vk_bot", "main.py"), "w").write("")
        fake_python = os.path.join(self.home, "botenv", "bin", "python")
        open(fake_python, "w").write("#!/bin/bash\nsleep 60\n")   # «бот» — просто долгий процесс
        os.chmod(fake_python, 0o755)
        self.addCleanup(shutil.rmtree, self.home, True)
        self.addCleanup(self.kill_bot)

    def run_script(self):
        subprocess.run(["bash", os.path.join(self.home, "vk_bot", "keep_alive.sh")], env={**os.environ, "HOME": self.home},
                       check=True, timeout=20)
        time.sleep(0.3)
        return int(open(os.path.join(self.home, "vk_bot", "bot.pid")).read())

    def kill_bot(self):
        try:
            pid = int(open(os.path.join(self.home, "vk_bot", "bot.pid")).read())
            os.kill(pid, signal.SIGKILL)
        except (OSError, ValueError):
            pass

    def alive(self, pid):
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        return not state.startswith("Z")

    def test_starts_once_and_restarts_after_kill(self):
        first = self.run_script()
        self.assertTrue(self.alive(first))
        self.assertEqual(self.run_script(), first)          # повторный вызов не плодит копии
        self.assertEqual(self.run_script(), first)
        os.kill(first, signal.SIGKILL)
        time.sleep(0.3)
        second = self.run_script()                          # процесс убит — поднимается заново
        self.assertNotEqual(second, first)
        self.assertTrue(self.alive(second))
        log = open(os.path.join(self.home, "vk_bot", "keep_alive.log"), encoding="utf-8").read()
        self.assertEqual(log.count("запуск бота"), 2)

    def test_stale_pid_file_does_not_block_start(self):
        open(os.path.join(self.home, "vk_bot", "bot.pid"), "w").write("999999")   # такого процесса нет
        self.assertTrue(self.alive(self.run_script()))


class PassengerWsgiTest(DbTestCase):
    def load(self):
        base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, base, True)
        os.symlink(ROOT, os.path.join(base, "vk_bot"))
        source = open(os.path.join(ROOT, "deploy", "passenger_wsgi.py"), encoding="utf-8").read()
        path = os.path.join(base, "passenger_wsgi.py")
        open(path, "w", encoding="utf-8").write(source.replace("/var/www/u0000000/data", base))
        cwd, saved_path = os.getcwd(), list(sys.path)
        self.addCleanup(os.chdir, cwd)
        self.addCleanup(lambda: sys.path.__setitem__(slice(None), saved_path))
        spec = importlib.util.spec_from_file_location("passenger_wsgi_under_test", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_exposes_working_wsgi_application(self):
        module = self.load()
        client = module.application.test_client()
        info = client.get("/api/me").get_json()
        self.assertTrue(info["authenticated"])
        self.assertEqual(client.get("/").status_code, 200)

    def test_settings_come_from_env(self):
        old = {k: os.environ.get(k) for k in ("WEB_INVITE_CODE", "WEB_ALLOW_GUESTS")}
        os.environ.update({"WEB_INVITE_CODE": "club-2026", "WEB_ALLOW_GUESTS": "0"})
        try:
            info = self.load().application.test_client().get("/api/me").get_json()
        finally:
            for key, value in old.items():
                os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        self.assertEqual((info["invite_required"], info["allow_guests"], info["authenticated"]), (True, False, False))

    def test_proxy_trust_can_be_switched_off_from_env(self):
        from web import app as web_app
        seen = {}
        original = web_app.create_app

        @functools.wraps(original)   # сигнатура должна остаться настоящей: по ней файл отбрасывает неизвестные настройки
        def spy(*args, **kw):
            seen.update(kw)
            return original(*args, **kw)

        web_app.create_app = spy
        os.environ["WEB_TRUST_PROXY"] = "0"
        try:
            self.load()
        finally:
            web_app.create_app = original
            os.environ.pop("WEB_TRUST_PROXY", None)
        self.assertIs(seen.get("trust_proxy"), False)


if __name__ == "__main__":
    unittest.main()
