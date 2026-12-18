# -*- coding: utf-8 -*-
"""Обработчики REST API по контракту docs/api.md.

Все ответы — JSON в UTF-8; ошибки — {"error": {"code", "message", "field?"}}.
Порядок проверок: маршрут/метод -> аутентификация -> CSRF -> роль ->
размер/тип тела -> JSON и валидация -> поиск объекта -> выполнение.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from . import auth
from .compat import TargetInput, service_error_kind
from .router import ApiError, Response, Router

logger = logging.getLogger(__name__)

CANONICAL_KINDS: tuple[str, ...] = ("dns", "icmp", "tcp", "http")

_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_INT_RE = re.compile(r"^-?\d+$")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")

_EMPTY_STATS = {"count": 0, "min_ms": None, "avg_ms": None, "max_ms": None, "p95_ms": None}


# ---------------------------------------------------------------------------
# Ответы и ошибки
# ---------------------------------------------------------------------------
def error_payload(code: str, message: str, field: str | None = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if field is not None:
        error["field"] = field
    return {"error": error}


def json_response(
    status: int,
    payload: Any,
    *,
    headers: list[tuple[str, str]] | None = None,
    cache_control: str = "no-store",
) -> Response:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return Response(
        status=status,
        body=body,
        content_type="application/json; charset=utf-8",
        headers=list(headers or []),
        cache_control=cache_control,
    )


def api_error_response(exc: ApiError) -> Response:
    return json_response(
        exc.status,
        error_payload(exc.code, exc.message, exc.field),
        headers=exc.headers,
    )


def not_found_response() -> Response:
    return api_error_response(ApiError(404, "not_found", "Адрес не найден"))


def method_not_allowed_response(allowed: list[str]) -> Response:
    return api_error_response(
        ApiError(
            405,
            "method_not_allowed",
            "Метод не поддерживается",
            headers=[("Allow", ", ".join(allowed))],
        )
    )


def internal_error_response() -> Response:
    return api_error_response(ApiError(500, "internal_error", "Внутренняя ошибка сервера"))


# ---------------------------------------------------------------------------
# Вспомогательные проверки и преобразования
# ---------------------------------------------------------------------------
def _validation_error(field: str, detail: str) -> ApiError:
    return ApiError(400, "validation_error", f"Поле {field}: {detail}", field=field)


def _fmt_number(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def query_params(ctx: Any) -> dict[str, str]:
    """Параметры строки запроса: первое значение, повторы игнорируются."""
    cached = getattr(ctx, "_web_query", None)
    if cached is None:
        cached = {}
        for name, value in parse_qsl(ctx.query_string, keep_blank_values=True):
            if name not in cached:
                cached[name] = value
        setattr(ctx, "_web_query", cached)
    return cached


def parse_utc_strict(value: str, field: str) -> datetime:
    if not isinstance(value, str) or not _UTC_RE.match(value):
        raise _validation_error(field, "ожидается время в формате YYYY-MM-DDTHH:MM:SSZ")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise _validation_error(field, "некорректная дата или время") from None
    return parsed.replace(tzinfo=timezone.utc)


def format_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_period(params: dict[str, str], config: Any) -> tuple[str, str]:
    """Разрешает from/to по разделу 1.7 api.md; возвращает UTC-строки."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    from_dt: datetime | None = None
    to_dt: datetime | None = None
    if "from" in params:
        from_dt = parse_utc_strict(params["from"], "from")
    if "to" in params:
        to_dt = parse_utc_strict(params["to"], "to")
    if to_dt is None:
        to_dt = now
    if from_dt is None:
        from_dt = to_dt - timedelta(hours=24)
    if from_dt > to_dt:
        raise _validation_error("from", "начало периода должно быть не позже конца периода")
    max_days = float(getattr(getattr(config, "server", None), "max_query_range_days", 366))
    if (to_dt - from_dt).total_seconds() > max_days * 86400:
        raise _validation_error(
            "from", f"период не должен превышать {_fmt_number(max_days)} суток"
        )
    return format_utc(from_dt), format_utc(to_dt)


def parse_int_param(
    params: dict[str, str],
    name: str,
    default: int | None,
    minimum: int,
    maximum: int | None = None,
) -> int:
    if name not in params:
        if default is None:
            raise _validation_error(name, "параметр обязателен")
        return default
    raw = params[name]
    if not isinstance(raw, str) or not _INT_RE.match(raw.strip()):
        raise _validation_error(name, "ожидается целое число")
    value = int(raw.strip())
    if value < minimum or (maximum is not None and value > maximum):
        if maximum is None:
            raise _validation_error(name, f"значение должно быть не меньше {minimum}")
        raise _validation_error(name, f"значение должно быть в диапазоне {minimum}..{maximum}")
    return value


