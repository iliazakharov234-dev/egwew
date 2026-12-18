# -*- coding: utf-8 -*-
"""Общие помощники системных тестов (не содержит тестовых методов).

Системные тесты поднимают настоящую систему: MonitorService, WebServer и
демонстрационный стенд отдельным процессом demo\\target_app.py на свободных
портах, с временной базой данных и журналом во временном каталоге.
"""
from __future__ import annotations

import http.client
import json
import logging
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import replace
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
_ROOT_DIR = os.path.dirname(_TESTS_DIR)
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from monitor.config import configure_logging, default_config  # noqa: E402
from monitor.models import AppConfig, SystemClock, TargetInput, format_utc  # noqa: E402
from monitor.service import MonitorService  # noqa: E402
from monitor.web.server import WebServer  # noqa: E402

ROOT = Path(_ROOT_DIR)
DEMO_SCRIPT = ROOT / "demo" / "target_app.py"

ADMIN_USERNAME = "sysadmin"
ADMIN_PASSWORD = "SystemTest-Pass-123"
VIEWER_USERNAME = "sysviewer"
VIEWER_PASSWORD = "ViewerTest-Pass-456"


# ---------------------------------------------------------------------------
# Порты, время, конфигурация
# ---------------------------------------------------------------------------
def free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


def assert_port_free(case: Any, port: int) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", int(port)))
    except OSError as exc:
        case.fail(f"порт {port} всё ещё занят: {exc}")
    finally:
        sock.close()


class RecordingClock(SystemClock):
    """Системные часы, запоминающие первый вызов monotonic() (момент планирования)."""

    def __init__(self) -> None:
        self.first_monotonic: float | None = None

    def monotonic(self) -> float:
        value = time.monotonic()
        if self.first_monotonic is None:
            self.first_monotonic = value
        return value


def format_now_utc() -> str:
    return format_utc(datetime.now(timezone.utc))


