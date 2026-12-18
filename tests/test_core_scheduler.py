# -*- coding: utf-8 -*-
"""Тесты расписания на виртуальном времени: интервалы, параллельность, наложения."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest

from monitor.models import TargetInput
from monitor.scheduler import Scheduler
from monitor.storage import Storage
from test_core_support import (
    VirtualClock,
    make_config,
    make_probe,
    make_run,
)


class SchedulerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg = make_config(self._tmp.name)
        self.clock = VirtualClock("2026-12-17T10:00:00Z")
        self.storage = Storage(self.cfg, self.clock)
        self.storage.init_schema()
        self.storage.open_writer()
        self.schedulers: list[Scheduler] = []
        self.release_events: list[threading.Event] = []

    def tearDown(self) -> None:
        for event in self.release_events:
            event.set()
        for scheduler in self.schedulers:
            try:
                scheduler.stop(timeout=1.0)
            except Exception:
                pass
        try:
            self.storage.close_writer(2.0)
        finally:
            self._tmp.cleanup()

    def _target(self, name: str = "T", **overrides):
        values = dict(
            name=name,
            address="127.0.0.1",
            port=80,
            checks=("http",),
            interval_s=10.0,
            timeout_s=5.0,
            failure_threshold=3,
            recovery_threshold=2,
            enabled=True,
        )
        values.update(overrides)
        return self.storage.create_target(TargetInput(**values))

    def _ok_run(self, target, clock):
        kind = target.checks[0] if target.checks else "http"
        return make_run(
            target_id=target.id,
            success=True,
            started_at=clock.iso(),
            duration_ms=5.0,
            results=(make_probe(target.id, kind, "success", clock.iso(), 5.0),),
        )

    def _scheduler(self, run_func=None):
        sched = Scheduler(
            self.cfg, self.storage, self.clock, run_func=run_func or self._ok_run
        )
        self.schedulers.append(sched)
        return sched

    def test_tick_schedules_immediately_and_respects_interval(self) -> None:
        target = self._target(interval_s=10.0)
        sched = self._scheduler()
        self.assertEqual(sched.tick(), [target.id])
        self.assertTrue(sched.wait_idle(2.0))
        self.assertEqual(self.storage.get_history(
            target.id, "2026-12-17T00:00:00Z", "2026-12-17T23:59:59Z"
        ).total, 1)
        self.clock.advance(9.9)
        self.assertEqual(sched.tick(), [])
        self.clock.advance(0.2)
        self.assertEqual(sched.tick(), [target.id])
        self.assertTrue(sched.wait_idle(2.0))
        self.assertEqual(self.storage.get_history(
            target.id, "2026-12-17T00:00:00Z", "2026-12-17T23:59:59Z"
        ).total, 2)

    def test_tick_runs_targets_in_parallel(self) -> None:
        t1 = self._target("T1")
        t2 = self._target("T2")
        barrier = threading.Barrier(2)
        seen: list[int] = []
        lock = threading.Lock()

        def parallel_run(target, clock):
            barrier.wait(timeout=1.0)
            with lock:
                seen.append(target.id)
            return self._ok_run(target, clock)

        sched = self._scheduler(parallel_run)
        launched = sched.tick()
        self.assertEqual(launched, [t1.id, t2.id])
        self.assertTrue(sched.wait_idle(2.0))
        self.assertEqual(sorted(seen), [1, 2])

    def test_tick_prevents_overlap_and_counts_skipped_attempts(self) -> None:
        target = self._target(interval_s=1.0)
        started = threading.Event()
        release = threading.Event()
        self.release_events.append(release)

        def blocking_run(t, clock):
            started.set()
            release.wait(timeout=2.0)
            return self._ok_run(t, clock)

        sched = self._scheduler(blocking_run)
        self.assertEqual(sched.tick(), [target.id])
        self.assertTrue(started.wait(1.0))
        self.clock.advance(2.0)
        with self.assertLogs("monitor.scheduler", level="WARNING") as captured:
            self.assertEqual(sched.tick(), [])
        self.assertEqual(sched.overlaps_total, 1)
        self.assertTrue(any("still in flight" in line for line in captured.output))
        release.set()
        self.assertTrue(sched.wait_idle(2.0))
        # next_due уже в прошлом -> следующий прогон сразу после завершения.
        self.assertEqual(sched.tick(), [target.id])
        self.assertTrue(sched.wait_idle(2.0))
        self.assertEqual(
            self.storage.get_history(
                target.id, "2026-12-17T00:00:00Z", "2026-12-17T23:59:59Z"
            ).total,
            2,
        )

    def test_disabled_target_is_not_scheduled_and_refresh_picks_changes(self) -> None:
        target = self._target("Off", enabled=False)
        sched = self._scheduler()
        self.assertEqual(sched.tick(), [])
        self.storage.set_target_enabled(target.id, True)
        sched.refresh_targets()
        self.assertEqual(sched.tick(), [target.id])
        self.assertTrue(sched.wait_idle(2.0))
        self.storage.set_target_enabled(target.id, False)
        sched.refresh_targets()
        self.clock.advance(20)
        self.assertEqual(sched.tick(), [])

    def test_refresh_changed_target_keeps_nearest_due(self) -> None:
        target = self._target("T", interval_s=10.0)
        sched = self._scheduler()
        self.assertEqual(sched.tick(), [target.id])
        self.assertTrue(sched.wait_idle(2.0))
        # next_due = 1010; после сдвига на 5 с и смены интервала на 20:
        # min(1010, 1005 + 20) = 1010.
        self.clock.advance(5.0)
        updated = self.storage.update_target(
            target.id,
            TargetInput(
                name="T2",
                address="127.0.0.1",
                port=80,
                checks=("http",),
                interval_s=20.0,
                timeout_s=5.0,
                failure_threshold=3,
                recovery_threshold=2,
                enabled=True,
            ),
        )
        self.assertEqual(updated.name, "T2")
        sched.refresh_targets()
        self.assertAlmostEqual(sched._next_due[target.id], 1010.0)
        self.clock.advance(4.9)
        self.assertEqual(sched.tick(), [])
        self.clock.advance(0.2)
        self.assertEqual(sched.tick(), [target.id])

    def test_new_target_refresh_gets_immediate_due(self) -> None:
        sched = self._scheduler()
        self.assertEqual(sched.tick(), [])
        self.clock.advance(12.0)
        target = self._target("New", interval_s=30.0)
        sched.refresh_targets()
        self.assertAlmostEqual(sched._next_due[target.id], self.clock.monotonic())
        self.assertEqual(sched.tick(), [target.id])

    def test_schedule_uses_monotonic_not_wall_time(self) -> None:
        target = self._target(interval_s=10.0)
        sched = self._scheduler()
        self.assertEqual(sched.tick(), [target.id])
        self.assertTrue(sched.wait_idle(2.0))
        due_before = sched._next_due[target.id]
        self.clock.set_now("2030-01-01T00:00:00Z")
        self.clock.advance(1.0)  # монотонное время сдвигается на 1 с
        self.assertEqual(sched._next_due[target.id], due_before)
        self.assertEqual(sched.tick(), [])
        self.clock.advance(10.0)
        self.assertEqual(sched.tick(), [target.id])

    def test_stop_respects_timeout_and_is_idempotent(self) -> None:
        target = self._target(interval_s=1.0)
        started = threading.Event()
        release = threading.Event()
        self.release_events.append(release)

        def slow_run(t, clock):
            started.set()
            release.wait(timeout=2.0)
            return self._ok_run(t, clock)

        sched = self._scheduler(slow_run)
        sched.refresh_targets()
        sched.start()
        self.assertIsNotNone(sched._thread)
        self.assertEqual(sched._thread.name, "monitor-scheduler")
        self.assertTrue(started.wait(1.0))
        t0 = time.monotonic()
        sched.stop(timeout=0.2)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.8)
        self.assertFalse(sched._thread is not None and sched._thread.is_alive())
        t1 = time.monotonic()
        sched.stop(timeout=0.2)
        self.assertLess(time.monotonic() - t1, 0.3)
        release.set()
        time.sleep(0.05)
        # Результат незавершившегося к остановке прогона не записан.
        self.assertEqual(
            self.storage.get_history(
                target.id, "2026-12-17T00:00:00Z", "2026-12-17T23:59:59Z"
            ).total,
            0,
        )

    def test_background_dispatcher_runs_initial_check(self) -> None:
        target = self._target("Bg", interval_s=30.0)
        sched = self._scheduler()
        sched.refresh_targets()
        sched.start()
        deadline = time.monotonic() + 2.0
        total = 0
        while time.monotonic() < deadline:
            total = self.storage.get_history(
                target.id, "2026-12-17T00:00:00Z", "2026-12-17T23:59:59Z"
            ).total
            if total >= 1:
                break
            time.sleep(0.02)
        sched.stop(timeout=1.0)
        self.assertGreaterEqual(total, 1)

    def test_overlaps_total_zero_under_normal_operation(self) -> None:
        target = self._target(interval_s=5.0)
        sched = self._scheduler()
        for _ in range(3):
            self.assertEqual(sched.tick(), [target.id])
            self.assertTrue(sched.wait_idle(2.0))
            self.clock.advance(5.0)
        self.assertEqual(sched.overlaps_total, 0)


if __name__ == "__main__":
    unittest.main()