def read_json_object(ctx: Any, *, allow_empty: bool = False) -> dict[str, Any]:
    data = ctx.read_body()
    if allow_empty and not data:
        return {}
    content_type = ctx.header("Content-Type") or ""
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise ApiError(415, "unsupported_media_type", "Требуется Content-Type: application/json")
    if not data:
        raise ApiError(400, "validation_error", "Некорректный JSON в теле запроса")
    try:
        text = data.decode("utf-8")
        obj = json.loads(text, parse_constant=_reject_json_constant)
    except (UnicodeDecodeError, ValueError):
        raise ApiError(400, "validation_error", "Некорректный JSON в теле запроса") from None
    if not isinstance(obj, dict):
        raise ApiError(400, "validation_error", "Некорректный JSON в теле запроса")
    return obj


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"недопустимая константа JSON: {value}")


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def call_service(
    fn: Any,
    *args: Any,
    conflict_message: str | None = None,
    not_found_message: str | None = None,
    **kwargs: Any,
) -> Any:
    """Вызывает метод фасада и переводит его исключения в ApiError."""
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        kind = service_error_kind(exc)
        if kind == "ValidationError":
            field = getattr(exc, "field", None)
            message = getattr(exc, "message", None) or str(exc) or "Некорректные данные"
            if field and not str(message).startswith("Поле "):
                message = f"Поле {field}: {message}"
            raise ApiError(400, "validation_error", str(message), field=field) from exc
        if kind == "NotFoundError":
            message = not_found_message
            if not message:
                resource = getattr(exc, "resource", None)
                message = {
                    "target": "Цель не найдена",
                    "user": "Пользователь не найден",
                    "incident": "Инцидент не найден",
                }.get(resource, "Ресурс не найден")
            raise ApiError(404, "not_found", message) from exc
        if kind == "AuthenticationError":
            raise ApiError(401, "invalid_credentials", "Неверный логин или пароль") from exc
        if kind == "ConflictError":
            message = conflict_message
            if not message:
                raw_reason = getattr(exc, "reason", None) or getattr(exc, "message", None)
                message = {
                    "username_taken": "Пользователь с таким именем уже существует",
                    "user_exists": "Пользователь с таким именем уже существует",
                    "last_admin": "Нельзя удалить последнего администратора",
                }.get(str(raw_reason), str(raw_reason) if raw_reason else "Конфликт данных")
            raise ApiError(409, "conflict", message) from exc
        raise


# ---------------------------------------------------------------------------
# Валидация TargetInput
# ---------------------------------------------------------------------------
def _validate_name(value: Any) -> str:
    if not isinstance(value, str):
        raise _validation_error("name", "ожидается строка")
    stripped = value.strip()
    if not (1 <= len(stripped) <= 100):
        raise _validation_error("name", "имя должно содержать от 1 до 100 символов")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in stripped):
        raise _validation_error("name", "имя не должно содержать управляющих символов")
    return stripped


def _validate_address(value: Any, port: int) -> str:
    if not isinstance(value, str):
        raise _validation_error("address", "ожидается строка")
    address = value.strip()
    if not (1 <= len(address) <= 255):
        raise _validation_error("address", "адрес должен содержать от 1 до 255 символов")
    if any(ord(ch) < 33 or ord(ch) == 127 for ch in address):
        raise _validation_error("address", "адрес не должен содержать пробелов и управляющих символов")
    if "://" in address:
        try:
            parts = urlsplit(address)
            explicit_port = parts.port
        except ValueError:
            raise _validation_error("address", "некорректный URL адреса") from None
        if parts.scheme.lower() not in ("http", "https"):
            raise _validation_error("address", "схема URL должна быть http или https")
        if not parts.hostname:
            raise _validation_error("address", "в URL должен быть указан хост")
        if parts.username is not None or parts.password is not None:
            raise _validation_error("address", "логин и пароль в адресе не допускаются")
        if explicit_port is not None and explicit_port != port:
            raise _validation_error(
                "address",
                f"порт в адресе ({explicit_port}) должен совпадать с полем port ({port})",
            )
        return address
    try:
        ipaddress.ip_address(address)
        return address
    except ValueError:
        pass
    if len(address) > 253:
        raise _validation_error("address", "доменное имя не должно превышать 253 символа")
    labels = address.split(".")
    for label in labels:
        if (
            not (1 <= len(label) <= 63)
            or not re.fullmatch(r"[A-Za-z0-9-]+", label)
            or label.startswith("-")
            or label.endswith("-")
        ):
            raise _validation_error("address", "адрес должен быть корректным URL, IP-адресом или доменом")
    return address


