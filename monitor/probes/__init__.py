# -*- coding: utf-8 -*-
"""Реестр проверок и выполнение полного прогона цели (FR-13, FR-14)."""
from __future__ import annotations

from typing import Callable

from ..models import (
    CANONICAL_KINDS,
    Clock,
    ProbeKind,
    ProbeResult,
    RunResult,
    Target,
    format_utc,
)
from .dns import probe_dns
from .http import probe_http
from .icmp import PingParseResult, parse_ping_output, probe_icmp
from .tcp import probe_tcp

ProbeFunc = Callable[[Target, Clock], ProbeResult]

PROBES: dict[str, ProbeFunc] = {
    "dns": probe_dns,
    "icmp": probe_icmp,
    "tcp": probe_tcp,
    "http": probe_http,
}


def run_run(target: Target, clock: Clock) -> RunResult:
    """Выполняет проверки цели последовательно в каноническом порядке."""
    t0 = clock.monotonic()
    started_at = format_utc(clock.now())
    results: list[ProbeResult] = []
    enabled = set(target.checks)
    kinds = [kind for kind in CANONICAL_KINDS if kind in enabled]

    for kind in kinds:
        probe = PROBES[kind]
        probe_t0 = clock.monotonic()
        try:
            result = probe(target, clock)
        except Exception as exc:  # непредвиденное исключение внутри проверки
            checked_at = format_utc(clock.now())
            elapsed = max(0.0, (clock.monotonic() - probe_t0) * 1000.0)
            result = ProbeResult(
                target_id=target.id,
                kind=kind,
                checked_at=checked_at,
                status="error",
                response_time_ms=elapsed,
                details=f"probe crashed: {type(exc).__name__}: {exc}",
                meta={},
            )
        results.append(result)

    duration_ms = max(0.0, (clock.monotonic() - t0) * 1000.0)
    success = bool(results) and all(r.status == "success" for r in results)
    failure_kind: ProbeKind | None = None
    failure_status = None
    for result in results:
        if result.status != "success":
            failure_kind = result.kind
            failure_status = result.status
            break

    return RunResult(
        run_id=0,
        target_id=target.id,
        started_at=started_at,
        duration_ms=duration_ms,
        success=success,
        results=tuple(results),
        failure_kind=failure_kind,
        failure_status=failure_status,
        incident_event=None,
    )


__all__ = [
    "PROBES",
    "PingParseResult",
    "parse_ping_output",
    "probe_dns",
    "probe_http",
    "probe_icmp",
    "probe_tcp",
    "run_run",
]
