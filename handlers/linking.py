"""
Вход через VK и привязка VK к веб-аккаунту без регистрации приложения VK.
Сайт показывает одноразовый код, человек отправляет его боту в VK — так бот узнаёт, чей это VK, а сайт — что вход разрешён.
Здесь вся логика: разбор сообщения с кодом, привязка или слияние аккаунтов, выбор при конфликте данных.
"""

import contextlib
import os
import re
import time
from typing import Optional, Tuple

from db import database as db
from handlers import router

# «ABCD-EFGH» или «/web ABCD-EFGH» (и без дефиса после /web). Просто восемь букв без дефиса — обычный текст, не код.
_CODE_RE = re.compile(r"^(?:/web\s+)?([A-Za-z0-9]{4}-[A-Za-z0-9]{4})$|^/web\s+([A-Za-z0-9]{8})$")

TEXT_CODE_UNKNOWN = "Код не найден или истёк. Получи новый на сайте."
TEXT_LOGIN_OK = "✅ Вход в веб-версию подтверждён — вернись на сайт.\nЕсли это был не ты, напиши /web_logout."
TEXT_LINK_OK = (
    "✅ VK привязан к веб-аккаунту: переписка и программа теперь общие.\n"
    "Закрыть все входы с сайта можно командой /web_logout."
)
TEXT_ALREADY_LINKED = "Этот VK уже привязан к веб-аккаунту."
TEXT_CONFLICT = "⚠️ И в VK, и в веб-версии уже есть данные. Вернись на сайт и выбери, какие оставить."
TEXT_WEB_HAS_OTHER_VK = "К этому веб-аккаунту уже привязан другой VK."
TEXT_FAILED = "Не получилось привязать аккаунт. Попробуй ещё раз с новым кодом."


def extract_code(text: str) -> Optional[str]:
    """Код из сообщения или None, если это не код."""
    m = _CODE_RE.match((text or "").strip())
    return (m.group(1) or m.group(2)).upper().replace("-", "") if m else None


def is_web_command(text: str) -> bool:
    """Команда /web без кода — подсказка, как открыть веб-версию."""
    return (text or "").strip().lower() == "/web"


def web_help_text() -> str:
    url = os.getenv("WEB_PUBLIC_URL", "").strip()
    where = f" ({url})" if url else ""
    return (
        f"Веб-версия{where}: открой сайт, нажми «Войти через VK» или «Привязать VK» и пришли мне сюда показанный код. "
        "Все входы с сайта закрываются командой /web_logout."
    )


def logout_web(user_id: int) -> str:
    count = db.delete_sessions_for_user(user_id)
    return "Все входы в веб-версию закрыты." if count else "Открытых входов в веб-версию нет."


@contextlib.contextmanager
def _locked(*user_ids: int):
    """Замки обоих аккаунтов (в порядке id, чтобы два потока не заблокировали друг друга)."""
    with contextlib.ExitStack() as stack:
        for uid in sorted(set(user_ids)):
            stack.enter_context(router.user_lock(uid))
        yield


def confirm_code(code: str, vk_id: int, now: Optional[float] = None) -> str:
    """Человек прислал код боту из VK. Возвращает текст ответа ему."""
    row = db.find_pending_code(code, now)
    if not row:
        return TEXT_CODE_UNKNOWN
    vk_account = db.resolve_vk_account(vk_id)
    if row["kind"] == "login":
        db.set_vk_code_status(row["id"], "confirmed", vk_account_id=vk_account)
        return TEXT_LOGIN_OK
    web_account = row["user_id"]
    if web_account is None:
        db.set_vk_code_status(row["id"], "failed", "failed")
        return TEXT_FAILED
    return _link(row, web_account, vk_account)


def _fail(row: dict, reason: str, text: str) -> str:
    db.set_vk_code_status(row["id"], "failed", reason)
    return text


def _link(row: dict, web_id: int, vk_account: int) -> str:
    with _locked(web_id, vk_account):
        if web_id == vk_account:
            db.set_vk_code_status(row["id"], "done")
            return TEXT_ALREADY_LINKED
        web_vk = db.get_external_id(web_id, "vk")
        if web_vk is not None:
            return _fail(row, "web_has_other_vk", TEXT_WEB_HAS_OTHER_VK)
        other_login = db.get_login(vk_account)
        if other_login:
            return _fail(row, "vk_has_other_web",
                         f"Этот VK уже связан с другим веб-аккаунтом (логин {other_login}). Войди на сайте под ним.")
        web_data, vk_data = db.account_has_data(web_id), db.account_has_data(vk_account)
        if web_data and vk_data:
            db.set_vk_code_status(row["id"], "conflict", vk_account_id=vk_account)
            return TEXT_CONFLICT
        keep, drop = (vk_account, web_id) if vk_data else (web_id, vk_account)
        if db.merge_accounts(keep, drop) != "ok":
            return _fail(row, "failed", TEXT_FAILED)
        db.set_vk_code_status(row["id"], "done", vk_account_id=keep)
        return TEXT_LINK_OK


def resolve_conflict(poll_token: str, session_user: Optional[int], keep: str,
                     now: Optional[float] = None) -> Tuple[str, Optional[str]]:
    """
    Человек выбрал на сайте, чьи данные оставить: keep = 'vk' или 'web'. Данные второго аккаунта удаляются.
    Возвращает (статус, причина): 'done' или 'error' с причиной 'forbidden' | 'no_conflict' | 'expired' | 'failed'.
    """
    now = time.time() if now is None else now
    if keep not in ("vk", "web"):
        return "error", "failed"
    row = db.get_vk_code_by_poll(poll_token)
    if not row or row["status"] != "conflict":
        return "error", "no_conflict"
    if row["expires_at"] <= now:
        return "error", "expired"
    web_id, vk_account = row["user_id"], row["vk_account_id"]
    if web_id is None or vk_account is None or session_user != web_id:
        return "error", "forbidden"
    with _locked(web_id, vk_account):
        keep_id, drop_id = (vk_account, web_id) if keep == "vk" else (web_id, vk_account)
        result = db.merge_accounts(keep_id, drop_id)
        if result != "ok":
            db.set_vk_code_status(row["id"], "failed", "failed")
            return "error", "failed"
        db.set_vk_code_status(row["id"], "done", vk_account_id=keep_id)
    return "done", None
