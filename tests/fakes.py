# -*- coding: utf-8 -*-
"""Подменный сервис для тестов веб-части (только стандартная библиотека).

Реализует публичный фасад MonitorService из docs/architecture.md (раздел 8)
с данными в памяти и собственным совместимым набором типов: веб-тесты не
зависят от ядра и не открывают сетевых соединений наружу.
"""
from __future__ import annotations

import csv
import io
import math
import re
import secrets
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

# ---------------------------------------------------------------------------
# Совместимые типы и исключения (имена и поля как в architecture.md)
# ---------------------------------------------------------------------------
CANONICAL_KINDS = ("dns", "icmp", "tcp", "http")
BUCKET_SIZES = (60, 300, 900, 1800, 3600, 7200, 21600, 43200, 86400, 604800)

ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = "admin-pass-12345"
VIEWER_USERNAME = "viewer"
VIEWER_PASSWORD = "viewer-pass-12345"


class MonitorError(Exception):
    def __init__(self, message: str = "") -> None:
        self.message = str(message)
        super().__init__(self.message)


class ValidationError(MonitorError):
    def __init__(self, field: str | None = None, message: str | None = None) -> None:
        self.field = field
        self.message = str(message if message is not None else f"Поле {field}: неверное значение")
        super().__init__(self.message)


class NotFoundError(MonitorError):
    def __init__(self, resource: str = "resource", id: Any = None) -> None:
        self.resource = resource
        self.id = id
        super().__init__(f"Ресурс {resource} не найден")


class AuthenticationError(MonitorError):
    def __init__(self, message: str = "Неверный логин или пароль") -> None:
        super().__init__(message)


class ConflictError(MonitorError):
    def __init__(self, reason: str = "", message: str | None = None) -> None:
        self.reason = reason
        self.message = str(message if message is not None else reason)
        super().__init__(self.message)


@dataclass(frozen=True)
class Target:
    id: int
    name: str
    address: str
    port: int
    checks: tuple[str, ...]
    interval_s: float
    timeout_s: float
    failure_threshold: int
    recovery_threshold: int
    expected_substring: str | None
    forbidden_substring: str | None
    enabled: bool
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class FailureInfo:
    kind: str
    status: str


@dataclass(frozen=True)
class TargetStatus:
    target: Target
    state: str
    open_incident_id: int | None
    last_run_at: str | None
    last_run_success: bool | None
    last_response_ms: float | None
    last_failure: FailureInfo | None
    consecutive_successes: int
    consecutive_failures: int
    updated_at: str


@dataclass(frozen=True)
class ProbeResult:
    target_id: int
    kind: str
    checked_at: str
    status: str
    response_time_ms: float
    details: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RunResult:
    run_id: int
    target_id: int
    started_at: str
    duration_ms: float
    success: bool
    results: tuple[ProbeResult, ...]
    failure_kind: str | None
    failure_status: str | None
    incident_event: str | None = None


@dataclass(frozen=True)
class RunPage:
    items: tuple[RunResult, ...]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True)
class Incident:
    id: int
    target_id: int
    target_name: str
    opened_at: str
    closed_at: str | None
    is_open: bool
    duration_s: float | None
    reason_kind: str
    reason_status: str
    reason_details: str


@dataclass(frozen=True)
class IncidentPage:
    items: tuple[Incident, ...]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True)
class TimeInterval:
    from_utc: str
    to_utc: str


@dataclass(frozen=True)
class ResponseTimeStats:
    count: int
    min_ms: float | None
    avg_ms: float | None
    max_ms: float | None
    p95_ms: float | None


@dataclass(frozen=True)
class AvailabilityReport:
    target_id: int
    from_utc: str
    to_utc: str
    total_runs: int
    successful_runs: int
    failed_runs: int
    availability_pct: float | None
    no_data: bool
    no_data_intervals: tuple[TimeInterval, ...]
    response_time: ResponseTimeStats
    by_kind: dict[str, ResponseTimeStats]
    kind_used: str
    slo_target_pct: float
    meets_slo: bool


@dataclass(frozen=True)
class ChartPoint:
    bucket_start: str
    total_runs: int
    failed_runs: int
    avg_ms: float | None
    min_ms: float | None
    max_ms: float | None
    p95_ms: float | None


