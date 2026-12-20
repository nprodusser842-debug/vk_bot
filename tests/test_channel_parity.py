"""
Паритет веба и VK: всё, что доступно в боковой панели сайта, доступно и кнопками VK; команды /web и /web_logout работают
в обоих каналах. Если добавите пункт в web/static/menu.js — тест напомнит добавить кнопку в VK (handlers/menu.py).
Запуск из корня проекта:  python -m unittest discover -s tests
"""

import json
import os
import re
import unittest

from test_web import WebCase

from db import database as db
from handlers import menu

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

try:
    import vk_api  # noqa: F401
except ImportError:
    vk_api = None


def web_menu_commands():
    """Команды из боковой панели веба (web/static/menu.js), приведённые к каноническому виду."""
    with open(os.path.join(ROOT, "web", "static", "menu.js"), encoding="utf-8") as f:
        source = f.read()
    return {menu.normalize_command(cmd) for _, cmd in re.findall(r'\["([^"]+)",\s*"(/[^"]+)"\]', source)}


class MenuParityTests(unittest.TestCase):
    def test_web_menu_is_parsed(self):
        self.assertGreaterEqual(len(web_menu_commands()), 10)   # защита от тихо поломанного разбора файла

    def test_every_vk_button_maps_to_a_command(self):
        for label in menu.MENU_KEYBOARD.labels():
            with self.subTest(label=label):
                self.assertTrue(menu.normalize_label(label).startswith("/"), label)

    def test_vk_menu_covers_every_web_menu_command(self):
        vk_commands = {menu.normalize_label(label) for label in menu.MENU_KEYBOARD.labels()}
        self.assertEqual(sorted(web_menu_commands() - vk_commands), [], "в VK-меню нет кнопок для пунктов веба")

    @unittest.skipIf(vk_api is None, "vk_api не установлен")
    def test_vk_keyboard_fits_vk_limits(self):
        data = json.loads(menu.MENU_KEYBOARD.to_vk_json())
        self.assertLessEqual(len(data["buttons"]), 10)                                   # VK: не больше 10 строк
        for row in data["buttons"]:
            self.assertLessEqual(len(row), 4)                                           # и 4 кнопок в строке
            for button in row:
                self.assertLessEqual(len(button["action"]["label"]), 40)                # подпись — до 40 символов


class WebCommandsTests(WebCase):
    CREDENTIALS = {"login": "parity", "password": "хорошийпароль-12345"}

    def sign_in(self, client):
        self.assertEqual(client.post("/api/auth/login", json=self.CREDENTIALS).status_code, 200)

    def setUp(self):
        super().setUp()
        self.assertEqual(self.client.post("/api/auth/register", json=self.CREDENTIALS).status_code, 201)
        self.client.post("/api/auth/logout", json={})

    def test_web_command_answers_instead_of_repeating_help(self):
        self.sign_in(self.client)
        self.assertEqual(self.post(self.client, "/web").status_code, 202)
        reply = self.messages(self.client)[-1]["text"]
        self.assertIn("Ты уже в веб-версии", reply)
        self.assertNotIn("Как мной пользоваться", reply)

    def test_web_logout_closes_other_devices_and_keeps_this_one(self):
        phone, laptop = self.app.test_client(), self.client
        self.sign_in(phone)
        self.sign_in(laptop)
        phone_token = phone.get_cookie("session").value
        laptop_token = laptop.get_cookie("session").value
        self.assertEqual(self.post(laptop, "/web_logout").status_code, 202)
        self.assertIsNone(db.get_session_user(phone_token))             # чужое устройство вышло
        self.assertIsNotNone(db.get_session_user(laptop_token))         # текущее осталось
        self.assertIn("Закрыл входы на других устройствах: 1", self.messages(laptop)[-1]["text"])

    def test_web_logout_without_other_devices(self):
        self.sign_in(self.client)
        self.post(self.client, "/web_logout")
        self.assertEqual(self.messages(self.client)[-1]["text"], "Других открытых входов нет.")
        self.assertIsNotNone(db.get_session_user(self.client.get_cookie("session").value))


if __name__ == "__main__":
    unittest.main()