def validate_target_input(payload: dict[str, Any], config: Any) -> Any:
    monitoring = getattr(config, "monitoring", None)

    def _default(name: str, fallback: Any) -> Any:
        value = getattr(monitoring, name, fallback) if monitoring is not None else fallback
        return fallback if value is None else value

    if "name" not in payload or payload.get("name") is None:
        raise _validation_error("name", "поле обязательно")
    name = _validate_name(payload["name"])

    if "address" not in payload or payload.get("address") is None:
        raise _validation_error("address", "поле обязательно")

    port_raw = payload.get("port", 80)
    if not _is_int(port_raw) or not (1 <= int(port_raw) <= 65535):
        raise _validation_error("port", "порт должен быть целым числом от 1 до 65535")
    port = int(port_raw)
    address = _validate_address(payload["address"], port)

    checks_raw = payload.get("checks", ["http"])
    if not isinstance(checks_raw, list) or any(not isinstance(item, str) for item in checks_raw):
        raise _validation_error("checks", "допустимые виды проверок: dns, icmp, tcp, http")
    if not checks_raw:
        raise _validation_error("checks", "нужен хотя бы один вид проверки")
    if len(set(checks_raw)) != len(checks_raw):
        raise _validation_error("checks", "виды проверок не должны повторяться")
    if any(item not in CANONICAL_KINDS for item in checks_raw):
        raise _validation_error("checks", "допустимые виды проверок: dns, icmp, tcp, http")
    checks = tuple(kind for kind in CANONICAL_KINDS if kind in checks_raw)

    min_interval = float(_default("min_interval_s", 5.0))
    interval_raw = payload.get("interval_s", _default("default_interval_s", 30.0))
    if not _is_number(interval_raw):
        raise _validation_error("interval_s", "интервал должен быть числом")
    interval_s = float(interval_raw)
    if interval_s < min_interval:
        raise _validation_error(
            "interval_s", f"интервал должен быть не меньше {_fmt_number(min_interval)} с"
        )
    if interval_s > 86400:
        raise _validation_error("interval_s", "интервал должен быть не больше 86400 с")

    timeout_raw = payload.get("timeout_s", _default("default_timeout_s", 5.0))
    if not _is_number(timeout_raw):
        raise _validation_error("timeout_s", "таймаут должен быть числом")
    timeout_s = float(timeout_raw)
    if timeout_s <= 0 or timeout_s > 300:
        raise _validation_error("timeout_s", "таймаут должен быть больше 0 и не больше 300 с")

    failure_raw = payload.get("failure_threshold", _default("default_failure_threshold", 3))
    if not _is_int(failure_raw) or not (1 <= int(failure_raw) <= 100):
        raise _validation_error("failure_threshold", "порог N должен быть целым числом от 1 до 100")
    recovery_raw = payload.get("recovery_threshold", _default("default_recovery_threshold", 2))
    if not _is_int(recovery_raw) or not (1 <= int(recovery_raw) <= 100):
        raise _validation_error("recovery_threshold", "порог M должен быть целым числом от 1 до 100")

    def _optional_text(field: str, fallback: Any) -> str | None:
        value = payload.get(field, fallback)
        if value is None:
            return None
        if not isinstance(value, str):
            raise _validation_error(field, "ожидается строка или null")
        if not (1 <= len(value) <= 256):
            raise _validation_error(field, "строка должна содержать от 1 до 256 символов")
        return value

    expected_substring = _optional_text("expected_substring", None)
    forbidden_substring = _optional_text("forbidden_substring", None)

    enabled_raw = payload.get("enabled", True)
    if not isinstance(enabled_raw, bool):
        raise _validation_error("enabled", "ожидается логическое значение true или false")

    return TargetInput(
        name=name,
        address=address,
        port=port,
        checks=checks,
        interval_s=interval_s,
        timeout_s=timeout_s,
        failure_threshold=int(failure_raw),
        recovery_threshold=int(recovery_raw),
        expected_substring=expected_substring,
        forbidden_substring=forbidden_substring,
        enabled=enabled_raw,
    )


# ---------------------------------------------------------------------------
# Сериализация объектов API
# ---------------------------------------------------------------------------
def user_to_json(user: Any) -> dict[str, Any]:
    return {
        "id": getattr(user, "id", None),
        "username": getattr(user, "username", None),
        "role": getattr(user, "role", None),
        "created_at": getattr(user, "created_at", None),
    }


def session_response(session: Any) -> dict[str, Any]:
    return {
        "user": user_to_json(getattr(session, "user", None)),
        "csrf_token": getattr(session, "csrf_token", None),
        "expires_at": getattr(session, "expires_at", None),
    }


