# -*- coding: utf-8 -*-
"""Тесты фасада MonitorService: жизненный цикл, цели, показатели, пользователи."""
from __future__ import annotations

import csv
import hashlib
import io
import sqlite3
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from monitor.models import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    TargetInput,
    ValidationError,
)
from monitor.service import MonitorService
from test_core_support import (
    open_db,
    LocalHttpServer,
    VirtualClock,
    free_port,
    make_config,
    make_probe,
    make_run,
    make_target,
)


class ServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg = make_config(self._tmp.name)
        self.clock = VirtualClock("2026-12-17T10:00:00Z")
        self.service = MonitorService(self.cfg, self.clock)

    def tearDown(self) -> None:
        try:
            self.service.stop(timeout=1.0)
        finally:
            self._tmp.cleanup()

    def _input(self, name: str = "Target", **overrides):
        values = dict(
            name=name,
            address="127.0.0.1",
            port=80,
            checks=("http",),
            interval_s=30.0,
            timeout_s=1.0,
            failure_threshold=2,
            recovery_threshold=2,
            expected_substring=None,
            forbidden_substring=None,
            enabled=True,
        )
        values.update(overrides)
        return TargetInput(**values)

    def _create(self, name: str = "Target", **overrides):
        return self.service.create_target(self._input(name, **overrides))

    def _success_run(self, target, clock):
        return make_run(
            target_id=target.id,
            success=True,
            started_at=clock.iso(),
            duration_ms=4.25,
            results=(make_probe(target.id, "http", "success", clock.iso(), 4.25),),
        )

    def _failure_run(self, target, clock):
        return make_run(
            target_id=target.id,
            success=False,
            started_at=clock.iso(),
            duration_ms=7.5,
            results=(
                make_probe(
                    target.id,
                    "http",
                    "http_error",
                    clock.iso(),
                    7.5,
                    "HTTP 503",
                ),
            ),
            failure_kind="http",
            failure_status="http_error",
        )

    def _run_sequence(self, outcomes: list[bool]):
        lock = threading.Lock()
        queue = list(outcomes)

        def fake(target, clock):
            with lock:
                ok = queue.pop(0)
            return self._success_run(target, clock) if ok else self._failure_run(target, clock)

        return fake

    def test_run_once_real_local_http_success(self) -> None:
        with LocalHttpServer(status=200, body="OK") as server:
            target = self._create(
                "Local",
                address="127.0.0.1",
                port=server.port,
                checks=("http",),
                timeout_s=1.0,
                expected_substring="OK",
            )
            results = self.service.run_once()
        self.assertEqual(len(results), 1)
        run = results[0]
        self.assertTrue(run.success)
        self.assertGreater(run.run_id, 0)
        self.assertEqual(run.target_id, target.id)
        self.assertIsNone(run.incident_event)
        self.assertEqual([p.kind for p in run.results], ["http"])
        page = self.service.get_history(
            target.id, "2026-12-17T00:00:00Z", "2026-12-17T23:59:59Z"
        )
        self.assertEqual(page.total, 1)
        status = self.service.get_status(target.id)
        self.assertEqual(status.state, "UP")
        self.assertTrue(status.last_run_success)
        self.assertGreaterEqual(status.last_response_ms, 0.0)

    def test_run_once_incidents_open_and_close_n_m(self) -> None:
        target = self._create(failure_threshold=2, recovery_threshold=2)
        with mock.patch(
            "monitor.probes.run_run",
            side_effect=self._run_sequence([False, False, True, True]),
        ):
            r1 = self.service.run_once()[0]
            self.clock.advance(1)
            r2 = self.service.run_once()[0]
            self.clock.advance(1)
            r3 = self.service.run_once()[0]
            self.clock.advance(1)
            r4 = self.service.run_once()[0]
        self.assertIsNone(r1.incident_event)
        self.assertEqual(r2.incident_event, "opened")
        self.assertIsNone(r3.incident_event)
        self.assertEqual(r4.incident_event, "closed")
        self.assertEqual(r1.started_at, "2026-12-17T10:00:00Z")
        self.assertEqual(r4.started_at, "2026-12-17T10:00:03Z")
        incidents = self.service.list_incidents(target_id=target.id)
        self.assertEqual(incidents.total, 1)
        inc = incidents.items[0]
        self.assertEqual(inc.opened_at, "2026-12-17T10:00:01Z")
        self.assertEqual(inc.closed_at, "2026-12-17T10:00:03Z")
        self.assertEqual(inc.reason_kind, "http")
        self.assertEqual(inc.reason_status, "http_error")
        self.assertEqual(inc.reason_details, "HTTP 503")
        self.assertFalse(inc.is_open)
        self.assertEqual(inc.duration_s, 2.0)
        self.assertEqual(self.service.get_status(target.id).state, "UP")

    def test_run_once_target_ids_and_unknown(self) -> None:
        enabled = self._create("Enabled", enabled=True)
        disabled = self._create("Disabled", enabled=False)
        with mock.patch("monitor.probes.run_run", side_effect=self._success_run):
            auto = self.service.run_once()
            self.assertEqual([r.target_id for r in auto], [enabled.id])
            explicit = self.service.run_once([disabled.id])
            self.assertEqual([r.target_id for r in explicit], [disabled.id])
            self.assertEqual(self.service.run_once([]), [])
        with self.assertRaises(NotFoundError):
            self.service.run_once([999])

    def test_run_once_standalone_opens_and_closes_monitor_interval(self) -> None:
        self._create()
        with mock.patch("monitor.probes.run_run", side_effect=self._success_run):
            self.clock.advance(5)
            self.service.run_once()
        with open_db(self.cfg.database.path) as conn:
            rows = conn.execute(
                "SELECT started_at, ended_at, stop_reason FROM monitor_intervals"
            ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "2026-12-17T10:00:05Z")
        self.assertEqual(rows[0][1], "2026-12-17T10:00:05Z")
        self.assertEqual(rows[0][2], "normal")

    def test_target_validation_errors_and_canonical_checks(self) -> None:
        bad_cases = [
            ("name", dict(name="")),
            ("name", dict(name="x" * 101)),
            ("name", dict(name="bad\nname")),
            ("name", dict(name=123)),
            ("address", dict(address="")),
            ("address", dict(address="x" * 256)),
            ("address", dict(address="ftp://host/path")),
            ("address", dict(address="http://user:pass@host/")),
            ("address", dict(address="http://127.0.0.1:8081/x", port=8080)),
            ("address", dict(address="bad host")),
            ("address", dict(address="bad_host!")),
            ("address", dict(address=("a" * 64) + ".com")),
            ("address", dict(address="http:///path")),
            ("port", dict(port=0)),
            ("port", dict(port=65536)),
            ("port", dict(port=True)),
            ("port", dict(port="80")),
            ("checks", dict(checks=())),
            ("checks", dict(checks=("dns", "dns"))),
            ("checks", dict(checks=("bad",))),
            ("checks", dict(checks="http")),
            ("interval_s", dict(interval_s=4.9)),
            ("interval_s", dict(interval_s=86401)),
            ("interval_s", dict(interval_s=True)),
            ("interval_s", dict(interval_s=float("nan"))),
            ("timeout_s", dict(timeout_s=0)),
            ("timeout_s", dict(timeout_s=301)),
            ("timeout_s", dict(timeout_s="5")),
            ("failure_threshold", dict(failure_threshold=0)),
            ("failure_threshold", dict(failure_threshold=101)),
            ("failure_threshold", dict(failure_threshold=True)),
            ("recovery_threshold", dict(recovery_threshold=0)),
            ("recovery_threshold", dict(recovery_threshold=101)),
            ("recovery_threshold", dict(recovery_threshold=False)),
            ("expected_substring", dict(expected_substring="")),
            ("expected_substring", dict(expected_substring="x" * 257)),
            ("expected_substring", dict(expected_substring=5)),
            ("forbidden_substring", dict(forbidden_substring="")),
            ("enabled", dict(enabled=1)),
        ]
        for field, overrides in bad_cases:
            with self.subTest(field=field, overrides=overrides):
                with self.assertRaises(ValidationError) as ctx:
                    self.service.create_target(self._input(**overrides))
                self.assertEqual(ctx.exception.field, field)
        self.assertEqual(self.service.list_targets(), [])
        valid = self.service.create_target(
            self._input(
                "  Space Name  ",
                address="  http://127.0.0.1:8081/health  ",
                port=8081,
                checks=("http", "dns"),
                expected_substring="OK",
                forbidden_substring="ERR",
            )
        )
        self.assertEqual(valid.name, "Space Name")
        self.assertEqual(valid.address, "http://127.0.0.1:8081/health")
        self.assertEqual(valid.checks, ("dns", "http"))

    def test_target_crud_events_and_not_found(self) -> None:
        target = self._create("Crud")
        self.assertEqual(target.checks, ("http",))
        status = self.service.get_status(target.id)
        self.assertEqual(status.state, "UNKNOWN")
        self.assertIsNone(status.last_run_at)
        updated = self.service.update_target(
            target.id,
            self._input("Crud 2", port=8080, checks=("tcp", "http"), interval_s=15.0),
        )
        self.assertEqual(updated.name, "Crud 2")
        self.assertEqual(updated.created_at, target.created_at)
        disabled = self.service.set_target_enabled(target.id, False)
        self.assertFalse(disabled.enabled)
        self.assertEqual(len(self.service.list_targets(False)), 0)
        self.assertEqual(len(self.service.list_targets(True)), 1)
        self.assertEqual(len(self.service.list_statuses(False)), 0)
        self.assertEqual(len(self.service.list_statuses(True)), 1)
        self.service.delete_target(target.id)
        with self.assertRaises(NotFoundError):
            self.service.get_target(target.id)
        with self.assertRaises(NotFoundError):
            self.service.get_status(target.id)
        with self.assertRaises(NotFoundError):
            self.service.update_target(target.id, self._input("x"))
        with self.assertRaises(NotFoundError):
            self.service.set_target_enabled(target.id, True)
        with self.assertRaises(NotFoundError):
            self.service.delete_target(target.id)
        with open_db(self.cfg.database.path) as conn:
            events = [
                r[0]
                for r in conn.execute("SELECT event_type FROM events ORDER BY id")
            ]
        self.assertEqual(
            events,
            ["target_created", "target_updated", "target_disabled", "target_deleted"],
        )

    def test_get_status_and_list_statuses_immediately_after_create(self) -> None:
        target = self._create("Fresh")
        status = self.service.get_status(target.id)
        self.assertEqual(status.target, target)
        self.assertEqual(status.state, "UNKNOWN")
        self.assertIsNone(status.open_incident_id)
        self.assertIsNone(status.last_run_at)
        self.assertIsNone(status.last_run_success)
        self.assertIsNone(status.last_response_ms)
        self.assertIsNone(status.last_failure)
        self.assertEqual(status.consecutive_successes, 0)
        self.assertEqual(status.consecutive_failures, 0)
        statuses = self.service.list_statuses()
        self.assertEqual(len(statuses), 1)
        self.assertEqual(statuses[0], status)

    def test_history_validation_and_csv_export(self) -> None:
        target = self._create("CSV")
        results = (
            make_probe(target.id, "http", "http_error", "2026-12-17T10:00:01Z", 9.1234, "bad"),
            make_probe(target.id, "tcp", "success", "2026-12-17T10:00:01Z", 2.0, "ok"),
        )
        run = make_run(
            target_id=target.id,
            success=False,
            started_at="2026-12-17T10:00:00Z",
            duration_ms=9.1234,
            results=results,
            failure_kind="http",
            failure_status="http_error",
        )
        # Сохраняем через писатель хранилища напрямую.
        self.service.storage.save_run(run, target, "2026-12-17T10:00:01Z")
        self.service.storage.save_run(
            make_run(
                target_id=target.id,
                success=True,
                started_at="2026-12-17T10:01:00Z",
                duration_ms=3.5,
            ),
            target,
            "2026-12-17T10:01:01Z",
        )
        page = self.service.get_history(
            target.id, "2026-12-17T10:00:00Z", "2026-12-17T10:02:00Z"
        )
        self.assertEqual(page.total, 2)
        self.assertFalse(page.items[0].success)
        self.assertEqual([p.kind for p in page.items[0].results], ["tcp", "http"])
        with self.assertRaises(ValidationError) as ctx:
            self.service.get_history(
                target.id, "2026-12-17T10:02:00Z", "2026-12-17T10:00:00Z"
            )
        self.assertEqual(ctx.exception.field, "from")
        for kwargs, field in (
            (dict(limit=0), "limit"),
            (dict(limit=True), "limit"),
            (dict(limit=1001), "limit"),
            (dict(offset=-1), "offset"),
            (dict(offset=True), "offset"),
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValidationError) as ctx2:
                    self.service.get_history(
                        target.id,
                        "2026-12-17T10:00:00Z",
                        "2026-12-17T10:02:00Z",
                        **kwargs,
                    )
                self.assertEqual(ctx2.exception.field, field)
        with self.assertRaises(ValidationError):
            self.service.get_history(target.id, "bad", "2026-12-17T10:02:00Z")
        with self.assertRaises(NotFoundError):
            self.service.get_history(999, "2026-12-17T10:00:00Z", "2026-12-17T10:02:00Z")

        csv_text = self.service.export_history_csv(
            target.id, "2026-12-17T10:00:00Z", "2026-12-17T10:02:00Z"
        )
        lines = csv_text.splitlines()
        self.assertEqual(
            lines[0],
            "run_id,target_id,started_at,duration_ms,success,failure_kind,"
            "failure_status,dns_status,icmp_status,tcp_status,http_status",
        )
        rows = list(csv.reader(io.StringIO(csv_text)))
        self.assertEqual(len(rows), 3)
        first = rows[1]
        self.assertEqual(first[2], "2026-12-17T10:00:00Z")
        self.assertEqual(first[3], "9.123")
        self.assertEqual(first[4], "0")
        self.assertEqual(first[5], "http")
        self.assertEqual(first[6], "http_error")
        self.assertEqual(first[9], "success")
        self.assertEqual(first[10], "http_error")
        second = rows[2]
        self.assertEqual(second[3], "3.5")
        self.assertEqual(second[4], "1")
        self.assertEqual(second[5], "")
        self.assertEqual(second[10], "success")
        self.assertEqual(second[7], "")
        with self.assertRaises(ValidationError):
            self.service.export_history_csv(
                target.id, "bad", "2026-12-17T10:02:00Z"
            )
        with self.assertRaises(NotFoundError):
            self.service.export_history_csv(
                999, "2026-12-17T10:00:00Z", "2026-12-17T10:02:00Z"
            )

    def test_availability_report_formula_slo_and_validation(self) -> None:
        target = self._create(checks=("tcp", "http"), failure_threshold=1)
        self.service.storage.save_run(
            make_run(
                target_id=target.id,
                success=True,
                started_at="2026-12-17T09:00:10Z",
                duration_ms=10.0,
                results=(
                    make_probe(target.id, "tcp", "success", "2026-12-17T09:00:10Z", 2.0),
                    make_probe(target.id, "http", "success", "2026-12-17T09:00:10Z", 8.0),
                ),
            ),
            target,
        )
        self.service.storage.save_run(
            make_run(
                target_id=target.id,
                success=True,
                started_at="2026-12-17T09:01:10Z",
                duration_ms=20.0,
                results=(
                    make_probe(target.id, "tcp", "success", "2026-12-17T09:01:10Z", 4.0),
                    make_probe(target.id, "http", "success", "2026-12-17T09:01:10Z", 16.0),
                ),
            ),
            target,
        )
        self.service.storage.save_run(
            make_run(
                target_id=target.id,
                success=False,
                started_at="2026-12-17T09:02:10Z",
                duration_ms=30.0,
                results=(
                    make_probe(target.id, "http", "http_error", "2026-12-17T09:02:10Z", 6.0),
                ),
                failure_kind="http",
                failure_status="http_error",
            ),
            target,
        )
        self.service.storage.open_interval("2026-12-17T09:00:00Z")
        self.service.storage.close_interval("2026-12-17T09:03:00Z", "normal")
        report = self.service.get_availability(
            target.id, "2026-12-17T09:00:00Z", "2026-12-17T09:03:00Z"
        )
        self.assertEqual(report.total_runs, 3)
        self.assertEqual(report.successful_runs, 2)
        self.assertEqual(report.failed_runs, 1)
        self.assertEqual(report.availability_pct, 66.67)
        self.assertFalse(report.no_data)
        self.assertFalse(report.meets_slo)
        self.assertEqual(report.slo_target_pct, 99.0)
        self.assertEqual(report.kind_used, "http")
        self.assertEqual(report.response_time.count, 2)
        self.assertEqual(report.response_time.avg_ms, 12.0)
        self.assertEqual(report.by_kind["run"].count, 2)
        self.assertEqual(report.by_kind["tcp"].count, 2)
        self.assertEqual(report.no_data_intervals, ())
        tcp_report = self.service.get_availability(
            target.id, "2026-12-17T09:00:00Z", "2026-12-17T09:03:00Z", kind="tcp"
        )
        self.assertEqual(tcp_report.kind_used, "tcp")
        self.assertEqual(tcp_report.response_time.avg_ms, 3.0)
        empty_report = self.service.get_availability(
            target.id, "2026-12-17T08:00:00Z", "2026-12-17T09:00:00Z"
        )
        self.assertTrue(empty_report.no_data)
        self.assertIsNone(empty_report.availability_pct)
        self.assertIsNone(empty_report.meets_slo)
        with self.assertRaises(ValidationError) as ctx:
            self.service.get_availability(
                target.id, "2026-12-17T09:00:00Z", "2026-12-17T09:03:00Z", kind="bad"
            )
        self.assertEqual(ctx.exception.field, "kind")
        with self.assertRaises(NotFoundError):
            self.service.get_availability(
                999, "2026-12-17T09:00:00Z", "2026-12-17T09:03:00Z"
            )

    def test_chart_service_and_validation(self) -> None:
        target = self._create()
        for offset, success, duration in ((5, True, 10.0), (15, True, 20.0), (25, False, 99.0)):
            self.service.storage.save_run(
                make_run(
                    target_id=target.id,
                    success=success,
                    started_at=f"2026-12-17T10:00:{offset:02d}Z",
                    duration_ms=duration,
                ),
                target,
            )
        series = self.service.get_chart(
            target.id,
            "2026-12-17T10:00:00Z",
            "2026-12-17T10:02:00Z",
            max_points=10,
        )
        self.assertEqual(series.target_id, target.id)
        self.assertEqual(series.bucket_s, 60)
        self.assertEqual(len(series.points), 3)
        point = series.points[0]
        self.assertEqual(point.total_runs, 3)
        self.assertEqual(point.failed_runs, 1)
        self.assertEqual(point.avg_ms, 15.0)
        self.assertEqual(point.min_ms, 10.0)
        self.assertEqual(point.max_ms, 20.0)
        self.assertEqual(point.p95_ms, 20.0)
        for bad in (9, 2001, True, "10"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError) as ctx:
                    self.service.get_chart(
                        target.id,
                        "2026-12-17T10:00:00Z",
                        "2026-12-17T10:02:00Z",
                        max_points=bad,
                    )
                self.assertEqual(ctx.exception.field, "max_points")
        with self.assertRaises(ValidationError):
            self.service.get_chart(
                target.id, "2026-12-17T10:02:00Z", "2026-12-17T10:00:00Z"
            )
        with self.assertRaises(NotFoundError):
            self.service.get_chart(
                999, "2026-12-17T10:00:00Z", "2026-12-17T10:02:00Z"
            )

    def test_incidents_service_validation_and_filters(self) -> None:
        target = self._create(failure_threshold=1, recovery_threshold=1)
        with mock.patch(
            "monitor.probes.run_run",
            side_effect=self._run_sequence([False, True]),
        ):
            self.service.run_once()
            self.clock.advance(10)
            self.service.run_once()
        self.assertEqual(self.service.list_incidents(status="closed").total, 1)
        self.assertEqual(self.service.list_incidents(status="open").total, 0)
        self.assertEqual(self.service.list_incidents(status="all").total, 1)
        self.assertEqual(self.service.list_incidents(target_id=999).total, 0)
        self.assertEqual(
            self.service.list_incidents(
                from_utc="2026-12-17T10:00:00Z", to_utc="2026-12-17T10:00:05Z"
            ).total,
            1,
        )
        self.assertEqual(
            self.service.list_incidents(
                from_utc="2026-12-17T10:01:00Z", to_utc="2026-12-17T10:02:00Z"
            ).total,
            0,
        )
        with self.assertRaises(ValidationError) as ctx:
            self.service.list_incidents(status="bad")  # type: ignore[arg-type]
        self.assertEqual(ctx.exception.field, "status")
        with self.assertRaises(ValidationError) as ctx2:
            self.service.list_incidents(limit=0)
        self.assertEqual(ctx2.exception.field, "limit")
        with self.assertRaises(ValidationError) as ctx3:
            self.service.list_incidents(offset=-1)
        self.assertEqual(ctx3.exception.field, "offset")
        with self.assertRaises(ValidationError):
            self.service.list_incidents(from_utc="bad")

    def test_users_validation_conflict_and_password_storage(self) -> None:
        for username in ("ab", "a" * 33, "bad name", "bad@name", "", 123):
            with self.subTest(username=username):
                with self.assertRaises(ValidationError) as ctx:
                    self.service.create_user(username, "password123", "viewer")
                self.assertEqual(ctx.exception.field, "username")
        for password in ("short", "x" * 129, 12345678):
            with self.subTest(password=password):
                with self.assertRaises(ValidationError) as ctx:
                    self.service.create_user("valid_user", password, "viewer")
                self.assertEqual(ctx.exception.field, "password")
        with self.assertRaises(ValidationError) as ctx:
            self.service.create_user("valid_user", "password123", "root")  # type: ignore[arg-type]
        self.assertEqual(ctx.exception.field, "role")
        user = self.service.create_user("Alice_1", "password123", "admin")
        self.assertEqual(user.username, "Alice_1")
        self.assertEqual(user.role, "admin")
        with self.assertRaises(ConflictError):
            self.service.create_user("alice_1", "password123", "viewer")
        with open_db(self.cfg.database.path) as conn:
            row = conn.execute(
                "SELECT password_hash, password_salt, pbkdf2_iterations FROM users WHERE id=?",
                (user.id,),
            ).fetchone()
        self.assertEqual(len(row[0]), 64)
        self.assertGreaterEqual(len(row[1]), 32)
        self.assertGreaterEqual(row[2], 200000)
        self.assertNotEqual(row[0], "password123")
        digest = hashlib.pbkdf2_hmac(
            "sha256", b"password123", bytes.fromhex(row[1]), row[2], dklen=32
        ).hex()
        self.assertEqual(digest, row[0])
        listed = self.service.list_users()
        self.assertEqual([u.username for u in listed], ["Alice_1"])
        self.assertFalse(hasattr(listed[0], "password_hash"))
        status = self.service.get_status if False else None  # no-op clarity

    def test_authenticate_login_session_touch_logout(self) -> None:
        user = self.service.create_user("admin", "correct-pass", "admin")
        self.assertEqual(self.service.authenticate("admin", "correct-pass").id, user.id)
        self.assertEqual(self.service.authenticate("ADMIN", "correct-pass").username, "admin")
        for username, password in (("admin", "wrong-pass"), ("nobody", "correct-pass")):
            with self.subTest(username=username):
                with self.assertRaises(AuthenticationError) as ctx:
                    self.service.authenticate(username, password)
                self.assertEqual(str(ctx.exception), "Неверный логин или пароль")
        session = self.service.login("admin", "correct-pass", ttl_s=3600)
        self.assertIsInstance(session.token, str)
        self.assertGreaterEqual(len(session.token), 43)
        self.assertEqual(len(session.csrf_token), 64)
        self.assertEqual(session.created_at, "2026-12-17T10:00:00Z")
        self.assertEqual(session.expires_at, "2026-12-17T11:00:00Z")
        token_hash = hashlib.sha256(session.token.encode("utf-8")).hexdigest()
        with open_db(self.cfg.database.path) as conn:
            rows = conn.execute(
                "SELECT token_hash, csrf_token FROM sessions"
            ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], token_hash)
        self.assertNotEqual(rows[0][0], session.token)
        loaded = self.service.get_session(session.token)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.user.id, user.id)
        self.assertEqual(loaded.csrf_token, session.csrf_token)
        self.clock.advance(30)
        touch30 = self.service.get_session(session.token)
        self.assertEqual(touch30.last_seen_at, "2026-12-17T10:00:00Z")
        self.clock.advance(31)
        touch61 = self.service.get_session(session.token)
        self.assertEqual(touch61.last_seen_at, "2026-12-17T10:01:01Z")
        self.assertIsNone(self.service.get_session(""))
        self.assertIsNone(self.service.get_session("no-such-token"))
        self.assertTrue(self.service.logout(session.token))
        self.assertFalse(self.service.logout(session.token))
        self.assertIsNone(self.service.get_session(session.token))

    def test_login_expiration_ttl_and_cleanup_sessions(self) -> None:
        service = self.service
        service.create_user("user1", "password123", "admin")
        for bad in (0, -1, 2592001, True, "10"):
            with self.subTest(ttl=bad):
                with self.assertRaises(ValidationError) as ctx:
                    service.login("user1", "password123", ttl_s=bad)  # type: ignore[arg-type]
                self.assertEqual(ctx.exception.field, "ttl_s")
        with self.assertRaises(AuthenticationError):
            service.login("user1", "badpass123")
        s1 = service.login("user1", "password123", ttl_s=60)
        self.clock.advance(61)
        self.assertIsNone(service.get_session(s1.token))
        s2 = service.login("user1", "password123", ttl_s=30)
        s3 = service.login("user1", "password123", ttl_s=3600)
        self.clock.advance(31)
        removed = service.cleanup_expired_sessions()
        self.assertGreaterEqual(removed, 1)
        self.assertIsNone(service.get_session(s2.token))
        self.assertIsNotNone(service.get_session(s3.token))

    def test_change_password_and_delete_user_rules(self) -> None:
        admin = self.service.create_user("admin", "password123", "admin")
        viewer = self.service.create_user("viewer", "password123", "viewer")
        session = self.service.login("viewer", "password123")
        self.service.change_password(viewer.id, "newpassword456")
        self.assertIsNone(self.service.get_session(session.token))
        with self.assertRaises(AuthenticationError):
            self.service.authenticate("viewer", "password123")
        self.assertEqual(
            self.service.authenticate("viewer", "newpassword456").id, viewer.id
        )
        with self.assertRaises(ValidationError) as ctx:
            self.service.change_password(viewer.id, "short")
        self.assertEqual(ctx.exception.field, "password")
        with self.assertRaises(NotFoundError):
            self.service.change_password(999, "newpassword456")
        with self.assertRaises(ConflictError):
            self.service.delete_user(admin.id)
        self.service.delete_user(viewer.id)
        with self.assertRaises(AuthenticationError):
            self.service.authenticate("viewer", "newpassword456")
        admin2 = self.service.create_user("admin2", "password123", "admin")
        self.service.delete_user(admin.id)
        self.assertEqual(
            [u.username for u in self.service.list_users()], ["admin2"]
        )
        with self.assertRaises(NotFoundError):
            self.service.delete_user(999)
        self.assertEqual(admin2.role, "admin")

    def test_lifecycle_start_stop_restart_dangling_interval(self) -> None:
        self.service.storage.open_interval("2026-12-17T09:00:00Z")
        self.service.start()
        self.assertTrue(self.service.running)
        self.service.start()  # идемпотентно
        with open_db(self.cfg.database.path) as conn:
            rows = conn.execute(
                "SELECT started_at, heartbeat_at, ended_at, stop_reason "
                "FROM monitor_intervals ORDER BY id"
            ).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0], ("2026-12-17T09:00:00Z", "2026-12-17T09:00:00Z",
                                   "2026-12-17T09:00:00Z", None))
        self.assertEqual(rows[1][0], "2026-12-17T10:00:00Z")
        self.assertIsNone(rows[1][2])
        self.clock.advance(10)
        self.service.stop(timeout=2.0, reason="auto_stop")
        self.assertFalse(self.service.running)
        self.service.stop(timeout=2.0)  # идемпотентно
        with open_db(self.cfg.database.path) as conn:
            closed = conn.execute(
                "SELECT ended_at, stop_reason FROM monitor_intervals WHERE id=2"
            ).fetchone()
        self.assertEqual(closed, ("2026-12-17T10:00:10Z", "auto_stop"))
        self.clock.advance(5)
        self.service.start()
        self.assertTrue(self.service.running)
        self.clock.advance(1)
        self.service.stop(timeout=2.0, reason="signal")
        with open_db(self.cfg.database.path) as conn:
            intervals = conn.execute(
                "SELECT started_at, ended_at, stop_reason FROM monitor_intervals ORDER BY id"
            ).fetchall()
        self.assertEqual(len(intervals), 3)
        self.assertEqual(intervals[2], ("2026-12-17T10:00:15Z", "2026-12-17T10:00:16Z", "signal"))

    def test_lifecycle_scheduled_run_and_initial_maintenance(self) -> None:
        target = self._create("Bg", interval_s=30.0)
        with mock.patch("monitor.probes.run_run", side_effect=self._success_run):
            self.service.start()
            deadline = time.monotonic() + 2.0
            total = 0
            while time.monotonic() < deadline:
                total = self.service.get_history(
                    target.id, "2026-12-17T00:00:00Z", "2026-12-17T23:59:59Z"
                ).total
                if total >= 1:
                    break
                time.sleep(0.02)
            self.service.stop(timeout=2.0)
        self.assertGreaterEqual(total, 1)
        self.assertEqual(self.service.overlaps_total, 0)
        self.assertEqual(self.service.get_status(target.id).state, "UP")

    def test_stop_is_bounded_by_timeout(self) -> None:
        target = self._create("Slow", interval_s=5.0, timeout_s=0.2)
        started = threading.Event()
        release = threading.Event()

        def slow_probe(t, clock):
            started.set()
            release.wait(timeout=2.0)
            return self._success_run(t, clock)

        with mock.patch("monitor.probes.run_run", side_effect=slow_probe):
            self.service.start()
            self.assertTrue(started.wait(1.0))
            t0 = time.monotonic()
            self.service.stop(timeout=0.3, reason="normal")
            elapsed = time.monotonic() - t0
            self.release_worker = release  # type: ignore[attr-defined]
        release.set()
        time.sleep(0.05)
        self.assertLess(elapsed, 0.9)
        self.assertFalse(self.service.running)
        self.assertEqual(
            self.service.get_history(
                target.id, "2026-12-17T00:00:00Z", "2026-12-17T23:59:59Z"
            ).total,
            0,
        )

    def test_maintenance_and_backup_through_service(self) -> None:
        self.clock.set_now("2026-12-17T10:30:00Z")
        target = self._create("Maint")
        self.service.storage.save_run(
            make_run(
                target_id=target.id,
                success=True,
                started_at="2026-11-01T10:05:00Z",
                duration_ms=10.0,
                results=(
                    make_probe(target.id, "http", "success", "2026-11-01T10:05:01Z", 10.0),
                ),
            ),
            target,
            "2026-12-17T10:30:00Z",
        )
        self.service.run_maintenance()
        with open_db(self.cfg.database.path) as conn:
            summary = conn.execute(
                "SELECT total_count FROM hourly_summaries WHERE kind='run'"
            ).fetchone()
            runs_left = conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        self.assertEqual(summary[0], 1)
        self.assertEqual(runs_left, 0)
        dest = Path(self._tmp.name) / "backup" / "monitor_copy.db"
        self.service.backup_database(str(dest))
        self.assertTrue(dest.exists())
        with open_db(str(dest)) as conn:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM targets").fetchone()[0], 1
            )
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        self.assertIsNotNone(mode)


if __name__ == "__main__":
    unittest.main()
