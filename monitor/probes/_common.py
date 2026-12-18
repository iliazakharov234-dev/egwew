# -*- coding: utf-8 -*-
"""Вспомогательные функции проверок: извлечение хоста и ожидание с таймаутом."""
from __future__ import annotations

import queue
import socket
import threading
from typing import Any, Callable
from urllib.parse import urlsplit

from ..models import Target


class CallTimeout(Exception):
    """Вызов не завершился за отведённое время."""


def extract_host(address: str) -> str:
    """Возвращает имя хоста или IP из адреса цели (URL или строка)."""
    text = (address or "").strip()
    if "://" in text:
        try:
            parsed = urlsplit(text)
            return parsed.hostname or ""
        except ValueError:
            return ""
    if text.startswith("[") and text.endswith("]"):
        return text[1:-1]
    return text


def target_host(target: Target) -> str:
    return extract_host(target.address)


def call_with_timeout(fn: Callable[[], Any], timeout_s: float) -> Any:
    """Выполняет fn в отдельном потоке-демоне и ждёт не дольше timeout_s.

    При превышении времени поднимает CallTimeout; поток-демон не блокирует
    завершение процесса.
    """
    result_queue: "queue.Queue[tuple[bool, Any]]" = queue.Queue(maxsize=1)

    def runner() -> None:
        try:
            value = fn()
        except BaseException as exc:  # передаём исключение вызывающему потоку
            result_queue.put((False, exc))
        else:
            result_queue.put((True, value))

    thread = threading.Thread(target=runner, name="monitor-probe-helper", daemon=True)
    thread.start()
    try:
        ok, value = result_queue.get(timeout=max(0.0, float(timeout_s)))
    except queue.Empty as exc:
        raise CallTimeout("operation timed out") from exc
    if ok:
        return value
    raise value


def elapsed_ms(clock: Any, t0: float) -> float:
    return max(0.0, (clock.monotonic() - t0) * 1000.0)


def safe_peer(sock: socket.socket) -> str:
    try:
        peer = sock.getpeername()
    except OSError:
        return ""
    if isinstance(peer, tuple) and len(peer) >= 2:
        host = str(peer[0])
        if ":" in host and not host.startswith("["):
            return f"[{host}]:{peer[1]}"
        return f"{host}:{peer[1]}"
    return str(peer)
