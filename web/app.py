"""
Веб-интерфейс чата с тренером (Flask). Пока без регистрации: каждый браузер получает гостевой аккаунт по cookie,
позже к нему можно привязать логин/пароль и VK, не теряя данных.
"""

import hmac
import logging
import logging.handlers
import os
import threading
import time
from collections import defaultdict, deque
from typing import Deque, Dict, Optional
from urllib.parse import quote, urlparse

from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from flask import Flask, Response, abort, g, jsonify, request, send_from_directory

from core import tzutil
from db import database as db, web_sessions
from handlers import linking
from web import auth
from web.service import MAX_TEXT_CHARS, WebChat

COOKIE_NAME = "session"
NEW_ACCOUNTS_PER_HOUR = 20  # защита от массового создания гостевых аккаунтов с одного адреса
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SLOW_API_SECONDS = 3.0   # запросы к /api/ дольше этого попадают в журнал: по ним видно, где «тормозит» хостинг

log = logging.getLogger("trainer-bot.web")

_new_account_hits: Dict[str, Deque[float]] = defaultdict(deque)
_new_account_lock = threading.Lock()
_login_throttle = auth.LoginThrottle()
_vk_start_hits: Dict[str, Deque[float]] = defaultdict(deque)
settings = {"vk_group_id": None}  # заполняет main после запуска VK-бота: нужен для ссылки на сообщения сообщества
VK_STARTS_PER_HOUR = 20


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


def _allow_vk_start(ip: str) -> bool:
    now = time.monotonic()
    with _new_account_lock:
        hits = _vk_start_hits[ip]
        while hits and now - hits[0] > 3600:
            hits.popleft()
        if len(hits) >= VK_STARTS_PER_HOUR:
            return False
        hits.append(now)
        return True


def _setup_web_logging() -> None:
    """
    Под Passenger логирование не настроено, и ошибки теряются среди служебных записей хостинга. Тогда пишем в web.log
    (рядом с bot.log). Включается само под Passenger или явно: WEB_LOG_FILE=путь. Когда логи уже настроены (бот), не трогаем.
    """
    path = os.getenv("WEB_LOG_FILE", "").strip() or (os.path.join(PROJECT_DIR, "web.log") if os.getenv("PASSENGER_APP_ENV") else "")
    root = logging.getLogger()
    if not path or root.handlers:
        return
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=500_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(handler)
    root.setLevel(logging.INFO)


class _WebContext:
    """
    Настройки приложения и общие помощники для обработчиков. Раньше всё это жило замыканиями внутри create_app
    (300 строк в одной функции); теперь обработчики разложены по группам (_register_*), а помощники — здесь.
    """

    def __init__(self, chat: WebChat, invite_code: Optional[str], allow_guests: bool, allow_vk_login: bool) -> None:
        self.chat = chat
        self.invite_code = invite_code
        self.allow_guests = allow_guests
        self.allow_vk_login = allow_vk_login

    def current_user(self, create: bool = False) -> Optional[int]:
        user_id = db.get_session_user(request.cookies.get(COOKIE_NAME))
        if user_id is None and create and self.allow_guests:
            if not _may_create_account(request.remote_addr or "?"):
                abort(429)
            user_id = db.create_account()
            g.new_token = db.create_session(user_id)
        return user_id

    def check_origin(self) -> None:
        """Запросы, меняющие данные, принимаем только со своей страницы (защита от чужих сайтов)."""
        origin = request.headers.get("Origin")
        if origin and urlparse(origin).netloc != request.host:
            abort(403)

    def json_body(self) -> dict:
        self.check_origin()
        if not request.is_json:
            abort(415)
        payload = request.get_json(silent=True)
        return payload if isinstance(payload, dict) else {}

    def start_session(self, user_id: int) -> None:
        """Новая сессия на вход/регистрацию; прежняя закрывается (токен каждый раз новый)."""
        db.delete_session(request.cookies.get(COOKIE_NAME))
        g.new_token = db.create_session(user_id)

    def me_payload(self, user_id: Optional[int]) -> dict:
        base = {"allow_guests": self.allow_guests, "invite_required": bool(self.invite_code), "vk_login_enabled": self.allow_vk_login}
        if user_id is None:
            return {**base, "authenticated": False, "guest": False, "login": None, "vk_linked": False}
        login = db.get_login(user_id)
        vk_linked = db.get_external_id(user_id, "vk") is not None
        tz_name = db.get_user_timezone(user_id)
        return {**base, "authenticated": True, "guest": login is None and not vk_linked,
                "login": login, "vk_linked": vk_linked,
                "ready": db.get_or_create_user(user_id).get("fsm_state") == "ACTIVE",   # анкета пройдена, программа есть
                "timezone": tz_name or self.chat.tz.key, "timezone_set": tz_name is not None}