def parse_utc_str(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def make_config(tmpdir: Any, **overrides: Any) -> AppConfig:
    """Конфигурация для системного теста: временные БД/журнал, малые интервалы."""
    base = default_config()
    root = Path(str(tmpdir))
    sections: dict[str, Any] = {
        "server": replace(
            base.server,
            bind_host="127.0.0.1",
            port=0,
            max_body_bytes=65536,
            login_max_attempts=5,
            login_window_s=300.0,
            max_query_range_days=366.0,
            history_max_limit=1000,
        ),
        "database": replace(
            base.database,
            path=str(root / "monitor.db"),
            busy_timeout_ms=5000,
            retention_days=30,
            maintenance_interval_s=3600.0,
            heartbeat_interval_s=0.5,
            writer_queue_size=1000,
        ),
        "monitoring": replace(
            base.monitoring,
            min_interval_s=0.05,
            default_interval_s=0.3,
            default_timeout_s=0.5,
            default_failure_threshold=3,
            default_recovery_threshold=2,
            workers=10,
            scheduler_tick_s=0.02,
        ),
        "logging": replace(
            base.logging,
            level="INFO",
            file=str(root / "logs" / "monitor.log"),
            max_bytes=1048576,
            backup_count=5,
            console=False,
        ),
        "notifications": base.notifications,
        "reporting": base.reporting,
        "security": replace(
            base.security,
            pbkdf2_iterations=200000,
            session_token_bytes=32,
        ),
        "demo": base.demo,
    }
    for name, value in overrides.items():
        if value is None:
            continue
        if isinstance(value, dict):
            sections[name] = replace(sections[name], **value)
        else:
            sections[name] = value
    return replace(base, **sections)


def close_logging_handlers() -> None:
    root_logger = logging.getLogger()
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Демонстрационный стенд отдельным процессом
# ---------------------------------------------------------------------------
class StandProcess:
    """Запускает demo\\target_app.py отдельным процессом на свободных портах."""

    def __init__(self, *, port: int | None = None, control_port: int | None = None,
                 mode: str = "normal") -> None:
        self.port = int(port) if port is not None else free_port()
        self.control_port = int(control_port) if control_port is not None else free_port()
        while self.control_port == self.port:
            self.control_port = free_port()
        self.mode = mode
        self.proc: subprocess.Popen[bytes] | None = None

    def start(self, timeout: float = 6.0) -> "StandProcess":
        args = [
            sys.executable,
            str(DEMO_SCRIPT),
            "--host", "127.0.0.1",
            "--port", str(self.port),
            "--control-port", str(self.control_port),
            "--mode", str(self.mode),
        ]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(
            args,
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
        deadline = time.monotonic() + timeout
        last_error = ""
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"стенд завершился при запуске с кодом {self.proc.returncode}"
                )
            try:
                status, payload = self.ctl("GET", "/control/status", timeout=0.4)
                if status == 200 and isinstance(payload, dict):
                    return self
            except Exception as exc:  # noqa: BLE001
                last_error = f"{type(exc).__name__}: {exc}"
            time.sleep(0.03)
        self.stop()
        raise RuntimeError(f"стенд не ответил за {timeout} с: {last_error}")

    def ctl(self, method: str, path: str, payload: Any = None,
            timeout: float = 2.0) -> tuple[int, Any]:
        conn = http.client.HTTPConnection("127.0.0.1", self.control_port, timeout=timeout)
        try:
            body = None
            headers: dict[str, str] = {}
            if payload is not None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            try:
                parsed = json.loads(raw.decode("utf-8")) if raw else None
            except ValueError:
                parsed = raw.decode("utf-8", "replace")
            return resp.status, parsed
        finally:
            conn.close()

    def set_mode(self, payload: dict[str, Any]) -> dict[str, Any]:
        status, data = self.ctl("PUT", "/control/mode", payload)
        if status != 200:
            raise AssertionError(f"стенд не сменил режим: {status} {data}")
        return data

    def stop(self, via_control: bool = True) -> None:
        proc = self.proc
        if proc is None:
            return
        if via_control and proc.poll() is None:
            try:
                self.ctl("POST", "/control/stop", timeout=1.0)
            except Exception:
                pass
        try:
            proc.wait(timeout=4.0)
        except subprocess.TimeoutExpired:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
        self.proc = None


# ---------------------------------------------------------------------------
# Приёмник webhook для S-17
# ---------------------------------------------------------------------------
class WebhookReceiver:
    """Локальный HTTP-приёмник POST-запросов webhook на свободном порту."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length > 0 else b""
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except Exception:
                    parsed = None
                with receiver._lock:
                    receiver.requests.append(
                        {
                            "path": self.path,
                            "content_type": self.headers.get("Content-Type"),
                            "body": parsed,
                        }
                    )
                    if isinstance(parsed, dict):
                        receiver.events.append(parsed)
                data = b'{"status":"ok"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except OSError:
                    pass

            def log_message(self, format: str, *args: Any) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = int(self.server.server_address[1])
        self._thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.02},
            name="test-webhook-receiver",
            daemon=True,
        )

    def start(self) -> "WebhookReceiver":
        self._thread.start()
        return self

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self.events]

    def stop(self) -> None:
        try:
            self.server.shutdown()
        finally:
            self.server.server_close()
            self._thread.join(timeout=1.0)


# ---------------------------------------------------------------------------
# HTTP-ответ и системный стенд теста
# ---------------------------------------------------------------------------
class HttpResult:
    def __init__(self, status: int, reason: str, headers: list[tuple[str, str]], body: bytes) -> None:
        self.status = status
        self.reason = reason
        self.headers = headers
        self.body = body

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")

    def json(self) -> Any:
        return json.loads(self.text)

    def header(self, name: str, default: Any = None) -> Any:
        target = name.lower()
        for key, value in self.headers:
            if key.lower() == target:
                return value
        return default

    def headers_all(self, name: str) -> list[str]:
        target = name.lower()
        return [value for key, value in self.headers if key.lower() == target]

    def cookies(self) -> dict[str, str]:
        result: dict[str, str] = {}
        for value in self.headers_all("Set-Cookie"):
            first = value.split(";", 1)[0]
            if "=" in first:
                key, val = first.split("=", 1)
                result[key.strip()] = val.strip()
        return result


class SystemHarness:
    """Настоящая система во временном каталоге: стенд, MonitorService, WebServer."""

    def __init__(
        self,
        *,
        auto_start: bool = True,
        stand: bool = True,
        with_web: bool = True,
        clock: Any = None,
        **cfg_overrides: Any,
    ) -> None:
        self._closed = False
        self._tmp = tempfile.TemporaryDirectory(prefix="monitor_sys_", ignore_cleanup_errors=True)
        self.tmp = Path(self._tmp.name)
        self.cfg = make_config(self.tmp, **cfg_overrides)
        self.db_path = Path(self.cfg.database.path)
        self.clock = clock
        configure_logging(self.cfg)
        self.stand = StandProcess().start() if stand else None
        self.service = MonitorService(self.cfg, clock=self.clock)
        self.web: WebServer | None = None
        self.with_web = with_web
        if auto_start:
            self.start()

    # --- жизненный цикл ---
    def start(self) -> None:
        if self.service is None:
            self.service = MonitorService(self.cfg, clock=self.clock)
        self.service.start()
        if self.with_web:
            self.web = WebServer(self.service, self.cfg, host="127.0.0.1", port=0)
            self.web.start()

    @property
    def port(self) -> int:
        if self.web is None:
            raise RuntimeError("веб-сервер не запущен")
        return int(self.web.port)

    def restart_service(self) -> None:
        if self.web is not None:
            self.web.stop(timeout=3.0)
            self.web = None
        if self.service is not None:
            self.service.stop(timeout=3.0)
        self.service = MonitorService(self.cfg, clock=self.clock)
        self.start()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self.web is not None:
                try:
                    self.web.stop(timeout=3.0)
                except Exception:
                    pass
                self.web = None
            if self.service is not None:
                try:
                    self.service.stop(timeout=3.0)
                except Exception:
                    pass
                self.service = None
            if self.stand is not None:
                try:
                    self.stand.stop()
                except Exception:
                    pass
                self.stand = None
        finally:
            close_logging_handlers()
            self._tmp.cleanup()

    def __enter__(self) -> "SystemHarness":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # --- HTTP ---
    def raw_request(
        self,
        method: str,
        path: str,
        body: bytes | str | None = None,
        headers: dict[str, str] | None = None,
        *,
        port: int | None = None,
        timeout: float = 10.0,
    ) -> HttpResult:
        if isinstance(body, str):
            body = body.encode("utf-8")
        connection = http.client.HTTPConnection(
            "127.0.0.1", int(port or self.port), timeout=timeout
        )
        try:
            connection.request(method, path, body=body, headers=dict(headers or {}))
            response = connection.getresponse()
            data = response.read()
            return HttpResult(
                response.status, response.reason, response.getheaders(), data
            )
        finally:
            connection.close()

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        data: bytes | str | None = None,
        headers: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
        timeout: float = 10.0,
    ) -> HttpResult:
        request_headers = dict(headers or {})
        body = data
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/json")
        if cookies:
            cookie_text = "; ".join(f"{k}={v}" for k, v in cookies.items())
            if "Cookie" in request_headers:
                request_headers["Cookie"] += "; " + cookie_text
            else:
                request_headers["Cookie"] = cookie_text
        return self.raw_request(
            method, path, body=body, headers=request_headers, timeout=timeout
        )

    # --- аутентификация ---
    def preauth_csrf(self) -> tuple[str, str]:
        response = self.request("GET", "/api/auth/csrf")
        if response.status != 200:
            raise AssertionError(f"GET /api/auth/csrf -> {response.status}: {response.text}")
        token = response.json()["csrf_token"]
        cookie = response.cookies().get("monitor_csrf", token)
        return token, cookie

    def login_response(self, username: str, password: str) -> HttpResult:
        token, cookie = self.preauth_csrf()
        return self.request(
            "POST",
            "/api/auth/login",
            json_body={"username": username, "password": password},
            headers={"X-CSRF-Token": token},
            cookies={"monitor_csrf": cookie},
        )

    def login_session(self, username: str, password: str) -> dict[str, Any]:
        response = self.login_response(username, password)
        if response.status != 200:
            raise AssertionError(
                f"вход {username} не удался: {response.status} {response.text}"
            )
        payload = response.json()
        token = response.cookies()["monitor_session"]
        csrf = payload["csrf_token"]
        return {
            "session": token,
            "csrf": csrf,
            "cookies": {"monitor_session": token, "monitor_csrf": csrf},
            "user": payload["user"],
        }

    def auth_request(
        self,
        session: dict[str, Any] | None,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        data: bytes | str | None = None,
        headers: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
        include_csrf: bool = True,
        timeout: float = 10.0,
    ) -> HttpResult:
        request_headers = dict(headers or {})
        cookie_map = dict(session["cookies"]) if session else {}
        if cookies:
            cookie_map.update(cookies)
        upper = method.upper()
        if include_csrf and session and upper not in ("GET", "HEAD"):
            request_headers.setdefault("X-CSRF-Token", session["csrf"])
        return self.request(
            method,
            path,
            json_body=json_body,
            data=data,
            headers=request_headers,
            cookies=cookie_map,
            timeout=timeout,
        )

    # --- предметная область ---
    def target_input(self, **overrides: Any) -> TargetInput:
        if self.stand is None:
            raise RuntimeError("стенд не запущен")
        values: dict[str, Any] = dict(
            name="Демо-цель",
            address=f"http://127.0.0.1:{self.stand.port}/health",
            port=self.stand.port,
            checks=("tcp", "http"),
            interval_s=0.3,
            timeout_s=0.5,
            failure_threshold=3,
            recovery_threshold=2,
            expected_substring="OK",
            forbidden_substring=None,
            enabled=True,
        )
        values.update(overrides)
        return TargetInput(**values)

    def create_target(self, **overrides: Any) -> Any:
        return self.service.create_target(self.target_input(**overrides))

    def create_admin(self, username: str = ADMIN_USERNAME,
                     password: str = ADMIN_PASSWORD) -> Any:
        return self.service.create_user(username, password, "admin")

    def create_viewer(self, username: str = VIEWER_USERNAME,
                      password: str = VIEWER_PASSWORD) -> Any:
        return self.service.create_user(username, password, "viewer")

    # --- база данных ---
    def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def scalar(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        rows = self.query(sql, params)
        if not rows:
            return None
        return rows[0][0]

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        try:
            conn.execute(sql, params)
            conn.commit()
        finally:
            conn.close()

    # --- ожидания ---
    def wait_for(
        self,
        predicate: Callable[[], Any],
        timeout: float,
        message: str,
        *,
        interval: float = 0.02,
    ) -> Any:
        deadline = time.monotonic() + float(timeout)
        last_exc: Exception | None = None
        while True:
            try:
                value = predicate()
            except Exception as exc:  # noqa: BLE001
                value = None
                last_exc = exc
            if value:
                return value
            if time.monotonic() >= deadline:
                suffix = f" (последняя ошибка: {type(last_exc).__name__}: {last_exc})" if last_exc else ""
                raise AssertionError(f"не дождались за {timeout} с: {message}{suffix}")
            time.sleep(min(interval, max(0.0, deadline - time.monotonic())))
