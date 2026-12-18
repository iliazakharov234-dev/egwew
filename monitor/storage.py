# -*- coding: utf-8 -*-
"""Хранилище SQLite: схема, поток-писатель, чтение, обслуживание, пользователи.

Соответствует разделам 1.3, 4, 8, 9 docs/architecture.md.
"""
from __future__ import annotations

import json
import logging
import math
import queue
import sqlite3
import threading
import time
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

from .aggregator import (
    availability as calc_availability,
    build_hourly_summaries,
    chart_buckets,
    no_data_intervals as calc_no_data_intervals,
    response_stats,
    stats_from_summary_and_raw,
)
from .detector import TargetRuntime, apply_run
from .models import (
    CANONICAL_KINDS,
    AppConfig,
    AvailabilityReport,
    ChartPoint,
    ChartSeries,
    Clock,
    ConflictError,
    FailureInfo,
    Incident,
    IncidentPage,
    NotFoundError,
    ProbeResult,
    RunPage,
    RunResult,
    StopReason,
    SystemClock,
    Target,
    TargetInput,
    TargetState,
    TargetStatus,
    User,
    UserRole,
    format_utc,
    parse_utc,
)
from .notifier import build_event_payload

logger = logging.getLogger("monitor.storage")

_KIND_ORDER = {kind: idx for idx, kind in enumerate(CANONICAL_KINDS)}


@dataclass
class _WriteCommand:
    fn: Callable[..., Any]
    args: tuple[Any, ...]
    kwargs: dict[str, Any]
    future: Future
    group: str | None = None
    manual_tx: bool = False


_STOP_SENTINEL = object()