def target_status_to_json(status: Any) -> dict[str, Any]:
    target = getattr(status, "target", None)
    checks_src = list(getattr(target, "checks", ()) or ())
    checks = [kind for kind in CANONICAL_KINDS if kind in checks_src]
    for kind in checks_src:
        if kind not in checks:
            checks.append(kind)
    failure = getattr(status, "last_failure", None)
    last_failure = None
    if failure is not None:
        last_failure = {
            "kind": getattr(failure, "kind", None),
            "status": getattr(failure, "status", None),
        }
    return {
        "id": getattr(target, "id", None),
        "name": getattr(target, "name", None),
        "address": getattr(target, "address", None),
        "port": getattr(target, "port", None),
        "checks": checks,
        "interval_s": getattr(target, "interval_s", None),
        "timeout_s": getattr(target, "timeout_s", None),
        "failure_threshold": getattr(target, "failure_threshold", None),
        "recovery_threshold": getattr(target, "recovery_threshold", None),
        "expected_substring": getattr(target, "expected_substring", None),
        "forbidden_substring": getattr(target, "forbidden_substring", None),
        "enabled": getattr(target, "enabled", None),
        "created_at": getattr(target, "created_at", None),
        "updated_at": getattr(target, "updated_at", None),
        "state": getattr(status, "state", "UNKNOWN"),
        "open_incident_id": getattr(status, "open_incident_id", None),
        "last_run_at": getattr(status, "last_run_at", None),
        "last_run_success": getattr(status, "last_run_success", None),
        "last_response_ms": getattr(status, "last_response_ms", None),
        "last_failure": last_failure,
        "consecutive_successes": getattr(status, "consecutive_successes", 0),
        "consecutive_failures": getattr(status, "consecutive_failures", 0),
    }


def probe_to_json(probe: Any) -> dict[str, Any]:
    meta = getattr(probe, "meta", None)
    return {
        "kind": getattr(probe, "kind", None),
        "checked_at": getattr(probe, "checked_at", None),
        "status": getattr(probe, "status", None),
        "response_time_ms": getattr(probe, "response_time_ms", None),
        "details": getattr(probe, "details", ""),
        "meta": dict(meta) if isinstance(meta, dict) else {},
    }


def run_to_json(run: Any) -> dict[str, Any]:
    probes = list(getattr(run, "results", ()) or ())
    order = {kind: index for index, kind in enumerate(CANONICAL_KINDS)}
    probes.sort(key=lambda probe: order.get(getattr(probe, "kind", None), len(order)))
    return {
        "run_id": getattr(run, "run_id", None),
        "target_id": getattr(run, "target_id", None),
        "started_at": getattr(run, "started_at", None),
        "duration_ms": getattr(run, "duration_ms", None),
        "success": bool(getattr(run, "success", False)),
        "failure_kind": getattr(run, "failure_kind", None),
        "failure_status": getattr(run, "failure_status", None),
        "probes": [probe_to_json(probe) for probe in probes],
    }


def incident_to_json(incident: Any) -> dict[str, Any]:
    return {
        "id": getattr(incident, "id", None),
        "target_id": getattr(incident, "target_id", None),
        "target_name": getattr(incident, "target_name", None),
        "opened_at": getattr(incident, "opened_at", None),
        "closed_at": getattr(incident, "closed_at", None),
        "is_open": bool(getattr(incident, "is_open", False)),
        "duration_s": getattr(incident, "duration_s", None),
        "reason_kind": getattr(incident, "reason_kind", None),
        "reason_status": getattr(incident, "reason_status", None),
        "reason_details": getattr(incident, "reason_details", ""),
    }


def stats_to_json(stats: Any) -> dict[str, Any]:
    if stats is None:
        return dict(_EMPTY_STATS)
    if isinstance(stats, dict):
        return {
            "count": int(stats.get("count", 0)),
            "min_ms": stats.get("min_ms"),
            "avg_ms": stats.get("avg_ms"),
            "max_ms": stats.get("max_ms"),
            "p95_ms": stats.get("p95_ms"),
        }
    return {
        "count": int(getattr(stats, "count", 0)),
        "min_ms": getattr(stats, "min_ms", None),
        "avg_ms": getattr(stats, "avg_ms", None),
        "max_ms": getattr(stats, "max_ms", None),
        "p95_ms": getattr(stats, "p95_ms", None),
    }


