"""
VK-бот «AI-тренер»: принимает сообщения пользователей, ведёт анкету, составляет программы
и пересчитывает рабочие веса по отчётам о тренировках.

Бот публичный: личный VK ID не нужен, любой пользователь, написавший сообществу, получает
свой профиль и свою программу (всё хранится в базе по его user_id).

Запуск: python main.py   (ключи берутся из файла .env, см. .env.example)
"""

import datetime
import html
import logging
import logging.handlers
import os
import shutil
import sys
import tempfile
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from typing import Optional, Tuple
from zoneinfo import ZoneInfo

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

try:
    from dotenv import load_dotenv

    load_dotenv(os.path.join(BASE_DIR, ".env"))
except ImportError:  # python-dotenv не обязателен: переменные можно задать в системе
    pass

import requests
import vk_api
from vk_api.longpoll import VkEventType, VkLongPoll
from vk_api.utils import get_random_id

from core import alerts, refresh, reminders, tzutil
from db import database as db
from handlers import lifecycle, linking, router

log = logging.getLogger("trainer-bot")

VK_MESSAGE_LIMIT = 4000  # у VK лимит 4096 символов на сообщение
WORKERS = int(os.getenv("BOT_WORKERS", "4"))
TZ = ZoneInfo(os.getenv("BOT_TIMEZONE", "Europe/Moscow"))

# Напоминания: часы рассылки (REMINDER_EVENING_HOUR / REMINDER_MORNING_HOUR) заданы в core/reminders.py
REMINDER_CHECK_INTERVAL = int(os.getenv("REMINDER_CHECK_INTERVAL_SECONDS", "300"))


