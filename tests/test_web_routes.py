"""
Веб-приложение: create_app собирается из групп маршрутов (раньше одна функция на 300 строк). Тесты фиксируют полный набор
маршрутов и способ сборки, чтобы при будущих правках ничего не потерялось. Запуск из корня проекта:  python -m unittest discover -s tests
"""

import ast
import inspect
import unittest
from zoneinfo import ZoneInfo

from test_web import WebCase

from web import app as web_app
from web.service import WebChat

EXPECTED_ROUTES = {
    ("/", "GET"), ("/manifest.webmanifest", "GET"), ("/sw.js", "GET"),
    ("/api/me", "GET"), ("/api/timezone", "POST"),
    ("/api/auth/register", "POST"), ("/api/auth/login", "POST"), ("/api/auth/password", "POST"), ("/api/auth/logout", "POST"),
    ("/api/auth/vk/start", "POST"), ("/api/auth/vk/status", "POST"), ("/api/auth/vk/resolve", "POST"),
    ("/api/messages", "GET"), ("/api/message", "POST"), ("/api/files/<int:message_id>", "GET"),
}


class RouteTests(WebCase):
    def test_all_routes_are_registered(self):
        routes = {(r.rule, m) for r in self.app.url_map.iter_rules() for m in r.methods - {"HEAD", "OPTIONS"}
                  if r.endpoint != "static"}
        self.assertEqual(routes, EXPECTED_ROUTES)

    def test_hooks_and_error_handlers_are_installed(self):
        self.assertEqual([f.__name__ for fs in self.app.before_request_funcs.values() for f in fs], ["start_timer"])
        self.assertEqual([f.__name__ for fs in self.app.after_request_funcs.values() for f in fs], ["security_headers"])
        handlers = sorted(f.__name__ for spec in self.app.error_handler_spec.values() for d in spec.values() for f in d.values())
        self.assertEqual(handlers, ["http_error", "unhandled_error"])

    def test_security_headers_reach_every_response(self):
        resp = self.client.get("/api/me")
        self.assertEqual(resp.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("default-src 'self'", resp.headers["Content-Security-Policy"])


class SettingsTests(WebCase):
    def make(self, **kw):
        return web_app.create_app(WebChat(ZoneInfo("Europe/Moscow"), workers=1), **kw)

    def test_settings_reach_the_handlers(self):
        client = self.make(invite_code="секрет", allow_vk_login=False).test_client()
        me = client.get("/api/me").get_json()
        self.assertTrue(me["invite_required"])
        self.assertFalse(me["vk_login_enabled"])
        self.assertEqual(client.post("/api/auth/vk/start", json={}).status_code, 404)

    def test_guests_can_be_disabled(self):
        client = self.make(allow_guests=False).test_client()
        self.assertFalse(client.get("/api/me").get_json()["authenticated"])
        self.assertEqual(client.post("/api/message", json={"text": "привет"}).status_code, 401)

    def test_secure_cookies_flag(self):
        for secure in (True, False):
            with self.subTest(secure=secure):
                cookie = self.make(secure_cookies=secure).test_client().get("/api/me").headers["Set-Cookie"]
                self.assertEqual("Secure" in cookie, secure)


class StructureTests(unittest.TestCase):
    def test_create_app_is_only_an_assembler(self):
        tree = ast.parse(inspect.getsource(web_app))
        sizes = {n.name: n.end_lineno - n.lineno + 1 for n in tree.body if isinstance(n, ast.FunctionDef)}
        self.assertLessEqual(sizes["create_app"], 40)
        for name in ("_install_hooks", "_register_static", "_register_account_routes", "_register_password_routes",
                     "_register_vk_routes", "_register_chat_routes"):
            self.assertIn(name, sizes)
            self.assertLessEqual(sizes[name], 100, f"{name} снова разрослась")


if __name__ == "__main__":
    unittest.main()
