"""
Логин и пароль: хеширование (scrypt из стандартной библиотеки, лишних зависимостей нет),
проверка правил и ограничение числа неудачных попыток входа.
"""

import base64
import hashlib
import hmac
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from typing import Deque, Dict, Optional, Tuple

_N, _R, _P = 2 ** 14, 8, 1
_LOGIN_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
MIN_PASSWORD, MAX_PASSWORD = 8, 128


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return "scrypt${}${}${}${}${}".format(_N, _R, _P, base64.b64encode(salt).decode(), base64.b64encode(digest).decode())


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.scrypt(
            password.encode("utf-8"), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


# Проверка несуществующего логина тратит столько же времени, сколько настоящего: по скорости ответа нельзя узнать, есть ли логин
DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def validate_login(login: object) -> Optional[str]:
    """None — логин годится, иначе код ошибки."""
    if not isinstance(login, str) or not _LOGIN_RE.match(login):
        return "bad_login"
    return None


def validate_password(password: object, login: str = "") -> Optional[str]:
    if not isinstance(password, str) or not (MIN_PASSWORD <= len(password) <= MAX_PASSWORD):
        return "bad_password"
    if login and password.lower() == login.lower():
        return "bad_password"
    return None


class LoginThrottle:
    """Не больше max_fails неудачных входов за window секунд для пары (адрес, логин) и для адреса в целом."""

    def __init__(self, max_fails: int = 5, window: float = 600.0, ip_max_fails: int = 30):
        self.max_fails, self.window, self.ip_max_fails = max_fails, window, ip_max_fails
        self._hits: Dict[Tuple[str, str], Deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _count(self, key: Tuple[str, str], now: float) -> int:
        hits = self._hits[key]
        while hits and now - hits[0] > self.window:
            hits.popleft()
        return len(hits)

    def blocked(self, ip: str, login: str) -> bool:
        now = time.monotonic()
        with self._lock:
            return self._count((ip, login.lower()), now) >= self.max_fails or self._count((ip, ""), now) >= self.ip_max_fails

    def fail(self, ip: str, login: str) -> None:
        now = time.monotonic()
        with self._lock:
            self._hits[(ip, login.lower())].append(now)
            self._hits[(ip, "")].append(now)

    def success(self, ip: str, login: str) -> None:
        with self._lock:
            self._hits.pop((ip, login.lower()), None)

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()
