# -*- coding: utf-8 -*-
"""Тесты хранилища SQLite: схема, запись, обслуживание, чтение, пользователи."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from monitor.models import (
    ConflictError,
    NotFoundError,
    TargetInput,
)
from monitor.storage import Storage, floor_hour, raw_cutoff_hour
from test_core_support import (
    open_db,
    FakeNotifier,
    VirtualClock,
    make_config,
    make_probe,
    make_run,
    make_target,
)


class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg = make_config(self._tmp.name)
        self.clock = VirtualClock("2026-12-17T10:30:00Z")
        self.storage = Storage(self.cfg, self.clock)

    def tearDown(self) -> None:
        try:
            self.storage.close_writer(1.0)
        finally:
            self._tmp.cleanup()

    def _create(self, name: str = "Target", **kwargs):
        values = dict(
            name=name,
            address="127.0.0.1",
            port=80,
            checks=("http",),
            interval_s=30.0,
            timeout_s=5.0,
            failure_threshold=3,
            recovery_threshold=2,
            enabled=True,
        )
        values.update(kwargs)
        return self.storage.create_target(TargetInput(**values))

    def _event_types(self):
        with open_db(self.cfg.database.path) as conn:
            rows = conn.execute("SELECT event_type FROM events ORDER BY id").fetchall()
        return [r[0] for r in rows]

    def test_init_schema_idempotent_and_wal(self) -> None:
        self.storage.init_schema()
        self.storage.init_schema()
        with open_db(self.cfg.database.path) as conn:
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(str(mode).lower(), "wal")
        self.assertEqual(version, 1)
        for expected in (
            "targets",
            "target_state",
            "runs",
            "probe_results",
            "hourly_summaries",
            "monitor_intervals",
            "incidents",
            "events",
            "users",
            "sessions",
        ):
            self.assertIn(expected, tables)

    def test_target_crud_state_and_events(self) -> None:
        target = self._create("Alpha")
        self.assertEqual(target.id, 1)
        self.assertEqual(target.created_at, "2026-12-17T10:30:00Z")
        self.assertEqual(target.updated_at, target.created_at)
        self.assertEqual(self.storage.get_target(1), target)
        status = self.storage.get_status(1)
        self.assertEqual(status.state, "UNKNOWN")
        self.assertIsNone(status.last_run_at)
        self.assertIsNone(status.last_run_success)
        self.assertIsNone(status.last_response_ms)
        self.assertIsNone(status.last_failure)
        self.assertEqual(status.consecutive_successes, 0)
        self.assertEqual(status.consecutive_failures, 0)
        self.assertIsNone(status.open_incident_id)

        self.clock.advance(5)
        updated = self.storage.update_target(
            1,
            TargetInput(
                name="Alpha 2",
                address="127.0.0.1",
                port=8080,
                checks=("tcp", "http"),
                interval_s=15.0,
                timeout_s=2.0,
            ),
        )
        self.assertEqual(updated.name, "Alpha 2")
        self.assertEqual(updated.created_at, target.created_at)
        self.assertEqual(updated.updated_at, "2026-12-17T10:30:05Z")
        self.assertEqual(updated.checks, ("tcp", "http"))

        self.clock.advance(5)
        disabled = self.storage.set_target_enabled(1, False)
        self.assertFalse(disabled.enabled)
        self.assertEqual(self.storage.list_targets(include_disabled=False), [])
        self.assertEqual(len(self.storage.list_targets(True)), 1)
        self.assertEqual(len(self.storage.list_statuses(include_disabled=False)), 0)
        enabled = self.storage.set_target_enabled(1, True)
        self.assertTrue(enabled.enabled)

        self.storage.delete_target(1)
        with self.assertRaises(NotFoundError):
            self.storage.get_target(1)
        with self.assertRaises(NotFoundError):
            self.storage.delete_target(1)
        events = self._event_types()
        self.assertEqual(
            events,
            [
                "target_created",
                "target_updated",
                "target_disabled",
                "target_enabled",
                "target_deleted",
            ],
        )
        with open_db(self.cfg.database.path) as conn:
            last = conn.execute(
                "SELECT target_id, message FROM events WHERE event_type='target_deleted'"
            ).fetchone()
        self.assertIsNone(last[0])
        self.assertIn("Alpha 2", last[1])

    def test_schema_constraints_direct_sql(self) -> None:
        self.storage.init_schema()
        conn = sqlite3.connect(self.cfg.database.path)
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO targets (name, address, port, checks, interval_s, "
                    "timeout_s, created_at, updated_at) VALUES ('x','127.0.0.1',0,"
                    "'[\"http\"]',30,5,'2026-12-17T10:00:00Z','2026-12-17T10:00:00Z')"
                )
            conn.execute(
                "INSERT INTO targets (name, address, port, checks, interval_s, "
                "timeout_s, created_at, updated_at) VALUES ('x','127.0.0.1',80,"
                "'[\"http\"]',30,5,'2026-12-17T10:00:00Z','2026-12-17T10:00:00Z')"
            )
            tid = conn.execute("SELECT id FROM targets").fetchone()[0]
            conn.execute(
                "INSERT INTO incidents (target_id, opened_at, reason_kind, reason_status) "
                "VALUES (?, '2026-12-17T10:00:00Z', 'http', 'timeout')",
                (tid,),
            )
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO incidents (target_id, opened_at, reason_kind, reason_status) "
                    "VALUES (?, '2026-12-17T10:01:00Z', 'http', 'timeout')",
                    (tid,),
                )
        finally:
            conn.close()

    def test_save_run_updates_state_incidents_events_and_notifications(self) -> None:
        fake = FakeNotifier()
        self.storage.set_notifier(fake)
        target = self._create(failure_threshold=2, recovery_threshold=2)
        fail1 = make_run(
            success=False,
            started_at="2026-12-17T10:31:00Z",
            failure_kind="http",
            failure_status="http_error",
            results=(
                make_probe(1, "http", "http_error", "2026-12-17T10:31:01Z", 5.0, "HTTP 503"),
            ),
        )
        saved1 = self.storage.save_run(fail1, target)
        self.assertEqual(saved1.run_id, 1)
        self.assertIsNone(saved1.incident_event)
        st = self.storage.get_status(1)
        self.assertEqual(st.state, "UP")
        self.assertEqual(st.consecutive_failures, 1)
        self.assertFalse(st.last_run_success)
        self.assertEqual(st.last_failure.kind, "http")
        self.assertEqual(st.last_failure.status, "http_error")
        self.assertEqual(fake.events, [])

        fail2 = make_run(
            success=False,
            started_at="2026-12-17T10:32:00Z",
            failure_kind="http",
            failure_status="http_error",
            results=(
                make_probe(1, "http", "http_error", "2026-12-17T10:32:01Z", 6.0, "HTTP 503"),
            ),
        )
        saved2 = self.storage.save_run(fail2, target)
        self.assertEqual(saved2.incident_event, "opened")
        st2 = self.storage.get_status(1)
        self.assertEqual(st2.state, "DOWN")
        self.assertIsNotNone(st2.open_incident_id)
        open_id = st2.open_incident_id
        incidents = self.storage.list_incidents(status="open")
        self.assertEqual(incidents.total, 1)
        inc = incidents.items[0]
        self.assertEqual(inc.opened_at, "2026-12-17T10:32:00Z")
        self.assertIsNone(inc.closed_at)
        self.assertTrue(inc.is_open)
        self.assertIsNone(inc.duration_s)
        self.assertEqual(inc.reason_kind, "http")
        self.assertEqual(inc.reason_details, "HTTP 503")
        self.assertEqual(len(fake.events), 1)
        payload = fake.events[0]
        self.assertEqual(payload["event"], "incident_opened")
        self.assertEqual(payload["target"]["id"], 1)
        self.assertEqual(payload["incident"]["id"], open_id)
        self.assertEqual(payload["incident"]["reason_status"], "http_error")

        ok1 = self.storage.save_run(
            make_run(success=True, started_at="2026-12-17T10:33:00Z", duration_ms=7.0),
            target,
        )
        self.assertIsNone(ok1.incident_event)
        self.assertEqual(self.storage.get_status(1).state, "DOWN")
        self.assertEqual(self.storage.get_status(1).consecutive_successes, 1)

        ok2 = self.storage.save_run(
            make_run(success=True, started_at="2026-12-17T10:34:00Z", duration_ms=8.0),
            target,
        )
        self.assertEqual(ok2.incident_event, "closed")
        st3 = self.storage.get_status(1)
        self.assertEqual(st3.state, "UP")
        self.assertIsNone(st3.open_incident_id)
        self.assertEqual(st3.consecutive_successes, 2)
        self.assertIsNone(st3.last_failure)
        closed = self.storage.list_incidents(status="closed").items[0]
        self.assertEqual(closed.closed_at, "2026-12-17T10:34:00Z")
        self.assertEqual(closed.duration_s, 120.0)
        self.assertFalse(closed.is_open)
        self.assertEqual(len(fake.events), 2)
        self.assertEqual(fake.events[1]["event"], "incident_closed")
        self.assertEqual(fake.events[1]["incident"]["duration_s"], 120.0)
        self.assertEqual(
            self._event_types(),
            ["target_created", "incident_opened", "incident_closed"],
        )

    def test_state_and_counters_persist_across_storage_instances(self) -> None:
        target = self._create(failure_threshold=1, recovery_threshold=2)
        self.storage.save_run(
            make_run(success=False, started_at="2026-12-17T10:31:00Z"), target
        )
        self.storage.save_run(
            make_run(success=True, started_at="2026-12-17T10:32:00Z"), target
        )
        self.storage.close_writer()
        restarted = Storage(self.cfg, self.clock)
        st = restarted.get_status(1)
        self.assertEqual(st.state, "DOWN")
        self.assertEqual(st.consecutive_successes, 1)
        self.assertIsNotNone(st.open_incident_id)
        saved = restarted.save_run(
            make_run(success=True, started_at="2026-12-17T10:33:00Z"), target
        )
        self.assertEqual(saved.incident_event, "closed")
        self.assertEqual(restarted.get_status(1).state, "UP")
        restarted.close_writer(1.0)

    def test_history_pagination_and_probe_order(self) -> None:
        target = self._create()
        results = (
            make_probe(1, "http", "success", "2026-12-17T10:31:01Z", 5.0, "ok", {"k": 1}),
            make_probe(1, "tcp", "refused", "2026-12-17T10:31:01Z", 2.0, "refused", {"peer": "x"}),
        )
        run = make_run(
            success=False,
            started_at="2026-12-17T10:31:00Z",
            duration_ms=7.0,
            results=results,
            failure_kind="tcp",
            failure_status="refused",
        )
        self.storage.save_run(run, target)
        self.storage.save_run(
            make_run(success=True, started_at="2026-12-17T10:32:00Z", duration_ms=3.0),
            target,
        )
        page = self.storage.get_history(
            1, "2026-12-17T10:30:00Z", "2026-12-17T10:35:00Z", limit=1, offset=1
        )
        self.assertEqual(page.total, 2)
        self.assertEqual(page.limit, 1)
        self.assertEqual(page.offset, 1)
        self.assertEqual(len(page.items), 1)
        self.assertTrue(page.items[0].success)
        full = self.storage.get_history(
            1, "2026-12-17T10:30:00Z", "2026-12-17T10:35:00Z"
        )
        first = full.items[0]
        self.assertEqual([p.kind for p in first.results], ["tcp", "http"])
        self.assertEqual(first.results[1].meta, {"k": 1})
        self.assertEqual(first.failure_kind, "tcp")
        self.assertEqual(first.failure_status, "refused")

    def test_incident_listing_filters_and_period(self) -> None:
        t1 = self._create("T1", failure_threshold=1, recovery_threshold=1)
        t2 = self._create("T2", failure_threshold=1, recovery_threshold=1)
        self.storage.save_run(
            make_run(target_id=t1.id, success=False, started_at="2026-12-17T10:00:00Z"), t1
        )
        self.storage.save_run(
            make_run(target_id=t1.id, success=True, started_at="2026-12-17T10:10:00Z"), t1
        )
        self.storage.save_run(
            make_run(target_id=t2.id, success=False, started_at="2026-12-17T11:00:00Z"), t2
        )
        all_inc = self.storage.list_incidents()
        self.assertEqual(all_inc.total, 2)
        self.assertEqual(all_inc.items[0].target_id, t2.id)
        self.assertEqual(
            self.storage.list_incidents(status="open").total, 1
        )
        self.assertEqual(
            self.storage.list_incidents(status="closed").total, 1
        )
        self.assertEqual(
            self.storage.list_incidents(target_id=999).total, 0
        )
        overlap = self.storage.list_incidents(
            from_utc="2026-12-17T09:55:00Z", to_utc="2026-12-17T10:05:00Z"
        )
        self.assertEqual(overlap.total, 1)
        self.assertEqual(overlap.items[0].target_id, t1.id)
        page = self.storage.list_incidents(limit=1, offset=1)
        self.assertEqual(page.total, 2)
        self.assertEqual(len(page.items), 1)
        self.assertEqual(page.items[0].target_id, t1.id)

    def test_maintenance_builds_summaries_cleans_raw_and_sessions(self) -> None:
        self.clock.set_now("2026-12-17T10:30:00Z")
        target = self._create()
        fake = FakeNotifier()
        self.storage.set_notifier(fake)
        # Старые прогоны (старше 30 суток от 2026-12-17) за один час.
        self.storage.save_run(
            make_run(success=True, started_at="2026-11-01T10:05:00Z", duration_ms=10.0),
            target,
        )
        self.storage.save_run(
            make_run(
                success=False,
                started_at="2026-11-01T10:06:00Z",
                duration_ms=20.0,
                results=(make_probe(1, "http", "http_error", "2026-11-01T10:06:01Z", 4.0),),
            ),
            target,
        )
        # Свежий прогон в прошлом чате (09:00) и в текущем часе (10:00).
        self.storage.save_run(
            make_run(success=True, started_at="2026-12-17T09:15:00Z", duration_ms=5.0),
            target,
        )
        self.storage.save_run(
            make_run(success=True, started_at="2026-12-17T10:05:00Z", duration_ms=6.0),
            target,
        )
        # Создаём пользователя и две сессии (истёкшую и активную).
        self.storage.create_user(
            "alice", "admin", "h" * 64, "s" * 32, 200000, "2026-12-17T08:00:00Z"
        )
        self.storage.insert_session(
            "a" * 64, 1, "c" * 64, "2026-12-17T08:00:00Z",
            "2026-12-17T09:00:00Z", "2026-12-17T08:00:00Z",
        )
        self.storage.insert_session(
            "b" * 64, 1, "d" * 64, "2026-12-17T09:00:00Z",
            "2026-12-17T11:00:00Z", "2026-12-17T09:00:00Z",
        )
        result = self.storage.run_maintenance()
        self.assertGreaterEqual(result["summaries_built"], 2)
        connection = sqlite3.connect(self.cfg.database.path)
        try:
            summaries = connection.execute(
                "SELECT kind, bucket_start, total_count, failure_count, rtt_min_ms, "
                "rtt_avg_ms, rtt_max_ms, rtt_p95_ms FROM hourly_summaries "
                "WHERE target_id = 1 ORDER BY bucket_start, kind"
            ).fetchall()
            runs_left = connection.execute(
                "SELECT started_at FROM runs ORDER BY started_at"
            ).fetchall()
            probes_left = connection.execute(
                "SELECT COUNT(*) FROM probe_results"
            ).fetchone()[0]
            sessions = connection.execute("SELECT token_hash FROM sessions").fetchall()
            cleanup_events = connection.execute(
                "SELECT details_json FROM events WHERE event_type='maintenance_cleanup'"
            ).fetchall()
        finally:
            connection.close()
        by_key = {(r[0], r[1]): r for r in summaries}
        old_run = by_key[("run", "2026-11-01T10:00:00Z")]
        self.assertEqual(old_run[2], 2)
        self.assertEqual(old_run[3], 1)
        self.assertEqual(old_run[4], 10.0)
        self.assertEqual(old_run[6], 10.0)
        self.assertEqual(old_run[7], 10.0)
        old_http = by_key[("http", "2026-11-01T10:00:00Z")]
        self.assertEqual(old_http[2], 1)
        self.assertEqual(old_http[3], 1)
        self.assertIsNone(old_http[4])
        self.assertIn(("run", "2026-12-17T09:00:00Z"), by_key)
        self.assertNotIn(("run", "2026-12-17T10:00:00Z"), by_key)
        self.assertEqual(
            [r[0] for r in runs_left],
            ["2026-12-17T09:15:00Z", "2026-12-17T10:05:00Z"],
        )
        # Проверки старых прогонов удалены каскадом; остались проверки двух свежих.
        self.assertEqual(probes_left, 2)
        self.assertEqual([r[0] for r in sessions], ["b" * 64])
        self.assertEqual(len(cleanup_events), 1)
        self.assertIn('"runs_deleted":2', cleanup_events[0][0])
        self.assertIn('"sessions_deleted":1', cleanup_events[0][0])
        # Повторное обслуживание без изменений не пишет событие очистки.
        self.storage.run_maintenance()
        connection = sqlite3.connect(self.cfg.database.path)
        try:
            count = connection.execute(
                "SELECT COUNT(*) FROM events WHERE event_type='maintenance_cleanup'"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(count, 1)

    def test_maintenance_recomputes_last_completed_hour(self) -> None:
        self.clock.set_now("2026-12-17T10:30:00Z")
        target = self._create()
        self.storage.save_run(
            make_run(success=True, started_at="2026-12-17T09:10:00Z", duration_ms=10.0),
            target,
        )
        self.storage.run_maintenance()
        self.storage.save_run(
            make_run(success=True, started_at="2026-12-17T09:20:00Z", duration_ms=30.0),
            target,
        )
        self.storage.run_maintenance()
        with open_db(self.cfg.database.path) as conn:
            row = conn.execute(
                "SELECT total_count, failure_count, rtt_avg_ms, rtt_p95_ms "
                "FROM hourly_summaries WHERE kind='run' AND bucket_start='2026-12-17T09:00:00Z'"
            ).fetchone()
        self.assertEqual(row, (2, 0, 20.0, 30.0))

    def test_availability_combines_summaries_raw_and_monitor_intervals(self) -> None:
        self.clock.set_now("2026-12-17T10:30:00Z")
        target = self._create(checks=("tcp", "http"))
        # Старый прогон будет переведён в сводку и удалён из сырых данных.
        self.storage.save_run(
            make_run(success=True, started_at="2026-11-01T10:05:00Z", duration_ms=10.0),
            target,
        )
        self.storage.run_maintenance()
        # Свежий прогон остаётся в сырых данных.
        self.storage.save_run(
            make_run(
                success=False,
                started_at="2026-12-17T09:30:00Z",
                duration_ms=20.0,
                results=(
                    make_probe(1, "tcp", "success", "2026-12-17T09:30:01Z", 2.0),
                    make_probe(1, "http", "http_error", "2026-12-17T09:30:02Z", 8.0),
                ),
            ),
            target,
        )
        self.storage.open_interval("2026-12-17T09:00:00Z")
        self.storage.close_interval("2026-12-17T10:00:00Z", "normal")
        report = self.storage.availability_report(
            target,
            "2026-11-01T00:00:00Z",
            "2026-12-17T10:00:00Z",
            None,
            99.0,
        )
        self.assertEqual(report.total_runs, 2)
        self.assertEqual(report.successful_runs, 1)
        self.assertEqual(report.failed_runs, 1)
        self.assertEqual(report.availability_pct, 50.0)
        self.assertFalse(report.no_data)
        self.assertFalse(report.meets_slo)
        self.assertEqual(report.kind_used, "http")
        # Все HTTP-проверки в периоде неуспешны -> нет успешных измерений.
        self.assertEqual(report.response_time.count, 0)
        self.assertIsNone(report.response_time.avg_ms)
        # Успешные измерения: старый прогон (run) и TCP свежего прогона.
        self.assertEqual(report.by_kind["run"].count, 1)
        self.assertEqual(report.by_kind["run"].avg_ms, 10.0)
        self.assertEqual(report.by_kind["tcp"].count, 1)
        self.assertEqual(report.by_kind["tcp"].avg_ms, 2.0)
        self.assertEqual(len(report.no_data_intervals), 1)
        self.assertEqual(
            report.no_data_intervals[0].from_utc, "2026-11-01T00:00:00Z"
        )
        self.assertEqual(
            report.no_data_intervals[0].to_utc, "2026-12-17T09:00:00Z"
        )
        # Период вне покрытия монитора даёт разрыв «нет данных».
        report2 = self.storage.availability_report(
            target,
            "2026-12-17T08:00:00Z",
            "2026-12-17T09:15:00Z",
            "tcp",
            99.0,
        )
        self.assertEqual(report2.kind_used, "tcp")
        self.assertTrue(report2.no_data)
        self.assertIsNone(report2.availability_pct)
        self.assertIsNone(report2.meets_slo)
        self.assertEqual(len(report2.no_data_intervals), 1)
        self.assertEqual(
            report2.no_data_intervals[0].from_utc, "2026-12-17T08:00:00Z"
        )
        self.assertEqual(
            report2.no_data_intervals[0].to_utc, "2026-12-17T09:00:00Z"
        )

    def test_chart_series_buckets_and_stats(self) -> None:
        target = self._create()
        for started, success, duration in (
            ("2026-12-17T10:00:05Z", True, 10.0),
            ("2026-12-17T10:00:15Z", True, 20.0),
            ("2026-12-17T10:00:25Z", False, 99.0),
        ):
            self.storage.save_run(
                make_run(success=success, started_at=started, duration_ms=duration),
                target,
            )
        series = self.storage.chart_series(
            target, "2026-12-17T10:00:00Z", "2026-12-17T10:02:00Z", 10
        )
        self.assertEqual(series.bucket_s, 60)
        self.assertEqual(len(series.points), 3)
        first = series.points[0]
        self.assertEqual(first.bucket_start, "2026-12-17T10:00:00Z")
        self.assertEqual(first.total_runs, 3)
        self.assertEqual(first.failed_runs, 1)
        self.assertEqual(first.min_ms, 10.0)
        self.assertEqual(first.avg_ms, 15.0)
        self.assertEqual(first.max_ms, 20.0)
        self.assertEqual(first.p95_ms, 20.0)
        empty = series.points[1]
        self.assertEqual(empty.total_runs, 0)
        self.assertIsNone(empty.avg_ms)

    def test_backup_database_creates_readable_copy(self) -> None:
        self._create("One")
        dest = Path(self._tmp.name) / "backups" / "copy.db"
        self.storage.backup_database(str(dest))
        self.assertTrue(dest.exists())
        with open_db(str(dest)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM targets").fetchone()[0], 1)
        self._create("Two")
        self.storage.backup_database(str(dest))
        with open_db(str(dest)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM targets").fetchone()[0], 2)

    def test_users_sessions_and_events_storage(self) -> None:
        user = self.storage.create_user(
            "Alice", "admin", "a" * 64, "b" * 32, 200000, "2026-12-17T10:00:00Z"
        )
        self.assertEqual(user.id, 1)
        self.assertEqual(user.role, "admin")
        with self.assertRaises(ConflictError):
            self.storage.create_user(
                "alice", "viewer", "c" * 64, "d" * 32, 200000, "2026-12-17T10:00:00Z"
            )
        record = self.storage.get_auth_record("ALICE")
        self.assertIsNotNone(record)
        self.assertEqual(record["username"], "Alice")
        self.assertEqual(
            [u.username for u in self.storage.list_users()], ["Alice"]
        )
        with self.assertRaises(ConflictError):
            self.storage.delete_user(1, "2026-12-17T10:01:00Z")
        second = self.storage.create_user(
            "bob", "admin", "e" * 64, "f" * 32, 200000, "2026-12-17T10:01:00Z"
        )
        self.storage.delete_user(1, "2026-12-17T10:02:00Z")
        self.assertEqual([u.username for u in self.storage.list_users()], ["bob"])
        with self.assertRaises(NotFoundError):
            self.storage.delete_user(999)

        self.storage.insert_session(
            "1" * 64, second.id, "2" * 64, "2026-12-17T10:03:00Z",
            "2026-12-17T11:03:00Z", "2026-12-17T10:03:00Z",
        )
        rec = self.storage.get_session_record("1" * 64)
        self.assertIsNotNone(rec)
        self.assertEqual(rec["user"].username, "bob")
        self.storage.touch_session("1" * 64, "2026-12-17T10:05:00Z")
        self.assertEqual(
            self.storage.get_session_record("1" * 64)["last_seen_at"],
            "2026-12-17T10:05:00Z",
        )
        self.storage.change_password(
            second.id, "9" * 64, "8" * 32, 200000, "2026-12-17T10:06:00Z"
        )
        self.assertIsNone(self.storage.get_session_record("1" * 64))
        self.assertEqual(
            self.storage.cleanup_expired_sessions("2026-12-17T10:10:00Z"), 0
        )
        self.storage.insert_session(
            "3" * 64, second.id, "4" * 64, "2026-12-17T10:03:00Z",
            "2026-12-17T10:04:00Z", "2026-12-17T10:03:00Z",
        )
        self.assertEqual(
            self.storage.cleanup_expired_sessions("2026-12-17T10:10:00Z"), 1
        )
        self.assertTrue(self.storage.delete_session("3" * 64) is False)
        self.storage.insert_session(
            "5" * 64, second.id, "6" * 64, "2026-12-17T10:03:00Z",
            "2026-12-17T10:04:00Z", "2026-12-17T10:03:00Z",
        )
        self.assertTrue(self.storage.delete_session("5" * 64))
        events = self._event_types()
        self.assertIn("user_created", events)
        self.assertIn("user_password_changed", events)
        self.assertIn("user_deleted", events)

    def test_persistent_mode_writer_policy(self) -> None:
        self.storage.open_writer()
        self.storage.set_persistent_mode(True)
        self.assertTrue(self.storage.writer_running)
        target = self._create("Persistent")
        self.assertEqual(target.name, "Persistent")
        self.storage.close_writer(2.0)
        self.assertFalse(self.storage.writer_running)
        with self.assertRaises(RuntimeError):
            self.storage.write_event("monitor_started")
        self.storage.set_persistent_mode(False)
        event_id = self.storage.write_event("monitor_started")
        self.assertGreater(event_id, 0)

    def test_floor_hour_and_raw_cutoff(self) -> None:
        from datetime import datetime, timezone

        dt = datetime(2026, 12, 17, 10, 45, 30, 123, tzinfo=timezone.utc)
        self.assertEqual(floor_hour(dt).isoformat(), "2026-12-17T10:00:00+00:00")
        cutoff = raw_cutoff_hour(dt, 30)
        self.assertEqual(cutoff.isoformat(), "2026-11-17T10:00:00+00:00")


if __name__ == "__main__":
    unittest.main()
