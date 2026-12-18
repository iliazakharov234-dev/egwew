# -*- coding: utf-8 -*-
"""Аутентификация, cookie, CSRF, ограничение попыток входа, заголовки.

Модуль работает с сессиями только через фасад сервиса (get_session, login,
logout). Токены и cookie никогда не пишутся в журнал.
"""
from __future__ import annotations

import logging
import math
import re
import secrets
import threading
import time
from typing import Any, Callable

from .router import ApiError

logger = logging.getLogger(__name__)

SESSION_COOKIE = "monitor_session"
CSRF_COOKIE = "monitor_csrf"
CSRF_HEADER = "X-CSRF-Token"

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("Content-Security-Policy", "default-src 'self'"),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
)


def safe_log(value: Any, limit: int = 200) -> str:
    """Готовит пользовательскую строку для журнала: без управляющих символов."""
    text = str(value)
    cleaned = "".join(ch if ch >= " " and ch != "\x7f" else " " for ch in text)
    if len(cleaned) > limit:
        cleaned = cleaned[:limit] + "…"
    return cleaned


def parse_cookies(header_value: str | None) -> dict[str, str]:
    """Разбирает заголовок Cookie; при повторе имени берётся первое значение."""
    cookies: dict[str, str] = {}
    if not header_value:
        return cookies
    for part in str(header_value).split(";"):
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        if not name:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
            value = value[1:-1]
        if name not in cookies:
            cookies[name] = value
    return cookies


def get_cookies(ctx: Any) -> dict[str, str]:
    """Возвращает cookie запроса с кэшированием в контексте."""
    cached = getattr(ctx, "_web_cookies", None)
    if cached is None:
        cached = parse_cookies(ctx.header("Cookie"))
        setattr(ctx, "_web_cookies", cached)
    return cached


def constant_time_equals(first: str | None, second: str | None) -> bool:
    """Сравнение строк за постоянное время (hmac.compare_digest)."""
    import hmac

    if first is None or second is None:
        return False
    if not isinstance(first, str) or not isinstance(second, str):
        return False
    first_bytes = first.encode("utf-8", "surrogateescape")
    second_bytes = second.encode("utf-8", "surrogateescape")
    return hmac.compare_digest(first_bytes, second_bytes)


def is_hex64(token: str | None) -> bool:
    return isinstance(token, str) and bool(_HEX64_RE.match(token))


def get_request_session(ctx: Any) -> Any | None:
    """Возвращает активную сессию по cookie monitor_session или None."""
    token = get_cookies(ctx).get(SESSION_COOKIE)
    if not token:
        return None
    return ctx.service.get_session(token)


def require_api_session(ctx: Any) -> tuple[Any, str]:
    """Требует активную сессию для API; иначе 401 authentication_required."""
    token = get_cookies(ctx).get(SESSION_COOKIE)
    session = ctx.service.get_session(token) if token else None
    if session is None:
        raise ApiError(401, "authentication_required", "Требуется вход в систему")
    return session, token


def require_admin(session: Any) -> None:
    """Проверяет роль admin; иначе 403 forbidden."""
    user = getattr(session, "user", None)
    role = getattr(user, "role", None)
    if role != "admin":
        logger.warning(
            "Forbidden operation attempted by user %s (role %s)",
            safe_log(getattr(user, "username", "?")),
            safe_log(role),
        )
        raise ApiError(403, "forbidden", "Недостаточно прав")


def require_csrf(ctx: Any, session: Any) -> None:
    """Проверяет X-CSRF-Token против csrf_token сессии (и cookie monitor_csrf)."""
    header_value = ctx.header(CSRF_HEADER)
    expected = getattr(session, "csrf_token", None)
    if not constant_time_equals(header_value, expected):
        logger.warning("CSRF token missing or mismatched for %s %s", ctx.method, ctx.path)
        raise ApiError(403, "csrf_failed", "Неверный или отсутствующий CSRF-токен")
    cookies = get_cookies(ctx)
    cookie_value = cookies.get(CSRF_COOKIE)
    if cookie_value is not None and not constant_time_equals(cookie_value, expected):
        logger.warning("CSRF cookie mismatched for %s %s", ctx.method, ctx.path)
        raise ApiError(403, "csrf_failed", "Неверный или отсутствующий CSRF-токен")


def get_or_create_preauth_csrf(ctx: Any) -> tuple[str, bool]:
    """Возвращает (токен, создан_ли_новый) для формы входа."""
    cookies = get_cookies(ctx)
    existing = cookies.get(CSRF_COOKIE)
    if existing is not None and is_hex64(existing):
        return existing, False
    return secrets.token_hex(32), True


def verify_login_csrf(ctx: Any) -> bool:
    """Проверяет CSRF входа: заголовок X-CSRF-Token равен cookie monitor_csrf."""
    cookies = get_cookies(ctx)
    cookie_value = cookies.get(CSRF_COOKIE)
    header_value = ctx.header(CSRF_HEADER)
    if not is_hex64(cookie_value):
        return False
    if not header_value:
        return False
    return constant_time_equals(cookie_value, header_value)


def session_cookie_header(token: str, max_age: int) -> str:
    return (
        f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; "
        f"Max-Age={int(max_age)}"
    )


def csrf_cookie_header(token: str) -> str:
    return f"{CSRF_COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict"


def clear_session_cookie_header() -> str:
    return f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"


def clear_csrf_cookie_header() -> str:
    return f"{CSRF_COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"


class LoginAttemptLimiter:
    """Ограничение числа неудачных попыток входа по (логин, IP).

    Хранит моменты неудач в памяти процесса; окно и порог — из настроек
    server.login_window_s и server.login_max_attempts.
    """

    def __init__(
        self,
        max_attempts: int,
        window_s: float,
        *,
        now_fn: Callable[[], float] | None = None,
    ) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.window_s = max(0.001, float(window_s))
        self._now: Callable[[], float] = now_fn or time.monotonic
        self._lock = threading.Lock()
        self._failures: dict[tuple[str, str], list[float]] = {}

    @staticmethod
    def make_key(username: str, client_ip: str) -> tuple[str, str]:
        return (str(username).lower(), str(client_ip))

    def _prune(self, key: tuple[str, str], now: float) -> list[float]:
        entries = self._failures.get(key)
        if not entries:
            return []
        threshold = now - self.window_s
        fresh = [stamp for stamp in entries if stamp > threshold]
        if fresh:
            self._failures[key] = fresh
        else:
            self._failures.pop(key, None)
        return fresh

    def retry_after(self, key: tuple[str, str]) -> int | None:
        """Возвращает Retry-After в целых секундах или None, если не заблокировано."""
        with self._lock:
            now = self._now()
            fresh = self._prune(key, now)
            if len(fresh) < self.max_attempts:
                return None
            oldest = min(fresh)
            remaining = oldest + self.window_s - now
            return max(1, int(math.ceil(remaining)))

    def record_failure(self, key: tuple[str, str]) -> None:
        with self._lock:
            now = self._now()
            fresh = self._prune(key, now)
            fresh.append(now)
            self._failures[key] = fresh
            if len(self._failures) > 1024:
                self._cleanup_all(now)

    def reset(self, key: tuple[str, str]) -> None:
        with self._lock:
            self._failures.pop(key, None)

    def _cleanup_all(self, now: float) -> None:
        threshold = now - self.window_s
        for key in list(self._failures.keys()):
            fresh = [stamp for stamp in self._failures[key] if stamp > threshold]
            if fresh:
                self._failures[key] = fresh
            else:
                self._failures.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._failures.clear()