def _install_hooks(app: Flask, secure_cookies: bool) -> None:
    """Таймер запроса, JSON-ошибки API, защитные заголовки и cookie сессии."""
    @app.before_request
    def start_timer() -> None:
        g.started = time.monotonic()
    @app.errorhandler(HTTPException)
    def http_error(exc: HTTPException):
        # Для API всегда JSON: клиент по нему отличает ответ сервера от обрыва связи (раньше приходила HTML-страница)
        if request.path.startswith("/api/"):
            return jsonify({"error": (exc.name or "error").lower().replace(" ", "_")}), exc.code
        return exc
    @app.errorhandler(Exception)
    def unhandled_error(exc: Exception):
        log.exception("Необработанная ошибка: %s %s", request.method, request.path)
        if request.path.startswith("/api/"):
            return jsonify({"error": "server_error"}), 500
        return Response("Внутренняя ошибка сервера", status=500, mimetype="text/plain")
    @app.after_request
    def security_headers(resp: Response) -> Response:
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
        # картинки — только свои и гифки с техникой упражнений (core/exercise_videos.py); скрипты и всё остальное — только свои
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data: https://cdn.jsdelivr.net https://raw.githubusercontent.com; "
            "frame-ancestors 'none'"
        )
        if request.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
            took = time.monotonic() - g.get("started", time.monotonic())
            if resp.status_code >= 500 or took >= SLOW_API_SECONDS:
                log.warning("%s %s -> %s за %.1f с", request.method, request.path, resp.status_code, took)
        elif "Cache-Control" not in resp.headers:
            # Страница и статика: браузер каждый раз сверяется с сервером (быстрый ответ 304, если файл не менялся),
            # иначе после обновления сайта можно получить новый index.html со старым app.js и сломанную страницу
            resp.headers["Cache-Control"] = "no-cache"
        new_token = g.get("new_token")
        if new_token:
            resp.set_cookie(
                COOKIE_NAME, new_token, max_age=db.SESSION_DAYS * 86400,
                httponly=True, samesite="Lax", secure=secure_cookies, path="/",
            )
        return resp


def _register_static(app: Flask) -> None:
    """Страница чата, манифест приложения и service worker."""
    @app.get("/")
    def index():
        return send_from_directory(STATIC_DIR, "index.html")
    @app.get("/manifest.webmanifest")
    def manifest():
        return send_from_directory(STATIC_DIR, "manifest.webmanifest", mimetype="application/manifest+json")
    @app.get("/sw.js")
    def service_worker():
        # Service worker обязан отдаваться с корня (иначе у него будет узкая область) и никогда не кешироваться браузером
        resp = send_from_directory(STATIC_DIR, "sw.js", mimetype="text/javascript")
        resp.headers["Cache-Control"] = "no-cache"
        return resp


def _register_account_routes(app: Flask, ctx: _WebContext) -> None:
    """Кто я (/api/me) и часовой пояс."""
    @app.get("/api/me")
    def me():
        user_id = ctx.current_user(create=True)
        payload = ctx.me_payload(user_id)
        # вошли через VK меньше 15 минут назад: можно задать новый пароль без старого (забытый пароль)
        payload["recent_vk_login"] = bool(user_id is not None and web_sessions.is_recent_vk_login(request.cookies.get(COOKIE_NAME)))
        return jsonify(payload)
    @app.post("/api/timezone")
    def set_timezone():
        body = ctx.json_body()
        user_id = ctx.current_user()
        if user_id is None:
            return jsonify({"error": "login_required"}), 401
        raw = body.get("timezone")
        name = tzutil.parse_timezone(raw) if isinstance(raw, str) else None
        if not name:
            return jsonify({"error": "bad_timezone"}), 400
        db.set_user_timezone(user_id, name)
        return jsonify(ctx.me_payload(user_id))


