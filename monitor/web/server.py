# -*- coding: utf-8 -*-
"""HTTP-сервер веб-части (ThreadingHTTPServer) и раздача статики.

Сервер слушает адрес и порт из конфигурации (по умолчанию 127.0.0.1:8080),
добавляет обязательные заголовки безопасности на каждый ответ и не раскрывает
версию Python в заголовке Server.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from typing import Any

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import api, auth, pages
from .router import ApiError, MethodNotAllowed, PageError, PathNotFound, Response, Router

logger = logging.getLogger(__name__)

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

_STATIC_TYPES: dict[str, str] = {
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


# ---------------------------------------------------------------------------
# Раздача статических файлов
# ---------------------------------------------------------------------------
def _is_safe_static_path(raw_relative: str) -> bool:
    """Проверяет относительный путь статики до обращения к файловой системе."""
    if not raw_relative or len(raw_relative) > 512:
        return False
    if "%" in raw_relative or "\\" in raw_relative or "\x00" in raw_relative:
        return False
    if ":" in raw_relative or raw_relative.startswith("/") or raw_relative.endswith("/"):
        return False
    segments = raw_relative.split("/")
    for segment in segments:
        if segment in ("", ".", "..") or segment.startswith("."):
            return False
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in segment):
            return False
    return True


def _static_not_found() -> PageError:
    return PageError(
        404,
        "Страница не найдена",
        "Запрошенный файл не существует.",
        link="/summary",
        link_text="К сводке",
    )


def serve_static(ctx: Any, params: dict[str, str]) -> Response:
    raw_relative = params.get("path", "")
    if not _is_safe_static_path(raw_relative):
        raise _static_not_found()
    segments = raw_relative.split("/")
    extension = os.path.splitext(segments[-1])[1].lower()
    if extension not in _STATIC_TYPES:
        raise _static_not_found()
    static_root = os.path.realpath(STATIC_DIR)
    candidate = os.path.realpath(os.path.join(static_root, *segments))
    try:
        common = os.path.commonpath([static_root, candidate])
    except ValueError:
        raise _static_not_found() from None
    if common != static_root or not os.path.isfile(candidate):
        raise _static_not_found()
    try:
        with open(candidate, "rb") as handle:
            data = handle.read()
    except OSError:
        raise _static_not_found() from None
    return Response(
        status=200,
        body=data,
        content_type=_STATIC_TYPES[extension],
        cache_control="no-cache",
    )


# ---------------------------------------------------------------------------
# Контекст запроса
# ---------------------------------------------------------------------------
class _App:
    """Общие объекты приложения внутри запущенного сервера."""

    def __init__(self, service: Any, config: Any, router: Router, limiter: auth.LoginAttemptLimiter) -> None:
        self.service = service
        self.config = config
        self.router = router
        self.limiter = limiter


class RequestContext:
    """Данные одного HTTP-запроса для обработчиков."""

    def __init__(
        self,
        handler: "_MonitorHandler",
        app: _App,
        method: str,
        path: str,
        query_string: str,
    ) -> None:
        self.handler = handler
        self.app = app
        self.service = app.service
        self.config = app.config
        self.limiter = app.limiter
        self.method = method
        self.path = path
        self.query_string = query_string
        self.headers = handler.headers
        self.client_ip = handler.client_address[0] if handler.client_address else ""
        self._body: bytes | None = None

    def header(self, name: str, default: str | None = None) -> str | None:
        value = self.headers.get(name)
        return value if value is not None else default

    def read_body(self) -> bytes:
        """Читает тело с ограничением размера; больше лимита — 413 без остатка."""
        if self._body is not None:
            return self._body
        transfer_encoding = self.header("Transfer-Encoding")
        if transfer_encoding and transfer_encoding.strip().lower() not in ("", "identity"):
            self.handler.close_connection = True
            raise ApiError(400, "validation_error", "Некорректный заголовок тела запроса")
        raw_length = self.header("Content-Length")
        if raw_length is None:
            self._body = b""
            return self._body
        text = str(raw_length).strip()
        if not text or not text.isdigit():
            self.handler.close_connection = True
            raise ApiError(400, "validation_error", "Некорректный заголовок Content-Length")
        length = int(text)
        max_body = int(getattr(self.config.server, "max_body_bytes", 65536))
        if length > max_body:
            self.handler.close_connection = True
            raise ApiError(413, "payload_too_large", "Тело запроса слишком велико")
        if length == 0:
            self._body = b""
            return self._body
        chunks: list[bytes] = []
        remaining = length
        try:
            while remaining > 0:
                chunk = self.handler.rfile.read(remaining)
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
        except OSError:
            self.handler.close_connection = True
            raise ApiError(400, "validation_error", "Не удалось прочитать тело запроса") from None
        if remaining != 0:
            self.handler.close_connection = True
            raise ApiError(400, "validation_error", "Некорректный размер тела запроса")
        self._body = b"".join(chunks)
        return self._body


# ---------------------------------------------------------------------------
# HTTP-обработчик и сервер
# ---------------------------------------------------------------------------
class _MonitorHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    block_on_close = False

    app: _App


class _MonitorHandler(BaseHTTPRequestHandler):
    server_version = "MonitorWeb"
    sys_version = ""
    protocol_version = "HTTP/1.0"

    def version_string(self) -> str:
        return "MonitorWeb"

    def log_request(self, code: Any = "-", size: Any = "-") -> None:
        # Подробная строка запроса пишется в _dispatch без параметров запроса.
        return

    def log_message(self, format: str, *args: Any) -> None:
        logger.debug("HTTP: %s", format % args)

    def __getattr__(self, name: str) -> Any:
        # Любой метод HTTP (включая OPTIONS/PATCH и неизвестные) попадает в
        # маршрутизацию, где известный путь даёт 405 с Allow, а не 501.
        if name.startswith("do_"):
            return self._dispatch
        raise AttributeError(name)

    @staticmethod
    def _is_api_path(path: str) -> bool:
        return path == "/api" or path.startswith("/api/")

    @staticmethod
    def _split_target(target: str | None) -> tuple[str, str]:
        raw = target or "/"
        if raw.startswith("http://") or raw.startswith("https://"):
            from urllib.parse import urlsplit

            try:
                parts = urlsplit(raw)
            except ValueError:
                return "/", ""
            return parts.path or "/", parts.query
        if "?" in raw:
            path, query = raw.split("?", 1)
        else:
            path, query = raw, ""
        if not path.startswith("/"):
            path = "/" + path
        return path, query

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        """Замена стандартной HTML-ошибки без раскрытия версии Python."""
        self.close_connection = True
        try:
            status = int(code)
        except (TypeError, ValueError):
            status = 400
        if status >= 500:
            payload = api.error_payload("internal_error", "Внутренняя ошибка сервера")
        else:
            payload = api.error_payload("validation_error", "Некорректный HTTP-запрос")
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            for name, value in auth.SECURITY_HEADERS:
                self.send_header(name, value)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if getattr(self, "command", None) != "HEAD":
                self.wfile.write(body)
        except OSError:
            pass

    def _dispatch(self) -> None:
        app: _App = self.server.app
        raw_path, query_string = self._split_target(getattr(self, "path", "/"))
        method = str(getattr(self, "command", "GET") or "GET").upper()
        response: Response | None = None
        try:
            ctx = RequestContext(self, app, method, raw_path, query_string)
            try:
                route_handler, params = app.router.resolve(method, raw_path)
            except PathNotFound:
                if self._is_api_path(raw_path):
                    response = api.not_found_response()
                else:
                    response = pages.page_error_response(
                        PageError(
                            404,
                            "Страница не найдена",
                            "Запрошенная страница не существует.",
                            link="/summary",
                            link_text="К сводке",
                        )
                    )
            except MethodNotAllowed as exc:
                allow_header = [("Allow", ", ".join(exc.allowed))]
                if self._is_api_path(raw_path):
                    response = api.method_not_allowed_response(exc.allowed)
                else:
                    response = pages.page_error_response(
                        PageError(
                            405,
                            "Метод не поддерживается",
                            "Этот метод нельзя применить к указанному адресу.",
                            headers=allow_header,
                            link="/summary",
                            link_text="К сводке",
                        )
                    )
            else:
                response = route_handler(ctx, params)
                if not isinstance(response, Response):
                    logger.error(
                        "Route handler for %s %s returned unexpected %r",
                        method,
                        raw_path,
                        type(response).__name__,
                    )
                    response = (
                        api.internal_error_response()
                        if self._is_api_path(raw_path)
                        else pages.internal_error_page()
                    )
        except ApiError as exc:
            response = api.api_error_response(exc)
        except PageError as exc:
            response = pages.page_error_response(exc)
        except Exception:
            logger.exception("Unhandled error while processing %s %s", method, raw_path)
            if self._is_api_path(raw_path):
                response = api.internal_error_response()
            else:
                response = pages.internal_error_page()
        if response is None:
            response = api.internal_error_response()
        self._write_response(method, raw_path, response)

    def _write_response(self, method: str, raw_path: str, response: Response) -> None:
        body = response.body or b""
        try:
            self.send_response(int(response.status))
            if response.status != 204 and response.content_type:
                self.send_header("Content-Type", response.content_type)
            for name, value in response.headers:
                self.send_header(name, value)
            for name, value in auth.SECURITY_HEADERS:
                self.send_header(name, value)
            self.send_header("Cache-Control", response.cache_control or "no-store")
            if response.status != 204:
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if method != "HEAD" and response.status != 204 and body:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
            return
        except OSError:
            self.close_connection = True
            return
        logger.debug("%s %s -> %s", method, raw_path, response.status)


class WebServer:
    """Веб-сервер: запуск в отдельном потоке, остановка, фактические host/port."""

    def __init__(
        self,
        service: Any,
        config: Any,
        host: str | None = None,
        port: int | None = None,
    ) -> None:
        self._service = service
        self._config = config
        server_cfg = getattr(config, "server", None)
        self._requested_host = (
            host
            if host is not None
            else str(getattr(server_cfg, "bind_host", "127.0.0.1"))
        )
        self._requested_port = int(
            port if port is not None else getattr(server_cfg, "port", 8080)
        )
        self._host = self._requested_host
        self._port = self._requested_port
        self._httpd: _MonitorHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._limiter = auth.LoginAttemptLimiter(
            int(getattr(server_cfg, "login_max_attempts", 5)),
            float(getattr(server_cfg, "login_window_s", 300.0)),
        )

    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int:
        return self._port

    @property
    def base_url(self) -> str:
        host = self._host
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return f"http://{host}:{self._port}"

    @property
    def running(self) -> bool:
        return self._httpd is not None

    def start(self) -> None:
        with self._lock:
            if self._httpd is not None:
                return
            router = Router()
            api.register_routes(router)
            pages.register_routes(router)
            router.add("GET", "/static/{path:.*}", serve_static)
            router.add("HEAD", "/static/{path:.*}", serve_static)
            app = _App(
                service=self._service,
                config=self._config,
                router=router,
                limiter=self._limiter,
            )
            try:
                httpd = _MonitorHTTPServer(
                    (self._requested_host, self._requested_port), _MonitorHandler
                )
            except OSError:
                logger.error(
                    "Failed to bind web server on %s:%s",
                    self._requested_host,
                    self._requested_port,
                )
                raise
            httpd.app = app
            actual_host, actual_port = httpd.server_address[0], httpd.server_address[1]
            self._host = str(actual_host)
            self._port = int(actual_port)
            thread = threading.Thread(
                target=httpd.serve_forever,
                kwargs={"poll_interval": 0.1},
                name="monitor-web",
                daemon=True,
            )
            self._httpd = httpd
            self._thread = thread
            thread.start()
        logger.info("Web server started on http://%s:%s", self._host, self._port)

    def stop(self, timeout: float = 5.0) -> None:
        with self._lock:
            httpd = self._httpd
            thread = self._thread
            self._httpd = None
            self._thread = None
        if httpd is None:
            return
        try:
            httpd.shutdown()
        except Exception:
            pass
        try:
            httpd.server_close()
        except Exception:
            pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=max(0.0, float(timeout)))
        logger.info("Web server stopped")


def launch_web_server(
    service: Any,
    config: Any,
    *,
    host: str | None = None,
    port: int | None = None,
) -> WebServer:
    """Настраивает журналирование и запускает веб-сервер (для CLI и скриптов)."""
    try:
        from monitor.config import configure_logging  # ленивый импорт модуля ядра
    except ImportError:
        logger.warning("monitor.config.configure_logging is unavailable; logging is not configured")
    else:
        configure_logging(config)
    server = WebServer(service, config, host=host, port=port)
    server.start()
    return server