def availability_to_json(report: Any) -> dict[str, Any]:
    source = getattr(report, "by_kind", None) or {}
    by_kind = {key: stats_to_json(source.get(key)) for key in ("run", "dns", "icmp", "tcp", "http")}
    intervals = []
    for item in getattr(report, "no_data_intervals", ()) or ():
        intervals.append(
            {
                "from": getattr(item, "from_utc", None),
                "to": getattr(item, "to_utc", None),
            }
        )
    kind_used = getattr(report, "kind_used", "http")
    response_time = getattr(report, "response_time", None)
    if response_time is None:
        response_time = by_kind.get(kind_used, dict(_EMPTY_STATS))
    meets_slo = getattr(report, "meets_slo", None)
    if meets_slo is None:
        meets_slo = False
    return {
        "target_id": getattr(report, "target_id", None),
        "from": getattr(report, "from_utc", None),
        "to": getattr(report, "to_utc", None),
        "total_runs": getattr(report, "total_runs", 0),
        "successful_runs": getattr(report, "successful_runs", 0),
        "failed_runs": getattr(report, "failed_runs", 0),
        "availability_pct": getattr(report, "availability_pct", None),
        "no_data": bool(getattr(report, "no_data", False)),
        "no_data_intervals": intervals,
        "kind_used": kind_used,
        "response_time": stats_to_json(response_time),
        "by_kind": by_kind,
        "slo_target_pct": getattr(report, "slo_target_pct", None),
        "meets_slo": bool(meets_slo),
    }


def chart_to_json(series: Any) -> dict[str, Any]:
    points = []
    for point in getattr(series, "points", ()) or ():
        points.append(
            {
                "t": getattr(point, "bucket_start", None),
                "total_runs": getattr(point, "total_runs", 0),
                "failed_runs": getattr(point, "failed_runs", 0),
                "avg_ms": getattr(point, "avg_ms", None),
                "min_ms": getattr(point, "min_ms", None),
                "max_ms": getattr(point, "max_ms", None),
                "p95_ms": getattr(point, "p95_ms", None),
            }
        )
    return {
        "target_id": getattr(series, "target_id", None),
        "from": getattr(series, "from_utc", None),
        "to": getattr(series, "to_utc", None),
        "bucket_s": getattr(series, "bucket_s", None),
        "points": points,
    }


# ---------------------------------------------------------------------------
# Аутентификация и сессии
# ---------------------------------------------------------------------------
def api_auth_csrf(ctx: Any) -> Response:
    token, created = auth.get_or_create_preauth_csrf(ctx)
    headers = [("Set-Cookie", auth.csrf_cookie_header(token))] if created else []
    return json_response(200, {"csrf_token": token}, headers=headers)


def api_auth_login(ctx: Any) -> Response:
    # 1. CSRF до входа: заголовок равен cookie monitor_csrf.
    if not auth.verify_login_csrf(ctx):
        logger.warning("Login CSRF validation failed from %s", ctx.client_ip)
        raise ApiError(403, "csrf_failed", "Неверный или отсутствующий CSRF-токен")

    # 2. Тело: размер/тип (413/415), JSON (400).
    payload = read_json_object(ctx)
    username = payload.get("username")
    if not isinstance(username, str):
        raise _validation_error("username", "ожидается строка")

    # 3. Ограничение попыток до проверки пароля (429 до 400/401).
    key = auth.LoginAttemptLimiter.make_key(username, ctx.client_ip)
    retry_after = ctx.limiter.retry_after(key)
    if retry_after is not None:
        logger.warning(
            "Login rate limit exceeded for user %s from %s",
            auth.safe_log(username),
            ctx.client_ip,
        )
        raise ApiError(
            429,
            "too_many_attempts",
            "Слишком много неудачных попыток входа. Повторите попытку позже.",
            headers=[("Retry-After", str(retry_after))],
        )

    password = payload.get("password")
    if not isinstance(password, str):
        raise _validation_error("password", "ожидается строка")

    # 4. Проверка учётных данных.
    try:
        session = ctx.service.login(
            username, password, ttl_s=int(ctx.config.server.session_ttl_s)
        )
    except Exception as exc:
        kind = service_error_kind(exc)
        if kind == "AuthenticationError":
            ctx.limiter.record_failure(key)
            logger.warning(
                "Login failed for user %s from %s", auth.safe_log(username), ctx.client_ip
            )
            raise ApiError(401, "invalid_credentials", "Неверный логин или пароль") from exc
        if kind == "ValidationError":
            field = getattr(exc, "field", None)
            message = getattr(exc, "message", None) or str(exc)
            raise ApiError(400, "validation_error", str(message), field=field) from exc
        raise

    ctx.limiter.reset(key)
    logger.info("Login succeeded for user %s from %s", auth.safe_log(username), ctx.client_ip)
    max_age = int(ctx.config.server.session_ttl_s)
    headers = [
        ("Set-Cookie", auth.session_cookie_header(session.token, max_age)),
        ("Set-Cookie", auth.csrf_cookie_header(session.csrf_token)),
    ]
    return json_response(200, session_response(session), headers=headers)