@dataclass(frozen=True)
class ChartSeries:
    target_id: int
    from_utc: str
    to_utc: str
    bucket_s: int
    points: tuple[ChartPoint, ...]


@dataclass(frozen=True)
class User:
    id: int
    username: str
    role: str
    created_at: str


@dataclass(frozen=True)
class Session:
    token: str
    user: User
    csrf_token: str
    created_at: str
    expires_at: str
    last_seen_at: str


# ---------------------------------------------------------------------------
# Конфигурация для тестов
# ---------------------------------------------------------------------------
def make_config(
    *,
    server: dict[str, Any] | None = None,
    monitoring: dict[str, Any] | None = None,
    reporting: dict[str, Any] | None = None,
    security: dict[str, Any] | None = None,
) -> SimpleNamespace:
    """Создаёт объект настроек с полями AppConfig (как минимум нужные вебу)."""
    server_values: dict[str, Any] = {
        "bind_host": "127.0.0.1",
        "port": 8080,
        "max_body_bytes": 65536,
        "session_ttl_s": 28800,
        "login_max_attempts": 5,
        "login_window_s": 300.0,
        "max_query_range_days": 366.0,
        "history_max_limit": 1000,
    }
    monitoring_values: dict[str, Any] = {
        "min_interval_s": 5.0,
        "default_interval_s": 30.0,
        "default_timeout_s": 5.0,
        "default_failure_threshold": 3,
        "default_recovery_threshold": 2,
    }
    reporting_values: dict[str, Any] = {
        "slo_target_pct": 99.0,
        "chart_max_points": 240,
    }
    security_values: dict[str, Any] = {
        "pbkdf2_iterations": 200000,
        "session_token_bytes": 32,
    }
    if server:
        server_values.update(server)
    if monitoring:
        monitoring_values.update(monitoring)
    if reporting:
        reporting_values.update(reporting)
    if security:
        security_values.update(security)
    return SimpleNamespace(
        server=SimpleNamespace(**server_values),
        monitoring=SimpleNamespace(**monitoring_values),
        reporting=SimpleNamespace(**reporting_values),
        security=SimpleNamespace(**security_values),
        logging=SimpleNamespace(
            level="INFO", file="", max_bytes=1048576, backup_count=5, console=False
        ),
        database=SimpleNamespace(path="", busy_timeout_ms=5000, retention_days=30),
    )


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------
def _now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(text: str, field: str = "time") -> datetime:
    if not isinstance(text, str):
        raise ValidationError(field, f"Поле {field}: ожидается UTC-строка")
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        raise ValidationError(field, f"Поле {field}: неверный формат UTC") from None


def _epoch_seconds(moment: datetime) -> int:
    return int(moment.timestamp())


def _format_ms(value: Any) -> str:
    number = float(value)
    text = f"{number:.3f}".rstrip("0").rstrip(".")
    return text or "0"


def _stats(values: list[float]) -> ResponseTimeStats:
    if not values:
        return ResponseTimeStats(0, None, None, None, None)
    ordered = sorted(float(value) for value in values)
    count = len(ordered)
    index = max(0, math.ceil(0.95 * count) - 1)
    return ResponseTimeStats(
        count=count,
        min_ms=round(ordered[0], 3),
        avg_ms=round(sum(ordered) / count, 3),
        max_ms=round(ordered[-1], 3),
        p95_ms=round(ordered[index], 3),
    )


_FAKE_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")


