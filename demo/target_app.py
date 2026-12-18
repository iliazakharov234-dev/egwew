"""Демонстрационный стенд с управляемым поведением (контракт docs/contracts/demo_api.md).

Только стандартная библиотека Python (3.10+). Пакет monitor не импортируется.
Целевой HTTP-сервер (по умолчанию 127.0.0.1:8081) и контрольный HTTP-сервер
(по умолчанию 127.0.0.1:8082) слушают только loopback-адрес.
"""

from __future__ import annotations

import argparse
import html
import ipaddress
import json
import math
import os
import socket
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

VALID_MODES = ("normal", "delay", "error", "down", "alternating")

DEFAULT_DEMO = {
    "bind_host": "127.0.0.1",
    "port": 8081,
    "control_port": 8082,
    "initial_mode": "normal",
    "delay_ms": 1000,
    "error_code": 503,
    "content": "OK",
    "alternating_fail_s": 5.0,
    "alternating_ok_s": 5.0,
}

CONTROL_METHODS = {
    "/control/status": "GET",
    "/control/mode": "PUT",
    "/control/stop": "POST",
}

MAX_CONTROL_BODY_BYTES = 65536
SERVE_POLL_INTERVAL = 0.02

HTML_PAGE_TEMPLATE = (
    "<!DOCTYPE html>\n"
    "<html lang=\"ru\">\n"
    "<head>\n"
    "  <meta charset=\"utf-8\">\n"
    "  <title>Демо-стенд</title>\n"
    "</head>\n"
    "<body>\n"
    "  <h1>Демо-стенд</h1>\n"
    "  <p id=\"content\">{content}</p>\n"
    "</body>\n"
    "</html>\n"
)


class StandConfigError(ValueError):
    """Ошибка параметров запуска или файла настроек стенда."""