def setup_logging() -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    file_handler = logging.handlers.RotatingFileHandler(
        os.path.join(BASE_DIR, "bot.log"), maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    root.addHandler(console)
    root.addHandler(file_handler)
    # Не пишем в лог тексты запросов к API: там личные данные пользователей
    for noisy in ("httpx", "httpcore", "openai", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def split_message(text: str, limit: int = VK_MESSAGE_LIMIT) -> list:
    """Режет длинный текст на части по границам строк, чтобы уложиться в лимит VK."""
    text = text.strip() or "…"
    parts = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip("\n")
    parts.append(text)
    return parts


# Коды ошибок VK, при которых стоит повторить отправку без клавиатуры:
# 912 — «возможности бота» выключены в настройках сообщества, 100 — клавиатура не принята
KEYBOARD_ERROR_CODES = (912, 100)

DOCS_UNAVAILABLE_TEXT = "📎 Word-файл сейчас отправить не получилось, но весь план — в сообщении выше. Он сохранится, посмотреть его можно командой /my_program."


def parse_incoming(msg) -> Optional[Tuple[int, str]]:
    """
    Из сообщения Bots Long Poll достаёт (user_id, текст). Возвращает None для всего, на что бот
    отвечать не должен: исходящих сообщений, бесед, сообщений от сообществ.
    """
    if not isinstance(msg, dict) or msg.get("out"):
        return None
    from_id = msg.get("from_id")
    peer_id = msg.get("peer_id", from_id)
    if not isinstance(from_id, int) or from_id <= 0 or peer_id != from_id:
        return None
    return from_id, msg.get("text") or ""


class Bot:
    _docs_denied = False  # True — у ключа нет права «Документы» (ошибка 15), файлы не шлём

    def __init__(self, token: str):
        self.vk_session = vk_api.VkApi(token=token)
        self.vk = self.vk_session.get_api()
        self.upload = vk_api.VkUpload(self.vk_session)
        self._send_lock = threading.Lock()          # vk_api не потокобезопасен
        self._user_locks = defaultdict(threading.Lock)  # сообщения одного пользователя — строго по очереди
        self._user_locks_guard = threading.Lock()
        self.executor = ThreadPoolExecutor(max_workers=WORKERS)
        self._docs_denied = False
        self._legacy_longpoll = False  # True — слушаем через пользовательский Long Poll (запасной режим)
        self._stop_event = threading.Event()

    # ---------- отправка ----------

    def _send_one(self, user_id: int, params: dict) -> bool:
        """Одна отправка. При отказе VK пишет в лог ПОДРОБНО (раньше ошибка терялась) и возвращает False."""
        try:
            with self._send_lock:
                self.vk.messages.send(**params)
            return True
        except vk_api.exceptions.ApiError as exc:
            code = getattr(exc, "code", None)
            if params.get("keyboard") and code in KEYBOARD_ERROR_CODES:
                # Текст важнее кнопок: повторяем без клавиатуры, чтобы пользователь хотя бы получил ответ
                log.error("VK не принял клавиатуру для %s (код %s: %s) — отправляю без неё", user_id, code, exc)
                params = {k: v for k, v in params.items() if k != "keyboard"}
                return self._send_one(user_id, params)
            log.error("VK не принял сообщение для %s (код %s): %s", user_id, code, exc)
            return False

    @staticmethod
    def _vk_id(user_id: int) -> Optional[int]:
        """VK ID, которому нужно писать для этого аккаунта; None — у аккаунта нет привязанного VK (веб-аккаунт)."""
        external = db.get_external_id(user_id, "vk")
        if external and external.isdigit():
            return int(external)
        # Запись о привязке ещё не создана, но ID меньше границы веб-аккаунтов — это и есть VK ID (старые пользователи)
        return user_id if 0 < user_id < db.WEB_ID_START and external is None else None

    def send(self, user_id: int, text: str, keyboard=None) -> None:
        """Ответ бота: сохраняется в историю (её читает веб-клиент) и уходит в VK, если он привязан к аккаунту."""
        self._remember(user_id, "out", text, keyboard=keyboard)
        self._send_vk_text(user_id, text, keyboard)

    @staticmethod
    def _remember(user_id: int, direction: str, text: str, keyboard=None, file_name=None, file_data=None) -> None:
        """Пишет сообщение в историю. Сбой записи не должен мешать доставке, поэтому только лог."""
        try:
            kb = keyboard.to_dict() if hasattr(keyboard, "to_dict") else None
            db.add_message(user_id, direction, text, kb, file_name, file_data)
        except Exception:
            log.exception("Не удалось сохранить сообщение в историю (аккаунт %s)", user_id)

    def _send_vk_text(self, user_id: int, text: str, keyboard=None) -> None:
        """Отправка текста в VK (без записи в историю). keyboard — нейтральный Keyboard или готовый JSON VK."""
        vk_id = self._vk_id(user_id)
        if vk_id is None:
            log.debug("У аккаунта %s нет привязанного VK — сообщение в VK не отправляю", user_id)
            return
        vk_keyboard = keyboard.to_vk_json() if hasattr(keyboard, "to_vk_json") else keyboard
        parts = split_message(text)
        for i, part in enumerate(parts):
            params = {"user_id": vk_id, "random_id": get_random_id(), "message": part}
            if vk_keyboard and i == len(parts) - 1:
                params["keyboard"] = vk_keyboard
            if not self._send_one(user_id, params):
                return

    def send_document(self, user_id: int, filename: str, data: bytes) -> None:
        """Word-файл: сохраняется в историю (веб отдаёт его на скачивание) и уходит в VK, если он привязан."""
        self._remember(user_id, "out", "📎 План в Word", file_name=filename, file_data=data)
        self._send_vk_document(user_id, filename, data)

    def _send_vk_document(self, user_id: int, filename: str, data: bytes) -> None:
        """
        Загружает .docx в VK и отправляет пользователю. Для ключа сообщества нужно право «Документы».
        Если права нет (ошибка 15) или VK отказал по другой причине, пользователь получает короткое
        уведомление, а в лог уходит понятная подсказка без длинного трейсбека.
        """
        vk_id = self._vk_id(user_id)
        if vk_id is None:
            log.debug("У аккаунта %s нет привязанного VK — документ в VK не отправляю", user_id)
            return
        if self._docs_denied:
            self._send_vk_text(user_id, DOCS_UNAVAILABLE_TEXT)
            return
        tmp_dir = tempfile.mkdtemp(prefix="vkbot_")
        try:
            path = os.path.join(tmp_dir, "plan.docx")  # ASCII-имя на диске; красивое название уходит в title
            with open(path, "wb") as f:
                f.write(data)
            attachment = self._upload_document(vk_id, path, filename)
            self._send_one(user_id, {
                "user_id": vk_id, "random_id": get_random_id(),
                "message": "📎 План в Word", "attachment": attachment,
            })
        except vk_api.exceptions.ApiError as exc:
            code = getattr(exc, "code", None)
            if code == 15:
                # У ключа нет права «Документы»: повторять бессмысленно, пока владелец не пересоздаст ключ
                self._docs_denied = True
                log.error(
                    "VK отклонил загрузку документа (код 15): у ключа сообщества нет права «Документы». "
                    "Откройте сообщество → Управление → Работа с API → Ключи доступа, создайте НОВЫЙ ключ "
                    "с правами «Сообщения сообщества» и «Документы», впишите его в VK_TOKEN и перезапустите бота. "
                    "До тех пор Word-файлы отправляться не будут, пользователи получают только текст.")
            else:
                log.error("VK не принял документ для %s (код %s): %s", user_id, code, exc)
            self._send_vk_text(user_id, DOCS_UNAVAILABLE_TEXT)
        except Exception:
            log.exception("Не удалось отправить документ пользователю %s", user_id)
            self._send_vk_text(user_id, DOCS_UNAVAILABLE_TEXT)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def _upload_document(self, user_id: int, path: str, filename: str) -> str:
        """Загрузка файла в VK с повтором при сетевых сбоях. Ошибки VK API (в том числе 15) пробрасываются сразу."""
        last_exc = None
        for attempt in range(3):
            try:
                with self._send_lock:
                    saved = self.upload.document_message(path, title=filename, peer_id=user_id)
                if isinstance(saved, list):
                    saved = saved[0]
                doc = saved.get("doc", saved)
                attachment = f"doc{doc['owner_id']}_{doc['id']}"
                if doc.get("access_key"):
                    attachment += f"_{doc['access_key']}"
                return attachment
            except vk_api.exceptions.ApiError:
                raise
            except (requests.exceptions.RequestException, KeyError) as exc:
                last_exc = exc
                log.warning("Загрузка документа не удалась (попытка %d/3): %s", attempt + 1, exc)
                time.sleep(1 + attempt)
        raise last_exc

    # ---------- обработка ----------

    def _user_lock(self, user_id: int) -> threading.Lock:
        return router.user_lock(user_id)  # замок общий с веб-каналом

    def process(self, user_id: int, text: str) -> None:
        with self._user_lock(user_id):
            try:
                router.handle_message(
                    user_id, text, tzutil.now_for(user_id, TZ),
                    lambda msg, keyboard=None: self.send(user_id, msg, keyboard),
                    lambda filename, data: self.send_document(user_id, filename, data),
                )
            except Exception:
                log.exception("Ошибка при обработке сообщения пользователя %s", user_id)
                try:
                    self.send(user_id, router.GENERIC_ERROR_TEXT)
                except Exception:
                    log.exception("Не удалось отправить сообщение об ошибке пользователю %s", user_id)

    def on_message(self, vk_id: int, text: str) -> None:
        user_id = db.resolve_vk_account(vk_id)  # внутренний ID аккаунта (у VK-пользователей совпадает с VK ID)
        # Long Poll может отдавать переводы строк как <br> и HTML-сущности
        text = html.unescape(text.replace("<br>", "\n"))
        log.info("Входящее сообщение от %s (%d символов)", user_id, len(text))  # без текста: личные данные
        verdict = router.check_rate_limit(user_id)
        if verdict == "drop":
            return
        if verdict == "warn":
            self.send(user_id, "Слишком много сообщений подряд. Подожди минуту и продолжим.")
            return
        # Служебные сообщения про веб-версию (код привязки, /web, /web_logout) не попадают ни в историю, ни в тренера
        service_reply = self._web_service_reply(vk_id, user_id, text)
        if service_reply is not None:
            return
        self._remember(user_id, "in", text)
        self.executor.submit(self.process, user_id, text)

    def _say_vk(self, vk_id: int, text: str) -> None:
        """Ответ напрямую человеку в VK (без записи в историю: аккаунт после привязки может поменяться)."""
        self._send_one(vk_id, {"user_id": vk_id, "random_id": get_random_id(), "message": text})

    def _web_service_reply(self, vk_id: int, user_id: int, text: str) -> Optional[bool]:
        """Если сообщение относится к входу в веб — обрабатывает его в фоне и возвращает True, иначе None."""
        code = linking.extract_code(text)
        if code is not None:
            def handle():
                try:
                    self._say_vk(vk_id, linking.confirm_code(code, vk_id))
                except Exception:
                    log.exception("Не удалось обработать код привязки от VK %s", vk_id)
                    self._say_vk(vk_id, linking.TEXT_FAILED)
            self.executor.submit(handle)
            return True
        low = text.strip().lower()
        if linking.is_web_command(low):
            self.executor.submit(self._say_vk, vk_id, linking.web_help_text())
            return True
        if low == "/web_logout":
            self.executor.submit(lambda: self._say_vk(vk_id, linking.logout_web(user_id)))
            return True
        return None

    # ---------- напоминания ----------

    def _alerts_loop(self) -> None:
        """Раз в 30 секунд отправляет владельцу накопленные оповещения о сбоях модели (см. core/alerts.py)."""
        def send_to_owner(owner: int, text: str) -> bool:
            return self._send_one(owner, {"user_id": owner, "random_id": get_random_id(), "message": text})

        while not self._stop_event.is_set():
            try:
                alerts.flush(send_to_owner)
            except Exception:
                log.exception("Ошибка в цикле оповещений")
            self._stop_event.wait(30)

    def _reminder_loop(self) -> None:
        """
        Раз в REMINDER_CHECK_INTERVAL секунд проверяет, не настал ли час рассылки напоминаний — отдельно для каждого
        часового пояса, который есть у пользователей (у кого пояс не задан — пояс бота).
        Дедупликация — на уровне БД (db.claim_reminder), поэтому неточное попадание в час
        (или повторный запуск бота) не приводит к повторной отправке.
        """
        sent_by_zone: dict = {}
        while not self._stop_event.is_set():
            try:
                self._reminder_round(sent_by_zone)
            except Exception:
                log.exception("Ошибка в цикле напоминаний")
            self._stop_event.wait(REMINDER_CHECK_INTERVAL)

    def _reminder_round(self, sent_by_zone: dict) -> None:
        """Один обход: для каждого пояса — своё «сейчас» и свой список людей."""
        used = db.get_used_timezones()
        broken = [name for name in used if not tzutil.is_valid(name)]   # повреждённый пояс = пояс бота
        for name in {TZ.key, *(n for n in used if n not in broken)}:
            now = datetime.datetime.now(ZoneInfo(name))
            last_date, sent = sent_by_zone.get(name, (None, set()))
            if last_date != now.date():
                last_date, sent = now.date(), set()
            sent_by_zone[name] = (last_date, sent)
            users = db.get_user_ids_in_timezone(name, TZ.key)
            if name == TZ.key:
                for bad in broken:
                    users |= db.get_user_ids_in_timezone(bad, TZ.key)
            if users:
                self._reminder_tick(now, sent, users)
        today = datetime.datetime.now(TZ).date()
        if getattr(self, "_last_prune", None) != today:
            self._last_prune = today
            removed = db.prune_messages()
            if removed:
                log.info("Из истории переписки удалено старых сообщений: %d", removed)
            files = db.prune_files()
            if files:
                log.info("Из истории убрано Word-файлов старше %d дней: %d", db.file_retention_days(), files)

    def _reminder_tick(self, now: datetime.datetime, sent_hours_today: set, users=None) -> None:
        """
        Одна проверка по расписанию рассылок: вечернее и утреннее напоминания, предложение обновить программу.
        users — кому рассылать (люди одного часового пояса, now — время в этом поясе); None — всем.
        """
        only = {} if users is None else {"users": users}
        if now.hour == reminders.EVENING_HOUR and "evening" not in sent_hours_today:
            # сначала разбираем тренировки без отчёта: вечернее напоминание берёт день из цикла, который они двигают
            count = lifecycle.resolve_missed_workouts(now, self.send, self.send_document, **only)
            log.info("Пропущенные тренировки засчитаны: %d", count)
            count = reminders.send_evening_reminders(now, self.send, **only)
            log.info("Вечерние напоминания отправлены: %d", count)
            sent_hours_today.add("evening")
        if now.hour == reminders.MORNING_HOUR and "morning" not in sent_hours_today:
            count = lifecycle.send_missed_checks(now, self.send, **only)
            log.info("Вопросы про отчёт отправлены: %d", count)
            count = reminders.send_morning_reminders(now, self.send, **only)
            log.info("Утренние напоминания отправлены: %d", count)
            sent_hours_today.add("morning")
        if now.hour == refresh.OFFER_HOUR and "refresh" not in sent_hours_today:
            count = refresh.send_refresh_offers(now, self.send, lifecycle.refresh_offer_keyboard(), **only)
            log.info("Предложения обновить программу отправлены: %d", count)
            sent_hours_today.add("refresh")

    # ---------- основной цикл ----------

    def _resolve_group_id(self) -> Optional[int]:
        """ID сообщества: из VK_GROUP_ID или по ключу доступа. None — определить не удалось."""
        env_id = os.getenv("VK_GROUP_ID", "").strip().lstrip("-")
        if env_id.isdigit():
            return int(env_id)
        try:
            result = self.vk.groups.getById()
            groups = result.get("groups", []) if isinstance(result, dict) else result
            group = groups[0]
            log.info("Сообщество: «%s» (id %s)", group.get("name", "?"), group["id"])
            return int(group["id"])
        except Exception as exc:
            log.error("Не удалось определить ID сообщества по VK_TOKEN: %s. "
                      "Проверьте, что VK_TOKEN — ключ СООБЩЕСТВА, или задайте VK_GROUP_ID в .env", exc)
            return None

    def _listen_bots_longpoll(self, group_id: int) -> None:
        """Основной режим: Bots Long Poll API сообщества — получает сообщения ото всех пользователей."""
        from vk_api.bot_longpoll import VkBotEventType, VkBotLongPoll  # импорт здесь: нужен только в этом режиме

        try:
            longpoll = VkBotLongPoll(self.vk_session, group_id)
        except vk_api.exceptions.ApiError as exc:
            log.error(
                "Bots Long Poll недоступен (%s). Включите его: сообщество → Управление → Работа с API → "
                "Long Poll API → «Включён», версия API 5.103 или новее, во вкладке «Типы событий» "
                "отметьте «Входящее сообщение». Пока работаю через запасной режим.", exc)
            self._legacy_longpoll = True
            return
        log.info("Слушаю сообщения через Bots Long Poll (сообщество %s)", group_id)
        for event in longpoll.listen():
            if event.type != VkBotEventType.MESSAGE_NEW:
                continue
            obj = event.obj
            incoming = parse_incoming(obj.get("message", obj) if isinstance(obj, dict) else None)
            if incoming:
                self.on_message(*incoming)

    def _listen_user_longpoll(self) -> None:
        """Запасной режим: пользовательский Long Poll (как было раньше)."""
        log.info("Слушаю сообщения через пользовательский Long Poll (запасной режим)")
        longpoll = VkLongPoll(self.vk_session)
        for event in longpoll.listen():
            if event.type == VkEventType.MESSAGE_NEW and event.to_me and event.from_user:
                self.on_message(event.user_id, event.text or "")

    def run(self) -> None:
        log.info("Бот запущен (часовой пояс: %s, потоков: %s)", TZ.key, WORKERS)
        threading.Thread(target=self._reminder_loop, name="reminders", daemon=True).start()
        threading.Thread(target=self._alerts_loop, name="alerts", daemon=True).start()
        log.info("Оповещения владельцу о сбоях: %s", "включены" if alerts.enabled() else "выключены (не задан ADMIN_VK_ID)")
        group_id = self._resolve_group_id()
        if group_id and "web.app" in sys.modules:
            sys.modules["web.app"].settings["vk_group_id"] = group_id  # сайт покажет ссылку на сообщения сообщества
        while True:
            try:
                if group_id and not self._legacy_longpoll:
                    self._listen_bots_longpoll(group_id)
                else:
                    self._listen_user_longpoll()
            except KeyboardInterrupt:
                raise
            except Exception:
                log.exception("Соединение с VK прервано, переподключаюсь через 5 секунд")
                time.sleep(5)


def start_web_server(port: int) -> None:
    """Веб-чат в отдельном потоке рядом с VK-ботом (общая БД, общие замки и лимиты)."""
    from web.app import create_app
    from web.service import WebChat

    host = os.getenv("WEB_HOST", "127.0.0.1")
    secure = os.getenv("WEB_SECURE_COOKIES", "").strip().lower() in ("1", "true", "yes")
    app = create_app(
        WebChat(TZ, WORKERS), secure_cookies=secure,
        invite_code=os.getenv("WEB_INVITE_CODE", "").strip() or None,
        allow_guests=os.getenv("WEB_ALLOW_GUESTS", "1").strip().lower() not in ("0", "false", "no"),
        allow_vk_login=os.getenv("WEB_VK_LOGIN", "1").strip().lower() not in ("0", "false", "no"),
        trust_proxy=os.getenv("WEB_TRUST_PROXY", "").strip().lower() in ("1", "true", "yes"),
    )

    def serve() -> None:
        try:
            from waitress import serve as waitress_serve
            waitress_serve(app, host=host, port=port, threads=8, ident="trainer")
        except ImportError:
            log.warning("waitress не установлен — запускаю встроенный сервер Flask (для личного пользования подходит)")
            app.run(host=host, port=port, threaded=True)

    threading.Thread(target=serve, name="web", daemon=True).start()
    log.info("Веб-чат: http://%s:%s", host, port)


def main() -> None:
    setup_logging()

    vk_token = os.getenv("VK_TOKEN", "").strip()
    if not vk_token:
        sys.exit("Не задан VK_TOKEN. Скопируйте .env.example в .env и впишите ключи.")
    if not os.getenv("DEEPSEEK_API_KEY", "").strip():
        sys.exit("Не задан DEEPSEEK_API_KEY. Скопируйте .env.example в .env и впишите ключи.")

    db.init_db()
    web_port = os.getenv("WEB_PORT", "").strip()
    if web_port.isdigit():
        start_web_server(int(web_port))
    try:
        Bot(vk_token).run()
    except KeyboardInterrupt:
        log.info("Бот остановлен")


if __name__ == "__main__":
    main()
