# -*- coding: utf-8 -*-
"""TCP-проверка цели (FR-09)."""
from __future__ import annotations

import logging
import socket

from ..models import Clock, ProbeResult, Target, format_utc
from ._common import CallTimeout, elapsed_ms, safe_peer, target_host

logger = logging.getLogger(__name__)


def probe_tcp(target: Target, clock: Clock) -> ProbeResult:
    """Устанавливает TCP-соединение с (host, port) и сразу закрывает его."""
    t0 = clock.monotonic()
    host = target_host(target)
    port = target.port
    meta: dict[str, str] = {"peer": ""}

    if not host:
        return ProbeResult(
            target_id=target.id,
            kind="tcp",
            checked_at=format_utc(clock.now()),
            status="error",
            response_time_ms=elapsed_ms(clock, t0),
            details="Empty host for TCP check",
            meta=meta,
        )

    sock: socket.socket | None = None
    try:
        sock = socket.create_connection((host, port), timeout=target.timeout_s)
        peer = safe_peer(sock) or f"{host}:{port}"
        response_ms = elapsed_ms(clock, t0)
        return ProbeResult(
            target_id=target.id,
            kind="tcp",
            checked_at=format_utc(clock.now()),
            status="success",
            response_time_ms=response_ms,
            details=f"TCP connection to {peer} succeeded",
            meta={"peer": peer},
        )
    except (socket.timeout, TimeoutError, CallTimeout):
        return ProbeResult(
            target_id=target.id,
            kind="tcp",
            checked_at=format_utc(clock.now()),
            status="timeout",
            response_time_ms=elapsed_ms(clock, t0),
            details=f"TCP connection to {host}:{port} timed out after {target.timeout_s} s",
            meta=meta,
        )
    except ConnectionRefusedError:
        return ProbeResult(
            target_id=target.id,
            kind="tcp",
            checked_at=format_utc(clock.now()),
            status="refused",
            response_time_ms=elapsed_ms(clock, t0),
            details=f"TCP connection to {host}:{port} refused",
            meta=meta,
        )
    except socket.gaierror as exc:
        return ProbeResult(
            target_id=target.id,
            kind="tcp",
            checked_at=format_utc(clock.now()),
            status="dns_error",
            response_time_ms=elapsed_ms(clock, t0),
            details=f"DNS resolution failed for {host}: {exc}",
            meta=meta,
        )
    except OSError as exc:
        # В Windows таймаут сокета может прийти как OSError с кодом WSAETIMEDOUT.
        if isinstance(exc, TimeoutError) or getattr(exc, "winerror", None) == 10060:
            return ProbeResult(
                target_id=target.id,
                kind="tcp",
                checked_at=format_utc(clock.now()),
                status="timeout",
                response_time_ms=elapsed_ms(clock, t0),
                details=f"TCP connection to {host}:{port} timed out after {target.timeout_s} s",
                meta=meta,
            )
        return ProbeResult(
            target_id=target.id,
            kind="tcp",
            checked_at=format_utc(clock.now()),
            status="error",
            response_time_ms=elapsed_ms(clock, t0),
            details=f"TCP connection to {host}:{port} failed: {type(exc).__name__}: {exc}",
            meta=meta,
        )
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