def api_auth_logout(ctx: Any) -> Response:
    session, token = auth.require_api_session(ctx)
    auth.require_csrf(ctx, session)
    call_service(ctx.service.logout, token)
    username = getattr(getattr(session, "user", None), "username", "?")
    logger.info("Logout for user %s", auth.safe_log(username))
    headers = [
        ("Set-Cookie", auth.clear_session_cookie_header()),
        ("Set-Cookie", auth.clear_csrf_cookie_header()),
    ]
    return json_response(200, {"status": "ok"}, headers=headers)


def api_auth_session(ctx: Any) -> Response:
    session, _token = auth.require_api_session(ctx)
    return json_response(200, session_response(session))


# ---------------------------------------------------------------------------
# Цели
# ---------------------------------------------------------------------------
def api_targets_list(ctx: Any) -> Response:
    auth.require_api_session(ctx)
    params = query_params(ctx)
    include_disabled = True
    if "include_disabled" in params:
        raw = params["include_disabled"]
        if raw == "true":
            include_disabled = True
        elif raw == "false":
            include_disabled = False
        else:
            raise _validation_error("include_disabled", "ожидается true или false")
    statuses = call_service(ctx.service.list_statuses, include_disabled=include_disabled)
    items = sorted(statuses, key=lambda status: getattr(getattr(status, "target", None), "id", 0))
    return json_response(
        200, {"items": [target_status_to_json(item) for item in items], "total": len(items)}
    )


def api_target_create(ctx: Any) -> Response:
    session, _token = auth.require_api_session(ctx)
    auth.require_csrf(ctx, session)
    auth.require_admin(session)
    payload = read_json_object(ctx)
    data = validate_target_input(payload, ctx.config)
    created = call_service(ctx.service.create_target, data)
    status = call_service(ctx.service.get_status, created.id)
    logger.info(
        "Target %s created by user %s",
        getattr(created, "id", "?"),
        auth.safe_log(getattr(getattr(session, "user", None), "username", "?")),
    )
    return json_response(
        201,
        target_status_to_json(status),
        headers=[("Location", f"/api/targets/{created.id}")],
    )


def api_target_get(ctx: Any, params: dict[str, str]) -> Response:
    auth.require_api_session(ctx)
    target_id = int(params["id"])
    status = call_service(ctx.service.get_status, target_id)
    return json_response(200, target_status_to_json(status))


def api_target_update(ctx: Any, params: dict[str, str]) -> Response:
    session, _token = auth.require_api_session(ctx)
    auth.require_csrf(ctx, session)
    auth.require_admin(session)
    target_id = int(params["id"])
    payload = read_json_object(ctx)
    data = validate_target_input(payload, ctx.config)
    updated = call_service(ctx.service.update_target, target_id, data)
    status = call_service(ctx.service.get_status, updated.id)
    logger.info(
        "Target %s updated by user %s",
        target_id,
        auth.safe_log(getattr(getattr(session, "user", None), "username", "?")),
    )
    return json_response(200, target_status_to_json(status))


def api_target_delete(ctx: Any, params: dict[str, str]) -> Response:
    session, _token = auth.require_api_session(ctx)
    auth.require_csrf(ctx, session)
    auth.require_admin(session)
    target_id = int(params["id"])
    call_service(ctx.service.delete_target, target_id)
    logger.info(
        "Target %s deleted by user %s",
        target_id,
        auth.safe_log(getattr(getattr(session, "user", None), "username", "?")),
    )
    return Response(status=204, body=b"", content_type=None, cache_control="no-store")


def _api_target_set_enabled(ctx: Any, params: dict[str, str], enabled: bool) -> Response:
    session, _token = auth.require_api_session(ctx)
    auth.require_csrf(ctx, session)
    auth.require_admin(session)
    target_id = int(params["id"])
    read_json_object(ctx, allow_empty=True)
    updated = call_service(ctx.service.set_target_enabled, target_id, enabled)
    status = call_service(ctx.service.get_status, updated.id)
    logger.info(
        "Target %s %s by user %s",
        target_id,
        "enabled" if enabled else "disabled",
        auth.safe_log(getattr(getattr(session, "user", None), "username", "?")),
    )
    return json_response(200, target_status_to_json(status))


def api_target_enable(ctx: Any, params: dict[str, str]) -> Response:
    return _api_target_set_enabled(ctx, params, True)


