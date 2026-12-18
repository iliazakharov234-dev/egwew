# -*- coding: utf-8 -*-
"""Типы данных, исключения, часы и датаклассы настроек ядра.

Модуль соответствует разделу 6 и 7 docs/architecture.md.
"""
from __future__ import annotations

import ipaddress
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Protocol, runtime_checkable

ProbeKind = Literal["dns", "icmp", "tcp", "http"]
ProbeStatus = Literal[
    "success",
    "timeout",
    "refused",
    "dns_error",
    "http_error",
    "content_mismatch",
    "error",
]
TargetState = Literal["UNKNOWN", "UP", "DOWN"]
UserRole = Literal["admin", "viewer"]
IncidentStatus = Literal["open", "closed", "all"]
StopReason = Literal["normal", "signal", "auto_stop", "error"]

CANONICAL_KINDS: tuple[ProbeKind, ...] = ("dns", "icmp", "tcp", "http")
PROBE_KINDS: frozenset[str] = frozenset(CANONICAL_KINDS)
PROBE_STATUSES: frozenset[str] = frozenset(
    {
        "success",
        "timeout",
        "refused",
        "dns_error",
        "http_error",
        "content_mismatch",
        "error",
    }
)
USER_ROLES: frozenset[str] = frozenset({"admin", "viewer"})
STOP_REASONS: frozenset[str] = frozenset({"normal", "signal", "auto_stop", "error"})


# ---------------------------------------------------------------------------
# Исключения (раздел 7 architecture.md)
# ---------------------------------------------------------------------------
class MonitorError(Exception):
    """Базовое исключение ядра."""

    def __init__(self, message: str = "") -> None:
        self.message = str(message)
        super().__init__(self.message)


class ConfigError(MonitorError):
    """Ошибка чтения или проверки настроек; parameter — имя параметра."""

    def __init__(self, parameter: str = "", message: str | None = None) -> None:
        if message is None:
            self.parameter = ""
            full = parameter
        else:
            self.parameter = parameter
            full = f"{parameter}: {message}" if parameter else message
        super().__init__(full)


_FIELD_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")


def _looks_like_field(value: Any) -> bool:
    return isinstance(value, str) and bool(_FIELD_RE.match(value))


class ValidationError(MonitorError):
    """Неверные входные данные; field — имя поля (или None)."""

    def __init__(
        self,
        *args: Any,
        field: str | None = None,
        message: str | None = None,
    ) -> None:
        if len(args) == 1:
            if message is None:
                message = args[0]
            elif field is None:
                field = args[0]
        elif len(args) == 2:
            first, second = args
            if _looks_like_field(second) and not _looks_like_field(first):
                if field is None:
                    field = second
                if message is None:
                    message = first
            else:
                if field is None:
                    field = first
                if message is None:
                    message = second
        elif len(args) > 2:
            raise TypeError("ValidationError принимает не более двух позиционных аргументов")
        if field is None and message is None:
            message = "Некорректные данные"
        if message is None:
            message = f"Поле {field}: неверное значение" if field else "Некорректные данные"
        self.field: str | None = field
        super().__init__(str(message))


class NotFoundError(MonitorError):
    """Ресурс не найден."""

    _RESOURCE_NAMES = {
        "target": "Цель",
        "incident": "Инцидент",
        "user": "Пользователь",
        "session": "Сессия",
    }

    def __init__(self, resource: str = "resource", id: Any = None, message: str | None = None) -> None:
        self.resource = resource
        self.id = id
        if message is None:
            title = self._RESOURCE_NAMES.get(str(resource), "Ресурс")
            if id is None:
                message = f"{title} не найден"
            else:
                message = f"{title} не найден (id={id})"
        super().__init__(message)


class AuthenticationError(MonitorError):
    """Неверный логин или пароль. Текст сообщения всегда одинаковый."""

    DEFAULT_MESSAGE = "Неверный логин или пароль"

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or self.DEFAULT_MESSAGE)


class ConflictError(MonitorError):
    """Конфликт данных (занятое имя, последний администратор)."""

    def __init__(self, reason: str = "", message: str | None = None) -> None:
        self.reason = reason
        if message is None:
            message = reason
        super().__init__(message)


# ---------------------------------------------------------------------------
# Время (псевдонимы и функции)
# ---------------------------------------------------------------------------
_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


@runtime_checkable
class Clock(Protocol):
    def now(self) -> datetime:
        ...

    def monotonic(self) -> float:
        ...


class SystemClock:
    """Адаптер системных часов."""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def monotonic(self) -> float:
        return time.monotonic()


