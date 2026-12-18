# -*- coding: utf-8 -*-
"""Загрузка, проверка и вывод настроек, настройка журналирования.

Соответствует docs/config.md и разделу 1.1 docs/architecture.md.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import math
import os
import re
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .models import (
    AppConfig,
    ConfigError,
    DatabaseConfig,
    DemoConfig,
    LoggingConfig,
    MonitoringConfig,
    NotificationsConfig,
    ReportingConfig,
    SecurityConfig,
    ServerConfig,
    SmtpConfig,
    WebhookConfig,
)

_HOST_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _fmt_num(value: float) -> str:
    v = float(value)
    if v.is_integer():
        return str(int(v))
    return ("%g" % v)


def _need_int(param: str, value: Any, lo: int, hi: int) -> int:
    if not _is_int(value):
        raise ConfigError(param, "должно быть целым числом")
    if value < lo or value > hi:
        raise ConfigError(param, f"значение должно быть в диапазоне {lo}..{hi}")
    return int(value)


def _need_number(param: str, value: Any, lo: float, hi: float) -> float:
    if not _is_number(value):
        raise ConfigError(param, "должно быть числом")
    if value < lo or value > hi:
        raise ConfigError(
            param,
            f"значение должно быть в диапазоне {_fmt_num(lo)}..{_fmt_num(hi)}",
        )
    return float(value)


def _need_bool(param: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(param, "должно быть логическим значением")
    return value


def _need_str(
    param: str,
    value: Any,
    *,
    allow_empty: bool = False,
    max_len: int | None = None,
) -> str:
    if not isinstance(value, str):
        raise ConfigError(param, "должно быть строкой")
    if not allow_empty and not value.strip():
        raise ConfigError(param, "обязательный параметр")
    if max_len is not None and len(value) > max_len:
        raise ConfigError(param, f"длина строки не должна превышать {max_len}")
    return value


def _is_valid_host(value: str) -> bool:
    text = value.strip()
    if not text:
        return False
    try:
        ipaddress.ip_address(text)
        return True
    except ValueError:
        pass
    if len(text) > 253:
        return False
    labels = text.split(".")
    for label in labels:
        if not label or len(label) > 63 or not _HOST_LABEL_RE.match(label):
            return False
    return True


def _need_host(param: str, value: Any) -> str:
    text = _need_str(param, value)
    if not _is_valid_host(text):
        raise ConfigError(param, "некорректный IP-адрес или имя хоста")
    return text


def _is_valid_email(value: str) -> bool:
    if not isinstance(value, str) or not value or any(ch.isspace() for ch in value):
        return False
    parts = value.split("@")
    if len(parts) != 2:
        return False
    local, domain = parts
    return bool(local) and bool(domain) and "." in domain


def _check_section(raw: dict[str, Any], name: str, allowed: set[str]) -> dict[str, Any]:
    value = raw.get(name, {})
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise ConfigError(name, "должен быть объектом")
    for key in value:
        if key not in allowed:
            raise ConfigError(f"{name}.{key}", "неизвестный параметр")
    return value


def _parse_server(raw: dict[str, Any]) -> ServerConfig:
    section = _check_section(
        raw,
        "server",
        {
            "bind_host",
            "port",
            "max_body_bytes",
            "session_ttl_s",
            "login_max_attempts",
            "login_window_s",
            "max_query_range_days",
            "history_max_limit",
        },
    )
    return ServerConfig(
        bind_host=_need_host("server.bind_host", section.get("bind_host", "127.0.0.1")),
        port=_need_int("server.port", section.get("port", 8080), 1, 65535),
        max_body_bytes=_need_int(
            "server.max_body_bytes", section.get("max_body_bytes", 65536), 1024, 10485760
        ),
        session_ttl_s=_need_int(
            "server.session_ttl_s", section.get("session_ttl_s", 28800), 60, 2592000
        ),
        login_max_attempts=_need_int(
            "server.login_max_attempts", section.get("login_max_attempts", 5), 1, 100
        ),
        login_window_s=_need_number(
            "server.login_window_s", section.get("login_window_s", 300.0), 0.1, 86400
        ),
        max_query_range_days=_need_number(
            "server.max_query_range_days",
            section.get("max_query_range_days", 366.0),
            1,
            3660,
        ),
        history_max_limit=_need_int(
            "server.history_max_limit", section.get("history_max_limit", 1000), 1, 1000
        ),
    )


def _parse_database(raw: dict[str, Any]) -> DatabaseConfig:
    section = _check_section(
        raw,
        "database",
        {
            "path",
            "busy_timeout_ms",
            "retention_days",
            "maintenance_interval_s",
            "heartbeat_interval_s",
            "writer_queue_size",
        },
    )
    return DatabaseConfig(
        path=_need_str("database.path", section.get("path", "data/monitor.db")),
        busy_timeout_ms=_need_int(
            "database.busy_timeout_ms", section.get("busy_timeout_ms", 5000), 100, 60000
        ),
        retention_days=_need_int(
            "database.retention_days", section.get("retention_days", 30), 1, 3650
        ),
        maintenance_interval_s=_need_number(
            "database.maintenance_interval_s",
            section.get("maintenance_interval_s", 3600.0),
            0.5,
            86400,
        ),
        heartbeat_interval_s=_need_number(
            "database.heartbeat_interval_s",
            section.get("heartbeat_interval_s", 10.0),
            0.5,
            300,
        ),
        writer_queue_size=_need_int(
            "database.writer_queue_size", section.get("writer_queue_size", 1000), 10, 100000
        ),
    )


def _parse_monitoring(raw: dict[str, Any]) -> MonitoringConfig:
    section = _check_section(
        raw,
        "monitoring",
        {
            "min_interval_s",
            "default_interval_s",
            "default_timeout_s",
            "default_failure_threshold",
            "default_recovery_threshold",
            "workers",
            "scheduler_tick_s",
        },
    )
    min_interval = _need_number(
        "monitoring.min_interval_s", section.get("min_interval_s", 5.0), 0.05, 300
    )
    default_interval = section.get("default_interval_s", 30.0)
    if not _is_number(default_interval):
        raise ConfigError("monitoring.default_interval_s", "должно быть числом")
    if float(default_interval) < min_interval or float(default_interval) > 86400:
        raise ConfigError(
            "monitoring.default_interval_s",
            f"значение должно быть в диапазоне {_fmt_num(min_interval)}..86400",
        )
    default_timeout = section.get("default_timeout_s", 5.0)
    if not _is_number(default_timeout):
        raise ConfigError("monitoring.default_timeout_s", "должно быть числом")
    if float(default_timeout) <= 0 or float(default_timeout) > 300:
        raise ConfigError(
            "monitoring.default_timeout_s",
            "значение должно быть больше 0 и не больше 300",
        )
    return MonitoringConfig(
        min_interval_s=min_interval,
        default_interval_s=float(default_interval),
        default_timeout_s=float(default_timeout),
        default_failure_threshold=_need_int(
            "monitoring.default_failure_threshold",
            section.get("default_failure_threshold", 3),
            1,
            100,
        ),
        default_recovery_threshold=_need_int(
            "monitoring.default_recovery_threshold",
            section.get("default_recovery_threshold", 2),
            1,
            100,
        ),
        workers=_need_int("monitoring.workers", section.get("workers", 10), 1, 64),
        scheduler_tick_s=_need_number(
            "monitoring.scheduler_tick_s",
            section.get("scheduler_tick_s", 0.1),
            0.01,
            5.0,
        ),
    )


def _parse_logging(raw: dict[str, Any]) -> LoggingConfig:
    section = _check_section(
        raw,
        "logging",
        {"level", "file", "max_bytes", "backup_count", "console"},
    )
    level = section.get("level", "INFO")
    if not isinstance(level, str):
        raise ConfigError("logging.level", "должно быть строкой")
    if level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
        raise ConfigError("logging.level", "допустимые значения: DEBUG, INFO, WARNING, ERROR")
    return LoggingConfig(
        level=level,
        file=_need_str("logging.file", section.get("file", "data/logs/monitor.log")),
        max_bytes=_need_int(
            "logging.max_bytes", section.get("max_bytes", 1048576), 1024, 1073741824
        ),
        backup_count=_need_int(
            "logging.backup_count", section.get("backup_count", 5), 0, 100
        ),
        console=_need_bool("logging.console", section.get("console", True)),
    )


def _parse_notifications(raw: dict[str, Any]) -> NotificationsConfig:
    section = _check_section(raw, "notifications", {"webhook", "smtp"})

    wh = section.get("webhook", {})
    if wh is None:
        wh = {}
    if not isinstance(wh, dict):
        raise ConfigError("notifications.webhook", "должен быть объектом")
    for key in wh:
        if key not in {"enabled", "url", "timeout_s", "retries", "backoff_s"}:
            raise ConfigError(f"notifications.webhook.{key}", "неизвестный параметр")
    wh_enabled = _need_bool(
        "notifications.webhook.enabled", wh.get("enabled", False)
    )
    wh_url = _need_str(
        "notifications.webhook.url", wh.get("url", ""), allow_empty=True
    )
    if wh_enabled:
        if not wh_url.strip():
            raise ConfigError("notifications.webhook.url", "обязательный параметр")
        parsed = urlsplit(wh_url)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or any(ch.isspace() for ch in wh_url)
        ):
            raise ConfigError(
                "notifications.webhook.url",
                "ожидается корректный URL http:// или https:// с хостом",
            )
        try:
            parsed.port
        except ValueError as exc:
            raise ConfigError("notifications.webhook.url", "некорректный порт в URL") from exc

    webhook = WebhookConfig(
        enabled=wh_enabled,
        url=wh_url,
        timeout_s=_need_number(
            "notifications.webhook.timeout_s", wh.get("timeout_s", 5.0), 0.1, 60
        ),
        retries=_need_int(
            "notifications.webhook.retries", wh.get("retries", 3), 1, 10
        ),
        backoff_s=_need_number(
            "notifications.webhook.backoff_s", wh.get("backoff_s", 0.5), 0, 60
        ),
    )

    sm = section.get("smtp", {})
    if sm is None:
        sm = {}
    if not isinstance(sm, dict):
        raise ConfigError("notifications.smtp", "должен быть объектом")
    for key in sm:
        if key not in {
            "enabled",
            "host",
            "port",
            "security",
            "username",
            "from_addr",
            "to_addrs",
            "timeout_s",
        }:
            raise ConfigError(f"notifications.smtp.{key}", "неизвестный параметр")
    sm_enabled = _need_bool("notifications.smtp.enabled", sm.get("enabled", False))
    sm_host = _need_str(
        "notifications.smtp.host", sm.get("host", ""), allow_empty=True
    )
    if sm_enabled and not sm_host.strip():
        raise ConfigError("notifications.smtp.host", "обязательный параметр")
    sm_security = sm.get("security", "starttls")
    if not isinstance(sm_security, str) or sm_security not in ("none", "starttls", "ssl"):
        raise ConfigError("notifications.smtp.security", "допустимые значения: none, starttls, ssl")
    sm_username = _need_str(
        "notifications.smtp.username", sm.get("username", ""), allow_empty=True
    )
    sm_from = _need_str(
        "notifications.smtp.from_addr", sm.get("from_addr", ""), allow_empty=True
    )
    if sm_enabled:
        if not sm_from.strip():
            raise ConfigError("notifications.smtp.from_addr", "обязательный параметр")
        if not _is_valid_email(sm_from):
            raise ConfigError(
                "notifications.smtp.from_addr", "некорректный адрес отправителя"
            )
    raw_to = sm.get("to_addrs", [])
    if not isinstance(raw_to, list):
        raise ConfigError("notifications.smtp.to_addrs", "должно быть массивом строк")
    to_addrs: list[str] = []
    for item in raw_to:
        if not isinstance(item, str):
            raise ConfigError("notifications.smtp.to_addrs", "должно быть массивом строк")
        if not _is_valid_email(item):
            raise ConfigError(
                "notifications.smtp.to_addrs", "некорректный адрес получателя"
            )
        to_addrs.append(item)
    if sm_enabled and not to_addrs:
        raise ConfigError("notifications.smtp.to_addrs", "обязательный параметр")

    password = ""
    if sm_enabled and sm_username.strip():
        env_password = os.environ.get("MONITOR_SMTP_PASSWORD")
        if not env_password:
            raise ConfigError(
                "notifications.smtp.password",
                "переменная окружения MONITOR_SMTP_PASSWORD не задана",
            )
        password = env_password

    smtp = SmtpConfig(
        enabled=sm_enabled,
        host=sm_host,
        port=_need_int("notifications.smtp.port", sm.get("port", 587), 1, 65535),
        security=sm_security,
        username=sm_username,
        password=password,
        from_addr=sm_from,
        to_addrs=tuple(to_addrs),
        timeout_s=_need_number(
            "notifications.smtp.timeout_s", sm.get("timeout_s", 10.0), 0.1, 120
        ),
    )
    return NotificationsConfig(webhook=webhook, smtp=smtp)


def _parse_reporting(raw: dict[str, Any]) -> ReportingConfig:
    section = _check_section(raw, "reporting", {"slo_target_pct", "chart_max_points"})
    return ReportingConfig(
        slo_target_pct=_need_number(
            "reporting.slo_target_pct", section.get("slo_target_pct", 99.0), 0, 100
        ),
        chart_max_points=_need_int(
            "reporting.chart_max_points", section.get("chart_max_points", 240), 10, 2000
        ),
    )


def _parse_security(raw: dict[str, Any]) -> SecurityConfig:
    section = _check_section(raw, "security", {"pbkdf2_iterations", "session_token_bytes"})
    return SecurityConfig(
        pbkdf2_iterations=_need_int(
            "security.pbkdf2_iterations",
            section.get("pbkdf2_iterations", 200000),
            200000,
            2000000,
        ),
        session_token_bytes=_need_int(
            "security.session_token_bytes",
            section.get("session_token_bytes", 32),
            32,
            64,
        ),
    )


def _parse_demo(raw: dict[str, Any]) -> DemoConfig:
    section = _check_section(
        raw,
        "demo",
        {
            "bind_host",
            "port",
            "control_port",
            "initial_mode",
            "delay_ms",
            "error_code",
            "content",
            "alternating_fail_s",
            "alternating_ok_s",
        },
    )
    port = _need_int("demo.port", section.get("port", 8081), 1, 65535)
    control_port = _need_int(
        "demo.control_port", section.get("control_port", 8082), 1, 65535
    )
    if control_port == port:
        raise ConfigError("demo.control_port", "не должен совпадать с demo.port")
    initial_mode = section.get("initial_mode", "normal")
    if not isinstance(initial_mode, str) or initial_mode not in (
        "normal",
        "delay",
        "error",
        "down",
        "alternating",
    ):
        raise ConfigError(
            "demo.initial_mode",
            "допустимые значения: normal, delay, error, down, alternating",
        )
    content = section.get("content", "OK")
    if not isinstance(content, str):
        raise ConfigError("demo.content", "должно быть строкой")
    if len(content) > 2000:
        raise ConfigError("demo.content", "длина строки не должна превышать 2000")
    return DemoConfig(
        bind_host=_need_host("demo.bind_host", section.get("bind_host", "127.0.0.1")),
        port=port,
        control_port=control_port,
        initial_mode=initial_mode,
        delay_ms=_need_int("demo.delay_ms", section.get("delay_ms", 1000), 1, 600000),
        error_code=_need_int("demo.error_code", section.get("error_code", 503), 500, 599),
        content=content,
        alternating_fail_s=_need_number(
            "demo.alternating_fail_s",
            section.get("alternating_fail_s", 5.0),
            0.05,
            3600,
        ),
        alternating_ok_s=_need_number(
            "demo.alternating_ok_s",
            section.get("alternating_ok_s", 5.0),
            0.05,
            3600,
        ),
    )


def validate_config(raw: Any) -> AppConfig:
    """Проверяет словарь настроек (возможно частичный) и возвращает AppConfig."""
    if not isinstance(raw, dict):
        raise ConfigError("config", "корневой элемент должен быть объектом")
    allowed_sections = {
        "server",
        "database",
        "monitoring",
        "logging",
        "notifications",
        "reporting",
        "security",
        "demo",
    }
    for key in raw:
        if key not in allowed_sections:
            raise ConfigError(str(key), "неизвестный параметр")
    return AppConfig(
        server=_parse_server(raw),
        database=_parse_database(raw),
        monitoring=_parse_monitoring(raw),
        logging=_parse_logging(raw),
        notifications=_parse_notifications(raw),
        reporting=_parse_reporting(raw),
        security=_parse_security(raw),
        demo=_parse_demo(raw),
    )


def default_config() -> AppConfig:
    """Значения по умолчанию из docs/config.md."""
    return AppConfig()


def load_config(path: str | os.PathLike[str]) -> AppConfig:
    """Читает JSON-файл настроек UTF-8 и возвращает AppConfig."""
    file_path = Path(path)
    try:
        text = file_path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError("config", f"файл настроек не найден: {file_path}") from exc
    except OSError as exc:
        raise ConfigError("config", f"не удалось прочитать файл настроек: {exc}") from exc
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError("config", f"некорректный JSON: {exc}") from exc
    return validate_config(raw)


def config_to_dict(config: AppConfig) -> dict[str, Any]:
    """Сериализует AppConfig в словарь для JSON (без пароля SMTP)."""
    smtp = config.notifications.smtp
    webhook = config.notifications.webhook
    return {
        "server": {
            "bind_host": config.server.bind_host,
            "port": config.server.port,
            "max_body_bytes": config.server.max_body_bytes,
            "session_ttl_s": config.server.session_ttl_s,
            "login_max_attempts": config.server.login_max_attempts,
            "login_window_s": config.server.login_window_s,
            "max_query_range_days": config.server.max_query_range_days,
            "history_max_limit": config.server.history_max_limit,
        },
        "database": {
            "path": config.database.path,
            "busy_timeout_ms": config.database.busy_timeout_ms,
            "retention_days": config.database.retention_days,
            "maintenance_interval_s": config.database.maintenance_interval_s,
            "heartbeat_interval_s": config.database.heartbeat_interval_s,
            "writer_queue_size": config.database.writer_queue_size,
        },
        "monitoring": {
            "min_interval_s": config.monitoring.min_interval_s,
            "default_interval_s": config.monitoring.default_interval_s,
            "default_timeout_s": config.monitoring.default_timeout_s,
            "default_failure_threshold": config.monitoring.default_failure_threshold,
            "default_recovery_threshold": config.monitoring.default_recovery_threshold,
            "workers": config.monitoring.workers,
            "scheduler_tick_s": config.monitoring.scheduler_tick_s,
        },
        "logging": {
            "level": config.logging.level,
            "file": config.logging.file,
            "max_bytes": config.logging.max_bytes,
            "backup_count": config.logging.backup_count,
            "console": config.logging.console,
        },
        "notifications": {
            "webhook": {
                "enabled": webhook.enabled,
                "url": webhook.url,
                "timeout_s": webhook.timeout_s,
                "retries": webhook.retries,
                "backoff_s": webhook.backoff_s,
            },
            "smtp": {
                "enabled": smtp.enabled,
                "host": smtp.host,
                "port": smtp.port,
                "security": smtp.security,
                "username": smtp.username,
                "from_addr": smtp.from_addr,
                "to_addrs": list(smtp.to_addrs),
                "timeout_s": smtp.timeout_s,
            },
        },
        "reporting": {
            "slo_target_pct": config.reporting.slo_target_pct,
            "chart_max_points": config.reporting.chart_max_points,
        },
        "security": {
            "pbkdf2_iterations": config.security.pbkdf2_iterations,
            "session_token_bytes": config.security.session_token_bytes,
        },
        "demo": {
            "bind_host": config.demo.bind_host,
            "port": config.demo.port,
            "control_port": config.demo.control_port,
            "initial_mode": config.demo.initial_mode,
            "delay_ms": config.demo.delay_ms,
            "error_code": config.demo.error_code,
            "content": config.demo.content,
            "alternating_fail_s": config.demo.alternating_fail_s,
            "alternating_ok_s": config.demo.alternating_ok_s,
        },
    }


def configure_logging(config: AppConfig) -> None:
    """Настраивает корневой logger: RotatingFileHandler UTF-8 и UTC, при желании stderr."""
    log_cfg = config.logging
    log_path = Path(log_cfg.file)
    if log_path.parent and str(log_path.parent) not in ("", "."):
        log_path.parent.mkdir(parents=True, exist_ok=True)

    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    formatter.converter = time.gmtime  # type: ignore[attr-defined]

    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    level = getattr(logging, log_cfg.level, logging.INFO)
    root.setLevel(level)

    file_handler = RotatingFileHandler(
        str(log_path),
        maxBytes=int(log_cfg.max_bytes),
        backupCount=int(log_cfg.backup_count),
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    if log_cfg.console:
        stream_handler = logging.StreamHandler(sys.stderr)
        stream_handler.setLevel(level)
        stream_handler.setFormatter(formatter)
        root.addHandler(stream_handler)
