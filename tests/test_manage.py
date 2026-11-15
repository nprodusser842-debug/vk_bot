"""Служебные команды manage.py: резервная копия базы."""

import os
import sqlite3
import stat
import tempfile
import time
import unittest

from test_bot import DbTestCase

import manage
from db import database as db


class BackupTest(DbTestCase):
    def test_backup_is_a_complete_working_copy(self):
        uid = db.create_account()
        db.add_message(uid, "out", "привет", file_name="План.docx", file_data=b"PKdata")
        with tempfile.TemporaryDirectory() as folder:
            path = manage.backup(folder)
            self.assertTrue(os.path.basename(path).startswith("fitness_bot-"))
            conn = sqlite3.connect(path)
            try:
                self.assertEqual(conn.execute("SELECT text FROM messages").fetchone()[0], "привет")
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], 1)
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            finally:
                conn.close()

    def test_copy_is_private_on_posix(self):
        if os.name != "posix":
            self.skipTest("права доступа POSIX")
        with tempfile.TemporaryDirectory() as folder:
            mode = stat.S_IMODE(os.stat(manage.backup(folder)).st_mode)
            self.assertEqual(mode, 0o600)

    def test_keeps_only_latest_copies(self):
        with tempfile.TemporaryDirectory() as folder:
            names = []
            for _ in range(4):
                names.append(os.path.basename(manage.backup(folder, keep=2)))
                time.sleep(1.1)  # в имени файла время с точностью до секунды
            left = sorted(os.listdir(folder))
            self.assertEqual(left, names[-2:])

    def test_backup_while_database_is_being_written(self):
        uid = db.create_account()
        with tempfile.TemporaryDirectory() as folder, db.get_connection(immediate=True) as writer:
            writer.execute("INSERT INTO messages (user_id, direction, text) VALUES (?, 'in', 'в процессе записи')", (uid,))
            path = manage.backup(folder)   # писатель ещё не закоммитил — копия всё равно целостная
            conn = sqlite3.connect(path)
            try:
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