def api_target_disable(ctx: Any, params: dict[str, str]) -> Response:
    return _api_target_set_enabled(ctx, params, False)


# ---------------------------------------------------------------------------
# История, доступность, график, CSV
# ---------------------------------------------------------------------------
def api_target_history(ctx: Any, params: dict[str, str]) -> Response:
    auth.require_api_session(ctx)
    target_id = int(params["id"])
    query = query_params(ctx)
    from_utc, to_utc = resolve_period(query, ctx.config)
    max_limit = int(getattr(ctx.config.server, "history_max_limit", 1000))
    limit = parse_int_param(query, "limit", 100, 1, max_limit)
    offset = parse_int_param(query, "offset", 0, 0, None)
    page = call_service(
        ctx.service.get_history,
        target_id,
        from_utc,
        to_utc,
        limit=limit,
        offset=offset,
    )
    items = sorted(
        page.items,
        key=lambda run: (getattr(run, "started_at", ""), getattr(run, "run_id", 0)),
    )
    return json_response(
        200,
        {
            "target_id": target_id,
            "from": from_utc,
            "to": to_utc,
            "total": page.total,
            "limit": page.limit,
            "offset": page.offset,
            "items": [run_to_json(run) for run in items],
        },
    )


def api_target_availability(ctx: Any, params: dict[str, str]) -> Response:
    auth.require_api_session(ctx)
    target_id = int(params["id"])
    query = query_params(ctx)
    from_utc, to_utc = resolve_period(query, ctx.config)
    kind = query.get("kind")
    if kind is not None and kind not in CANONICAL_KINDS:
        raise _validation_error("kind", "допустимые виды проверок: dns, icmp, tcp, http")
    report = call_service(
        ctx.service.get_availability,
        target_id,
        from_utc,
        to_utc,
        kind=kind,
    )
    return json_response(200, availability_to_json(report))


def api_target_chart(ctx: Any, params: dict[str, str]) -> Response:
    auth.require_api_session(ctx)
    target_id = int(params["id"])
    query = query_params(ctx)
    from_utc, to_utc = resolve_period(query, ctx.config)
    default_points = int(getattr(ctx.config.reporting, "chart_max_points", 240))
    points = parse_int_param(query, "points", default_points, 10, 2000)
    series = call_service(
        ctx.service.get_chart,
        target_id,
        from_utc,
        to_utc,
        max_points=points,
    )
    return json_response(200, chart_to_json(series))


def api_target_history_csv(ctx: Any, params: dict[str, str]) -> Response:
    auth.require_api_session(ctx)
    target_id = int(params["id"])
    query = query_params(ctx)
    from_utc, to_utc = resolve_period(query, ctx.config)
    csv_text = call_service(ctx.service.export_history_csv, target_id, from_utc, to_utc)
    if isinstance(csv_text, bytes):
        body = csv_text
    else:
        body = str(csv_text).encode("utf-8")
    return Response(
        status=200,
        body=body,
        content_type="text/csv; charset=utf-8",
        headers=[
            ("Content-Disposition", f'attachment; filename="target_{target_id}_history.csv"')
        ],
        cache_control="no-store",
    )


# ---------------------------------------------------------------------------
# Инциденты
# ---------------------------------------------------------------------------
def api_incidents(ctx: Any) -> Response:
    auth.require_api_session(ctx)
    query = query_params(ctx)
    target_id: int | None = None
    if "target_id" in query:
        target_id = parse_int_param(query, "target_id", None, 1, None)
    status = query.get("status", "all")
    if status not in ("all", "open", "closed"):
        raise _validation_error("status", "допустимые значения: all, open, closed")
    from_utc, to_utc = resolve_period(query, ctx.config)
    max_limit = int(getattr(ctx.config.server, "history_max_limit", 1000))
    limit = parse_int_param(query, "limit", 100, 1, max_limit)
    offset = parse_int_param(query, "offset", 0, 0, None)
    page = call_service(
        ctx.service.list_incidents,
        target_id=target_id,
        status=status,
        from_utc=from_utc,
        to_utc=to_utc,
        limit=limit,
        offset=offset,
    )
    items = sorted(
        page.items,
        key=lambda incident: (getattr(incident, "opened_at", ""), getattr(incident, "id", 0)),
        reverse=True,
    )
    return json_response(
        200,
        {
            "items": [incident_to_json(item) for item in items],
            "total": page.total,
            "limit": page.limit,
            "offset": page.offset,
        },
    )


# ---------------------------------------------------------------------------
# Пользователи
# ---------------------------------------------------------------------------
def api_users_list(ctx: Any) -> Response:
    session, _token = auth.require_api_session(ctx)
    auth.require_admin(session)
    users = call_service(ctx.service.list_users)
    items = sorted(users, key=lambda user: getattr(user, "id", 0))
    return json_response(
        200, {"items": [user_to_json(user) for user in items], "total": len(items)}
    )


