"""Ссылка на поиск видео по технике в ответе на /technique."""

import os
import sys
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tests.test_bot import NOW, DbTestCase  # noqa: E402  (заодно ставит заглушку vk_api)
from core import exercise_videos, exercises_db, technique  # noqa: E402
from handlers import router  # noqa: E402


class VideoSearchTest(unittest.TestCase):
    def test_url_points_to_youtube_search_with_exercise_name(self):
        lib = exercises_db.EXERCISES_BY_ID["bench_press_barbell"]
        url = technique.video_search_url(lib)
        parsed = urlparse(url)
        self.assertEqual((parsed.scheme, parsed.netloc, parsed.path), ("https", "www.youtube.com", "/results"))
        query = parse_qs(parsed.query)["search_query"][0]
        self.assertTrue(query.startswith("Жим штанги лёжа"))
        self.assertTrue(query.endswith("техника выполнения"))
        self.assertNotIn(" ", url)

    def test_every_exercise_gets_a_clean_search_link(self):
        for lib in exercises_db.EXERCISE_LIBRARY:
            url = technique.video_search_url(lib)
            self.assertTrue(url.startswith("https://www.youtube.com/results?search_query="), lib["id"])
            self.assertNotIn("(", parse_qs(urlparse(url).query)["search_query"][0], lib["id"])

    def test_technique_reply_has_search_link_with_and_without_gif(self):
        with mock.patch.object(exercise_videos, "VIDEO_URLS", {"plank": "https://youtu.be/abc"}):
            with_gif = technique.technique_reply("планка", None)
        self.assertIn("https://youtu.be/abc", with_gif)
        self.assertIn("🔎 Больше видео по технике: https://www.youtube.com/results?search_query=", with_gif)
        with mock.patch.object(exercise_videos, "VIDEO_URLS", {}):
            without_gif = technique.technique_reply("планка", None)
        self.assertIn("пока нет", without_gif)
        self.assertIn("🔎 Больше видео по технике:", without_gif)


class RouterTest(DbTestCase):
    def test_free_form_request_gets_search_link(self):
        self.make_user_with_program()
        out = []
        router.handle_message(1, "покажи технику жима лёжа", NOW, lambda t, keyboard=None: out.append(t), None)
        self.assertIn("youtube.com/results?search_query=", out[0])


if __name__ == "__main__":
    unittest.main()