class _ApiError(Exception):
    """Ошибка контрольного API с HTTP-кодом и телом по схеме контракта."""

    def __init__(self, status, code, message, *, field=None, headers=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.field = field
        self.headers = dict(headers or {})

    def payload(self):
        err = {"code": self.code, "message": self.message}
        if self.field is not None:
            err["field"] = self.field
        return {"error": err}


def _utc_stamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class _StandLogger:
    """Короткий журнал стенда в stderr (сообщения на английском)."""

    def __init__(self, stream=None):
        self._stream = stream
        self._lock = threading.Lock()

    def log(self, level, message):
        line = f"{_utc_stamp()} {level} {message}\n"
        with self._lock:
            stream = self._stream if self._stream is not None else sys.stderr
            try:
                stream.write(line)
                stream.flush()
            except Exception:
                pass


def _format_host_port(host, port):
    if ":" in host:
        return f"[{host}]:{port}"
    return f"{host}:{port}"


def _os_error_code(exc):
    return getattr(exc, "winerror", None) or getattr(exc, "errno", None) or "?"


# ---------------------------------------------------------------------------
# Проверка параметров (CLI, файл настроек, внутренний конструктор)
# ---------------------------------------------------------------------------

def _validate_host(value, name="bind_host"):
    if not isinstance(value, str):
        raise StandConfigError(f"{name}: expected a loopback address string")
    text = value.strip()
    if not text:
        raise StandConfigError(f"{name}: empty host")
    if text.lower() == "localhost":
        return "127.0.0.1"
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        raise StandConfigError(
            f"{name}: only loopback addresses are allowed (127.0.0.1 or localhost)"
        ) from None
    if not addr.is_loopback:
        raise StandConfigError(
            f"{name}: only loopback addresses are allowed (127.0.0.1 or localhost)"
        )
    return str(addr)


def _validate_int(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not (low <= value <= high):
        raise StandConfigError(f"{name}: expected integer in range {low}..{high}")
    return value


def _validate_number(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise StandConfigError(f"{name}: expected number in range {low}..{high}")
    number = float(value)
    if not math.isfinite(number) or not (low <= number <= high):
        raise StandConfigError(f"{name}: expected number in range {low}..{high}")
    return number


def _validate_mode(value, name="initial_mode"):
    if not isinstance(value, str) or value not in VALID_MODES:
        raise StandConfigError(f"{name}: expected one of {', '.join(VALID_MODES)}")
    return value


def _validate_content(value, name="content"):
    if not isinstance(value, str) or len(value) > 2000:
        raise StandConfigError(f"{name}: expected string of 0..2000 characters")
    return value


def _validate_settings(settings, *, allow_zero_ports):
    """Проверяет словарь с ключами DEFAULT_DEMO и возвращает нормализованный словарь."""
    unknown = sorted(set(settings) - set(DEFAULT_DEMO))
    if unknown:
        raise StandConfigError(f"{unknown[0]}: unknown parameter")
    result = {}
    result["bind_host"] = _validate_host(settings["bind_host"], "bind_host")
    port_low = 0 if allow_zero_ports else 1
    result["port"] = _validate_int(settings["port"], "port", port_low, 65535)
    result["control_port"] = _validate_int(
        settings["control_port"], "control_port", port_low, 65535
    )
    if (
        result["port"] != 0
        and result["control_port"] != 0
        and result["port"] == result["control_port"]
    ):
        raise StandConfigError("control_port: must differ from port")
    result["initial_mode"] = _validate_mode(settings["initial_mode"], "initial_mode")
    result["delay_ms"] = _validate_int(settings["delay_ms"], "delay_ms", 1, 600000)
    result["error_code"] = _validate_int(settings["error_code"], "error_code", 500, 599)
    result["content"] = _validate_content(settings["content"], "content")
    result["alternating_fail_s"] = _validate_number(
        settings["alternating_fail_s"], "alternating_fail_s", 0.05, 3600.0
    )
    result["alternating_ok_s"] = _validate_number(
        settings["alternating_ok_s"], "alternating_ok_s", 0.05, 3600.0
    )
    return result


def _load_demo_config(path):
    """Читает секцию demo из JSON-файла настроек; возвращает только заданные ключи."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except OSError as exc:
        raise StandConfigError(
            f"config: cannot read file ({type(exc).__name__}, code {_os_error_code(exc)})"
        ) from None
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise StandConfigError(f"config: invalid JSON ({exc})") from None
    if not isinstance(raw, dict):
        raise StandConfigError("config: top-level JSON value must be an object")
    demo = raw.get("demo")
    if demo is None:
        return {}
    if not isinstance(demo, dict):
        raise StandConfigError("demo: section must be a JSON object")
    unknown = sorted(set(demo) - set(DEFAULT_DEMO))
    if unknown:
        raise StandConfigError(f"demo.{unknown[0]}: unknown parameter")
    return dict(demo)


# ---------------------------------------------------------------------------
# HTTP-серверы
# ---------------------------------------------------------------------------

class _StandHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    # На Windows SO_REUSEADDR позволяет второму сокету занять тот же порт,
    # поэтому для надёжного обнаружения занятого порта он отключён.
    allow_reuse_address = os.name != "nt"
    allow_reuse_port = False

    def __init__(self, server_address, handler_class, stand):
        self.stand = stand
        super().__init__(server_address, handler_class)

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
            return
        try:
            self.stand._log("ERROR", f"unhandled server error: {type(exc).__name__}")
        except Exception:
            pass


class _StandHTTPServerV6(_StandHTTPServer):
    address_family = socket.AF_INET6


def _make_server(host, port, handler_class, stand):
    server_cls = _StandHTTPServerV6 if ":" in host else _StandHTTPServer
    return server_cls((host, port), handler_class, stand)


class _BaseStandHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "DemoStand/1.0"
    sys_version = ""
    timeout = 5.0

    def version_string(self):
        return "DemoStand/1.0"

    def log_message(self, fmt, *args):
        # Доступ не журналируется, чтобы stderr содержал только события стенда.
        return

    def __getattr__(self, name):
        if name.startswith("do_"):
            return self._handle_request
        raise AttributeError(name)

    def do_GET(self):
        self._handle_request()

    def do_HEAD(self):
        self._handle_request()

    def do_POST(self):
        self._handle_request()

    def do_PUT(self):
        self._handle_request()

    def do_DELETE(self):
        self._handle_request()

    def do_PATCH(self):
        self._handle_request()

    def do_OPTIONS(self):
        self._handle_request()


class _TargetHandler(_BaseStandHandler):
    """Обработчик демонстрируемого веб-приложения."""

    def _send(self, status, body, content_type, *, head, extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if not head and body:
            try:
                self.wfile.write(body)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionError, OSError):
                pass

    def _handle_request(self):
        stand = self.server.stand
        method = self.command
        path = urlsplit(self.path).path

        with stand._cond:
            stand._requests_total += 1
            mode = stand._mode
            content = stand._content
            delay_ms = stand._delay_ms
            error_code = stand._error_code

        if method not in ("GET", "HEAD"):
            self._send(
                405,
                b"Method Not Allowed",
                "text/plain; charset=utf-8",
                head=False,
                extra_headers={"Allow": "GET, HEAD"},
            )
            return
        is_head = method == "HEAD"
        if path not in ("/", "/health"):
            self._send(404, b"Not Found", "text/plain; charset=utf-8", head=is_head)
            return
        if mode == "error":
            body = f"Error {error_code}".encode("utf-8")
            self._send(error_code, body, "text/plain; charset=utf-8", head=is_head)
            return
        if mode == "delay":
            time.sleep(delay_ms / 1000.0)
        if path == "/health":
            body = content.encode("utf-8")
            content_type = "text/plain; charset=utf-8"
        else:
            page = HTML_PAGE_TEMPLATE.format(content=html.escape(content, quote=True))
            body = page.encode("utf-8")
            content_type = "text/html; charset=utf-8"
        self._send(200, body, content_type, head=is_head)


class _ControlHandler(_BaseStandHandler):
    """Обработчик контрольного API стенда."""

    def _send_json(self, status, payload, extra_headers=None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionError, OSError):
                pass

    def _read_body(self):
        length_header = self.headers.get("Content-Length")
        if length_header is None:
            return b""
        try:
            length = int(length_header)
        except (TypeError, ValueError):
            raise _ApiError(
                400, "validation_error", "Некорректная длина тела запроса"
            ) from None
        if length < 0 or length > MAX_CONTROL_BODY_BYTES:
            raise _ApiError(400, "validation_error", "Некорректная длина тела запроса")
        if length == 0:
            return b""
        data = self.rfile.read(length)
        if len(data) != length:
            raise _ApiError(400, "validation_error", "Неполное тело запроса")
        return data

    def _handle_request(self):
        stand = self.server.stand
        method = self.command
        path = urlsplit(self.path).path
        allowed = CONTROL_METHODS.get(path)
        try:
            if allowed is None:
                raise _ApiError(404, "not_found", "Неизвестный путь")
            if method != allowed:
                raise _ApiError(
                    405,
                    "method_not_allowed",
                    "Метод не поддерживается",
                    headers={"Allow": allowed},
                )
            if path == "/control/status":
                with stand._cond:
                    payload = stand._status_locked()
                self._send_json(200, payload)
                return
            if path == "/control/mode":
                raw = self._read_body()
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    raise _ApiError(
                        400, "validation_error", "Некорректный JSON в теле запроса"
                    ) from None
                try:
                    data = json.loads(text)
                except (json.JSONDecodeError, ValueError):
                    raise _ApiError(
                        400, "validation_error", "Некорректный JSON в теле запроса"
                    ) from None
                if not isinstance(data, dict):
                    raise _ApiError(
                        400, "validation_error", "Тело запроса должно быть JSON-объектом"
                    )
                payload = stand.apply_mode_update(data)
                self._send_json(200, payload)
                return
            if path == "/control/stop":
                if not stand.request_stop():
                    raise _ApiError(503, "service_unavailable", "Стенд останавливается")
                try:
                    self._send_json(200, {"status": "stopping"})
                finally:
                    threading.Thread(
                        target=stand._finish_stop, name="demo-stop", daemon=True
                    ).start()
                return
            raise _ApiError(404, "not_found", "Неизвестный путь")
        except _ApiError as exc:
            self._send_json(exc.status, exc.payload(), extra_headers=exc.headers)
        except Exception as exc:
            stand._log("ERROR", f"control request failed: {type(exc).__name__}")
            try:
                self._send_json(
                    500,
                    {"error": {"code": "internal_error", "message": "Внутренняя ошибка стенда"}},
                )
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Стенд
# ---------------------------------------------------------------------------

class DemoStand:
    """Стенд с управляемым поведением; start() неблокирующий, stop() идемпотентен."""

    def __init__(
        self,
        host="127.0.0.1",
        port=8081,
        control_port=8082,
        initial_mode="normal",
        delay_ms=1000,
        error_code=503,
        content="OK",
        alternating_fail_s=5.0,
        alternating_ok_s=5.0,
        log_stream=None,
    ):
        settings = _validate_settings(
            {
                "bind_host": host,
                "port": port,
                "control_port": control_port,
                "initial_mode": initial_mode,
                "delay_ms": delay_ms,
                "error_code": error_code,
                "content": content,
                "alternating_fail_s": alternating_fail_s,
                "alternating_ok_s": alternating_ok_s,
            },
            allow_zero_ports=True,
        )
        self._log = _StandLogger(log_stream).log
        self._cond = threading.Condition(threading.RLock())
        self._target_host = settings["bind_host"]
        self._control_host = settings["bind_host"]
        self._requested_port = settings["port"]
        self._target_port = settings["port"]  # 0 — фактический порт ещё не выбран ОС
        self._control_port = settings["control_port"]
        self._mode = settings["initial_mode"]
        self._delay_ms = settings["delay_ms"]
        self._error_code = settings["error_code"]
        self._content = settings["content"]
        self._alternating_fail_s = settings["alternating_fail_s"]
        self._alternating_ok_s = settings["alternating_ok_s"]

        self._target_server = None
        self._target_thread = None
        self._control_server = None
        self._control_thread = None
        self._phase_thread = None
        self._phase = None
        self._phase_deadline = None
        self._requests_total = 0

        self._started = False
        self._stopping = False
        self._stop_requested = False
        self._stopped_flag = False
        self._stopped_event = threading.Event()
        self._finish_lock = threading.Lock()

    # --- свойства для тестов и внутреннего использования ---
    @property
    def host(self):
        return self._target_host

    @property
    def control_port(self):
        with self._cond:
            return self._control_port

    @property
    def target_port(self):
        with self._cond:
            return self._target_port

    @property
    def mode(self):
        with self._cond:
            return self._mode

    def status(self):
        with self._cond:
            return self._status_locked()

    def wait_stopped(self, timeout=None):
        return self._stopped_event.wait(timeout)

    @property
    def is_stopped(self):
        return self._stopped_event.is_set()

    # --- состояние ---
    def _status_locked(self):
        phase = None
        remaining = None
        if self._mode == "alternating":
            phase = self._phase
            if self._phase_deadline is not None:
                remaining = max(0.0, self._phase_deadline - time.monotonic())
                remaining = round(remaining, 3)
        return {
            "mode": self._mode,
            "target_host": self._target_host,
            "target_port": self._target_port,
            "target_listening": self._target_server is not None,
            "delay_ms": self._delay_ms,
            "error_code": self._error_code,
            "content": self._content,
            "alternating": {
                "fail_s": self._alternating_fail_s,
                "ok_s": self._alternating_ok_s,
                "phase": phase,
                "phase_remaining_s": remaining,
            },
            "requests_total": self._requests_total,
        }

    # --- целевой сервер (вызывается под self._cond) ---
    def _create_target_server_locked(self):
        bind_port = self._target_port if self._target_port != 0 else 0
        server = _make_server(self._target_host, bind_port, _TargetHandler, self)
        self._target_port = server.server_address[1]
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": SERVE_POLL_INTERVAL},
            name="demo-target",
            daemon=True,
        )
        thread.start()
        return server, thread

    def _stop_target_locked(self):
        server = self._target_server
        thread = self._target_thread
        self._target_server = None
        self._target_thread = None
        if server is not None:
            server.shutdown()
            server.server_close()
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)

    # --- запуск и остановка ---
    def start(self):
        log_lines = []
        with self._cond:
            if self._started:
                return
            if self._stopping:
                raise RuntimeError("demo stand is stopping or stopped")
            control_server = _make_server(
                self._control_host, self._control_port, _ControlHandler, self
            )
            actual_control_port = control_server.server_address[1]
            target_server = None
            target_thread = None
            try:
                if self._mode in ("normal", "delay", "error"):
                    target_server, target_thread = self._create_target_server_locked()
            except OSError:
                control_server.server_close()
                raise
            self._control_port = actual_control_port
            self._control_server = control_server
            self._control_thread = threading.Thread(
                target=control_server.serve_forever,
                kwargs={"poll_interval": SERVE_POLL_INTERVAL},
                name="demo-control",
                daemon=True,
            )
            self._target_server = target_server
            self._target_thread = target_thread
            if self._mode == "alternating":
                self._phase = "down"
                self._phase_deadline = time.monotonic() + self._alternating_fail_s
            else:
                self._phase = None
                self._phase_deadline = None
            self._started = True
            self._control_thread.start()
            self._phase_thread = threading.Thread(
                target=self._phase_loop, name="demo-phase", daemon=True
            )
            self._phase_thread.start()
            control_addr = _format_host_port(self._control_host, self._control_port)
            target_addr = _format_host_port(self._target_host, self._target_port)
            initial_mode = self._mode
            target_listening = self._target_server is not None
        log_lines.append(("INFO", f"demo stand control listening on {control_addr}"))
        if target_listening:
            log_lines.append(
                ("INFO", f"demo target listening on {target_addr} mode={initial_mode}")
            )
        else:
            log_lines.append(
                ("INFO", f"demo target not listening on {target_addr} mode={initial_mode}")
            )
        for level, message in log_lines:
            self._log(level, message)

    def request_stop(self):
        """Помечает остановку; True — если этот вызов инициировал её первым."""
        with self._cond:
            if self._stopping or self._stopped_flag:
                return False
            self._stopping = True
            self._stop_requested = True
            self._cond.notify_all()
            return True

    def _finish_stop(self):
        with self._finish_lock:
            self._log("INFO", "stop requested")
            with self._cond:
                self._stop_requested = True
                self._cond.notify_all()
                phase_thread = self._phase_thread
            if phase_thread is not None and phase_thread.is_alive():
                phase_thread.join(timeout=1.0)
            with self._cond:
                self._stop_target_locked()
                self._target_server = None
                self._target_thread = None
                control_server = self._control_server
                control_thread = self._control_thread
                self._control_server = None
                self._control_thread = None
            if control_server is not None:
                control_server.shutdown()
                control_server.server_close()
            if control_thread is not None and control_thread.is_alive():
                control_thread.join(timeout=1.0)
            self._log("INFO", "demo stand stopped")
            with self._cond:
                self._stopped_flag = True
            self._stopped_event.set()

    def stop(self, timeout=2.0):
        """Остановить стенд (идемпотентно, повторный вызов безопасен)."""
        if self.request_stop():
            self._finish_stop()
        else:
            self._stopped_event.wait(timeout)
        return None

    # --- переключение режима ---
    def apply_mode_update(self, payload):
        if not isinstance(payload, dict):
            raise _ApiError(
                400, "validation_error", "Тело запроса должно быть JSON-объектом"
            )
        if "mode" not in payload:
            raise _ApiError(
                400, "validation_error", "Поле mode: обязательное поле", field="mode"
            )
        mode = payload["mode"]
        if not isinstance(mode, str) or mode not in VALID_MODES:
            raise _ApiError(
                400,
                "validation_error",
                "Поле mode: недопустимый режим",
                field="mode",
            )

        def api_int(key, low, high, message):
            value = payload[key]
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not (low <= value <= high)
            ):
                raise _ApiError(400, "validation_error", message, field=key)
            return value

        def api_number(key, low, high, message):
            value = payload[key]
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or not (low <= float(value) <= high)
            ):
                raise _ApiError(400, "validation_error", message, field=key)
            return float(value)

        with self._cond:
            if self._stopping:
                raise _ApiError(503, "service_unavailable", "Стенд останавливается")
            new_delay_ms = self._delay_ms
            new_error_code = self._error_code
            new_content = self._content
            new_fail_s = self._alternating_fail_s
            new_ok_s = self._alternating_ok_s
            if "delay_ms" in payload:
                new_delay_ms = api_int(
                    "delay_ms",
                    1,
                    600000,
                    "Поле delay_ms: значение должно быть целым числом в диапазоне 1..600000",
                )
            if "error_code" in payload:
                new_error_code = api_int(
                    "error_code",
                    500,
                    599,
                    "Поле error_code: значение должно быть целым числом в диапазоне 500..599",
                )
            if "content" in payload:
                value = payload["content"]
                if not isinstance(value, str) or len(value) > 2000:
                    raise _ApiError(
                        400,
                        "validation_error",
                        "Поле content: значение должно быть строкой длиной 0..2000 символов",
                        field="content",
                    )
                new_content = value
            if "alternating_fail_s" in payload:
                new_fail_s = api_number(
                    "alternating_fail_s",
                    0.05,
                    3600.0,
                    "Поле alternating_fail_s: значение должно быть числом в диапазоне 0.05..3600",
                )
            if "alternating_ok_s" in payload:
                new_ok_s = api_number(
                    "alternating_ok_s",
                    0.05,
                    3600.0,
                    "Поле alternating_ok_s: значение должно быть числом в диапазоне 0.05..3600",
                )

            # Все поля проверены; применяем изменения атомарно.
            if mode in ("normal", "delay", "error"):
                if self._target_server is None:
                    try:
                        target_server, target_thread = self._create_target_server_locked()
                    except OSError:
                        display_port = self._target_port or self._requested_port
                        raise _ApiError(
                            409,
                            "port_in_use",
                            f"Не удалось занять целевой порт {display_port}",
                        ) from None
                    self._target_server = target_server
                    self._target_thread = target_thread
                self._mode = mode
                self._delay_ms = new_delay_ms
                self._error_code = new_error_code
                self._content = new_content
                self._alternating_fail_s = new_fail_s
                self._alternating_ok_s = new_ok_s
                self._phase = None
                self._phase_deadline = None
            elif mode == "down":
                if self._target_server is not None:
                    self._stop_target_locked()
                self._mode = "down"
                self._delay_ms = new_delay_ms
                self._error_code = new_error_code
                self._content = new_content
                self._alternating_fail_s = new_fail_s
                self._alternating_ok_s = new_ok_s
                self._phase = None
                self._phase_deadline = None
            else:  # alternating
                if self._target_server is not None:
                    self._stop_target_locked()
                self._mode = "alternating"
                self._delay_ms = new_delay_ms
                self._error_code = new_error_code
                self._content = new_content
                self._alternating_fail_s = new_fail_s
                self._alternating_ok_s = new_ok_s
                self._phase = "down"
                self._phase_deadline = time.monotonic() + new_fail_s
            self._cond.notify_all()
            status_payload = self._status_locked()
            detail = ""
            if mode == "delay":
                detail = f" (delay_ms={new_delay_ms})"
            elif mode == "error":
                detail = f" (error_code={new_error_code})"
            elif mode == "alternating":
                detail = f" (fail_s={new_fail_s}, ok_s={new_ok_s})"
            log_message = f"mode changed to {mode}{detail}"
        self._log("INFO", log_message)
        return status_payload

    # --- поток фаз режима alternating ---
    def _phase_loop(self):
        while True:
            with self._cond:
                if self._stop_requested:
                    return
                if self._mode != "alternating":
                    self._cond.wait()
                    continue
                deadline = self._phase_deadline
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining > 0:
                        self._cond.wait(remaining)
                        continue
                if self._phase == "down":
                    try:
                        target_server, target_thread = self._create_target_server_locked()
                    except OSError as exc:
                        self._log(
                            "ERROR",
                            "demo alternating could not open target port "
                            f"{self._target_port}: {type(exc).__name__} "
                            f"(code {_os_error_code(exc)})",
                        )
                        self._phase = "down"
                        self._phase_deadline = time.monotonic() + 0.05
                        continue
                    self._target_server = target_server
                    self._target_thread = target_thread
                    self._phase = "ok"
                    self._phase_deadline = time.monotonic() + self._alternating_ok_s
                    self._log(
                        "INFO",
                        "demo alternating phase ok: target listening on "
                        + _format_host_port(self._target_host, self._target_port),
                    )
                else:
                    self._stop_target_locked()
                    self._phase = "down"
                    self._phase_deadline = time.monotonic() + self._alternating_fail_s
                    self._log(
                        "INFO", "demo alternating phase down: target listening stopped"
                    )


# ---------------------------------------------------------------------------
# Командная строка
# ---------------------------------------------------------------------------

def _build_parser():
    parser = argparse.ArgumentParser(
        prog="demo/target_app.py",
        description="Controllable demo stand (target HTTP server + local control API).",
    )
    parser.add_argument("--config", metavar="PATH", default=None)
    parser.add_argument("--host", metavar="HOST", default=None)
    parser.add_argument("--port", metavar="N", type=int, default=None)
    parser.add_argument("--control-port", metavar="N", type=int, default=None, dest="control_port")
    parser.add_argument("--mode", metavar="MODE", default=None)
    parser.add_argument("--delay-ms", metavar="N", type=int, default=None, dest="delay_ms")
    parser.add_argument("--error-code", metavar="N", type=int, default=None, dest="error_code")
    parser.add_argument("--content", metavar="TEXT", default=None)
    parser.add_argument(
        "--alternating-fail-s", metavar="X", type=float, default=None, dest="alternating_fail_s"
    )
    parser.add_argument(
        "--alternating-ok-s", metavar="X", type=float, default=None, dest="alternating_ok_s"
    )
    return parser


def _resolve_settings(args):
    settings = dict(DEFAULT_DEMO)
    if args.config is not None:
        demo_overrides = _load_demo_config(args.config)
        config_settings = dict(DEFAULT_DEMO)
        config_settings.update(demo_overrides)
        # В файле настроек порты 0 недопустимы (docs/config.md, раздел 8).
        settings = _validate_settings(config_settings, allow_zero_ports=False)
    overrides = {
        "bind_host": args.host,
        "port": args.port,
        "control_port": args.control_port,
        "initial_mode": args.mode,
        "delay_ms": args.delay_ms,
        "error_code": args.error_code,
        "content": args.content,
        "alternating_fail_s": args.alternating_fail_s,
        "alternating_ok_s": args.alternating_ok_s,
    }
    for key, value in overrides.items():
        if value is not None:
            settings[key] = value
    return _validate_settings(settings, allow_zero_ports=True)


def main(argv=None):
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        return code if isinstance(code, int) else 2
    try:
        settings = _resolve_settings(args)
    except StandConfigError as exc:
        print(f"ERROR {exc}", file=sys.stderr, flush=True)
        return 2
    stand = DemoStand(
        host=settings["bind_host"],
        port=settings["port"],
        control_port=settings["control_port"],
        initial_mode=settings["initial_mode"],
        delay_ms=settings["delay_ms"],
        error_code=settings["error_code"],
        content=settings["content"],
        alternating_fail_s=settings["alternating_fail_s"],
        alternating_ok_s=settings["alternating_ok_s"],
    )
    try:
        stand.start()
    except OSError as exc:
        print(
            "ERROR demo stand failed to start: "
            f"{type(exc).__name__} (code {_os_error_code(exc)})",
            file=sys.stderr,
            flush=True,
        )
        return 1
    try:
        while not stand.wait_stopped(0.2):
            pass
    except KeyboardInterrupt:
        stand.stop(timeout=1.0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