def _validate_username(value: Any) -> str:
    if not isinstance(value, str) or not _USERNAME_RE.match(value):
        raise _validation_error(
            "username", "логин должен содержать 3–32 символа A-Z, a-z, 0-9, «_», «.», «-»"
        )
    return value


def _validate_password(value: Any, field: str) -> str:
    if not isinstance(value, str) or not (8 <= len(value) <= 128):
        raise _validation_error(field, "пароль должен содержать от 8 до 128 символов")
    return value


def api_users_create(ctx: Any) -> Response:
    session, _token = auth.require_api_session(ctx)
    auth.require_csrf(ctx, session)
    auth.require_admin(session)
    payload = read_json_object(ctx)
    username = _validate_username(payload.get("username"))
    password = _validate_password(payload.get("password"), "password")
    role = payload.get("role", "viewer")
    if role not in ("admin", "viewer"):
        raise _validation_error("role", "допустимые роли: admin, viewer")
    user = call_service(
        ctx.service.create_user,
        username,
        password,
        role,
        conflict_message="Пользователь с таким именем уже существует",
    )
    logger.info(
        "User %s created by user %s",
        auth.safe_log(username),
        auth.safe_log(getattr(getattr(session, "user", None), "username", "?")),
    )
    return json_response(
        201,
        user_to_json(user),
        headers=[("Location", f"/api/users/{user.id}")],
    )


def api_user_password(ctx: Any, params: dict[str, str]) -> Response:
    session, _token = auth.require_api_session(ctx)
    auth.require_csrf(ctx, session)
    auth.require_admin(session)
    user_id = int(params["id"])
    payload = read_json_object(ctx)
    new_password = _validate_password(payload.get("new_password"), "new_password")
    call_service(ctx.service.change_password, user_id, new_password)
    logger.info(
        "Password changed for user id %s by user %s",
        user_id,
        auth.safe_log(getattr(getattr(session, "user", None), "username", "?")),
    )
    return json_response(200, {"status": "ok"})


def api_user_delete(ctx: Any, params: dict[str, str]) -> Response:
    session, _token = auth.require_api_session(ctx)
    auth.require_csrf(ctx, session)
    auth.require_admin(session)
    user_id = int(params["id"])
    call_service(
        ctx.service.delete_user,
        user_id,
        conflict_message="Нельзя удалить последнего администратора",
    )
    logger.info(
        "User id %s deleted by user %s",
        user_id,
        auth.safe_log(getattr(getattr(session, "user", None), "username", "?")),
    )
    return Response(status=204, body=b"", content_type=None, cache_control="no-store")


# ---------------------------------------------------------------------------
# Регистрация маршрутов
# ---------------------------------------------------------------------------
def register_routes(router: Router) -> None:
    id_pattern = r"[1-9][0-9]*"

    router.add("GET", "/api/auth/csrf", api_auth_csrf)
    router.add("POST", "/api/auth/login", api_auth_login)
    router.add("POST", "/api/auth/logout", api_auth_logout)
    router.add("GET", "/api/auth/session", api_auth_session)

    router.add("GET", "/api/targets", api_targets_list)
    router.add("POST", "/api/targets", api_target_create)
    router.add("GET", f"/api/targets/{{id:{id_pattern}}}", api_target_get)
    router.add("PUT", f"/api/targets/{{id:{id_pattern}}}", api_target_update)
    router.add("DELETE", f"/api/targets/{{id:{id_pattern}}}", api_target_delete)
    router.add("POST", f"/api/targets/{{id:{id_pattern}}}/enable", api_target_enable)
    router.add("POST", f"/api/targets/{{id:{id_pattern}}}/disable", api_target_disable)
    router.add("GET", f"/api/targets/{{id:{id_pattern}}}/history", api_target_history)
    router.add("GET", f"/api/targets/{{id:{id_pattern}}}/availability", api_target_availability)
    router.add("GET", f"/api/targets/{{id:{id_pattern}}}/chart", api_target_chart)
    router.add("GET", f"/api/targets/{{id:{id_pattern}}}/history.csv", api_target_history_csv)

    router.add("GET", "/api/incidents", api_incidents)

    router.add("GET", "/api/users", api_users_list)
    router.add("POST", "/api/users", api_users_create)
    router.add("POST", f"/api/users/{{id:{id_pattern}}}/password", api_user_password)
    router.add("DELETE", f"/api/users/{{id:{id_pattern}}}", api_user_delete)
