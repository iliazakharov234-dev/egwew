# -*- coding: utf-8 -*-
"""Тесты автомата инцидентов и чистых функций показателей."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone

from monitor.aggregator import (
    availability,
    build_hourly_summaries,
    chart_buckets,
    nearest_rank_percentile,
    no_data_intervals,
    response_stats,
    stats_from_summary_and_raw,
)
from monitor.detector import TargetRuntime, apply_run
from monitor.models import parse_utc
from test_core_support import make_run, make_target


class DetectorTests(unittest.TestCase):
    def test_unknown_success_becomes_up(self) -> None:
        target = make_target(failure_threshold=3, recovery_threshold=2)
        res = apply_run(TargetRuntime(), make_run(success=True), target)
        self.assertEqual(res.state, "UP")
        self.assertEqual(res.consecutive_successes, 1)
        self.assertEqual(res.consecutive_failures, 0)
        self.assertIsNone(res.incident_event)

    def test_unknown_failure_below_threshold_becomes_up(self) -> None:
        target = make_target(failure_threshold=3, recovery_threshold=2)
        res1 = apply_run(TargetRuntime(), make_run(success=False), target)
        self.assertEqual(res1.state, "UP")
        self.assertEqual(res1.consecutive_failures, 1)
        self.assertEqual(res1.consecutive_successes, 0)
        self.assertIsNone(res1.incident_event)
        runtime = TargetRuntime(
            state=res1.state,
            consecutive_successes=0,
            consecutive_failures=1,
        )
        res2 = apply_run(runtime, make_run(success=False), target)
        self.assertEqual(res2.state, "UP")
        self.assertEqual(res2.consecutive_failures, 2)
        self.assertIsNone(res2.incident_event)

    def test_unknown_failure_at_threshold_opens_incident(self) -> None:
        target = make_target(failure_threshold=3, recovery_threshold=2)
        runtime = TargetRuntime(
            state="UP", consecutive_successes=0, consecutive_failures=2
        )
        res = apply_run(runtime, make_run(success=False), target)
        self.assertEqual(res.state, "DOWN")
        self.assertEqual(res.consecutive_failures, 3)
        self.assertEqual(res.incident_event, "opened")

    def test_up_success_resets_failure_series(self) -> None:
        target = make_target(failure_threshold=3, recovery_threshold=2)
        runtime = TargetRuntime(
            state="UP", consecutive_successes=1, consecutive_failures=2
        )
        res = apply_run(runtime, make_run(success=True), target)
        self.assertEqual(res.state, "UP")
        self.assertEqual(res.consecutive_successes, 2)
        self.assertEqual(res.consecutive_failures, 0)
        self.assertIsNone(res.incident_event)

    def test_up_failure_opens_after_n_and_resets_successes(self) -> None:
        target = make_target(failure_threshold=2, recovery_threshold=3)
        runtime = TargetRuntime(
            state="UP", consecutive_successes=5, consecutive_failures=0
        )
        r1 = apply_run(runtime, make_run(success=False), target)
        self.assertEqual(r1.state, "UP")
        self.assertEqual(r1.consecutive_successes, 0)
        self.assertEqual(r1.consecutive_failures, 1)
        runtime2 = TargetRuntime(
            state=r1.state,
            consecutive_successes=r1.consecutive_successes,
            consecutive_failures=r1.consecutive_failures,
        )
        r2 = apply_run(runtime2, make_run(success=False), target)
        self.assertEqual(r2.state, "DOWN")
        self.assertEqual(r2.incident_event, "opened")

    def test_down_failure_does_not_duplicate_incident(self) -> None:
        target = make_target(failure_threshold=3, recovery_threshold=2)
        runtime = TargetRuntime(
            state="DOWN",
            consecutive_successes=0,
            consecutive_failures=3,
            open_incident_id=11,
        )
        res = apply_run(runtime, make_run(success=False), target)
        self.assertEqual(res.state, "DOWN")
        self.assertEqual(res.consecutive_failures, 4)
        self.assertEqual(res.consecutive_successes, 0)
        self.assertEqual(res.open_incident_id, 11)
        self.assertIsNone(res.incident_event)

    def test_down_success_below_m_stays_down_then_closes(self) -> None:
        target = make_target(failure_threshold=3, recovery_threshold=2)
        runtime = TargetRuntime(
            state="DOWN",
            consecutive_successes=0,
            consecutive_failures=3,
            open_incident_id=7,
        )
        r1 = apply_run(runtime, make_run(success=True), target)
        self.assertEqual(r1.state, "DOWN")
        self.assertEqual(r1.consecutive_successes, 1)
        self.assertEqual(r1.consecutive_failures, 0)
        self.assertEqual(r1.open_incident_id, 7)
        self.assertIsNone(r1.incident_event)
        runtime2 = TargetRuntime(
            state="DOWN",
            consecutive_successes=r1.consecutive_successes,
            consecutive_failures=0,
            open_incident_id=7,
        )
        r2 = apply_run(runtime2, make_run(success=True), target)
        self.assertEqual(r2.state, "UP")
        self.assertIsNone(r2.open_incident_id)
        self.assertEqual(r2.incident_event, "closed")

    def test_down_failure_after_success_resets_recovery_counter(self) -> None:
        target = make_target(failure_threshold=3, recovery_threshold=3)
        runtime = TargetRuntime(
            state="DOWN",
            consecutive_successes=2,
            consecutive_failures=1,
            open_incident_id=5,
        )
        res = apply_run(runtime, make_run(success=False), target)
        self.assertEqual(res.state, "DOWN")
        self.assertEqual(res.consecutive_successes, 0)
        self.assertEqual(res.consecutive_failures, 2)
        self.assertIsNone(res.incident_event)

    def test_thresholds_one_open_and_close_immediately(self) -> None:
        target = make_target(failure_threshold=1, recovery_threshold=1)
        opened = apply_run(TargetRuntime(state="UP"), make_run(success=False), target)
        self.assertEqual(opened.state, "DOWN")
        self.assertEqual(opened.incident_event, "opened")
        closed = apply_run(
            TargetRuntime(state="DOWN", open_incident_id=3),
            make_run(success=True),
            target,
        )
        self.assertEqual(closed.state, "UP")
        self.assertEqual(closed.incident_event, "closed")
        self.assertIsNone(closed.open_incident_id)


class AggregatorTests(unittest.TestCase):
    def test_nearest_rank_percentile_known_values(self) -> None:
        self.assertIsNone(nearest_rank_percentile([], 0.95))
        self.assertEqual(nearest_rank_percentile(list(range(1, 101)), 0.95), 95)
        self.assertEqual(nearest_rank_percentile(list(range(1, 21)), 0.95), 19)
        self.assertEqual(nearest_rank_percentile(list(range(1, 11)), 0.95), 10)
        self.assertEqual(nearest_rank_percentile([5.0, 1.0, 9.0], 0.5), 5.0)
        self.assertEqual(nearest_rank_percentile([5.0, 1.0, 9.0], 1.0), 9.0)

    def test_response_stats_known_values(self) -> None:
        stats = response_stats([10.0, 20.0, 30.0, 40.0])
        self.assertEqual(stats.count, 4)
        self.assertEqual(stats.min_ms, 10.0)
        self.assertEqual(stats.avg_ms, 25.0)
        self.assertEqual(stats.max_ms, 40.0)
        self.assertEqual(stats.p95_ms, 40.0)
        empty = response_stats([])
        self.assertEqual(empty.count, 0)
        self.assertIsNone(empty.min_ms)
        self.assertIsNone(empty.avg_ms)
        self.assertIsNone(empty.max_ms)
        self.assertIsNone(empty.p95_ms)

    def test_availability_formula_and_rounding(self) -> None:
        self.assertIsNone(availability(0, 0))
        self.assertEqual(availability(3, 2), 66.67)
        self.assertEqual(availability(4, 3), 75.0)
        self.assertEqual(availability(10, 10), 100.0)
        self.assertEqual(availability(10, 0), 0.0)

    def test_chart_buckets_small_and_large_ranges(self) -> None:
        size, starts = chart_buckets(
            "2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z", 10
        )
        self.assertEqual(size, 900)
        self.assertEqual(len(starts), 5)
        self.assertEqual(starts[0], "2026-01-01T00:00:00Z")
        self.assertEqual(starts[-1], "2026-01-01T01:00:00Z")
        size_small, starts_small = chart_buckets(
            "2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z", 240
        )
        self.assertEqual(size_small, 60)
        self.assertEqual(len(starts_small), 61)
        size_big, starts_big = chart_buckets(
            "2026-01-01T00:00:00Z", "2026-04-11T00:00:00Z", 10
        )
        # 100 суток: недельная корзина не помещается -> 2 недели.
        self.assertEqual(size_big, 604800 * 2)
        self.assertLessEqual(len(starts_big), 11)
        self.assertTrue(all(s.endswith("Z") for s in starts_big))

    def test_build_hourly_summaries_groups_and_stats(self) -> None:
        entries = [
            {"target_id": 1, "kind": "run", "bucket_start": "2026-01-01T10:00:00Z",
             "success": True, "value_ms": 10.0},
            {"target_id": 1, "kind": "run", "bucket_start": "2026-01-01T10:00:00Z",
             "success": True, "value_ms": 30.0},
            {"target_id": 1, "kind": "run", "bucket_start": "2026-01-01T10:00:00Z",
             "success": False, "value_ms": 99.0},
            {"target_id": 1, "kind": "http", "bucket_start": "2026-01-01T10:00:00Z",
             "success": False, "value_ms": 5.0},
        ]
        rows = build_hourly_summaries(entries)
        by_key = {(r["kind"], r["bucket_start"]): r for r in rows}
        run = by_key[("run", "2026-01-01T10:00:00Z")]
        self.assertEqual(run["total_count"], 3)
        self.assertEqual(run["failure_count"], 1)
        self.assertEqual(run["rtt_min_ms"], 10.0)
        self.assertEqual(run["rtt_avg_ms"], 20.0)
        self.assertEqual(run["rtt_max_ms"], 30.0)
        self.assertEqual(run["rtt_p95_ms"], 30.0)
        http = by_key[("http", "2026-01-01T10:00:00Z")]
        self.assertEqual(http["total_count"], 1)
        self.assertEqual(http["failure_count"], 1)
        self.assertIsNone(http["rtt_avg_ms"])

    def test_stats_from_summary_and_raw_weighted(self) -> None:
        summary_rows = [
            {"total_count": 4, "failure_count": 1, "rtt_min_ms": 5.0,
             "rtt_avg_ms": 10.0, "rtt_max_ms": 20.0, "rtt_p95_ms": 20.0},
            {"total_count": 1, "failure_count": 0, "rtt_min_ms": 30.0,
             "rtt_avg_ms": 30.0, "rtt_max_ms": 30.0, "rtt_p95_ms": 30.0},
        ]
        stats = stats_from_summary_and_raw(summary_rows, [40.0, 50.0])
        self.assertEqual(stats.count, 3 + 1 + 2)
        self.assertEqual(stats.min_ms, 5.0)
        self.assertEqual(stats.max_ms, 50.0)
        self.assertEqual(stats.avg_ms, (10.0 * 3 + 30.0 + 40.0 + 50.0) / 6)
        self.assertEqual(stats.p95_ms, 50.0)

    def test_no_data_intervals_complement(self) -> None:
        t = lambda h, m=0: datetime(2026, 1, 1, h, m, 0, tzinfo=timezone.utc)
        gaps = no_data_intervals(
            "2026-01-01T00:00:00Z",
            "2026-01-01T04:00:00Z",
            [(t(1), t(2)), (t(3), t(4))],
        )
        self.assertEqual(
            [(g.from_utc, g.to_utc) for g in gaps],
            [
                ("2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z"),
                ("2026-01-01T02:00:00Z", "2026-01-01T03:00:00Z"),
            ],
        )
        covered = no_data_intervals(
            "2026-01-01T00:00:00Z",
            "2026-01-01T02:00:00Z",
            [(t(0), t(2))],
        )
        self.assertEqual(covered, [])
        self.assertEqual(parse_utc(gaps[0].from_utc).hour, 0)


if __name__ == "__main__":
    unittest.main()
