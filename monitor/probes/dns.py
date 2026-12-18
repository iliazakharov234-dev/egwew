# -*- coding: utf-8 -*-
"""DNS-проверка цели (FR-07)."""
from __future__ import annotations

import ipaddress
import logging
import socket
import time
from typing import Any

from ..models import Clock, ProbeResult, Target, format_utc
from ._common import CallTimeout, call_with_timeout, target_host

logger = logging.getLogger(__name__)


def probe_dns(target: Target, clock: Clock) -> ProbeResult:
    """Разрешает имя цели в IP-адрес с ограничением таймаута цели."""
    t0 = clock.monotonic()
    host = target_host(target)
    checked_at = format_utc(clock.now())
    meta: dict[str, Any] = {"ip": None, "addresses": []}

    if not host:
        return ProbeResult(
            target_id=target.id,
            kind="dns",
            checked_at=checked_at,
            status="dns_error",
            response_time_ms=max(0.0, (clock.monotonic() - t0) * 1000.0),
            details="Empty host name",
            meta=meta,
        )

    # IP-литерал не требует разрешения имени.
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        ip_text = str(literal)
        meta = {"ip": ip_text, "addresses": [ip_text]}
        return ProbeResult(
            target_id=target.id,
            kind="dns",
            checked_at=format_utc(clock.now()),
            status="success",
            response_time_ms=max(0.0, (clock.monotonic() - t0) * 1000.0),
            details=f"IP literal {ip_text}",
            meta=meta,
        )

    timeout_s = target.timeout_s
    try:
        infos = call_with_timeout(
            lambda: socket.getaddrinfo(host, target.port, type=socket.SOCK_STREAM),
            timeout_s,
        )
    except CallTimeout:
        meta = {"ip": None, "addresses": []}
        return ProbeResult(
            target_id=target.id,
            kind="dns",
            checked_at=format_utc(clock.now()),
            status="dns_error",
            response_time_ms=max(0.0, (clock.monotonic() - t0) * 1000.0),
            details="DNS resolution timed out",
            meta=meta,
        )
    except (socket.gaierror, OSError) as exc:
        meta = {"ip": None, "addresses": []}
        return ProbeResult(
            target_id=target.id,
            kind="dns",
            checked_at=format_utc(clock.now()),
            status="dns_error",
            response_time_ms=max(0.0, (clock.monotonic() - t0) * 1000.0),
            details=f"DNS resolution failed: {exc}",
            meta=meta,
        )
    except Exception as exc:  # непредвиденная ошибка разрешения
        meta = {"ip": None, "addresses": []}
        return ProbeResult(
            target_id=target.id,
            kind="dns",
            checked_at=format_utc(clock.now()),
            status="dns_error",
            response_time_ms=max(0.0, (clock.monotonic() - t0) * 1000.0),
            details=f"DNS resolution failed: {type(exc).__name__}: {exc}",
            meta=meta,
        )

    addresses: list[str] = []
    for info in infos or []:
        try:
            addr = info[4][0]
        except (IndexError, TypeError):
            continue
        text = str(addr)
        if text and text not in addresses:
            addresses.append(text)

    elapsed = max(0.0, (clock.monotonic() - t0) * 1000.0)
    if not addresses:
        return ProbeResult(
            target_id=target.id,
            kind="dns",
            checked_at=format_utc(clock.now()),
            status="dns_error",
            response_time_ms=elapsed,
            details=f"DNS resolution returned no addresses for {host}",
            meta={"ip": None, "addresses": []},
        )
    first_ip = addresses[0]
    return ProbeResult(
        target_id=target.id,
        kind="dns",
        checked_at=format_utc(clock.now()),
        status="success",
        response_time_ms=elapsed,
        details=f"Resolved {host} to {first_ip}",
        meta={"ip": first_ip, "addresses": addresses},
    )