# ---------------------------------------------------------------------------
# Подменный сервис
# ---------------------------------------------------------------------------
class FakeService:
    """In-memory реализация публичного фасада MonitorService."""

    def __init__(self, config: Any = None, clock: Any = None) -> None:
        self._config = config if config is not None else make_config()
        self._clock = clock
        self._lock = threading.RLock()
        self._running = False
        self._overlaps_total = 0
        self._next_target_id = 1
        self._next_user_id = 1
        self._next_run_id = 1001
        self._next_incident_id = 1
        self._targets: dict[int, Target] = {}
        self._states: dict[int, dict[str, Any]] = {}
        self._runs: list[RunResult] = []
        self._incidents: list[Incident] = []
        self._users: dict[int, User] = {}
        self._passwords: dict[int, str] = {}
        self._sessions: dict[str, Session] = {}
        self._seed()

    # -- свойства фасада -------------------------------------------------
    @property
    def config(self) -> Any:
        return self._config

    @property
    def running(self) -> bool:
        return self._running

    @property
    def overlaps_total(self) -> int:
        return self._overlaps_total

    # -- жизненный цикл (заглушки) --------------------------------------
    def start(self) -> None:
        self._running = True

    def stop(self, timeout: float = 5.0, *, reason: str = "normal") -> None:
        self._running = False

    def run_once(self, target_ids: Any = None) -> list[RunResult]:
        return []

    def run_maintenance(self) -> None:
        return None

    def backup_database(self, destination_path: str) -> None:
        return None

    def _now_iso(self) -> str:
        return _iso(_now_utc())

    # -- начальные данные ------------------------------------------------
    def _seed(self) -> None:
        now = self._now0 = _now_utc()
        created = _iso(now - timedelta(days=2))

        admin = self._add_user(ADMIN_USERNAME, ADMIN_PASSWORD, "admin", created_at=created)
        viewer_created = _iso(now - timedelta(days=1))
        self._add_user(VIEWER_USERNAME, VIEWER_PASSWORD, "viewer", created_at=viewer_created)
        self._next_user_id = max(admin.id + 1, 3)

        # Цель 1: UP, 30 прогонов за последние ~15 часов, 27 успешных и 3 неудачных.
        end_run = (now - timedelta(minutes=20)).replace(second=0)
        target1 = self._add_target(
            name="Демо-стенд",
            address="http://127.0.0.1:8081/health",
            port=8081,
            checks=("tcp", "http"),
            interval_s=10.0,
            timeout_s=5.0,
            failure_threshold=3,
            recovery_threshold=2,
            expected_substring="OK",
            forbidden_substring=None,
            enabled=True,
            created_at=_iso(now - timedelta(days=2)),
        )
        run_ids: list[int] = []
        last_run: RunResult | None = None
        for index in range(30):
            started = end_run - timedelta(minutes=30 * (29 - index))
            success = index not in (7, 15, 23)
            if success:
                duration = round(10.0 + (index % 6) * 2.5, 2)
                probes = (
                    ProbeResult(target1.id, "tcp", _iso(started), "success", 1.1, "Connect succeeded", {}),
                    ProbeResult(target1.id, "http", _iso(started), "success", round(duration - 1.0, 2), "HTTP 200", {"http_status": 200}),
                )
                failure_kind = None
                failure_status = None
            else:
                duration = 5005.0
                probes = (
                    ProbeResult(target1.id, "tcp", _iso(started), "success", 1.0, "Connect succeeded", {}),
                    ProbeResult(target1.id, "http", _iso(started), "http_error", 5000.0, "HTTP 503", {"http_status": 503}),
                )
                failure_kind = "http"
                failure_status = "http_error"
            run = RunResult(
                run_id=self._next_run_id,
                target_id=target1.id,
                started_at=_iso(started),
                duration_ms=duration,
                success=success,
                results=probes,
                failure_kind=failure_kind,
                failure_status=failure_status,
            )
            self._next_run_id += 1
            self._runs.append(run)
            run_ids.append(run.run_id)
            last_run = run
        self._states[target1.id] = {
            "state": "UP",
            "open_incident_id": None,
            "last_run_at": last_run.started_at if last_run else None,
            "last_run_success": last_run.success if last_run else None,
            "last_response_ms": last_run.duration_ms if last_run else None,
            "last_failure": None,
            "consecutive_successes": 2,
            "consecutive_failures": 0,
            "updated_at": last_run.started_at if last_run else created,
        }

        # Цель 2: DOWN, открытый инцидент, 3 неудачных прогона.
        target2 = self._add_target(
            name="Недоступный узел",
            address="http://127.0.0.1:9999/health",
            port=9999,
            checks=("http",),
            interval_s=30.0,
            timeout_s=5.0,
            failure_threshold=2,
            recovery_threshold=2,
            expected_substring=None,
            forbidden_substring=None,
            enabled=True,
            created_at=_iso(now - timedelta(days=1)),
        )
        open_incident_id = self._next_incident_id
        self._next_incident_id += 1
        last_run2: RunResult | None = None
        for offset in (3, 2, 1):
            started = now - timedelta(minutes=offset * 2)
            run = RunResult(
                run_id=self._next_run_id,
                target_id=target2.id,
                started_at=_iso(started),
                duration_ms=5005.0,
                success=False,
                results=(
                    ProbeResult(target2.id, "http", _iso(started), "http_error", 5000.0, "HTTP 503", {"http_status": 503}),
                ),
                failure_kind="http",
                failure_status="http_error",
            )
            self._next_run_id += 1
            self._runs.append(run)
            last_run2 = run
        self._states[target2.id] = {
            "state": "DOWN",
            "open_incident_id": open_incident_id,
            "last_run_at": last_run2.started_at if last_run2 else None,
            "last_run_success": False,
            "last_response_ms": 5005.0,
            "last_failure": FailureInfo("http", "http_error"),
            "consecutive_successes": 0,
            "consecutive_failures": 3,
            "updated_at": last_run2.started_at if last_run2 else created,
        }

        # Цель 3: UNKNOWN, без прогонов.
        target3 = self._add_target(
            name="Новая цель",
            address="http://127.0.0.1:8082/health",
            port=8082,
            checks=("dns", "tcp", "http"),
            interval_s=30.0,
            timeout_s=5.0,
            failure_threshold=3,
            recovery_threshold=2,
            expected_substring=None,
            forbidden_substring=None,
            enabled=True,
            created_at=_iso(now),
        )
        self._states[target3.id] = {
            "state": "UNKNOWN",
            "open_incident_id": None,
            "last_run_at": None,
            "last_run_success": None,
            "last_response_ms": None,
            "last_failure": None,
            "consecutive_successes": 0,
            "consecutive_failures": 0,
            "updated_at": target3.created_at,
        }

        # Инциденты: открытый у цели 2 и закрытый у цели 1 (за последние сутки).
        self._incidents = [
            Incident(
                id=open_incident_id,
                target_id=target2.id,
                target_name=target2.name,
                opened_at=_iso(now - timedelta(minutes=10)),
                closed_at=None,
                is_open=True,
                duration_s=None,
                reason_kind="http",
                reason_status="http_error",
                reason_details="HTTP status 503",
            ),
            Incident(
                id=self._next_incident_id,
                target_id=target1.id,
                target_name=target1.name,
                opened_at=_iso(now - timedelta(hours=3)),
                closed_at=_iso(now - timedelta(hours=3) + timedelta(seconds=300)),
                is_open=False,
                duration_s=300.0,
                reason_kind="tcp",
                reason_status="timeout",
                reason_details="Connect timed out",
            ),
        ]
        self._next_incident_id += 1
        self._next_target_id = max(target1.id, target2.id, target3.id) + 1

    def _add_target(self, **values: Any) -> Target:
        target_id = self._next_target_id
        self._next_target_id += 1
        checks = tuple(kind for kind in CANONICAL_KINDS if kind in tuple(values["checks"]))
        target = Target(
            id=target_id,
            name=values["name"],
            address=values["address"],
            port=int(values["port"]),
            checks=checks,
            interval_s=float(values["interval_s"]),
            timeout_s=float(values["timeout_s"]),
            failure_threshold=int(values["failure_threshold"]),
            recovery_threshold=int(values["recovery_threshold"]),
            expected_substring=values.get("expected_substring"),
            forbidden_substring=values.get("forbidden_substring"),
            enabled=bool(values.get("enabled", True)),
            created_at=values["created_at"],
            updated_at=values.get("updated_at", values["created_at"]),
        )
        self._targets[target.id] = target
        return target

    def _add_user(self, username: str, password: str, role: str, *, created_at: str) -> User:
        user_id = self._next_user_id
        self._next_user_id += 1
        user = User(id=user_id, username=username, role=role, created_at=created_at)
        self._users[user_id] = user
        self._passwords[user_id] = password
        return user

    # -- цели ------------------------------------------------------------
    def _require_target(self, target_id: int) -> Target:
        target = self._targets.get(int(target_id))
        if target is None:
            raise NotFoundError("target", target_id)
        return target

    def list_targets(self, include_disabled: bool = True) -> list[Target]:
        with self._lock:
            targets = [self._targets[key] for key in sorted(self._targets)]
            if not include_disabled:
                targets = [target for target in targets if target.enabled]
            return targets

    def get_target(self, target_id: int) -> Target:
        with self._lock:
            return self._require_target(target_id)

    def create_target(self, data: Any) -> Target:
        with self._lock:
            name = str(getattr(data, "name", "")).strip()
            address = str(getattr(data, "address", "")).strip()
            if not name:
                raise ValidationError("name", "Поле name: обязательное поле")
            if not address:
                raise ValidationError("address", "Поле address: обязательное поле")
            now_iso = self._now_iso()
            target = self._add_target(
                name=name,
                address=address,
                port=getattr(data, "port", 80),
                checks=tuple(getattr(data, "checks", ("http",))),
                interval_s=getattr(data, "interval_s", 30.0),
                timeout_s=getattr(data, "timeout_s", 5.0),
                failure_threshold=getattr(data, "failure_threshold", 3),
                recovery_threshold=getattr(data, "recovery_threshold", 2),
                expected_substring=getattr(data, "expected_substring", None),
                forbidden_substring=getattr(data, "forbidden_substring", None),
                enabled=getattr(data, "enabled", True),
                created_at=now_iso,
            )
            self._states[target.id] = {
                "state": "UNKNOWN",
                "open_incident_id": None,
                "last_run_at": None,
                "last_run_success": None,
                "last_response_ms": None,
                "last_failure": None,
                "consecutive_successes": 0,
                "consecutive_failures": 0,
                "updated_at": now_iso,
            }
            return target

    def update_target(self, target_id: int, data: Any) -> Target:
        with self._lock:
            old = self._require_target(target_id)
            checks = tuple(kind for kind in CANONICAL_KINDS if kind in tuple(getattr(data, "checks", ("http",))))
            updated = Target(
                id=old.id,
                name=str(getattr(data, "name", "")).strip(),
                address=str(getattr(data, "address", "")).strip(),
                port=int(getattr(data, "port", 80)),
                checks=checks,
                interval_s=float(getattr(data, "interval_s", 30.0)),
                timeout_s=float(getattr(data, "timeout_s", 5.0)),
                failure_threshold=int(getattr(data, "failure_threshold", 3)),
                recovery_threshold=int(getattr(data, "recovery_threshold", 2)),
                expected_substring=getattr(data, "expected_substring", None),
                forbidden_substring=getattr(data, "forbidden_substring", None),
                enabled=bool(getattr(data, "enabled", True)),
                created_at=old.created_at,
                updated_at=self._now_iso(),
            )
            self._targets[old.id] = updated
            return updated

    def set_target_enabled(self, target_id: int, enabled: bool) -> Target:
        with self._lock:
            old = self._require_target(target_id)
            updated = Target(
                id=old.id,
                name=old.name,
                address=old.address,
                port=old.port,
                checks=old.checks,
                interval_s=old.interval_s,
                timeout_s=old.timeout_s,
                failure_threshold=old.failure_threshold,
                recovery_threshold=old.recovery_threshold,
                expected_substring=old.expected_substring,
                forbidden_substring=old.forbidden_substring,
                enabled=bool(enabled),
                created_at=old.created_at,
                updated_at=self._now_iso(),
            )
            self._targets[old.id] = updated
            return updated

    def delete_target(self, target_id: int) -> None:
        with self._lock:
            self._require_target(target_id)
            del self._targets[int(target_id)]
            self._states.pop(int(target_id), None)
            self._runs = [run for run in self._runs if run.target_id != int(target_id)]
            self._incidents = [item for item in self._incidents if item.target_id != int(target_id)]

    # -- состояние -------------------------------------------------------
    def _status(self, target: Target) -> TargetStatus:
        state = self._states.get(target.id, {})
        failure = state.get("last_failure")
        return TargetStatus(
            target=target,
            state=state.get("state", "UNKNOWN"),
            open_incident_id=state.get("open_incident_id"),
            last_run_at=state.get("last_run_at"),
            last_run_success=state.get("last_run_success"),
            last_response_ms=state.get("last_response_ms"),
            last_failure=failure,
            consecutive_successes=state.get("consecutive_successes", 0),
            consecutive_failures=state.get("consecutive_failures", 0),
            updated_at=state.get("updated_at", target.updated_at),
        )

    def get_status(self, target_id: int) -> TargetStatus:
        with self._lock:
            return self._status(self._require_target(target_id))

    def list_statuses(self, include_disabled: bool = True) -> list[TargetStatus]:
        with self._lock:
            return [self._status(target) for target in self.list_targets(include_disabled)]

    # -- история и показатели -------------------------------------------
    def _runs_in_period(self, target_id: int, from_utc: str, to_utc: str) -> list[RunResult]:
        return sorted(
            (
                run
                for run in self._runs
                if run.target_id == target_id and from_utc <= run.started_at <= to_utc
            ),
            key=lambda run: (run.started_at, run.run_id),
        )

    def get_history(
        self,
        target_id: int,
        from_utc: str,
        to_utc: str,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> RunPage:
        with self._lock:
            self._require_target(target_id)
            if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 1000):
                raise ValidationError("limit", "Поле limit: значение должно быть в диапазоне 1..1000")
            if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
                raise ValidationError("offset", "Поле offset: значение должно быть не меньше 0")
            runs = self._runs_in_period(int(target_id), from_utc, to_utc)
            total = len(runs)
            items = tuple(runs[offset : offset + limit])
            return RunPage(items=items, total=total, limit=limit, offset=offset)

    def export_history_csv(self, target_id: int, from_utc: str, to_utc: str) -> str:
        with self._lock:
            self._require_target(target_id)
            runs = self._runs_in_period(int(target_id), from_utc, to_utc)
        output = io.StringIO()
        writer = csv.writer(output, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
        writer.writerow(
            [
                "run_id",
                "target_id",
                "started_at",
                "duration_ms",
                "success",
                "failure_kind",
                "failure_status",
                "dns_status",
                "icmp_status",
                "tcp_status",
                "http_status",
            ]
        )
        for run in runs:
            statuses = {probe.kind: probe.status for probe in run.results}
            writer.writerow(
                [
                    run.run_id,
                    run.target_id,
                    run.started_at,
                    _format_ms(run.duration_ms),
                    "1" if run.success else "0",
                    run.failure_kind or "",
                    run.failure_status or "",
                    statuses.get("dns", ""),
                    statuses.get("icmp", ""),
                    statuses.get("tcp", ""),
                    statuses.get("http", ""),
                ]
            )
        return output.getvalue()

    def get_availability(
        self,
        target_id: int,
        from_utc: str,
        to_utc: str,
        *,
        kind: str | None = None,
    ) -> AvailabilityReport:
        with self._lock:
            target = self._require_target(target_id)
            if kind is not None and kind not in CANONICAL_KINDS:
                raise ValidationError("kind", "Поле kind: допустимые виды проверок: dns, icmp, tcp, http")
            runs = self._runs_in_period(int(target_id), from_utc, to_utc)
            total_runs = len(runs)
            successful_runs = sum(1 for run in runs if run.success)
            failed_runs = total_runs - successful_runs
            availability_pct = (
                round(successful_runs / total_runs * 100.0, 2) if total_runs > 0 else None
            )
            by_kind: dict[str, ResponseTimeStats] = {}
            by_kind["run"] = _stats([run.duration_ms for run in runs if run.success])
            for probe_kind in CANONICAL_KINDS:
                values = [
                    probe.response_time_ms
                    for run in runs
                    for probe in run.results
                    if probe.kind == probe_kind and probe.status == "success"
                ]
                by_kind[probe_kind] = _stats(values)
            if kind is not None:
                kind_used = kind
            elif "http" in target.checks:
                kind_used = "http"
            else:
                kind_used = next((item for item in CANONICAL_KINDS if item in target.checks), "http")
            slo = float(self._config.reporting.slo_target_pct)
            meets_slo = availability_pct is not None and availability_pct >= slo
            return AvailabilityReport(
                target_id=int(target_id),
                from_utc=from_utc,
                to_utc=to_utc,
                total_runs=total_runs,
                successful_runs=successful_runs,
                failed_runs=failed_runs,
                availability_pct=availability_pct,
                no_data=total_runs == 0,
                no_data_intervals=(),
                response_time=by_kind[kind_used],
                by_kind=by_kind,
                kind_used=kind_used,
                slo_target_pct=slo,
                meets_slo=meets_slo,
            )

    def get_chart(
        self,
        target_id: int,
        from_utc: str,
        to_utc: str,
        *,
        max_points: int | None = None,
    ) -> ChartSeries:
        with self._lock:
            self._require_target(target_id)
            limit_points = (
                int(max_points)
                if max_points is not None
                else int(self._config.reporting.chart_max_points)
            )
            if not isinstance(limit_points, int) or not (10 <= limit_points <= 2000):
                raise ValidationError("max_points", "Поле max_points: значение должно быть в диапазоне 10..2000")
            from_dt = _parse_iso(from_utc, "from")
            to_dt = _parse_iso(to_utc, "to")
            if from_dt > to_dt:
                raise ValidationError("from", "Поле from: начало периода позже конца")
            from_ts = _epoch_seconds(from_dt)
            to_ts = _epoch_seconds(to_dt)
            range_seconds = max(0, to_ts - from_ts)
            bucket_s: int | None = None
            for size in BUCKET_SIZES:
                first_bucket = (from_ts // size) * size
                last_bucket = (to_ts // size) * size
                count = (last_bucket - first_bucket) // size + 1
                if count <= limit_points:
                    bucket_s = size
                    break
            if bucket_s is None:
                unit = 604800
                bucket_s = unit * max(1, int(math.ceil(range_seconds / (unit * limit_points))))
            runs = self._runs_in_period(int(target_id), from_utc, to_utc)
            first_bucket = (from_ts // bucket_s) * bucket_s
            last_bucket = (to_ts // bucket_s) * bucket_s
            points: list[ChartPoint] = []
            bucket_start = first_bucket
            while bucket_start <= last_bucket:
                bucket_end = bucket_start + bucket_s
                bucket_runs = [
                    run
                    for run in runs
                    if bucket_start <= _epoch_seconds(_parse_iso(run.started_at)) < bucket_end
                ]
                successful = [run.duration_ms for run in bucket_runs if run.success]
                stats = _stats(successful)
                points.append(
                    ChartPoint(
                        bucket_start=_iso(datetime.fromtimestamp(bucket_start, tz=timezone.utc)),
                        total_runs=len(bucket_runs),
                        failed_runs=sum(1 for run in bucket_runs if not run.success),
                        avg_ms=stats.avg_ms,
                        min_ms=stats.min_ms,
                        max_ms=stats.max_ms,
                        p95_ms=stats.p95_ms,
                    )
                )
                bucket_start += bucket_s
            return ChartSeries(
                target_id=int(target_id),
                from_utc=from_utc,
                to_utc=to_utc,
                bucket_s=int(bucket_s),
                points=tuple(points),
            )

    def list_incidents(
        self,
        *,
        target_id: int | None = None,
        status: str = "all",
        from_utc: str | None = None,
        to_utc: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> IncidentPage:
        with self._lock:
            if status not in ("all", "open", "closed"):
                raise ValidationError("status", "Поле status: допустимые значения: all, open, closed")
            if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 1000):
                raise ValidationError("limit", "Поле limit: значение должно быть в диапазоне 1..1000")
            if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
                raise ValidationError("offset", "Поле offset: значение должно быть не меньше 0")
            selected: list[Incident] = []
            for item in self._incidents:
                if target_id is not None and item.target_id != int(target_id):
                    continue
                if status == "open" and not item.is_open:
                    continue
                if status == "closed" and item.is_open:
                    continue
                if to_utc is not None and item.opened_at > to_utc:
                    continue
                if from_utc is not None:
                    if item.closed_at is not None and item.closed_at < from_utc:
                        continue
                selected.append(item)
            selected.sort(key=lambda item: (item.opened_at, item.id), reverse=True)
            total = len(selected)
            items = tuple(selected[offset : offset + limit])
            return IncidentPage(items=items, total=total, limit=limit, offset=offset)

    # -- тестовый помощник ----------------------------------------------
    def add_run(
        self,
        target_id: int,
        *,
        started_at: str | None = None,
        success: bool = True,
        duration_ms: float = 10.0,
        failure_kind: str | None = None,
        failure_status: str | None = None,
        probe_statuses: dict[str, str] | None = None,
    ) -> RunResult:
        """Добавляет прогон в память (для проверки CSV и граничных случаев)."""
        with self._lock:
            target = self._require_target(target_id)
            if started_at is None:
                started_at = self._now_iso()
            statuses = probe_statuses or {kind: "success" for kind in target.checks}
            probes = tuple(
                ProbeResult(
                    target_id=target.id,
                    kind=kind,
                    checked_at=started_at,
                    status=status,
                    response_time_ms=round(duration_ms / max(1, len(statuses)), 2),
                    details="",
                    meta={},
                )
                for kind, status in statuses.items()
            )
            run = RunResult(
                run_id=self._next_run_id,
                target_id=target.id,
                started_at=started_at,
                duration_ms=float(duration_ms),
                success=success,
                results=probes,
                failure_kind=failure_kind,
                failure_status=failure_status,
            )
            self._next_run_id += 1
            self._runs.append(run)
            return run

    # -- пользователи и сессии ------------------------------------------
    def create_user(self, username: str, password: str, role: str = "viewer") -> User:
        with self._lock:
            if not isinstance(username, str) or not _FAKE_USERNAME_RE.match(username):
                raise ValidationError("username", "Поле username: недопустимое имя пользователя")
            if not isinstance(password, str) or not (8 <= len(password) <= 128):
                raise ValidationError("password", "Поле password: длина от 8 до 128 символов")
            if role not in ("admin", "viewer"):
                raise ValidationError("role", "Поле role: допустимые роли: admin, viewer")
            lowered = username.lower()
            if any(user.username.lower() == lowered for user in self._users.values()):
                raise ConflictError("username_taken", "Пользователь с таким именем уже существует")
            user = self._add_user(username, password, role, created_at=self._now_iso())
            return user

    def list_users(self) -> list[User]:
        with self._lock:
            return [self._users[key] for key in sorted(self._users)]

    def delete_user(self, user_id: int) -> None:
        with self._lock:
            user = self._users.get(int(user_id))
            if user is None:
                raise NotFoundError("user", user_id)
            if user.role == "admin":
                admins = [item for item in self._users.values() if item.role == "admin"]
                if len(admins) <= 1:
                    raise ConflictError("last_admin", "Нельзя удалить последнего администратора")
            del self._users[user.id]
            self._passwords.pop(user.id, None)
            for token in [key for key, value in self._sessions.items() if value.user.id == user.id]:
                self._sessions.pop(token, None)

    def change_password(self, user_id: int, new_password: str) -> None:
        with self._lock:
            user = self._users.get(int(user_id))
            if user is None:
                raise NotFoundError("user", user_id)
            if not isinstance(new_password, str) or not (8 <= len(new_password) <= 128):
                raise ValidationError("new_password", "Поле new_password: длина от 8 до 128 символов")
            self._passwords[user.id] = new_password
            for token in [key for key, value in self._sessions.items() if value.user.id == user.id]:
                self._sessions.pop(token, None)

    def authenticate(self, username: str, password: str) -> User:
        with self._lock:
            user = None
            for candidate in self._users.values():
                if candidate.username == username:
                    user = candidate
                    break
            if user is None or self._passwords.get(user.id) != password:
                raise AuthenticationError()
            return user

    def login(self, username: str, password: str, *, ttl_s: int | None = None) -> Session:
        with self._lock:
            user = self.authenticate(username, password)
            ttl = self._config.server.session_ttl_s if ttl_s is None else ttl_s
            if not isinstance(ttl, int) or isinstance(ttl, bool) or not (0 < ttl <= 2592000):
                raise ValidationError("ttl_s", "Поле ttl_s: неверное время жизни сессии")
            now = _now_utc()
            session = Session(
                token=secrets.token_urlsafe(32),
                user=user,
                csrf_token=secrets.token_hex(32),
                created_at=_iso(now),
                expires_at=_iso(now + timedelta(seconds=ttl)),
                last_seen_at=_iso(now),
            )
            self._sessions[session.token] = session
            return session

    def get_session(self, token: str) -> Session | None:
        with self._lock:
            if not token or token not in self._sessions:
                return None
            session = self._sessions[token]
            if session.expires_at <= _iso(_now_utc()):
                self._sessions.pop(token, None)
                return None
            if session.user.id not in self._users:
                self._sessions.pop(token, None)
                return None
            return session

    def logout(self, token: str) -> bool:
        with self._lock:
            return self._sessions.pop(token, None) is not None

    def cleanup_expired_sessions(self) -> int:
        with self._lock:
            now_text = _iso(_now_utc())
            expired = [key for key, value in self._sessions.items() if value.expires_at <= now_text]
            for key in expired:
                self._sessions.pop(key, None)
            return len(expired)