def _register_password_routes(app: Flask, ctx: _WebContext) -> None:
    """Регистрация по логину, вход по паролю, смена пароля, выход."""
    @app.post("/api/auth/register")
    def register():
        body = ctx.json_body()
        login, password, invite = body.get("login"), body.get("password"), body.get("invite")
        session_user = ctx.current_user()
        # Тому, кто уже вошёл через VK, код приглашения не нужен: он и так внутри
        needs_invite = ctx.invite_code and not (session_user is not None and db.get_external_id(session_user, "vk"))
        if needs_invite and not (isinstance(invite, str) and hmac.compare_digest(invite.strip(), ctx.invite_code)):
            return jsonify({"error": "bad_invite"}), 403
        error = auth.validate_login(login) or auth.validate_password(password, login if isinstance(login, str) else "")
        if error:
            return jsonify({"error": error}), 400
        if db.get_credentials_by_login(login):
            return jsonify({"error": "login_taken"}), 409
        user_id = ctx.current_user()
        created_here = False
        if user_id is not None and db.get_login(user_id) is not None:
            return jsonify({"error": "already_registered"}), 409
        if user_id is None:
            # Нового человека заводим отдельным аккаунтом; гостя (с его перепиской и данными) — просто «повышаем»
            if not _may_create_account(request.remote_addr or "?"):
                abort(429)
            user_id, created_here = db.create_account(), True
        result = db.create_credentials(user_id, login, auth.hash_password(password))
        if result != "ok":
            if created_here:
                db.delete_account_if_empty(user_id)
            return jsonify({"error": "login_taken" if result == "login_taken" else "failed"}), 409
        ctx.start_session(user_id)
        return jsonify(ctx.me_payload(user_id)), 201
    @app.post("/api/auth/login")
    def login_route():
        body = ctx.json_body()
        login, password = body.get("login"), body.get("password")
        if not isinstance(login, str) or not isinstance(password, str) or len(login) > 64 or len(password) > 256:
            return jsonify({"error": "bad_credentials"}), 401
        ip = request.remote_addr or "?"
        if _login_throttle.blocked(ip, login):
            return jsonify({"error": "too_many_attempts"}), 429
        cred = db.get_credentials_by_login(login)
        ok = auth.verify_password(password, cred["password_hash"] if cred else auth.DUMMY_HASH)
        if not (cred and ok):
            _login_throttle.fail(ip, login)
            return jsonify({"error": "bad_credentials"}), 401
        _login_throttle.success(ip, login)
        ctx.start_session(cred["user_id"])
        return jsonify(ctx.me_payload(cred["user_id"]))
    @app.post("/api/auth/password")
    def change_password():
        """Смена пароля: по старому паролю либо (забыл пароль) в течение 15 минут после входа через VK."""
        body = ctx.json_body()
        user_id = ctx.current_user()
        if user_id is None:
            return jsonify({"error": "login_required"}), 401
        login = db.get_login(user_id)
        if login is None:
            return jsonify({"error": "no_login"}), 409
        new_password, old_password = body.get("new_password"), body.get("old_password")
        error = auth.validate_password(new_password, login) if isinstance(new_password, str) else "bad_password"
        if error:
            return jsonify({"error": error}), 400
        token = request.cookies.get(COOKIE_NAME)
        if not web_sessions.is_recent_vk_login(token):
            ip = request.remote_addr or "?"
            if _login_throttle.blocked(ip, login):
                return jsonify({"error": "too_many_attempts"}), 429
            cred = db.get_credentials_by_login(login)
            if not (isinstance(old_password, str) and len(old_password) <= 256 and cred
                    and auth.verify_password(old_password, cred["password_hash"])):
                _login_throttle.fail(ip, login)
                return jsonify({"error": "bad_credentials"}), 401
            _login_throttle.success(ip, login)
        db.set_password_hash(login, auth.hash_password(new_password))   # закрывает ВСЕ входы, в том числе этот
        ctx.start_session(user_id)                                          # поэтому текущему браузеру выдаём новый
        return jsonify({"ok": True})
    @app.post("/api/auth/logout")
    def logout():
        ctx.check_origin()
        db.delete_session(request.cookies.get(COOKIE_NAME))
        resp = jsonify({"ok": True})
        resp.delete_cookie(COOKIE_NAME, path="/")
        return resp


