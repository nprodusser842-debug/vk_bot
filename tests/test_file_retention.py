"""
Word-файлы в истории чата хранятся ограниченно (по умолчанию 14 дней, сообщения — 180): файл можно получить заново,
а каждая копия попадает во все резервные копии базы. Плюс команда manage.py cleanup.
Запуск из корня проекта:  python -m unittest discover -s tests
"""

import contextlib
import io
import os
import unittest
from unittest import mock

from test_bot import DbTestCase

import manage
from db import database as db


class PruneFilesTests(DbTestCase):
    def add(self, uid, text, age_days, with_file=True):
        message_id = db.add_message(uid, "out", text, file_name="plan.docx" if with_file else None,
                                    file_data=b"x" * 1000 if with_file else None)
        with db.get_connection() as conn:
            conn.execute("UPDATE messages SET created_at = datetime('now', ?) WHERE id = ?", (f"-{age_days} days", message_id))
        return message_id

    def test_old_files_go_recent_stay_text_stays(self):
        uid = db.create_account()
        old = self.add(uid, "📎 План в Word", 20)
        recent = self.add(uid, "📎 План в Word", 3)
        plain_old = self.add(uid, "просто текст", 100, with_file=False)
        self.assertEqual(db.prune_files(14), 1)
        self.assertIsNone(db.get_message_file(uid, old))
        self.assertIsNotNone(db.get_message_file(uid, recent))
        by_id = {m["id"]: m for m in db.get_messages(uid)}
        self.assertFalse(by_id[old]["has_file"])
        self.assertTrue(by_id[recent]["has_file"])
        self.assertIn("файл удалён по сроку хранения", by_id[old]["text"])
        self.assertTrue(by_id[old]["text"].startswith("📎 План в Word"))     # исходный текст на месте
        self.assertEqual(by_id[plain_old]["text"], "просто текст")           # у сообщений без файла ничего не меняется

    def test_second_run_does_nothing_and_note_is_not_duplicated(self):
        uid = db.create_account()
        old = self.add(uid, "📎 План в Word", 30)
        self.assertEqual(db.prune_files(14), 1)
        self.assertEqual(db.prune_files(14), 0)
        text = next(m["text"] for m in db.get_messages(uid) if m["id"] == old)
        self.assertEqual(text.count("файл удалён по сроку хранения"), 1)

    def test_default_period_is_shorter_than_message_period(self):
        with mock.patch.dict(os.environ, {"FILE_RETENTION_DAYS": ""}):
            self.assertEqual(db.file_retention_days(), 14)
        self.assertLess(db.file_retention_days(), db.MESSAGE_RETENTION_DAYS)

    def test_environment_variable_sets_the_period(self):
        uid = db.create_account()
        old = self.add(uid, "📎 План в Word", 5)
        with mock.patch.dict(os.environ, {"FILE_RETENTION_DAYS": "3"}):
            self.assertEqual(db.file_retention_days(), 3)
            self.assertEqual(db.prune_files(), 1)                       # 5 дней > 3: файл убран
        self.assertIsNone(db.get_message_file(uid, old))
        for bad in ("0", "-2", "много"):
            with self.subTest(value=bad), mock.patch.dict(os.environ, {"FILE_RETENTION_DAYS": bad}):
                self.assertEqual(db.file_retention_days(), 14)          # некорректное значение — по умолчанию


class CleanupCommandTests(DbTestCase):
    def run_cleanup(self, **kw):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = manage.cleanup(**kw)
        return code, out.getvalue()

    def test_cleanup_reports_and_works(self):
        uid = db.create_account()
        old = db.add_message(uid, "out", "📎 План", file_name="a.docx", file_data=b"x" * 5000)
        with db.get_connection() as conn:
            conn.execute("UPDATE messages SET created_at = datetime('now', '-40 days') WHERE id = ?", (old,))
        code, text = self.run_cleanup()
        self.assertEqual(code, 0)
        self.assertIn("Убрано Word-файлов старше 14 дней: 1", text)
        self.assertIn("Размер базы:", text)

    def test_vacuum_shrinks_the_file(self):
        uid = db.create_account()
        ids = [db.add_message(uid, "out", "📎 План", file_name="a.docx", file_data=os.urandom(50_000)) for _ in range(20)]
        with db.get_connection() as conn:
            conn.execute("UPDATE messages SET created_at = datetime('now', '-40 days')")
        with db.get_connection() as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        before = os.path.getsize(db.DB_FILE)
        code, text = self.run_cleanup(vacuum=True)
        self.assertEqual((code, len(ids)), (0, 20))
        self.assertLess(os.path.getsize(db.DB_FILE), before / 2)
        self.assertNotIn("не уменьшается", text)

    def test_missing_database(self):
        with mock.patch.object(manage.db, "DB_FILE", "/нет/такой/базы.db"):
            code, text = self.run_cleanup()
        self.assertEqual(code, 1)
        self.assertIn("не найдена", text)


if __name__ == "__main__":
    unittest.main()
