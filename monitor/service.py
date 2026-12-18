# -*- coding: utf-8 -*-
"""Фасад ядра MonitorService (раздел 8 docs/architecture.md)."""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import ipaddress
import logging
import math
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any, Sequence
from urllib.parse import urlsplit

from . import probes
from .models import (
    PROBE_KINDS,
    USER_ROLES,
    AppConfig,
    AuthenticationError,
    AvailabilityReport,
    ChartSeries,
    Clock,
    IncidentPage,
    IncidentStatus,
    NotFoundError,
    ProbeKind,
    RunPage,
    RunResult,
    Session,
    StopReason,
    SystemClock,
    Target,
    TargetInput,
    TargetStatus,
    User,
    UserRole,
    ValidationError,
    format_utc,
    parse_utc,
)
from .notifier import Notifier
from .scheduler import Scheduler
from .storage import Storage

logger = logging.getLogger("monitor.service")

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
_HOST_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _hash_password(password: str, salt: bytes, iterations: int) -> str:
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, int(iterations), dklen=32
    )
    return digest.hex()


def _format_duration(value: float) -> str:
    text = f"{round(float(value), 3):.3f}".rstrip("0").rstrip(".")
    if text in ("", "-0"):
        text = "0"
    return text


class MonitorService:
    """Единственная публичная точка входа в ядро мониторинга."""

    def __init__(self, config: AppConfig, clock: Clock | None = None) -> None:
        self._config = config
        self._clock: Clock = clock or SystemClock()
        self.storage = Storage(config, self._clock)
        self._lock = threading.RLock()
        self._running = False
        self._scheduler: Scheduler | None = None
        self._notifier: Notifier | None = None
        self._maint_stop: threading.Event | None = None
        self._maint_thread: threading.Thread | None = None
        self._overlaps_snapshot = 0

    # ------------------------------------------------------------------
    # Свойства
    # ------------------------------------------------------------------
    @property
    def config(self) -> AppConfig:
        return self._config

    @property
    def running(self) -> bool:
        return self._running

    @property
    def overlaps_total(self) -> int:
        scheduler = self._scheduler
        if scheduler is not None:
            return scheduler.overlaps_total
        return int(self._overlaps_snapshot)

    # ------------------------------------------------------------------
    # Жизненный цикл
    # ------------------------------------------------------------------
    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self.storage.ensure_schema()
            self.storage.open_writer()
            self.storage.set_persistent_mode(True)
            notifier = Notifier(self._config, self._clock)
            scheduler: Scheduler | None = None
            try:
                notifier.start()
                self.storage.set_notifier(notifier)
                self.storage.close_dangling_intervals()
                now_iso = format_utc(self._clock.now())
                self.storage.open_interval(now_iso)
                scheduler = Scheduler(
                    self._config, self.storage, self._clock, notifier=notifier
                )
                scheduler.refresh_targets()
                scheduler.start()
                self._scheduler = scheduler
                self._notifier = notifier
                self._overlaps_snapshot = 0
                self._running = True
                self._start_maintenance_thread()
            except Exception:
                if scheduler is not None:
                    try:
                        scheduler.stop(1.0)
                    except Exception:
                        pass
                try:
                    notifier.stop(1.0)
                except Exception:
                    pass
                try:
                    self.storage.set_notifier(None)
                    self.storage.close_writer(1.0)
                except Exception:
                    pass
                self.storage.set_persistent_mode(False)
                self._scheduler = None
                self._notifier = None
                self._running = False
                raise

    def _start_maintenance_thread(self) -> None:
        stop_event = threading.Event()
        self._maint_stop = stop_event
        thread = threading.Thread(
            target=self._maintenance_loop,
            args=(stop_event,),
            name="monitor-maintenance",
            daemon=True,
        )
        self._maint_thread = thread
        thread.start()

    def _maintenance_loop(self, stop_event: threading.Event) -> None:
        interval = max(0.5, float(self._config.database.maintenance_interval_s))
        while not stop_event.is_set():
            try:
                self.storage.run_maintenance()
            except Exception as exc:
                logger.error(
                    "Maintenance cycle failed: %s: %s", type(exc).__name__, exc
                )
            if stop_event.wait(interval):
                break

    def stop(self, timeout: float = 5.0, *, reason: StopReason = "normal") -> None:
        with self._lock:
            scheduler = self._scheduler
            notifier = self._notifier
            maint_stop = self._maint_stop
            if (
                not self._running
                and scheduler is None
                and notifier is None
                and not self.storage.writer_running
            ):
                return
            self._running = False
            if scheduler is not None:
                self._overlaps_snapshot = scheduler.overlaps_total
            self._scheduler = None
            self._notifier = None
            self._maint_stop = None
            self._maint_thread = None

        budget = max(0.0, float(timeout))
        deadline = time.monotonic() + budget
        scheduler_budget = (
            max(0.0, budget - min(0.3, budget * 0.25)) if budget > 0 else 0.0
        )
        if maint_stop is not None:
            maint_stop.set()
        if scheduler is not None:
            try:
                scheduler.stop(timeout=scheduler_budget)
            except Exception as exc:
                logger.warning("Scheduler stop issue: %s", exc)

        if self.storage.writer_running:
            try:
                remaining = max(0.0, deadline - time.monotonic())
                future = self.storage.submit(
                    self.storage._cmd_close_interval,
                    format_utc(self._clock.now()),
                    str(reason),
                )
                future.result(timeout=min(0.5, remaining))
            except Exception as exc:
                logger.warning("Could not close monitor interval cleanly: %s", exc)

        if notifier is not None:
            remaining = max(0.0, deadline - time.monotonic())
            try:
                notifier.stop(timeout=remaining)
            except Exception as exc:
                logger.warning("Notifier stop issue: %s", exc)

        remaining = max(0.0, deadline - time.monotonic())
        self.storage.close_writer(timeout=remaining)
        self.storage.set_notifier(None)
        self.storage.set_persistent_mode(False)

    def run_once(self, target_ids: Sequence[int] | None = None) -> list[RunResult]:
        if target_ids is None:
            targets = self.list_targets(include_disabled=False)
        else:
            unique_ids: list[int] = []
            for raw_id in target_ids:
                tid = int(raw_id)
                if tid not in unique_ids:
                    unique_ids.append(tid)
            unique_ids.sort()
            targets = [self.get_target(tid) for tid in unique_ids]
        if not targets:
            return []
        targets = sorted(targets, key=lambda t: t.id)

        was_running = self._running
        temp_notifier: Notifier | None = None
        temp_writer = False
        if not was_running:
            self.storage.ensure_schema()
            self.storage.open_writer()
            temp_writer = True
            temp_notifier = Notifier(self._config, self._clock)
            temp_notifier.start()
            self.storage.set_notifier(temp_notifier)
            self.storage.open_interval(format_utc(self._clock.now()))

        try:
            max_workers = max(
                1, min(len(targets), int(self._config.monitoring.workers))
            )
            runs_by_target: dict[int, RunResult] = {}
            with ThreadPoolExecutor(
                max_workers=max_workers, thread_name_prefix="monitor-worker"
            ) as executor:
                futures = {
                    executor.submit(probes.run_run, target, self._clock): target
                    for target in targets
                }
                for future, target in futures.items():
                    runs_by_target[target.id] = future.result()

            saved: list[RunResult] = []
            for target in targets:
                saved.append(
                    self.storage.save_run(
                        runs_by_target[target.id],
                        target,
                        format_utc(self._clock.now()),
                    )
                )
            return saved
        finally:
            if not was_running:
                try:
                    self.storage.close_interval(
                        format_utc(self._clock.now()), "normal"
                    )
                except Exception as exc:
                    logger.warning("Could not close temporary interval: %s", exc)
                if temp_notifier is not None:
                    try:
                        temp_notifier.stop(timeout=1.0)
                    except Exception:
                        pass
                self.storage.set_notifier(None)
                if temp_writer:
                    self.storage.close_writer(timeout=5.0)

    def run_maintenance(self) -> None:
        self.storage.run_maintenance()

    def backup_database(self, destination_path: str) -> None:
        self.storage.backup_database(destination_path)

    # ------------------------------------------------------------------
    # Валидация цели
    # ------------------------------------------------------------------
    def _validate_checks(self, raw: Any) -> tuple[ProbeKind, ...]:
        if isinstance(raw, (str, bytes)) or raw is None:
            raise ValidationError("Поле checks: требуется непустой список видов проверок", field="checks")
        try:
            items = list(raw)
        except TypeError as exc:
            raise ValidationError("Поле checks: требуется список видов проверок", field="checks") from exc
        if not items:
            raise ValidationError("Поле checks: список не должен быть пустым", field="checks")
        seen: set[str] = set()
        for item in items:
            if not isinstance(item, str) or item not in PROBE_KINDS:
                raise ValidationError(
                    "Поле checks: недопустимый вид проверки", field="checks"
                )
            if item in seen:
                raise ValidationError(
                    "Поле checks: виды проверок не должны повторяться", field="checks"
                )
            seen.add(item)
        return tuple(kind for kind in ("dns", "icmp", "tcp", "http") if kind in seen)  # type: ignore[return-value]

    @staticmethod
    def _validate_address(raw_address: Any, port: int) -> str:
        if not isinstance(raw_address, str):
            raise ValidationError("Поле address: ожидается строка", field="address")
        address = raw_address.strip()
        if len(address) < 1 or len(address) > 255:
            raise ValidationError(
                "Поле address: длина должна быть от 1 до 255 символов",
                field="address",
            )
        for ch in address:
            if ch.isspace() or ord(ch) < 32:
                raise ValidationError(
                    "Поле address: пробелы и управляющие символы недопустимы",
                    field="address",
                )
        if "://" in address:
            try:
                parts = urlsplit(address)
            except ValueError as exc:
                raise ValidationError("Поле address: некорректный URL", field="address") from exc
            if parts.scheme.lower() not in ("http", "https"):
                raise ValidationError(
                    "Поле address: схема URL должна быть http или https",
                    field="address",
                )
            if not parts.hostname:
                raise ValidationError(
                    "Поле address: URL должен содержать имя хоста", field="address"
                )
            if parts.username is not None or parts.password is not None or "@" in parts.netloc:
                raise ValidationError(
                    "Поле address: логин и пароль в URL недопустимы", field="address"
                )
            try:
                explicit_port = parts.port
            except ValueError as exc:
                raise ValidationError(
                    "Поле address: некорректный порт в URL", field="address"
                ) from exc
            if explicit_port is not None and int(explicit_port) != int(port):
                raise ValidationError(
                    "Поле address: порт в URL должен совпадать с port",
                    field="address",
                )
            return address

        try:
            ipaddress.ip_address(address)
            return address
        except ValueError:
            pass
        if len(address) > 253:
            raise ValidationError(
                "Поле address: имя хоста длиннее 253 символов", field="address"
            )
        for label in address.split("."):
            if not label or len(label) > 63 or not _HOST_LABEL_RE.match(label):
                raise ValidationError(
                    "Поле address: некорректный IP-адрес или доменное имя",
                    field="address",
                )
        return address

    def _validate_target_input(self, data: Any) -> TargetInput:
        name = getattr(data, "name", None)
        if not isinstance(name, str):
            raise ValidationError("Поле name: ожидается строка", field="name")
        name_text = name.strip()
        if len(name_text) < 1 or len(name_text) > 100:
            raise ValidationError(
                "Поле name: длина должна быть от 1 до 100 символов", field="name"
            )
        if any(ord(ch) < 32 for ch in name_text):
            raise ValidationError(
                "Поле name: управляющие символы недопустимы", field="name"
            )

        port = getattr(data, "port", 80)
        if not _is_int(port) or not (1 <= int(port) <= 65535):
            raise ValidationError(
                "Поле port: целое число в диапазоне 1..65535", field="port"
            )

        address = self._validate_address(getattr(data, "address", None), int(port))
        checks = self._validate_checks(getattr(data, "checks", None))

        interval_s = getattr(data, "interval_s", None)
        min_interval = float(self._config.monitoring.min_interval_s)
        if not _is_number(interval_s):
            raise ValidationError("Поле interval_s: ожидается число", field="interval_s")
        if float(interval_s) < min_interval or float(interval_s) > 86400:
            raise ValidationError(
                f"Поле interval_s: значение должно быть в диапазоне {min_interval:g}..86400",
                field="interval_s",
            )

        timeout_s = getattr(data, "timeout_s", None)
        if not _is_number(timeout_s):
            raise ValidationError("Поле timeout_s: ожидается число", field="timeout_s")
        if float(timeout_s) <= 0 or float(timeout_s) > 300:
            raise ValidationError(
                "Поле timeout_s: значение должно быть больше 0 и не больше 300",
                field="timeout_s",
            )

        failure_threshold = getattr(data, "failure_threshold", None)
        if not _is_int(failure_threshold) or not (1 <= int(failure_threshold) <= 100):
            raise ValidationError(
                "Поле failure_threshold: целое число в диапазоне 1..100",
                field="failure_threshold",
            )
        recovery_threshold = getattr(data, "recovery_threshold", None)
        if not _is_int(recovery_threshold) or not (1 <= int(recovery_threshold) <= 100):
            raise ValidationError(
                "Поле recovery_threshold: целое число в диапазоне 1..100",
                field="recovery_threshold",
            )

        def check_substring(value: Any, field: str) -> str | None:
            if value is None:
                return None
            if not isinstance(value, str) or not (1 <= len(value) <= 256):
                raise ValidationError(
                    f"Поле {field}: None или строка длиной 1..256",
                    field=field,
                )
            return value

        expected = check_substring(
            getattr(data, "expected_substring", None), "expected_substring"
        )
        forbidden = check_substring(
            getattr(data, "forbidden_substring", None), "forbidden_substring"
        )

        enabled = getattr(data, "enabled", True)
        if not isinstance(enabled, bool):
            raise ValidationError("Поле enabled: ожидается логическое значение", field="enabled")

        return TargetInput(
            name=name_text,
            address=address,
            port=int(port),
            checks=checks,
            interval_s=float(interval_s),
            timeout_s=float(timeout_s),
            failure_threshold=int(failure_threshold),
            recovery_threshold=int(recovery_threshold),
            expected_substring=expected,
            forbidden_substring=forbidden,
            enabled=enabled,
        )

    def _refresh_scheduler(self) -> None:
        scheduler = self._scheduler
        if scheduler is not None and self._running:
            try:
                scheduler.refresh_targets()
            except Exception as exc:
                logger.error("Scheduler refresh failed: %s: %s", type(exc).__name__, exc)

    # ------------------------------------------------------------------
    # Цели
    # ------------------------------------------------------------------
    def list_targets(self, include_disabled: bool = True) -> list[Target]:
        return self.storage.list_targets(include_disabled=include_disabled)

    def get_target(self, target_id: int) -> Target:
        return self.storage.get_target(int(target_id))

    def create_target(self, data: TargetInput) -> Target:
        validated = self._validate_target_input(data)
        target = self.storage.create_target(validated, format_utc(self._clock.now()))
        self._refresh_scheduler()
        return target

    def update_target(self, target_id: int, data: TargetInput) -> Target:
        validated = self._validate_target_input(data)
        target = self.storage.update_target(
            int(target_id), validated, format_utc(self._clock.now())
        )
        self._refresh_scheduler()
        return target

    def set_target_enabled(self, target_id: int, enabled: bool) -> Target:
        if not isinstance(enabled, bool):
            raise ValidationError(
                "Поле enabled: ожидается логическое значение", field="enabled"
            )
        target = self.storage.set_target_enabled(
            int(target_id), enabled, format_utc(self._clock.now())
        )
        self._refresh_scheduler()
        return target

    def delete_target(self, target_id: int) -> None:
        self.storage.delete_target(int(target_id), format_utc(self._clock.now()))
        self._refresh_scheduler()

    # ------------------------------------------------------------------
    # Состояние
    # ------------------------------------------------------------------
    def get_status(self, target_id: int) -> TargetStatus:
        return self.storage.get_status(int(target_id))

    def list_statuses(self, include_disabled: bool = True) -> list[TargetStatus]:
        return self.storage.list_statuses(include_disabled=include_disabled)

    # ------------------------------------------------------------------
    # История и показатели
    # ------------------------------------------------------------------
    @staticmethod
    def _validate_range(from_utc: Any, to_utc: Any) -> None:
        from_dt = parse_utc(from_utc, field="from")
        to_dt = parse_utc(to_utc, field="to")
        if from_dt > to_dt:
            raise ValidationError(
                "Поле from: начало периода больше конца периода", field="from"
            )

    @staticmethod
    def _validate_limit_offset(
        limit: Any, offset: Any, *, max_limit: int = 1000
    ) -> None:
        if not _is_int(limit) or not (1 <= int(limit) <= int(max_limit)):
            raise ValidationError(
                f"Поле limit: целое число в диапазоне 1..{max_limit}", field="limit"
            )
        if not _is_int(offset) or int(offset) < 0:
            raise ValidationError(
                "Поле offset: целое число не меньше 0", field="offset"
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
        self._validate_range(from_utc, to_utc)
        self._validate_limit_offset(
            limit, offset, max_limit=int(self._config.server.history_max_limit)
        )
        target = self.get_target(target_id)
        return self.storage.get_history(
            target.id, from_utc, to_utc, limit=int(limit), offset=int(offset)
        )

    def export_history_csv(
        self, target_id: int, from_utc: str, to_utc: str
    ) -> str:
        self._validate_range(from_utc, to_utc)
        target = self.get_target(target_id)
        runs = self.storage.fetch_all_runs(target.id, from_utc, to_utc)
        buffer = io.StringIO()
        writer = csv.writer(
            buffer, lineterminator="\n", quoting=csv.QUOTE_MINIMAL
        )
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
            statuses = {result.kind: result.status for result in run.results}
            writer.writerow(
                [
                    run.run_id,
                    run.target_id,
                    run.started_at,
                    _format_duration(run.duration_ms),
                    "1" if run.success else "0",
                    run.failure_kind or "",
                    run.failure_status or "",
                    statuses.get("dns", ""),
                    statuses.get("icmp", ""),
                    statuses.get("tcp", ""),
                    statuses.get("http", ""),
                ]
            )
        return buffer.getvalue()

    def get_availability(
        self,
        target_id: int,
        from_utc: str,
        to_utc: str,
        *,
        kind: ProbeKind | None = None,
    ) -> AvailabilityReport:
        self._validate_range(from_utc, to_utc)
        if kind is not None and (not isinstance(kind, str) or kind not in PROBE_KINDS):
            raise ValidationError(
                "Поле kind: недопустимый вид проверки", field="kind"
            )
        target = self.get_target(target_id)
        return self.storage.availability_report(
            target,
            from_utc,
            to_utc,
            kind,
            float(self._config.reporting.slo_target_pct),
        )

    def get_chart(
        self,
        target_id: int,
        from_utc: str,
        to_utc: str,
        *,
        max_points: int | None = None,
    ) -> ChartSeries:
        self._validate_range(from_utc, to_utc)
        if max_points is None:
            max_points = int(self._config.reporting.chart_max_points)
        if not _is_int(max_points) or not (10 <= int(max_points) <= 2000):
            raise ValidationError(
                "Поле max_points: целое число в диапазоне 10..2000",
                field="max_points",
            )
        target = self.get_target(target_id)
        return self.storage.chart_series(
            target, from_utc, to_utc, int(max_points)
        )

    def list_incidents(
        self,
        *,
        target_id: int | None = None,
        status: IncidentStatus = "all",
        from_utc: str | None = None,
        to_utc: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> IncidentPage:
        if status not in ("open", "closed", "all"):
            raise ValidationError(
                "Поле status: допустимые значения: open, closed, all",
                field="status",
            )
        self._validate_limit_offset(limit, offset, max_limit=1000)
        if from_utc is not None:
            parse_utc(from_utc, field="from")
        if to_utc is not None:
            parse_utc(to_utc, field="to")
        if from_utc is not None and to_utc is not None:
            if parse_utc(from_utc, field="from") > parse_utc(to_utc, field="to"):
                raise ValidationError(
                    "Поле from: начало периода больше конца периода", field="from"
                )
        return self.storage.list_incidents(
            target_id=target_id,
            status=status,
            from_utc=from_utc,
            to_utc=to_utc,
            limit=int(limit),
            offset=int(offset),
        )

    # ------------------------------------------------------------------
    # Пользователи и сессии
    # ------------------------------------------------------------------
    @staticmethod
    def _validate_username(username: Any) -> str:
        if not isinstance(username, str) or not _USERNAME_RE.match(username):
            raise ValidationError(
                "Поле username: 3–32 символа [A-Za-z0-9_.-]", field="username"
            )
        return username

    @staticmethod
    def _validate_password(password: Any) -> str:
        if not isinstance(password, str) or not (8 <= len(password) <= 128):
            raise ValidationError(
                "Поле password: длина пароля должна быть от 8 до 128 символов",
                field="password",
            )
        return password

    @staticmethod
    def _validate_role(role: Any) -> UserRole:
        if not isinstance(role, str) or role not in USER_ROLES:
            raise ValidationError(
                "Поле role: допустимые значения: admin, viewer", field="role"
            )
        return role  # type: ignore[return-value]

    def create_user(
        self, username: str, password: str, role: UserRole = "viewer"
    ) -> User:
        username_text = self._validate_username(username)
        self._validate_password(password)
        role_value = self._validate_role(role)
        iterations = max(200000, int(self._config.security.pbkdf2_iterations))
        salt = secrets.token_bytes(16)
        password_hash = _hash_password(password, salt, iterations)
        return self.storage.create_user(
            username_text,
            role_value,
            password_hash,
            salt.hex(),
            iterations,
            format_utc(self._clock.now()),
        )

    def list_users(self) -> list[User]:
        return self.storage.list_users()

    def delete_user(self, user_id: int) -> None:
        self.storage.delete_user(int(user_id), format_utc(self._clock.now()))

    def change_password(self, user_id: int, new_password: str) -> None:
        password = self._validate_password(new_password)
        iterations = max(200000, int(self._config.security.pbkdf2_iterations))
        salt = secrets.token_bytes(16)
        password_hash = _hash_password(password, salt, iterations)
        self.storage.change_password(
            int(user_id),
            password_hash,
            salt.hex(),
            iterations,
            format_utc(self._clock.now()),
        )

    def authenticate(self, username: str, password: str) -> User:
        iterations = max(200000, int(self._config.security.pbkdf2_iterations))
        record = None
        if isinstance(username, str) and isinstance(password, str):
            record = self.storage.get_auth_record(username)
        if record is None:
            # Фиктивная сверка для выравнивания времени ответа.
            hashlib.pbkdf2_hmac(
                "sha256",
                (password if isinstance(password, str) else "").encode("utf-8"),
                b"\x00" * 16,
                iterations,
                dklen=32,
            )
            logger.warning(
                'Login failed for user "%s"',
                str(username).replace("\n", " ").replace("\r", " ")[:64],
            )
            raise AuthenticationError()
        try:
            salt = bytes.fromhex(str(record["password_salt"]))
            stored = bytes.fromhex(str(record["password_hash"]))
            record_iterations = int(record["pbkdf2_iterations"])
        except (ValueError, TypeError):
            raise AuthenticationError() from None
        entered = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt,
            record_iterations,
            dklen=32,
        )
        if not hmac.compare_digest(entered, stored):
            logger.warning('Login failed for user "%s"', record["username"])
            raise AuthenticationError()
        user = User(
            id=int(record["id"]),
            username=str(record["username"]),
            role=str(record["role"]),  # type: ignore[arg-type]
            created_at=str(record["created_at"]),
        )
        logger.info('Login succeeded for user "%s"', user.username)
        return user

    def login(
        self, username: str, password: str, *, ttl_s: int | None = None
    ) -> Session:
        if ttl_s is not None:
            if not _is_int(ttl_s) or not (0 < int(ttl_s) <= 2592000):
                raise ValidationError(
                    "Поле ttl_s: целое число в диапазоне 1..2592000", field="ttl_s"
                )
            ttl = int(ttl_s)
        else:
            ttl = int(self._config.server.session_ttl_s)
        user = self.authenticate(username, password)
        token_bytes = max(32, int(self._config.security.session_token_bytes))
        token = secrets.token_urlsafe(token_bytes)
        csrf_token = secrets.token_hex(32)
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        now_dt = self._clock.now()
        created_at = format_utc(now_dt)
        expires_at = format_utc(now_dt + timedelta(seconds=ttl))
        self.storage.insert_session(
            token_hash,
            user.id,
            csrf_token,
            created_at,
            expires_at,
            created_at,
        )
        return Session(
            token=token,
            user=user,
            csrf_token=csrf_token,
            created_at=created_at,
            expires_at=expires_at,
            last_seen_at=created_at,
        )

    def get_session(self, token: str) -> Session | None:
        if not isinstance(token, str) or not token:
            return None
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        record = self.storage.get_session_record(token_hash)
        if record is None:
            return None
        now_dt = self._clock.now()
        now_iso = format_utc(now_dt)
        if record["expires_at"] <= now_iso:
            try:
                self.storage.delete_session(token_hash)
            except Exception as exc:
                logger.warning("Could not delete expired session: %s", exc)
            return None
        last_seen = record["last_seen_at"]
        try:
            last_dt = parse_utc(last_seen, field="last_seen")
            if (now_dt - last_dt).total_seconds() >= 60:
                self.storage.touch_session(token_hash, now_iso)
                last_seen = now_iso
        except Exception:
            pass
        return Session(
            token=token,
            user=record["user"],
            csrf_token=record["csrf_token"],
            created_at=record["created_at"],
            expires_at=record["expires_at"],
            last_seen_at=last_seen,
        )

    def logout(self, token: str) -> bool:
        if not isinstance(token, str) or not token:
            return False
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        return self.storage.delete_session(token_hash)

    def cleanup_expired_sessions(self) -> int:
        return self.storage.cleanup_expired_sessions(format_utc(self._clock.now()))
