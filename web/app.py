"""
Веб-интерфейс чата с тренером (Flask). Пока без регистрации: каждый браузер получает гостевой аккаунт по cookie,
позже к нему можно привязать логин/пароль и VK, не теряя данных.
"""

import os
import threading
import time
from collections import defaultdict, deque
from typing import Deque, Dict, Optional
from urllib.parse import quote, urlparse

from flask import Flask, Response, abort, g, jsonify, request, send_from_directory

from db import database as db
from web.service import MAX_TEXT_CHARS, WebChat

COOKIE_NAME = "session"
NEW_ACCOUNTS_PER_HOUR = 20  # защита от массового создания гостевых аккаунтов с одного адреса
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

_new_account_hits: Dict[str, Deque[float]] = defaultdict(deque)
_new_account_lock = threading.Lock()


def _may_create_account(ip: str) -> bool:
    now = time.monotonic()
    with _new_account_lock:
        hits = _new_account_hits[ip]
        while hits and now - hits[0] > 3600:
            hits.popleft()
        if len(hits) >= NEW_ACCOUNTS_PER_HOUR:
            return False
        hits.append(now)
        return True


def create_app(chat: WebChat, secure_cookies: bool = False) -> Flask:
    app = Flask(__name__, static_folder=STATIC_DIR, static_url_path="/static")
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024

    @app.after_request
    def security_headers(resp: Response) -> Response:
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
        if request.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        new_token = g.get("new_token")
        if new_token:
            resp.set_cookie(
                COOKIE_NAME, new_token, max_age=db.SESSION_DAYS * 86400,
                httponly=True, samesite="Lax", secure=secure_cookies, path="/",
            )
        return resp

    def current_user(create: bool = False) -> Optional[int]:
        user_id = db.get_session_user(request.cookies.get(COOKIE_NAME))
        if user_id is None and create:
            if not _may_create_account(request.remote_addr or "?"):
                abort(429)
            user_id = db.create_account()
            g.new_token = db.create_session(user_id)
        return user_id

    def check_origin() -> None:
        """Запросы, меняющие данные, принимаем только со своей страницы (защита от чужих сайтов)."""
        origin = request.headers.get("Origin")
        if origin and urlparse(origin).netloc != request.host:
            abort(403)

    @app.get("/")
    def index():
        return send_from_directory(STATIC_DIR, "index.html")

    @app.get("/api/me")
    def me():
        user_id = current_user(create=True)
        return jsonify({"guest": True, "vk_linked": db.get_external_id(user_id, "vk") is not None})

    @app.get("/api/messages")
    def messages():
        user_id = current_user()
        if user_id is None:
            return jsonify({"messages": []})
        after = request.args.get("after", default=0, type=int) or 0
        return jsonify({"messages": db.get_messages(user_id, after_id=max(after, 0), limit=100)})

    @app.post("/api/message")
    def post_message():
        check_origin()
        if not request.is_json:
            abort(415)
        payload = request.get_json(silent=True)
        text = payload.get("text") if isinstance(payload, dict) else None
        if not isinstance(text, str) or not text.strip():
            return jsonify({"error": "empty"}), 400
        if len(text) > MAX_TEXT_CHARS:
            return jsonify({"error": "too_long"}), 413
        user_id = current_user(create=True)
        if chat.submit(user_id, text.strip()) == "limited":
            return jsonify({"error": "rate_limited"}), 429
        return jsonify({"ok": True}), 202

    @app.get("/api/files/<int:message_id>")
    def download(message_id: int):
        user_id = current_user()
        file = db.get_message_file(user_id, message_id) if user_id is not None else None
        if not file:
            abort(404)
        resp = Response(file["data"], mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        resp.headers["Content-Disposition"] = f"attachment; filename=plan.docx; filename*=UTF-8''{quote(file['name'])}"
        return resp

    return app
