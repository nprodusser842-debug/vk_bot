"""Тесты разбора ссылок в сообщениях веб-чата (web/static/richtext.js). Нужен node; без него тесты пропускаются."""

import json
import os
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JS = os.path.join(ROOT, "web", "static", "richtext.js")
GIF = "https://cdn.jsdelivr.net/gh/nprodusser842-debug/vk_bot_gifs@main/gifs/bench_press_barbell.gif"


def run_js(expr: str):
    code = f"const R = require({json.dumps(JS)}); process.stdout.write(JSON.stringify({expr}));"
    out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=20, check=True).stdout
    return json.loads(out)


@unittest.skipUnless(shutil.which("node"), "node не установлен")
class RichTextTest(unittest.TestCase):
    def split(self, text):
        return run_js(f"R.splitRich({json.dumps(text)})")

    def test_technique_message_gets_clickable_gif_link(self):
        parts = self.split(f"🎯 Жим\\n\\n• держи лопатки\\n\\n🎞 Как выполнять: {GIF}\\nНа гифке — близкий вариант.".replace("\\n", "\n"))
        self.assertEqual([p["type"] for p in parts], ["text", "link", "text"])
        self.assertEqual(parts[1]["url"], GIF)
        self.assertTrue(parts[1]["image"])
        self.assertTrue(parts[0]["value"].endswith("Как выполнять: "))
        self.assertTrue(parts[2]["value"].startswith("\nНа гифке"))

    def test_plain_links_are_links_but_not_images(self):
        parts = self.split("Смотри https://youtu.be/abc123, а ещё (https://example.com/a).")
        links = [p for p in parts if p["type"] == "link"]
        self.assertEqual([p["url"] for p in links], ["https://youtu.be/abc123", "https://example.com/a"])
        self.assertFalse(any(p["image"] for p in links))
        self.assertEqual(parts[-1], {"type": "text", "value": ")."})   # знаки препинания остались текстом

    def test_long_links_get_short_label(self):
        search = "https://www.youtube.com/results?search_query=%D0%96%D0%B8%D0%BC+%D1%82%D0%B5%D1%85%D0%BD%D0%B8%D0%BA%D0%B0"
        link = [p for p in self.split(f"🔎 Больше видео: {search}") if p["type"] == "link"][0]
        self.assertEqual(link["url"], search)
        self.assertEqual(link["label"], "youtube.com/…")
        short = [p for p in self.split("Смотри https://youtu.be/abc123") if p["type"] == "link"][0]
        self.assertEqual(short["label"], "youtu.be/abc123")

    def test_images_only_from_trusted_hosts_over_https(self):
        self.assertTrue(run_js(f"R.isInlineImage({json.dumps(GIF)})"))
        self.assertTrue(run_js('R.isInlineImage("https://raw.githubusercontent.com/u/r/main/gifs/a.gif")'))
        self.assertFalse(run_js('R.isInlineImage("https://evil.example/a.gif")'))
        self.assertFalse(run_js('R.isInlineImage("http://cdn.jsdelivr.net/a.gif")'))
        self.assertFalse(run_js('R.isInlineImage("https://cdn.jsdelivr.net/a.html")'))

    def test_text_without_links_and_dangerous_schemes(self):
        self.assertEqual(self.split("просто текст"), [{"type": "text", "value": "просто текст"}])
        self.assertEqual(self.split(""), [])
        parts = self.split("javascript:alert(1) и <script>")
        self.assertEqual([p["type"] for p in parts], ["text"])


if __name__ == "__main__":
    unittest.main()