def floor_hour(dt: datetime) -> datetime:
    """Начало часа UTC для момента времени."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.replace(minute=0, second=0, microsecond=0)


def raw_cutoff_hour(now: datetime, retention_days: int) -> datetime:
    """Начало часа UTC, не позже которого наступает срок хранения сырых данных."""
    return floor_hour(now - timedelta(days=int(retention_days)))


def _json_compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class Storage:
    """Потокобезопасное хранилище: один писатель, независимые чтения."""

    def __init__(self, config: AppConfig, clock: Clock | None = None) -> None:
        self.config = config
        self.clock: Clock = clock or SystemClock()
        self.db_path = Path(config.database.path)
        self.busy_timeout_ms = int(config.database.busy_timeout_ms)
        self._schema_lock = threading.RLock()
        self._schema_initialized = False
        self._writer_lock = threading.Lock()
        self._writer_thread: threading.Thread | None = None
        self._queue: "queue.Queue[Any] | None" = None
        self._closing = False
        self._persistent_mode = False
        self._stop_requested = threading.Event()
        self._writer_ready = threading.Event()
        self._writer_init_error: BaseException | None = None
        self._notifier: Any = None
        self._notifier_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Схема и соединения
    # ------------------------------------------------------------------
    @property
    def schema_path(self) -> Path:
        return Path(__file__).resolve().parent.parent / "docs" / "db_schema.sql"

    def init_schema(self) -> None:
        """Идемпотентно создаёт схему и проверяет режим WAL."""
        with self._schema_lock:
            if str(self.db_path.parent) not in ("", "."):
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
            schema_text = self.schema_path.read_text(encoding="utf-8")
            conn = sqlite3.connect(
                str(self.db_path), timeout=self.busy_timeout_ms / 1000.0
            )
            try:
                conn.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
                conn.execute("PRAGMA foreign_keys = ON")
                conn.executescript(schema_text)
                conn.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
                journal_row = conn.execute("PRAGMA journal_mode").fetchone()
                journal = str(journal_row[0]).lower() if journal_row else ""
                if journal != "wal":
                    conn.execute("PRAGMA journal_mode = WAL")
                    journal_row = conn.execute("PRAGMA journal_mode").fetchone()
                    journal = str(journal_row[0]).lower() if journal_row else ""
                if journal != "wal":
                    raise RuntimeError("SQLite WAL journal mode could not be enabled")
            finally:
                conn.close()
            self._schema_initialized = True

    def ensure_schema(self) -> None:
        with self._schema_lock:
            if not self._schema_initialized or not self.db_path.exists():
                self.init_schema()

    @contextmanager
    def _read_conn(self) -> Iterator[sqlite3.Connection]:
        self.ensure_schema()
        conn = sqlite3.connect(str(self.db_path), timeout=self.busy_timeout_ms / 1000.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
            conn.execute("PRAGMA query_only = ON")
            yield conn
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Поток-писатель
    # ------------------------------------------------------------------
    @property
    def writer_running(self) -> bool:
        thread = self._writer_thread
        return bool(
            thread is not None and thread.is_alive() and not self._closing
        )

    def set_persistent_mode(self, enabled: bool) -> None:
        self._persistent_mode = bool(enabled)

    def set_notifier(self, notifier: Any) -> None:
        with self._notifier_lock:
            self._notifier = notifier

    def _deliver_notification(self, payload: Any) -> None:
        if not payload:
            return
        with self._notifier_lock:
            notifier = self._notifier
        if notifier is None:
            return
        try:
            notifier.notify(payload)
        except Exception as exc:
            logger.warning("Failed to enqueue notification: %s", exc)

    def open_writer(self) -> None:
        with self._writer_lock:
            if (
                self._writer_thread is not None
                and self._writer_thread.is_alive()
                and not self._closing
            ):
                return
            self.ensure_schema()
            self._closing = False
            self._stop_requested = threading.Event()
            self._writer_ready = threading.Event()
            self._writer_init_error = None
            self._queue = queue.Queue(
                maxsize=max(1, int(self.config.database.writer_queue_size))
            )
            self._writer_thread = threading.Thread(
                target=self._writer_loop,
                name="monitor-db-writer",
                daemon=True,
            )
            self._writer_thread.start()
        self._writer_ready.wait(timeout=5.0)
        if self._writer_init_error is not None:
            raise self._writer_init_error

    def submit(
        self,
        fn: Callable[..., Any],
        *args: Any,
        group: str | None = None,
        manual_tx: bool = False,
        **kwargs: Any,
    ) -> Future:
        with self._writer_lock:
            thread = self._writer_thread
            q = self._queue
            if thread is None or not thread.is_alive() or self._closing or q is None:
                raise RuntimeError("DB writer is not running")
            future: Future = Future()
            command = _WriteCommand(
                fn=fn,
                args=args,
                kwargs=kwargs,
                future=future,
                group=group,
                manual_tx=manual_tx,
            )
            q.put(command)
            return future

    def close_writer(self, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._writer_lock:
            thread = self._writer_thread
            q = self._queue
            if thread is None or not thread.is_alive():
                self._queue = None
                self._writer_thread = None
                return
            self._closing = True
            self._stop_requested.set()
            if q is not None:
                try:
                    q.put_nowait(_STOP_SENTINEL)
                except queue.Full:
                    pass
        remaining = max(0.0, deadline - time.monotonic())
        thread.join(remaining)
        if thread.is_alive():
            logger.warning("DB writer did not finish within stop timeout")
            return
        with self._writer_lock:
            if self._writer_thread is thread:
                self._writer_thread = None
            self._queue = None

    def call_write(
        self,
        fn: Callable[..., Any],
        *args: Any,
        group: str | None = None,
        manual_tx: bool = False,
        **kwargs: Any,
    ) -> Any:
        """Выполняет запись через поток-писатель (или временный писатель)."""
        self.ensure_schema()
        if self._persistent_mode:
            if not self.writer_running:
                raise RuntimeError("DB writer is not running")
            return self.submit(
                fn, *args, group=group, manual_tx=manual_tx, **kwargs
            ).result()
        if (
            self._closing
            and self._writer_thread is not None
            and self._writer_thread.is_alive()
        ):
            raise RuntimeError("DB writer is shutting down")
        if self.writer_running:
            try:
                return self.submit(
                    fn, *args, group=group, manual_tx=manual_tx, **kwargs
                ).result()
            except RuntimeError:
                pass
        self.open_writer()
        try:
            return self.submit(
                fn, *args, group=group, manual_tx=manual_tx, **kwargs
            ).result()
        finally:
            self.close_writer()

    def _writer_loop(self) -> None:
        q = self._queue
        assert q is not None
        conn: sqlite3.Connection | None = None
        try:
            if str(self.db_path.parent) not in ("", "."):
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(
                str(self.db_path),
                timeout=self.busy_timeout_ms / 1000.0,
                isolation_level=None,
                check_same_thread=True,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
            conn.execute("PRAGMA synchronous = NORMAL")
            self._writer_ready.set()
        except BaseException as exc:
            self._writer_init_error = exc
            self._writer_ready.set()
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            return

        try:
            while True:
                try:
                    first = q.get(timeout=0.05)
                except queue.Empty:
                    if self._stop_requested.is_set():
                        break
                    continue
                if first is _STOP_SENTINEL:
                    q.task_done()
                    break
                batch: list[_WriteCommand] = [first]
                stop_after = False
                while len(batch) < 50:
                    try:
                        item = q.get_nowait()
                    except queue.Empty:
                        break
                    if item is _STOP_SENTINEL:
                        stop_after = True
                        q.task_done()
                        break
                    batch.append(item)
                try:
                    self._process_batch(conn, batch)
                finally:
                    for _ in batch:
                        q.task_done()
                if stop_after:
                    break
        finally:
            try:
                conn.close()
            except Exception:
                pass
            self._writer_ready.set()

    def _process_batch(self, conn: sqlite3.Connection, batch: list[_WriteCommand]) -> None:
        index = 0
        while index < len(batch):
            command = batch[index]
            if command.group == "run":
                run_commands: list[_WriteCommand] = []
                while index < len(batch) and batch[index].group == "run":
                    run_commands.append(batch[index])
                    index += 1
                self._process_run_group(conn, run_commands)
                continue
            index += 1
            if command.manual_tx:
                try:
                    result = command.fn(conn, *command.args, **command.kwargs)
                except BaseException as exc:
                    if conn.in_transaction:
                        try:
                            conn.execute("ROLLBACK")
                        except Exception:
                            pass
                    command.future.set_exception(exc)
                else:
                    command.future.set_result(result)
                continue
            try:
                conn.execute("BEGIN IMMEDIATE")
                result = command.fn(conn, *command.args, **command.kwargs)
                conn.execute("COMMIT")
            except BaseException as exc:
                if conn.in_transaction:
                    try:
                        conn.execute("ROLLBACK")
                    except Exception:
                        pass
                command.future.set_exception(exc)
            else:
                command.future.set_result(result)

    def _process_run_group(self, conn: sqlite3.Connection, commands: list[_WriteCommand]) -> None:
        results: list[tuple[_WriteCommand, Any]] = []
        errors: list[tuple[_WriteCommand, BaseException]] = []
        commit_error: BaseException | None = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            for command in commands:
                conn.execute("SAVEPOINT run_cmd")
                try:
                    value = command.fn(conn, *command.args, **command.kwargs)
                except BaseException as exc:
                    conn.execute("ROLLBACK TO SAVEPOINT run_cmd")
                    conn.execute("RELEASE SAVEPOINT run_cmd")
                    errors.append((command, exc))
                else:
                    conn.execute("RELEASE SAVEPOINT run_cmd")
                    results.append((command, value))
            conn.execute("COMMIT")
        except BaseException as exc:
            commit_error = exc
            if conn.in_transaction:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
        if commit_error is not None:
            for command in commands:
                if not command.future.done():
                    command.future.set_exception(commit_error)
            return
        for command, value in results:
            updated_run, notify_payload = value
            self._deliver_notification(notify_payload)
            command.future.set_result(updated_run)
        for command, exc in errors:
            command.future.set_exception(exc)

    # ------------------------------------------------------------------
    # Вспомогательные запросы
    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_target(row: sqlite3.Row) -> Target:
        try:
            raw_checks = json.loads(row["checks"]) if row["checks"] else []
        except (TypeError, ValueError):
            raw_checks = []
        if not isinstance(raw_checks, list):
            raw_checks = []
        check_set = {str(item) for item in raw_checks}
        checks = tuple(kind for kind in CANONICAL_KINDS if kind in check_set)
        return Target(
            id=int(row["id"]),
            name=str(row["name"]),
            address=str(row["address"]),
            port=int(row["port"]),
            checks=checks,  # type: ignore[arg-type]
            interval_s=float(row["interval_s"]),
            timeout_s=float(row["timeout_s"]),
            failure_threshold=int(row["failure_threshold"]),
            recovery_threshold=int(row["recovery_threshold"]),
            expected_substring=row["expected_substring"],
            forbidden_substring=row["forbidden_substring"],
            enabled=bool(row["enabled"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    @staticmethod
    def _row_to_user(row: sqlite3.Row) -> User:
        return User(
            id=int(row["id"]),
            username=str(row["username"]),
            role=str(row["role"]),  # type: ignore[arg-type]
            created_at=str(row["created_at"]),
        )

    @staticmethod
    def _insert_event(
        conn: sqlite3.Connection,
        created_at: str,
        event_type: str,
        *,
        target_id: int | None = None,
        incident_id: int | None = None,
        user_id: int | None = None,
        message: str = "",
        details: dict[str, Any] | None = None,
    ) -> int:
        details_json = _json_compact(details or {})
        cur = conn.execute(
            "INSERT INTO events (created_at, event_type, target_id, incident_id, "
            "user_id, message, details_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                created_at,
                event_type,
                target_id,
                incident_id,
                user_id,
                message,
                details_json,
            ),
        )
        return int(cur.lastrowid)

    @staticmethod
    def _target_brief(target: Target) -> dict[str, Any]:
        return {
            "id": target.id,
            "name": target.name,
            "address": target.address,
            "port": target.port,
        }

    def _now_iso(self) -> str:
        return format_utc(self.clock.now())

    # ------------------------------------------------------------------
    # События (публичная запись для сервиса)
    # ------------------------------------------------------------------
    def write_event(
        self,
        event_type: str,
        *,
        target_id: int | None = None,
        incident_id: int | None = None,
        user_id: int | None = None,
        message: str = "",
        details: dict[str, Any] | None = None,
        created_at: str | None = None,
    ) -> int:
        now_iso = created_at or self._now_iso()
        return int(
            self.call_write(
                self._cmd_write_event,
                event_type,
                now_iso,
                target_id,
                incident_id,
                user_id,
                message,
                details,
            )
        )

    def _cmd_write_event(
        self,
        conn: sqlite3.Connection,
        event_type: str,
        created_at: str,
        target_id: int | None,
        incident_id: int | None,
        user_id: int | None,
        message: str,
        details: dict[str, Any] | None,
    ) -> int:
        return self._insert_event(
            conn,
            created_at,
            event_type,
            target_id=target_id,
            incident_id=incident_id,
            user_id=user_id,
            message=message,
            details=details,
        )

    # ------------------------------------------------------------------
    # Прогоны и инциденты
    # ------------------------------------------------------------------
    def save_run(self, run: RunResult, target: Target, now_iso: str | None = None) -> RunResult:
        """Сохраняет прогон одной транзакцией через писателя и возвращает RunResult."""
        moment = now_iso or self._now_iso()
        return self.call_write(
            self._cmd_commit_run, run, target, moment, group="run"
        )

    def _cmd_commit_run(
        self,
        conn: sqlite3.Connection,
        run: RunResult,
        target: Target,
        now_iso: str,
    ) -> tuple[RunResult, dict[str, Any] | None]:
        success_int = 1 if run.success else 0
        status = "success" if run.success else "failed"
        cur = conn.execute(
            "INSERT INTO runs (target_id, started_at, duration_ms, success, status, "
            "failure_kind, failure_status) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                run.target_id,
                run.started_at,
                float(run.duration_ms),
                success_int,
                status,
                None if run.success else run.failure_kind,
                None if run.success else run.failure_status,
            ),
        )
        run_id = int(cur.lastrowid)

        for result in run.results:
            conn.execute(
                "INSERT INTO probe_results (run_id, target_id, kind, checked_at, "
                "status, response_time_ms, details, meta_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    run.target_id,
                    result.kind,
                    result.checked_at,
                    result.status,
                    float(max(0.0, result.response_time_ms)),
                    result.details,
                    _json_compact(result.meta or {}),
                ),
            )

        state_row = conn.execute(
            "SELECT state, consecutive_successes, consecutive_failures, open_incident_id "
            "FROM target_state WHERE target_id = ?",
            (run.target_id,),
        ).fetchone()
        if state_row is None:
            raise RuntimeError(f"target_state row missing for target {run.target_id}")
        runtime = TargetRuntime(
            state=state_row["state"],
            consecutive_successes=int(state_row["consecutive_successes"]),
            consecutive_failures=int(state_row["consecutive_failures"]),
            open_incident_id=state_row["open_incident_id"],
        )
        detection = apply_run(runtime, run, target)

        incident_event: str | None = None
        notify_payload: dict[str, Any] | None = None
        open_incident_id = detection.open_incident_id

        failure_details = ""
        if not run.success:
            for result in run.results:
                if result.status != "success":
                    failure_details = result.details
                    break

        if detection.incident_event == "opened":
            reason_kind = run.failure_kind or "error"
            reason_status = run.failure_status or "error"
            inc_cur = conn.execute(
                "INSERT INTO incidents (target_id, opened_at, closed_at, reason_kind, "
                "reason_status, reason_details) VALUES (?, ?, NULL, ?, ?, ?)",
                (
                    run.target_id,
                    run.started_at,
                    reason_kind,
                    reason_status,
                    failure_details,
                ),
            )
            incident_id = int(inc_cur.lastrowid)
            open_incident_id = incident_id
            incident_event = "opened"
            payload = build_event_payload(
                "incident_opened",
                now_iso,
                target,
                {
                    "id": incident_id,
                    "opened_at": run.started_at,
                    "closed_at": None,
                    "reason_kind": reason_kind,
                    "reason_status": reason_status,
                    "reason_details": failure_details,
                    "duration_s": None,
                },
            )
            notify_payload = payload
            self._insert_event(
                conn,
                now_iso,
                "incident_opened",
                target_id=run.target_id,
                incident_id=incident_id,
                message=f'Incident opened for target "{target.name}"',
                details=payload,
            )
        elif detection.incident_event == "closed":
            incident_id = runtime.open_incident_id
            incident_event = "closed"
            if incident_id is not None:
                conn.execute(
                    "UPDATE incidents SET closed_at = ? WHERE id = ? AND closed_at IS NULL",
                    (run.started_at, incident_id),
                )
                inc_row = conn.execute(
                    "SELECT id, opened_at, closed_at, reason_kind, reason_status, reason_details "
                    "FROM incidents WHERE id = ?",
                    (incident_id,),
                ).fetchone()
                if inc_row is not None:
                    duration_s = None
                    if inc_row["closed_at"] is not None:
                        try:
                            duration_s = (
                                parse_utc(str(inc_row["closed_at"]))
                                - parse_utc(str(inc_row["opened_at"]))
                            ).total_seconds()
                        except Exception:
                            duration_s = None
                    incident_dict = {
                        "id": int(inc_row["id"]),
                        "opened_at": str(inc_row["opened_at"]),
                        "closed_at": inc_row["closed_at"],
                        "reason_kind": inc_row["reason_kind"],
                        "reason_status": inc_row["reason_status"],
                        "reason_details": inc_row["reason_details"],
                        "duration_s": duration_s,
                    }
                    payload = build_event_payload(
                        "incident_closed", now_iso, target, incident_dict
                    )
                    notify_payload = payload
                    self._insert_event(
                        conn,
                        now_iso,
                        "incident_closed",
                        target_id=run.target_id,
                        incident_id=incident_id,
                        message=f'Incident closed for target "{target.name}"',
                        details=payload,
                    )
            open_incident_id = None

        conn.execute(
            "UPDATE target_state SET state = ?, consecutive_successes = ?, "
            "consecutive_failures = ?, open_incident_id = ?, last_run_at = ?, "
            "last_run_success = ?, last_response_ms = ?, last_failure_kind = ?, "
            "last_failure_status = ?, updated_at = ? WHERE target_id = ?",
            (
                detection.state,
                int(detection.consecutive_successes),
                int(detection.consecutive_failures),
                open_incident_id,
                run.started_at,
                1 if run.success else 0,
                float(max(0.0, run.duration_ms)),
                None if run.success else run.failure_kind,
                None if run.success else run.failure_status,
                now_iso,
                run.target_id,
            ),
        )

        updated = RunResult(
            run_id=run_id,
            target_id=run.target_id,
            started_at=run.started_at,
            duration_ms=run.duration_ms,
            success=run.success,
            results=run.results,
            failure_kind=run.failure_kind,
            failure_status=run.failure_status,
            incident_event=incident_event,
        )
        return updated, notify_payload

    def _build_run_result(
        self, conn: sqlite3.Connection, row: sqlite3.Row
    ) -> RunResult:
        probe_rows = conn.execute(
            "SELECT target_id, kind, checked_at, status, response_time_ms, details, meta_json "
            "FROM probe_results WHERE run_id = ?",
            (int(row["id"]),),
        ).fetchall()
        probe_rows = sorted(
            probe_rows, key=lambda r: _KIND_ORDER.get(str(r["kind"]), 99)
        )
        results: list[ProbeResult] = []
        for prow in probe_rows:
            try:
                meta = json.loads(prow["meta_json"]) if prow["meta_json"] else {}
            except (TypeError, ValueError):
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            results.append(
                ProbeResult(
                    target_id=int(prow["target_id"]),
                    kind=str(prow["kind"]),  # type: ignore[arg-type]
                    checked_at=str(prow["checked_at"]),
                    status=str(prow["status"]),  # type: ignore[arg-type]
                    response_time_ms=float(prow["response_time_ms"]),
                    details=str(prow["details"] or ""),
                    meta=meta,
                )
            )
        return RunResult(
            run_id=int(row["id"]),
            target_id=int(row["target_id"]),
            started_at=str(row["started_at"]),
            duration_ms=float(row["duration_ms"]),
            success=bool(row["success"]),
            results=tuple(results),
            failure_kind=row["failure_kind"],
            failure_status=row["failure_status"],
            incident_event=None,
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
        with self._read_conn() as conn:
            total_row = conn.execute(
                "SELECT COUNT(*) AS c FROM runs WHERE target_id = ? "
                "AND started_at >= ? AND started_at <= ?",
                (target_id, from_utc, to_utc),
            ).fetchone()
            total = int(total_row["c"]) if total_row else 0
            rows = conn.execute(
                "SELECT id, target_id, started_at, duration_ms, success, failure_kind, "
                "failure_status FROM runs WHERE target_id = ? "
                "AND started_at >= ? AND started_at <= ? "
                "ORDER BY started_at ASC, id ASC LIMIT ? OFFSET ?",
                (target_id, from_utc, to_utc, int(limit), int(offset)),
            ).fetchall()
            items = tuple(self._build_run_result(conn, row) for row in rows)
        return RunPage(items=items, total=total, limit=int(limit), offset=int(offset))

    def fetch_all_runs(
        self, target_id: int, from_utc: str, to_utc: str
    ) -> tuple[RunResult, ...]:
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT id, target_id, started_at, duration_ms, success, failure_kind, "
                "failure_status FROM runs WHERE target_id = ? "
                "AND started_at >= ? AND started_at <= ? "
                "ORDER BY started_at ASC, id ASC",
                (target_id, from_utc, to_utc),
            ).fetchall()
            return tuple(self._build_run_result(conn, row) for row in rows)

    # ------------------------------------------------------------------
    # Показатели
    # ------------------------------------------------------------------
    def availability_report(
        self,
        target: Target,
        from_utc: str,
        to_utc: str,
        kind: str | None,
        slo_target_pct: float,
    ) -> AvailabilityReport:
        now_dt = self.clock.now()
        cutoff_dt = raw_cutoff_hour(now_dt, self.config.database.retention_days)
        cutoff_iso = format_utc(cutoff_dt)
        from_dt = parse_utc(from_utc, field="from")
        to_dt = parse_utc(to_utc, field="to")
        raw_from_iso = max(from_utc, cutoff_iso)

        with self._read_conn() as conn:
            run_summary_rows = conn.execute(
                "SELECT bucket_start, total_count, failure_count, rtt_min_ms, rtt_avg_ms, "
                "rtt_max_ms, rtt_p95_ms FROM hourly_summaries "
                "WHERE target_id = ? AND kind = 'run' AND bucket_start >= ? "
                "AND bucket_start <= ? AND bucket_start < ?",
                (target.id, from_utc, to_utc, cutoff_iso),
            ).fetchall()
            raw_runs = conn.execute(
                "SELECT success, duration_ms FROM runs WHERE target_id = ? "
                "AND started_at >= ? AND started_at <= ?",
                (target.id, raw_from_iso, to_utc),
            ).fetchall()

            summary_total = sum(int(r["total_count"]) for r in run_summary_rows)
            summary_success = sum(
                int(r["total_count"]) - int(r["failure_count"]) for r in run_summary_rows
            )
            summary_failed = sum(int(r["failure_count"]) for r in run_summary_rows)
            raw_success = sum(1 for r in raw_runs if int(r["success"]) == 1)
            raw_failed = len(raw_runs) - raw_success
            total_runs = summary_total + len(raw_runs)
            successful_runs = summary_success + raw_success
            failed_runs = summary_failed + raw_failed

            raw_run_values = [
                float(r["duration_ms"])
                for r in raw_runs
                if int(r["success"]) == 1
            ]
            run_stats = stats_from_summary_and_raw(run_summary_rows, raw_run_values)

            by_kind: dict[str, Any] = {"run": run_stats}
            for probe_kind in CANONICAL_KINDS:
                p_summary = conn.execute(
                    "SELECT bucket_start, total_count, failure_count, rtt_min_ms, "
                    "rtt_avg_ms, rtt_max_ms, rtt_p95_ms FROM hourly_summaries "
                    "WHERE target_id = ? AND kind = ? AND bucket_start >= ? "
                    "AND bucket_start <= ? AND bucket_start < ?",
                    (target.id, probe_kind, from_utc, to_utc, cutoff_iso),
                ).fetchall()
                p_raw = conn.execute(
                    "SELECT status, response_time_ms FROM probe_results "
                    "WHERE target_id = ? AND kind = ? AND checked_at >= ? AND checked_at <= ?",
                    (target.id, probe_kind, raw_from_iso, to_utc),
                ).fetchall()
                p_values = [
                    float(r["response_time_ms"])
                    for r in p_raw
                    if str(r["status"]) == "success"
                ]
                by_kind[probe_kind] = stats_from_summary_and_raw(p_summary, p_values)

            interval_rows = conn.execute(
                "SELECT started_at, ended_at FROM monitor_intervals "
                "WHERE (ended_at IS NULL OR ended_at >= ?) AND started_at <= ?",
                (from_utc, to_utc),
            ).fetchall()

        coverage: list[tuple[datetime, datetime]] = []
        for row in interval_rows:
            try:
                start = parse_utc(str(row["started_at"]))
                if row["ended_at"] is None:
                    end = now_dt
                else:
                    end = parse_utc(str(row["ended_at"]))
            except Exception:
                continue
            coverage.append((start, end))
        gaps = calc_no_data_intervals(from_utc, to_utc, coverage)

        if kind is not None:
            kind_used = kind
        elif "http" in target.checks:
            kind_used = "http"
        elif target.checks:
            kind_used = target.checks[0]
        else:
            kind_used = "http"

        availability_pct = calc_availability(total_runs, successful_runs)
        meets_slo: bool | None
        if availability_pct is None:
            meets_slo = None
        else:
            meets_slo = availability_pct >= slo_target_pct

        return AvailabilityReport(
            target_id=target.id,
            from_utc=from_utc,
            to_utc=to_utc,
            total_runs=total_runs,
            successful_runs=successful_runs,
            failed_runs=failed_runs,
            availability_pct=availability_pct,
            no_data=total_runs == 0,
            no_data_intervals=tuple(gaps),
            response_time=by_kind[kind_used],
            by_kind=by_kind,
            kind_used=kind_used,
            slo_target_pct=float(slo_target_pct),
            meets_slo=meets_slo,
        )

    def chart_series(
        self,
        target: Target,
        from_utc: str,
        to_utc: str,
        max_points: int,
    ) -> ChartSeries:
        size, starts = chart_buckets(from_utc, to_utc, max_points)
        now_dt = self.clock.now()
        cutoff_iso = format_utc(
            raw_cutoff_hour(now_dt, self.config.database.retention_days)
        )
        raw_from_iso = max(from_utc, cutoff_iso)

        with self._read_conn() as conn:
            summary_all = conn.execute(
                "SELECT bucket_start, total_count, failure_count, rtt_min_ms, "
                "rtt_avg_ms, rtt_max_ms, rtt_p95_ms FROM hourly_summaries "
                "WHERE target_id = ? AND kind = 'run' AND bucket_start >= ? "
                "AND bucket_start <= ? AND bucket_start < ? "
                "ORDER BY bucket_start ASC",
                (target.id, from_utc, to_utc, cutoff_iso),
            ).fetchall()
            raw_runs = conn.execute(
                "SELECT started_at, success, duration_ms FROM runs "
                "WHERE target_id = ? AND started_at >= ? AND started_at <= ? "
                "ORDER BY started_at ASC, id ASC",
                (target.id, raw_from_iso, to_utc),
            ).fetchall()

        summary_rows = [dict(r) for r in summary_all]
        raw_dicts = [
            {
                "started_at": str(r["started_at"]),
                "success": bool(r["success"]),
                "duration_ms": float(r["duration_ms"]),
            }
            for r in raw_runs
        ]

        from datetime import timedelta as _td

        bucket_list = list(starts)
        bucket_ends = [
            format_utc(parse_utc(bucket_start) + _td(seconds=int(size)))
            for bucket_start in bucket_list
        ]

        # Both queries are ordered by time, so each bucket is assembled in one
        # linear pass instead of scanning all rows for every bucket.  Boundary
        # conditions remain exactly the same as the original bucket filter.
        raw_totals = [0] * len(bucket_list)
        raw_faileds = [0] * len(bucket_list)
        raw_values: list[list[float]] = [[] for _ in bucket_list]
        raw_idx = 0
        raw_len = len(raw_dicts)
        for idx, bucket_start in enumerate(bucket_list):
            raw_low = max(bucket_start, from_utc, cutoff_iso)
            end_iso = bucket_ends[idx]
            while raw_idx < raw_len and raw_dicts[raw_idx]["started_at"] < raw_low:
                raw_idx += 1
            while raw_idx < raw_len and raw_dicts[raw_idx]["started_at"] < end_iso:
                row = raw_dicts[raw_idx]
                if row["started_at"] <= to_utc:
                    raw_totals[idx] += 1
                    if row["success"]:
                        raw_values[idx].append(row["duration_ms"])
                    else:
                        raw_faileds[idx] += 1
                raw_idx += 1

        summary_buckets: list[list[dict[str, Any]]] = [
            [] for _ in bucket_list
        ]
        sum_idx = 0
        sum_len = len(summary_rows)
        for idx, bucket_start in enumerate(bucket_list):
            end_iso = bucket_ends[idx]
            while (
                sum_idx < sum_len
                and str(summary_rows[sum_idx]["bucket_start"]) < bucket_start
            ):
                sum_idx += 1
            while (
                sum_idx < sum_len
                and str(summary_rows[sum_idx]["bucket_start"]) < end_iso
            ):
                row = summary_rows[sum_idx]
                ts = str(row["bucket_start"])
                if ts >= bucket_start and ts < cutoff_iso:
                    summary_buckets[idx].append(row)
                sum_idx += 1

        points: list[ChartPoint] = []
        for idx, bucket_start in enumerate(bucket_list):
            b_summaries = summary_buckets[idx]
            total_runs = (
                sum(int(r["total_count"]) for r in b_summaries) + raw_totals[idx]
            )
            failed_runs = (
                sum(int(r["failure_count"]) for r in b_summaries) + raw_faileds[idx]
            )
            stats = stats_from_summary_and_raw(b_summaries, raw_values[idx])
            if total_runs == 0:
                points.append(
                    ChartPoint(
                        bucket_start=bucket_start,
                        total_runs=0,
                        failed_runs=0,
                        avg_ms=None,
                        min_ms=None,
                        max_ms=None,
                        p95_ms=None,
                    )
                )
            else:
                points.append(
                    ChartPoint(
                        bucket_start=bucket_start,
                        total_runs=total_runs,
                        failed_runs=failed_runs,
                        avg_ms=stats.avg_ms,
                        min_ms=stats.min_ms,
                        max_ms=stats.max_ms,
                        p95_ms=stats.p95_ms,
                    )
                )
        return ChartSeries(
            target_id=target.id,
            from_utc=from_utc,
            to_utc=to_utc,
            bucket_s=int(size),
            points=tuple(points),
        )

    # ------------------------------------------------------------------
    # Инциденты
    # ------------------------------------------------------------------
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
        clauses: list[str] = []
        params: list[Any] = []
        if target_id is not None:
            clauses.append("i.target_id = ?")
            params.append(int(target_id))
        if status == "open":
            clauses.append("i.closed_at IS NULL")
        elif status == "closed":
            clauses.append("i.closed_at IS NOT NULL")
        if to_utc is not None:
            clauses.append("i.opened_at <= ?")
            params.append(to_utc)
        if from_utc is not None:
            clauses.append("(i.closed_at IS NULL OR i.closed_at >= ?)")
            params.append(from_utc)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""

        with self._read_conn() as conn:
            total_row = conn.execute(
                "SELECT COUNT(*) AS c FROM incidents i" + where, params
            ).fetchone()
            total = int(total_row["c"]) if total_row else 0
            rows = conn.execute(
                "SELECT i.id, i.target_id, t.name AS target_name, i.opened_at, "
                "i.closed_at, i.reason_kind, i.reason_status, i.reason_details "
                "FROM incidents i JOIN targets t ON t.id = i.target_id"
                + where
                + " ORDER BY i.opened_at DESC, i.id DESC LIMIT ? OFFSET ?",
                params + [int(limit), int(offset)],
            ).fetchall()

        items: list[Incident] = []
        for row in rows:
            opened_at = str(row["opened_at"])
            closed_at = row["closed_at"]
            duration_s: float | None = None
            if closed_at is not None:
                try:
                    duration_s = (
                        parse_utc(str(closed_at)) - parse_utc(opened_at)
                    ).total_seconds()
                except Exception:
                    duration_s = None
            items.append(
                Incident(
                    id=int(row["id"]),
                    target_id=int(row["target_id"]),
                    target_name=str(row["target_name"]),
                    opened_at=opened_at,
                    closed_at=str(closed_at) if closed_at is not None else None,
                    is_open=closed_at is None,
                    duration_s=duration_s,
                    reason_kind=str(row["reason_kind"]),  # type: ignore[arg-type]
                    reason_status=str(row["reason_status"]),  # type: ignore[arg-type]
                    reason_details=str(row["reason_details"] or ""),
                )
            )
        return IncidentPage(
            items=tuple(items), total=total, limit=int(limit), offset=int(offset)
        )

    # ------------------------------------------------------------------
    # Цели
    # ------------------------------------------------------------------
    def list_targets(self, include_disabled: bool = True) -> list[Target]:
        with self._read_conn() as conn:
            if include_disabled:
                rows = conn.execute(
                    "SELECT * FROM targets ORDER BY id ASC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM targets WHERE enabled = 1 ORDER BY id ASC"
                ).fetchall()
        return [self._row_to_target(row) for row in rows]

    def get_target(self, target_id: int) -> Target:
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT * FROM targets WHERE id = ?", (int(target_id),)
            ).fetchone()
        if row is None:
            raise NotFoundError("target", target_id)
        return self._row_to_target(row)

    def _fetch_target_row(
        self, conn: sqlite3.Connection, target_id: int
    ) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM targets WHERE id = ?", (int(target_id),)
        ).fetchone()

    def create_target(self, data: TargetInput, now_iso: str | None = None) -> Target:
        moment = now_iso or self._now_iso()
        return self.call_write(self._cmd_create_target, data, moment)

    def _cmd_create_target(
        self, conn: sqlite3.Connection, data: TargetInput, now_iso: str
    ) -> Target:
        checks_json = json.dumps(list(data.checks), ensure_ascii=False, separators=(",", ":"))
        cur = conn.execute(
            "INSERT INTO targets (name, address, port, checks, interval_s, timeout_s, "
            "failure_threshold, recovery_threshold, expected_substring, forbidden_substring, "
            "enabled, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                data.name,
                data.address,
                int(data.port),
                checks_json,
                float(data.interval_s),
                float(data.timeout_s),
                int(data.failure_threshold),
                int(data.recovery_threshold),
                data.expected_substring,
                data.forbidden_substring,
                1 if data.enabled else 0,
                now_iso,
                now_iso,
            ),
        )
        target_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO target_state (target_id, state, consecutive_successes, "
            "consecutive_failures, updated_at) VALUES (?, 'UNKNOWN', 0, 0, ?)",
            (target_id, now_iso),
        )
        row = self._fetch_target_row(conn, target_id)
        assert row is not None
        target = self._row_to_target(row)
        self._insert_event(
            conn,
            now_iso,
            "target_created",
            target_id=target_id,
            message=f'Target "{target.name}" created',
            details={"target": self._target_brief(target)},
        )
        return target

    def update_target(
        self, target_id: int, data: TargetInput, now_iso: str | None = None
    ) -> Target:
        moment = now_iso or self._now_iso()
        return self.call_write(self._cmd_update_target, int(target_id), data, moment)

    def _cmd_update_target(
        self, conn: sqlite3.Connection, target_id: int, data: TargetInput, now_iso: str
    ) -> Target:
        existing = self._fetch_target_row(conn, target_id)
        if existing is None:
            raise NotFoundError("target", target_id)
        checks_json = json.dumps(list(data.checks), ensure_ascii=False, separators=(",", ":"))
        conn.execute(
            "UPDATE targets SET name = ?, address = ?, port = ?, checks = ?, "
            "interval_s = ?, timeout_s = ?, failure_threshold = ?, recovery_threshold = ?, "
            "expected_substring = ?, forbidden_substring = ?, enabled = ?, updated_at = ? "
            "WHERE id = ?",
            (
                data.name,
                data.address,
                int(data.port),
                checks_json,
                float(data.interval_s),
                float(data.timeout_s),
                int(data.failure_threshold),
                int(data.recovery_threshold),
                data.expected_substring,
                data.forbidden_substring,
                1 if data.enabled else 0,
                now_iso,
                target_id,
            ),
        )
        row = self._fetch_target_row(conn, target_id)
        assert row is not None
        target = self._row_to_target(row)
        self._insert_event(
            conn,
            now_iso,
            "target_updated",
            target_id=target_id,
            message=f'Target "{target.name}" updated',
            details={"target": self._target_brief(target)},
        )
        return target

    def set_target_enabled(
        self, target_id: int, enabled: bool, now_iso: str | None = None
    ) -> Target:
        moment = now_iso or self._now_iso()
        return self.call_write(
            self._cmd_set_target_enabled, int(target_id), bool(enabled), moment
        )

    def _cmd_set_target_enabled(
        self, conn: sqlite3.Connection, target_id: int, enabled: bool, now_iso: str
    ) -> Target:
        existing = self._fetch_target_row(conn, target_id)
        if existing is None:
            raise NotFoundError("target", target_id)
        conn.execute(
            "UPDATE targets SET enabled = ?, updated_at = ? WHERE id = ?",
            (1 if enabled else 0, now_iso, target_id),
        )
        row = self._fetch_target_row(conn, target_id)
        assert row is not None
        target = self._row_to_target(row)
        event_type = "target_enabled" if enabled else "target_disabled"
        verb = "enabled" if enabled else "disabled"
        self._insert_event(
            conn,
            now_iso,
            event_type,
            target_id=target_id,
            message=f'Target "{target.name}" {verb}',
            details={"target": self._target_brief(target)},
        )
        return target

    def delete_target(self, target_id: int, now_iso: str | None = None) -> None:
        moment = now_iso or self._now_iso()
        self.call_write(self._cmd_delete_target, int(target_id), moment)

    def _cmd_delete_target(
        self, conn: sqlite3.Connection, target_id: int, now_iso: str
    ) -> None:
        existing = self._fetch_target_row(conn, target_id)
        if existing is None:
            raise NotFoundError("target", target_id)
        name = str(existing["name"])
        conn.execute("DELETE FROM targets WHERE id = ?", (target_id,))
        self._insert_event(
            conn,
            now_iso,
            "target_deleted",
            target_id=None,
            message=f'Target "{name}" deleted',
            details={"id": target_id, "name": name},
        )

    # ------------------------------------------------------------------
    # Состояние цели
    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_status(row: sqlite3.Row) -> TargetStatus:
        try:
            last_failure = None
            if row["last_failure_kind"] is not None and row["last_failure_status"] is not None:
                last_failure = FailureInfo(
                    kind=str(row["last_failure_kind"]),  # type: ignore[arg-type]
                    status=str(row["last_failure_status"]),  # type: ignore[arg-type]
                )
            last_run_success = row["st_last_run_success"]
            status = TargetStatus(
                target=Storage._row_to_target(row),
                state=str(row["st_state"]),  # type: ignore[arg-type]
                open_incident_id=row["st_open_incident_id"],
                last_run_at=row["st_last_run_at"],
                last_run_success=(
                    bool(last_run_success) if last_run_success is not None else None
                ),
                last_response_ms=row["st_last_response_ms"],
                last_failure=last_failure,
                consecutive_successes=int(row["st_consecutive_successes"]),
                consecutive_failures=int(row["st_consecutive_failures"]),
                updated_at=str(row["st_updated_at"]),
            )
            return status
        except Exception:
            raise

    _STATUS_SELECT = (
        "SELECT t.id, t.name, t.address, t.port, t.checks, t.interval_s, t.timeout_s, "
        "t.failure_threshold, t.recovery_threshold, t.expected_substring, "
        "t.forbidden_substring, t.enabled, t.created_at, t.updated_at, "
        "s.state AS st_state, s.consecutive_successes AS st_consecutive_successes, "
        "s.consecutive_failures AS st_consecutive_failures, "
        "s.open_incident_id AS st_open_incident_id, s.last_run_at AS st_last_run_at, "
        "s.last_run_success AS st_last_run_success, "
        "s.last_response_ms AS st_last_response_ms, "
        "s.last_failure_kind, s.last_failure_status, s.updated_at AS st_updated_at "
        "FROM targets t JOIN target_state s ON s.target_id = t.id"
    )

    def get_status(self, target_id: int) -> TargetStatus:
        with self._read_conn() as conn:
            row = conn.execute(
                self._STATUS_SELECT + " WHERE t.id = ?", (int(target_id),)
            ).fetchone()
        if row is None:
            raise NotFoundError("target", target_id)
        return self._row_to_status(row)

    def list_statuses(self, include_disabled: bool = True) -> list[TargetStatus]:
        sql = self._STATUS_SELECT
        if not include_disabled:
            sql += " WHERE t.enabled = 1"
        sql += " ORDER BY t.id ASC"
        with self._read_conn() as conn:
            rows = conn.execute(sql).fetchall()
        return [self._row_to_status(row) for row in rows]

    # ------------------------------------------------------------------
    # Интервалы монитора
    # ------------------------------------------------------------------
    def close_dangling_intervals(self) -> int:
        return int(self.call_write(self._cmd_close_dangling_intervals))

    def _cmd_close_dangling_intervals(self, conn: sqlite3.Connection) -> int:
        cur = conn.execute(
            "UPDATE monitor_intervals SET ended_at = heartbeat_at, stop_reason = NULL "
            "WHERE ended_at IS NULL"
        )
        return int(cur.rowcount or 0)

    def open_interval(self, started_at: str) -> int:
        return int(self.call_write(self._cmd_open_interval, started_at))

    def _cmd_open_interval(self, conn: sqlite3.Connection, started_at: str) -> int:
        cur = conn.execute(
            "INSERT INTO monitor_intervals (started_at, heartbeat_at, ended_at, stop_reason) "
            "VALUES (?, ?, NULL, NULL)",
            (started_at, started_at),
        )
        return int(cur.lastrowid)

    def close_interval(self, ended_at: str, reason: StopReason) -> int:
        return int(self.call_write(self._cmd_close_interval, ended_at, str(reason)))

    def _cmd_close_interval(
        self, conn: sqlite3.Connection, ended_at: str, reason: str
    ) -> int:
        cur = conn.execute(
            "UPDATE monitor_intervals SET "
            "ended_at = CASE WHEN ? < started_at THEN started_at ELSE ? END, "
            "stop_reason = ? WHERE ended_at IS NULL",
            (ended_at, ended_at, reason),
        )
        return int(cur.rowcount or 0)

    def heartbeat(self, timestamp: str) -> None:
        self.call_write(self._cmd_heartbeat, timestamp)

    def _cmd_heartbeat(self, conn: sqlite3.Connection, timestamp: str) -> None:
        conn.execute(
            "UPDATE monitor_intervals SET heartbeat_at = ? WHERE ended_at IS NULL",
            (timestamp,),
        )

    # ------------------------------------------------------------------
    # Обслуживание: сводки, очистка, сессии
    # ------------------------------------------------------------------
    def run_maintenance(self) -> dict[str, int]:
        return dict(self.call_write(self._cmd_run_maintenance))

    def _cmd_run_maintenance(self, conn: sqlite3.Connection) -> dict[str, int]:
        now_dt = self.clock.now()
        now_iso = format_utc(now_dt)
        current_hour = floor_hour(now_dt)
        current_hour_iso = format_utc(current_hour)
        last_completed = current_hour - timedelta(hours=1)
        last_completed_iso = format_utc(last_completed)
        cutoff_dt = raw_cutoff_hour(now_dt, self.config.database.retention_days)
        cutoff_iso = format_utc(cutoff_dt)

        existing_rows = conn.execute(
            "SELECT target_id, kind, bucket_start FROM hourly_summaries"
        ).fetchall()
        existing = {
            (int(r["target_id"]), str(r["kind"]), str(r["bucket_start"]))
            for r in existing_rows
        }

        # Сырые прогоны за завершённые часы.
        entry_groups: dict[tuple[int, str, str], list[dict[str, Any]]] = {}
        run_rows = conn.execute(
            "SELECT target_id, started_at, success, duration_ms FROM runs "
            "WHERE started_at < ? ORDER BY id ASC",
            (current_hour_iso,),
        ).fetchall()
        for row in run_rows:
            started = str(row["started_at"])
            bucket = started[:13] + ":00:00Z"
            key = (int(row["target_id"]), "run", bucket)
            if key not in existing or bucket == last_completed_iso:
                entry_groups.setdefault(key, []).append(
                    {
                        "target_id": key[0],
                        "kind": "run",
                        "bucket_start": bucket,
                        "success": bool(int(row["success"]) == 1),
                        "value_ms": float(row["duration_ms"]),
                    }
                )

        probe_rows = conn.execute(
            "SELECT target_id, kind, checked_at, status, response_time_ms "
            "FROM probe_results WHERE checked_at < ? ORDER BY id ASC",
            (current_hour_iso,),
        ).fetchall()
        for row in probe_rows:
            checked = str(row["checked_at"])
            bucket = checked[:13] + ":00:00Z"
            kind = str(row["kind"])
            key = (int(row["target_id"]), kind, bucket)
            if key not in existing or bucket == last_completed_iso:
                entry_groups.setdefault(key, []).append(
                    {
                        "target_id": key[0],
                        "kind": kind,
                        "bucket_start": bucket,
                        "success": str(row["status"]) == "success",
                        "value_ms": float(row["response_time_ms"]),
                    }
                )

        summaries_built = 0
        for key in sorted(entry_groups):
            rows = build_hourly_summaries(entry_groups[key])
            for summary in rows:
                conn.execute(
                    "INSERT INTO hourly_summaries (target_id, kind, bucket_start, "
                    "total_count, failure_count, rtt_min_ms, rtt_avg_ms, rtt_max_ms, "
                    "rtt_p95_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(target_id, kind, bucket_start) DO UPDATE SET "
                    "total_count = excluded.total_count, "
                    "failure_count = excluded.failure_count, "
                    "rtt_min_ms = excluded.rtt_min_ms, "
                    "rtt_avg_ms = excluded.rtt_avg_ms, "
                    "rtt_max_ms = excluded.rtt_max_ms, "
                    "rtt_p95_ms = excluded.rtt_p95_ms",
                    (
                        summary["target_id"],
                        summary["kind"],
                        summary["bucket_start"],
                        summary["total_count"],
                        summary["failure_count"],
                        summary["rtt_min_ms"],
                        summary["rtt_avg_ms"],
                        summary["rtt_max_ms"],
                        summary["rtt_p95_ms"],
                    ),
                )
                summaries_built += 1

        # Удаление устаревших сырых прогонов пакетами по 5000 строк.
        runs_deleted = 0
        while True:
            cur = conn.execute(
                "DELETE FROM runs WHERE id IN ("
                "SELECT id FROM runs WHERE started_at < ? LIMIT 5000)",
                (cutoff_iso,),
            )
            deleted = int(cur.rowcount or 0)
            runs_deleted += deleted
            if deleted < 5000:
                break

        cur = conn.execute(
            "DELETE FROM sessions WHERE expires_at <= ?", (now_iso,)
        )
        sessions_deleted = int(cur.rowcount or 0)

        total_deleted = runs_deleted + sessions_deleted
        if total_deleted > 0:
            self._insert_event(
                conn,
                now_iso,
                "maintenance_cleanup",
                message=(
                    f"Maintenance removed {runs_deleted} run(s) and "
                    f"{sessions_deleted} session(s)"
                ),
                details={
                    "runs_deleted": runs_deleted,
                    "sessions_deleted": sessions_deleted,
                    "summaries_built": summaries_built,
                },
            )
        logger.info(
            "Maintenance completed: summaries=%d runs_deleted=%d sessions_deleted=%d",
            summaries_built,
            runs_deleted,
            sessions_deleted,
        )
        return {
            "summaries_built": summaries_built,
            "runs_deleted": runs_deleted,
            "sessions_deleted": sessions_deleted,
        }

    # ------------------------------------------------------------------
    # Пользователи
    # ------------------------------------------------------------------
    def create_user(
        self,
        username: str,
        role: UserRole,
        password_hash: str,
        password_salt: str,
        iterations: int,
        now_iso: str | None = None,
    ) -> User:
        moment = now_iso or self._now_iso()
        return self.call_write(
            self._cmd_create_user,
            username,
            str(role),
            password_hash,
            password_salt,
            int(iterations),
            moment,
        )

    def _cmd_create_user(
        self,
        conn: sqlite3.Connection,
        username: str,
        role: str,
        password_hash: str,
        password_salt: str,
        iterations: int,
        now_iso: str,
    ) -> User:
        dup = conn.execute(
            "SELECT id FROM users WHERE username = ? COLLATE NOCASE", (username,)
        ).fetchone()
        if dup is not None:
            raise ConflictError("Пользователь с таким именем уже существует")
        try:
            cur = conn.execute(
                "INSERT INTO users (username, role, password_hash, password_salt, "
                "pbkdf2_iterations, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    username,
                    role,
                    password_hash,
                    password_salt,
                    int(iterations),
                    now_iso,
                    now_iso,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise ConflictError("Пользователь с таким именем уже существует") from exc
        user_id = int(cur.lastrowid)
        self._insert_event(
            conn,
            now_iso,
            "user_created",
            user_id=user_id,
            message=f'User "{username}" created with role {role}',
            details={"username": username, "role": role},
        )
        return User(
            id=user_id,
            username=username,
            role=role,  # type: ignore[arg-type]
            created_at=now_iso,
        )

    def list_users(self) -> list[User]:
        with self._read_conn() as conn:
            rows = conn.execute(
                "SELECT id, username, role, created_at FROM users ORDER BY id ASC"
            ).fetchall()
        return [self._row_to_user(row) for row in rows]

    def get_auth_record(self, username: str) -> sqlite3.Row | None:
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT id, username, role, password_hash, password_salt, "
                "pbkdf2_iterations, created_at FROM users "
                "WHERE username = ? COLLATE NOCASE",
                (username,),
            ).fetchone()
        return row

    def delete_user(self, user_id: int, now_iso: str | None = None) -> None:
        moment = now_iso or self._now_iso()
        self.call_write(self._cmd_delete_user, int(user_id), moment)

    def _cmd_delete_user(
        self, conn: sqlite3.Connection, user_id: int, now_iso: str
    ) -> None:
        row = conn.execute(
            "SELECT id, username, role FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError("user", user_id)
        if str(row["role"]) == "admin":
            count_row = conn.execute(
                "SELECT COUNT(*) AS c FROM users WHERE role = 'admin'"
            ).fetchone()
            if int(count_row["c"] if count_row else 0) <= 1:
                raise ConflictError("Нельзя удалить последнего администратора")
        username = str(row["username"])
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        self._insert_event(
            conn,
            now_iso,
            "user_deleted",
            user_id=None,
            message=f'User "{username}" deleted',
            details={"username": username},
        )

    def change_password(
        self,
        user_id: int,
        password_hash: str,
        password_salt: str,
        iterations: int,
        now_iso: str | None = None,
    ) -> None:
        moment = now_iso or self._now_iso()
        self.call_write(
            self._cmd_change_password,
            int(user_id),
            password_hash,
            password_salt,
            int(iterations),
            moment,
        )

    def _cmd_change_password(
        self,
        conn: sqlite3.Connection,
        user_id: int,
        password_hash: str,
        password_salt: str,
        iterations: int,
        now_iso: str,
    ) -> None:
        row = conn.execute(
            "SELECT id, username FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError("user", user_id)
        conn.execute(
            "UPDATE users SET password_hash = ?, password_salt = ?, "
            "pbkdf2_iterations = ?, updated_at = ? WHERE id = ?",
            (password_hash, password_salt, int(iterations), now_iso, user_id),
        )
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        self._insert_event(
            conn,
            now_iso,
            "user_password_changed",
            user_id=user_id,
            message=f'Password changed for user "{row["username"]}"',
            details={"username": str(row["username"])},
        )

    # ------------------------------------------------------------------
    # Сессии
    # ------------------------------------------------------------------
    def insert_session(
        self,
        token_hash: str,
        user_id: int,
        csrf_token: str,
        created_at: str,
        expires_at: str,
        last_seen_at: str,
    ) -> None:
        self.call_write(
            self._cmd_insert_session,
            token_hash,
            int(user_id),
            csrf_token,
            created_at,
            expires_at,
            last_seen_at,
        )

    def _cmd_insert_session(
        self,
        conn: sqlite3.Connection,
        token_hash: str,
        user_id: int,
        csrf_token: str,
        created_at: str,
        expires_at: str,
        last_seen_at: str,
    ) -> None:
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, csrf_token, created_at, "
            "last_seen_at, expires_at) VALUES (?, ?, ?, ?, ?, ?)",
            (token_hash, user_id, csrf_token, created_at, last_seen_at, expires_at),
        )

    def get_session_record(self, token_hash: str) -> dict[str, Any] | None:
        with self._read_conn() as conn:
            row = conn.execute(
                "SELECT s.token_hash, s.csrf_token, s.created_at, s.expires_at, "
                "s.last_seen_at, u.id AS user_id, u.username, u.role, "
                "u.created_at AS user_created_at FROM sessions s "
                "JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?",
                (token_hash,),
            ).fetchone()
        if row is None:
            return None
        return {
            "token_hash": str(row["token_hash"]),
            "csrf_token": str(row["csrf_token"]),
            "created_at": str(row["created_at"]),
            "expires_at": str(row["expires_at"]),
            "last_seen_at": str(row["last_seen_at"]),
            "user": User(
                id=int(row["user_id"]),
                username=str(row["username"]),
                role=str(row["role"]),  # type: ignore[arg-type]
                created_at=str(row["user_created_at"]),
            ),
        }

    def touch_session(self, token_hash: str, last_seen_at: str) -> None:
        self.call_write(self._cmd_touch_session, token_hash, last_seen_at)

    def _cmd_touch_session(
        self, conn: sqlite3.Connection, token_hash: str, last_seen_at: str
    ) -> None:
        conn.execute(
            "UPDATE sessions SET last_seen_at = ? WHERE token_hash = ?",
            (last_seen_at, token_hash),
        )

    def delete_session(self, token_hash: str) -> bool:
        return bool(self.call_write(self._cmd_delete_session, token_hash))

    def _cmd_delete_session(self, conn: sqlite3.Connection, token_hash: str) -> bool:
        cur = conn.execute(
            "DELETE FROM sessions WHERE token_hash = ?", (token_hash,)
        )
        return int(cur.rowcount or 0) > 0

    def cleanup_expired_sessions(self, now_iso: str | None = None) -> int:
        moment = now_iso or self._now_iso()
        return int(self.call_write(self._cmd_delete_expired_sessions, moment))

    def _cmd_delete_expired_sessions(
        self, conn: sqlite3.Connection, now_iso: str
    ) -> int:
        cur = conn.execute(
            "DELETE FROM sessions WHERE expires_at <= ?", (now_iso,)
        )
        return int(cur.rowcount or 0)

    # ------------------------------------------------------------------
    # Резервное копирование
    # ------------------------------------------------------------------
    def backup_database(self, destination_path: str) -> None:
        self.ensure_schema()
        dest = Path(destination_path)
        if str(dest.parent) not in ("", "."):
            dest.parent.mkdir(parents=True, exist_ok=True)
        src_conn = sqlite3.connect(
            str(self.db_path), timeout=self.busy_timeout_ms / 1000.0
        )
        try:
            src_conn.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
            dst_conn = sqlite3.connect(str(dest))
            try:
                src_conn.backup(dst_conn)
                dst_conn.commit()
            finally:
                dst_conn.close()
        finally:
            src_conn.close()
