# -*- coding: utf-8 -*-
"""Общие помощники тестов ядра (без сети и без внешних библиотек)."""
from __future__ import annotations

import logging
import socket
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterator

from monitor.config import default_config
from monitor.models import AppConfig, ProbeResult, RunResult, Target, format_utc, parse_utc


class VirtualClock:
    """Управляемые часы: now и monotonic двигаются только через advance()."""

    def __init__(self, start_iso: str = "2026-12-17T10:00:00Z", mono: float = 1000.0) -> None:
        self._now = parse_utc(start_iso, field="now")
        self._mono = float(mono)
        self._lock = threading.Lock()

    def now(self) -> datetime:
        with self._lock:
            return self._now

    def monotonic(self) -> float:
        with self._lock:
            return self._mono

    def advance(self, seconds: float) -> None:
        with self._lock:
            self._now = self._now + timedelta(seconds=float(seconds))
            self._mono += float(seconds)

    def set_now(self, iso: str) -> None:
        with self._lock:
            self._now = parse_utc(iso, field="now")

    def iso(self) -> str:
        return format_utc(self.now())


def make_config(tmpdir: Any, **sections: dict[str, Any]) -> AppConfig:
    base = default_config()
    root = Path(str(tmpdir))
    db = replace(
        base.database,
        path=str(root / "monitor.db"),
        maintenance_interval_s=3600.0,
        heartbeat_interval_s=0.5,
    )
    log = replace(
        base.logging,
        file=str(root / "logs" / "monitor.log"),
        console=False,
    )
    kwargs: dict[str, Any] = {"database": db, "logging": log}
    for section, overrides in sections.items():
        current = kwargs.get(section, getattr(base, section))
        kwargs[section] = replace(current, **overrides)
    return replace(base, **kwargs)


def make_target(target_id: int = 1, **overrides: Any) -> Target:
    values: dict[str, Any] = dict(
        id=target_id,
        name=f"Target {target_id}",
        address="127.0.0.1",
        port=80,
        checks=("http",),
        interval_s=30.0,
        timeout_s=5.0,
        failure_threshold=3,
        recovery_threshold=2,
        expected_substring=None,
        forbidden_substring=None,
        enabled=True,
        created_at="2026-12-17T10:00:00Z",
        updated_at="2026-12-17T10:00:00Z",
    )
    values.update(overrides)
    return Target(**values)


def make_probe(
    target_id: int = 1,
    kind: str = "http",
    status: str = "success",
    checked_at: str = "2026-12-17T10:00:01Z",
    response_time_ms: float = 12.5,
    details: str = "",
    meta: dict[str, Any] | None = None,
) -> ProbeResult:
    return ProbeResult(
        target_id=target_id,
        kind=kind,  # type: ignore[arg-type]
        checked_at=checked_at,
        status=status,  # type: ignore[arg-type]
        response_time_ms=response_time_ms,
        details=details,
        meta=meta or {},
    )


def make_run(
    target_id: int = 1,
    success: bool = True,
    started_at: str = "2026-12-17T10:00:00Z",
    duration_ms: float = 12.5,
    results: tuple[ProbeResult, ...] | None = None,
    failure_kind: str | None = None,
    failure_status: str | None = None,
) -> RunResult:
    if results is None:
        if success:
            results = (make_probe(target_id, "http", "success"),)
        else:
            fk = failure_kind or "http"
            fs = failure_status or "http_error"
            results = (make_probe(target_id, fk, fs, details="boom"),)
    if success:
        failure_kind = None
        failure_status = None
    else:
        if failure_kind is None or failure_status is None:
            first_failed = next(
                (r for r in results if r.status != "success"), results[0]
            )
            failure_kind = failure_kind or first_failed.kind
            failure_status = failure_status or first_failed.status
    return RunResult(
        run_id=0,
        target_id=target_id,
        started_at=started_at,
        duration_ms=duration_ms,
        success=success,
        results=results,
        failure_kind=failure_kind,  # type: ignore[arg-type]
        failure_status=failure_status,  # type: ignore[arg-type]
        incident_event=None,
    )


class FakeNotifier:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.notify_raises: Exception | None = None

    def notify(self, payload: dict[str, Any]) -> bool:
        if self.notify_raises is not None:
            raise self.notify_raises
        self.events.append(dict(payload))
        return True


class LocalHttpServer:
    """Локальный HTTP-сервер для проверок HTTP на loopback."""

    def __init__(
        self,
        *,
        status: int = 200,
        body: bytes | str = b"OK",
        content_type: str = "text/plain; charset=utf-8",
        delay: float = 0.0,
        location: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.config = {
            "status": int(status),
            "body": body,
            "content_type": content_type,
            "delay": float(delay),
            "location": location,
            "extra_headers": extra_headers or {},
        }
        handler_cls = _make_handler()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self.server.daemon_threads = True
        self.server.test_config = self.config  # type: ignore[attr-defined]
        self.port = int(self.server.server_address[1])
        self._thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.02},
            name="test-http-server",
            daemon=True,
        )

    def start(self) -> "LocalHttpServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        try:
            self.server.shutdown()
        finally:
            self.server.server_close()
            self._thread.join(timeout=1.0)

    def __enter__(self) -> "LocalHttpServer":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()


def _make_handler() -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:  # noqa: N802
            cfg = self.server.test_config  # type: ignore[attr-defined]
            if cfg["delay"] > 0:
                time.sleep(cfg["delay"])
            body = cfg["body"]
            self.send_response(cfg["status"])
            self.send_header("Content-Type", cfg["content_type"])
            self.send_header("Content-Length", str(len(body)))
            if cfg["location"]:
                self.send_header("Location", cfg["location"])
            for key, value in cfg["extra_headers"].items():
                self.send_header(key, value)
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass

        def log_message(self, format: str, *args: Any) -> None:
            return

    return Handler


def free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


class ListeningTcpServer:
    """TCP-сокет на loopback: принимает одно соединение и закрывает его."""

    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = int(self.sock.getsockname()[1])
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)

    def start(self) -> "ListeningTcpServer":
        self._thread.start()
        return self

    def _accept_loop(self) -> None:
        self.sock.settimeout(0.05)
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.close()
            except OSError:
                pass

    def stop(self) -> None:
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass
        self._thread.join(timeout=1.0)

    def __enter__(self) -> "ListeningTcpServer":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()


@contextmanager
def open_db(path: Any) -> Iterator[sqlite3.Connection]:
    """Открывает соединение SQLite и гарантированно закрывает его."""
    conn = sqlite3.connect(str(path))
    try:
        yield conn
        conn.commit()
    except BaseException:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()


def close_logging_handlers() -> None:
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass
