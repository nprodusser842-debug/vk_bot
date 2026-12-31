"""
Кеширование веба: страница и статика с Cache-Control: no-cache (браузер сверяется с сервером, иначе после обновления сайта
можно получить новый index.html со старым app.js), данные /api — no-store; service worker кеширует оболочку целиком.
Запуск из корня проекта:  python -m unittest discover -s tests
"""

import os
import re
import unittest

from test_web import WebCase

SW_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "static", "sw.js")


class CacheHeaderTests(WebCase):
    def test_page_and_static_are_revalidated(self):
        for path in ("/", "/static/app.js", "/static/style.css", "/manifest.webmanifest", "/sw.js"):
            with self.subTest(path=path):
                resp = self.client.get(path)
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.headers["Cache-Control"], "no-cache")

    def test_api_is_never_cached(self):
        self.assertEqual(self.client.get("/api/me").headers["Cache-Control"], "no-store")
        self.assertEqual(self.client.get("/api/messages").headers["Cache-Control"], "no-store")

    def test_error_pages_get_a_cache_header_too(self):
        self.assertEqual(self.client.get("/нет-такой-страницы").headers["Cache-Control"], "no-cache")


class ServiceWorkerShellTests(WebCase):
    def shell(self):
        source = open(SW_PATH, encoding="utf-8").read()
        block = re.search(r"var SHELL = \[(.*?)\];", source, re.S).group(1)
        return re.findall(r'"([^"]+)"', block)

    def test_every_shell_file_is_served(self):
        # если хотя бы один файл из списка не отдаётся, установка service worker падает целиком
        paths = self.shell()
        self.assertGreaterEqual(len(paths), 8)
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_shell_covers_every_script_and_style_of_the_page(self):
        resp = self.client.get("/")
        html = resp.get_data(as_text=True)
        resp.close()
        used = re.findall(r'(?:src|href)="(/static/[^"]+\.(?:js|css))"', html)
        self.assertTrue(used)
        self.assertEqual(sorted(set(used) - set(self.shell())), [], "файл страницы не попадёт в офлайн-оболочку")

    def test_cache_version_is_bumped(self):
        self.assertIn('var CACHE = "trainer-shell-v2";', open(SW_PATH, encoding="utf-8").read())


if __name__ == "__main__":
    unittest.main()
