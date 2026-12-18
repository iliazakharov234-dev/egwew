# -*- coding: utf-8 -*-
"""HTTP(S)-проверка цели (FR-10, FR-11, FR-12)."""
from __future__ import annotations

import http.client
import logging
import socket
import ssl
from typing import Any
from urllib.parse import urlsplit

from ..models import Clock, ProbeResult, Target, format_utc
from ._common import elapsed_ms

logger = logging.getLogger(__name__)

MAX_BODY_BYTES = 65536
USER_AGENT = "Monitor/1.0"


def build_http_url(target: Target) -> str:
    """Строит URL проверки из адреса и порта цели."""
    address = (target.address or "").strip()
    lower = address.lower()
    if lower.startswith("http://") or lower.startswith("https://"):
        parts = urlsplit(address)
        scheme = parts.scheme.lower()
        host = parts.hostname or ""
        if not host:
            raise ValueError("URL does not contain a host")
        host_fmt = f"[{host}]" if ":" in host else host
        try:
            explicit_port = parts.port
        except ValueError as exc:
            raise ValueError(f"invalid port in URL: {exc}") from exc
        port = explicit_port if explicit_port is not None else int(target.port)
        path = parts.path or "/"
        if parts.query:
            path = f"{path}?{parts.query}"
        return f"{scheme}://{host_fmt}:{port}{path}"
    host = address
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    host_fmt = f"[{host}]" if ":" in host else host
    return f"http://{host_fmt}:{int(target.port)}/"


def _decode_body(body: bytes, content_type_header: str | None) -> str:
    charset = None
    if content_type_header:
        # Быстрый разбор параметра charset без email-заголовков.
        for part in content_type_header.split(";")[1:]:
            part = part.strip()
            if part.lower().startswith("charset="):
                charset = part.split("=", 1)[1].strip().strip('"').strip("'")
                break
    if charset:
        try:
            return body.decode(charset, errors="replace")
        except LookupError:
            pass
    return body.decode("utf-8", errors="replace")


def probe_http(target: Target, clock: Clock) -> ProbeResult:
    """Выполняет GET-запрос с ограничением таймаута и размера тела."""
    t0 = clock.monotonic()
    meta: dict[str, Any] = {
        "http_status": None,
        "url": "",
        "content_ok": None,
        "tls_error": None,
    }

    try:
        url = build_http_url(target)
    except ValueError as exc:
        return ProbeResult(
            target_id=target.id,
            kind="http",
            checked_at=format_utc(clock.now()),
            status="error",
            response_time_ms=elapsed_ms(clock, t0),
            details=f"Invalid HTTP URL: {exc}",
            meta=meta,
        )
    meta["url"] = url
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = parts.hostname or ""
    try:
        port = parts.port or (443 if scheme == "https" else 80)
    except ValueError:
        port = int(target.port)
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"

    conn: http.client.HTTPConnection | None = None
    try:
        timeout = target.timeout_s
        if scheme == "https":
            context = ssl.create_default_context()
            context.check_hostname = True
            context.verify_mode = ssl.CERT_REQUIRED
            conn = http.client.HTTPSConnection(
                host, port, timeout=timeout, context=context
            )
        else:
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
        conn.request(
            "GET",
            path,
            headers={"User-Agent": USER_AGENT, "Connection": "close", "Accept": "*/*"},
        )
        response = conn.getresponse()
        status_code = int(response.status)
        body = response.read(MAX_BODY_BYTES)[:MAX_BODY_BYTES]
        content_type = response.getheader("Content-Type")
        response_ms = elapsed_ms(clock, t0)
        meta["http_status"] = status_code

        if 200 <= status_code <= 399:
            expected = target.expected_substring
            forbidden = target.forbidden_substring
            content_checked = expected is not None or forbidden is not None
            content_ok: bool | None
            if content_checked:
                text = _decode_body(body, content_type)
                problem = ""
                if expected is not None and expected not in text:
                    problem = "expected substring not found"
                elif forbidden is not None and forbidden in text:
                    problem = "forbidden substring found"
                if problem:
                    meta["content_ok"] = False
                    return ProbeResult(
                        target_id=target.id,
                        kind="http",
                        checked_at=format_utc(clock.now()),
                        status="content_mismatch",
                        response_time_ms=response_ms,
                        details=f"HTTP {status_code}, content mismatch: {problem}",
                        meta=meta,
                    )
                content_ok = True
            else:
                content_ok = None
            meta["content_ok"] = content_ok
            return ProbeResult(
                target_id=target.id,
                kind="http",
                checked_at=format_utc(clock.now()),
                status="success",
                response_time_ms=response_ms,
                details=f"HTTP {status_code}, content OK"
                if content_ok
                else f"HTTP {status_code}",
                meta=meta,
            )

        meta["content_ok"] = None
        return ProbeResult(
            target_id=target.id,
            kind="http",
            checked_at=format_utc(clock.now()),
            status="http_error",
            response_time_ms=response_ms,
            details=f"HTTP status {status_code}",
            meta=meta,
        )
    except ssl.SSLCertVerificationError as exc:
        err_text = str(exc)
        meta["tls_error"] = err_text
        return ProbeResult(
            target_id=target.id,
            kind="http",
            checked_at=format_utc(clock.now()),
            status="error",
            response_time_ms=elapsed_ms(clock, t0),
            details=f"TLS certificate verification failed: {err_text}",
            meta=meta,
        )
    except ssl.SSLError as exc:
        err_text = str(exc)
        meta["tls_error"] = err_text
        return ProbeResult(
            target_id=target.id,
            kind="http",
            checked_at=format_utc(clock.now()),
            status="error",
            response_time_ms=elapsed_ms(clock, t0),
            details=f"TLS error: {err_text}",
            meta=meta,
        )
    except (socket.timeout, TimeoutError):
        return ProbeResult(
            target_id=target.id,
            kind="http",
            checked_at=format_utc(clock.now()),
            status="timeout",
            response_time_ms=elapsed_ms(clock, t0),
            details=f"HTTP request timed out after {target.timeout_s} s",
            meta=meta,
        )
    except ConnectionRefusedError:
        return ProbeResult(
            target_id=target.id,
            kind="http",
            checked_at=format_utc(clock.now()),
            status="refused",
            response_time_ms=elapsed_ms(clock, t0),
            details=f"Connection refused: {host}:{port}",
            meta=meta,
        )
    except socket.gaierror as exc:
        return ProbeResult(
            target_id=target.id,
            kind="http",
            checked_at=format_utc(clock.now()),
            status="dns_error",
            response_time_ms=elapsed_ms(clock, t0),
            details=f"DNS resolution failed for {host}: {exc}",
            meta=meta,
        )
    except Exception as exc:
        # http.client.HTTPException, OSError (включая таймауты сокета) и прочие.
        if isinstance(exc, (socket.timeout, TimeoutError)):
            status = "timeout"
            details = f"HTTP request timed out after {target.timeout_s} s"
        else:
            status = "error"
            details = f"HTTP request failed: {type(exc).__name__}: {exc}"
        return ProbeResult(
            target_id=target.id,
            kind="http",
            checked_at=format_utc(clock.now()),
            status=status,
            response_time_ms=elapsed_ms(clock, t0),
            details=details,
            meta=meta,
        )
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