def format_utc(dt: datetime) -> str:
    """Переводит момент времени в UTC и форматирует YYYY-MM-DDTHH:MM:SSZ."""
    if not isinstance(dt, datetime):
        raise ValidationError("Ожидается объект datetime", field="time")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(text: str, field: str = "time") -> datetime:
    """Строго разбирает UTC-строку YYYY-MM-DDTHH:MM:SSZ."""
    if not isinstance(text, str) or not _UTC_RE.match(text):
        raise ValidationError(
            f"Поле {field}: ожидается время в формате YYYY-MM-DDTHH:MM:SSZ",
            field=field,
        )
    try:
        dt = datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise ValidationError(
            f"Поле {field}: некорректная дата или время ({exc})",
            field=field,
        ) from exc
    return dt.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Данные предметной области (раздел 6)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class TargetInput:
    name: str
    address: str
    port: int = 80
    checks: tuple[ProbeKind, ...] = ("http",)
    interval_s: float = 30.0
    timeout_s: float = 5.0
    failure_threshold: int = 3
    recovery_threshold: int = 2
    expected_substring: str | None = None
    forbidden_substring: str | None = None
    enabled: bool = True


@dataclass(frozen=True)
class Target:
    id: int
    name: str
    address: str
    port: int
    checks: tuple[ProbeKind, ...]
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
class ProbeResult:
    target_id: int
    kind: ProbeKind
    checked_at: str
    status: ProbeStatus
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
    failure_kind: ProbeKind | None
    failure_status: ProbeStatus | None
    incident_event: str | None = None


@dataclass(frozen=True)
class FailureInfo:
    kind: ProbeKind
    status: ProbeStatus


@dataclass(frozen=True)
class TargetStatus:
    target: Target
    state: TargetState
    open_incident_id: int | None
    last_run_at: str | None
    last_run_success: bool | None
    last_response_ms: float | None
    last_failure: FailureInfo | None
    consecutive_successes: int
    consecutive_failures: int
    updated_at: str


@dataclass(frozen=True)
class Incident:
    id: int
    target_id: int
    target_name: str
    opened_at: str
    closed_at: str | None
    is_open: bool
    duration_s: float | None
    reason_kind: ProbeKind
    reason_status: ProbeStatus
    reason_details: str


@dataclass(frozen=True)
class IncidentPage:
    items: tuple[Incident, ...]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True)
class RunPage:
    items: tuple[RunResult, ...]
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
    meets_slo: bool | None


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
    role: UserRole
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
# Настройки (раздел 6.9 architecture.md, docs/config.md)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ServerConfig:
    bind_host: str = "127.0.0.1"
    port: int = 8080
    max_body_bytes: int = 65536
    session_ttl_s: int = 28800
    login_max_attempts: int = 5
    login_window_s: float = 300.0
    max_query_range_days: float = 366.0
    history_max_limit: int = 1000


@dataclass(frozen=True)
class DatabaseConfig:
    path: str = "data/monitor.db"
    busy_timeout_ms: int = 5000
    retention_days: int = 30
    maintenance_interval_s: float = 3600.0
    heartbeat_interval_s: float = 10.0
    writer_queue_size: int = 1000


@dataclass(frozen=True)
class MonitoringConfig:
    min_interval_s: float = 5.0
    default_interval_s: float = 30.0
    default_timeout_s: float = 5.0
    default_failure_threshold: int = 3
    default_recovery_threshold: int = 2
    workers: int = 10
    scheduler_tick_s: float = 0.1


@dataclass(frozen=True)
class LoggingConfig:
    level: str = "INFO"
    file: str = "data/logs/monitor.log"
    max_bytes: int = 1048576
    backup_count: int = 5
    console: bool = True


@dataclass(frozen=True)
class WebhookConfig:
    enabled: bool = False
    url: str = ""
    timeout_s: float = 5.0
    retries: int = 3
    backoff_s: float = 0.5


@dataclass(frozen=True)
class SmtpConfig:
    enabled: bool = False
    host: str = ""
    port: int = 587
    security: str = "starttls"
    username: str = ""
    password: str = field(default="", repr=False, compare=False)
    from_addr: str = ""
    to_addrs: tuple[str, ...] = ()
    timeout_s: float = 10.0


@dataclass(frozen=True)
class NotificationsConfig:
    webhook: WebhookConfig = field(default_factory=WebhookConfig)
    smtp: SmtpConfig = field(default_factory=SmtpConfig)


@dataclass(frozen=True)
class ReportingConfig:
    slo_target_pct: float = 99.0
    chart_max_points: int = 240


@dataclass(frozen=True)
class SecurityConfig:
    pbkdf2_iterations: int = 200000
    session_token_bytes: int = 32


@dataclass(frozen=True)
class DemoConfig:
    bind_host: str = "127.0.0.1"
    port: int = 8081
    control_port: int = 8082
    initial_mode: str = "normal"
    delay_ms: int = 1000
    error_code: int = 503
    content: str = "OK"
    alternating_fail_s: float = 5.0
    alternating_ok_s: float = 5.0


@dataclass(frozen=True)
class AppConfig:
    server: ServerConfig = field(default_factory=ServerConfig)
    database: DatabaseConfig = field(default_factory=DatabaseConfig)
    monitoring: MonitoringConfig = field(default_factory=MonitoringConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    notifications: NotificationsConfig = field(default_factory=NotificationsConfig)
    reporting: ReportingConfig = field(default_factory=ReportingConfig)
    security: SecurityConfig = field(default_factory=SecurityConfig)
    demo: DemoConfig = field(default_factory=DemoConfig)