def _register_vk_routes(app: Flask, ctx: _WebContext) -> None:
    """Вход и привязка через код из VK."""
    @app.post("/api/auth/vk/start")
    def vk_start():
        ctx.json_body()  # проверка Origin и типа запроса
        if not ctx.allow_vk_login:
            abort(404)
        if not _allow_vk_start(request.remote_addr or "?"):
            abort(429)
        user_id = ctx.current_user()
        # Есть открытая сессия — привязываем VK к ней; нет — это вход в уже существующий аккаунт VK
        issued = db.create_vk_code("link" if user_id is not None else "login", user_id)
        group_id = settings.get("vk_group_id")
        return jsonify({
            "code": issued["code"], "poll_token": issued["poll_token"], "expires_in": db.CODE_TTL_SECONDS,
            "kind": "link" if user_id is not None else "login",
            "vk_url": f"https://vk.me/club{group_id}" if group_id else None,
        })
    @app.post("/api/auth/vk/status")
    def vk_status():
        body = ctx.json_body()
        row = db.get_vk_code_by_poll(body.get("poll_token") if isinstance(body.get("poll_token"), str) else None)
        if not row:
            return jsonify({"status": "expired"})
        if row["status"] in ("pending", "confirmed", "conflict") and row["expires_at"] <= time.time():
            return jsonify({"status": "expired"})
        if row["status"] == "confirmed" and row["kind"] == "login":
            if db.claim_confirmed_code(row["id"]):
                ctx.start_session(row["vk_account_id"])
                web_sessions.mark_vk_login(g.new_token)
                return jsonify({"status": "done", "me": ctx.me_payload(row["vk_account_id"])})
            return jsonify({"status": "pending"})  # параллельный запрос уже завершает вход
        if row["status"] == "done":
            return jsonify({"status": "done", "me": ctx.me_payload(ctx.current_user())})
        if row["status"] == "failed":
            return jsonify({"status": "failed", "reason": row["reason"] or "failed"})
        return jsonify({"status": "conflict" if row["status"] == "conflict" else "pending"})
    @app.post("/api/auth/vk/resolve")
    def vk_resolve():
        body = ctx.json_body()
        token, keep = body.get("poll_token"), body.get("keep")
        status, reason = linking.resolve_conflict(
            token if isinstance(token, str) else "", ctx.current_user(), keep if isinstance(keep, str) else "")
        if status != "done":
            return jsonify({"status": "failed", "reason": reason}), 403 if reason == "forbidden" else 400
        return jsonify({"status": "done", "me": ctx.me_payload(ctx.current_user())})


def _register_chat_routes(app: Flask, ctx: _WebContext) -> None:
    """Переписка: история, отправка сообщения, скачивание файла."""
    @app.get("/api/messages")
    def messages():
        user_id = ctx.current_user()
        if user_id is None:
            return jsonify({"messages": []})
        after = request.args.get("after", default=0, type=int) or 0
        return jsonify({"messages": db.get_messages(user_id, after_id=max(after, 0), limit=100)})
    @app.post("/api/message")
    def post_message():
        ctx.check_origin()
        if not request.is_json:
            abort(415)
        payload = request.get_json(silent=True)
        text = payload.get("text") if isinstance(payload, dict) else None
        if not isinstance(text, str) or not text.strip():
            return jsonify({"error": "empty"}), 400
        if len(text) > MAX_TEXT_CHARS:
            return jsonify({"error": "too_long"}), 413
        user_id = ctx.current_user(create=True)
        if user_id is None:
            return jsonify({"error": "login_required"}), 401
        if ctx.chat.submit(user_id, text.strip(), request.cookies.get(COOKIE_NAME)) == "limited":
            return jsonify({"error": "rate_limited"}), 429
        return jsonify({"ok": True}), 202
    @app.get("/api/files/<int:message_id>")
    def download(message_id: int):
        user_id = ctx.current_user()
        file = db.get_message_file(user_id, message_id) if user_id is not None else None
        if not file:
            abort(404)
        resp = Response(file["data"], mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        resp.headers["Content-Disposition"] = f"attachment; filename=plan.docx; filename*=UTF-8''{quote(file['name'])}"
        return resp


def create_app(
    chat: WebChat, secure_cookies: bool = False, invite_code: Optional[str] = None, allow_guests: bool = True,
    allow_vk_login: bool = True, trust_proxy: bool = False,
) -> Flask:
    """
    invite_code — если задан, регистрация по логину требует этот код (чтобы чужие не заводили аккаунты).
    allow_guests=False — писать боту можно только после входа или регистрации.
    allow_vk_login=False — вход и привязка через код из VK выключены.
    trust_proxy=True — сайт стоит за обратным прокси (Caddy, nginx): настоящий адрес посетителя берётся из
    X-Forwarded-For, который ставит прокси. Включать ТОЛЬКО за прокси: при прямом доступе заголовок можно подделать.
    """
    app = Flask(__name__, static_folder=STATIC_DIR, static_url_path="/static")
    if trust_proxy:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
    _setup_web_logging()

    ctx = _WebContext(chat, invite_code, allow_guests, allow_vk_login)
    _install_hooks(app, secure_cookies)
    _register_static(app)
    _register_account_routes(app, ctx)
    _register_password_routes(app, ctx)
    _register_vk_routes(app, ctx)
    _register_chat_routes(app, ctx)
    return app
