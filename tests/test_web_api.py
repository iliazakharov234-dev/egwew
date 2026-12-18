# -*- coding: utf-8 -*-
"""Тесты REST API: цели, история, показатели, график, CSV, инциденты, пользователи."""
from __future__ import annotations

import csv
import io
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

import fakes  # noqa: E402
from test_web_base import WebClientMixin  # noqa: E402

BUCKET_SIZES = {60, 300, 900, 1800, 3600, 7200, 21600, 43200, 86400, 604800}
CSV_HEADER = (
    "run_id,target_id,started_at,duration_ms,success,failure_kind,"
    "failure_status,dns_status,icmp_status,tcp_status,http_status"
)


def utc_iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def period(days: float = 1.0):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    return utc_iso(now - timedelta(days=days)), utc_iso(now)


VALID_TARGET = {
    "name": "Новая цель API",
    "address": "http://127.0.0.1:9090/health",
    "port": 9090,
    "checks": ["tcp", "http"],
    "interval_s": 15.0,
    "timeout_s": 2.5,
    "failure_threshold": 4,
    "recovery_threshold": 3,
    "expected_substring": "OK",
    "forbidden_substring": "ERROR",
    "enabled": True,
}


class TargetApiTest(WebClientMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.admin = self.admin_session()
        self.viewer = self.viewer_session()

    def test_viewer_can_read_all_endpoints(self):
        from_24, to = period(1)
        checks = [
            ("/api/targets", None),
            ("/api/targets/1", None),
            ("/api/targets/1/history?from=" + quote(from_24) + "&to=" + quote(to), None),
            ("/api/targets/1/availability?from=" + quote(from_24) + "&to=" + quote(to), None),
            ("/api/targets/1/chart?from=" + quote(from_24) + "&to=" + quote(to), None),
            ("/api/incidents", None),
            ("/api/auth/session", None),
        ]
        for path, _ in checks:
            response = self.auth_request("GET", path, self.viewer)
            self.assertEqual(response.status, 200, msg=path + " -> " + response.text)
            self.assertIsInstance(response.json(), dict)
        targets = self.auth_request("GET", "/api/targets", self.viewer).json()
        self.assertEqual(targets["total"], 3)
        self.assertEqual([item["id"] for item in targets["items"]], [1, 2, 3])
        self.assertEqual(
            [item["state"] for item in targets["items"]], ["UP", "DOWN", "UNKNOWN"]
        )

    def test_viewer_mutations_forbidden(self):
        requests = [
            ("POST", "/api/targets", VALID_TARGET),
            ("PUT", "/api/targets/1", VALID_TARGET),
            ("DELETE", "/api/targets/1", None),
            ("POST", "/api/targets/1/disable", None),
            ("POST", "/api/targets/1/enable", None),
            ("POST", "/api/users", {"username": "newuser", "password": "password-123", "role": "viewer"}),
            ("POST", "/api/users/2/password", {"new_password": "password-456"}),
            ("DELETE", "/api/users/3", None),
        ]
        for method, path, body in requests:
            response = self.auth_request(method, path, self.viewer, json_body=body)
            self.assertEqual(response.status, 403, msg=f"{method} {path}: {response.text}")
            self.assertEqual(response.json()["error"]["code"], "forbidden")
        users = self.auth_request("GET", "/api/users", self.viewer)
        self.assertEqual(users.status, 403)
        self.assertEqual(users.json()["error"]["code"], "forbidden")
        self.assertEqual(len(self.fake.list_targets()), 3)

    def test_target_status_json_shape(self):
        response = self.auth_request("GET", "/api/targets/1", self.admin)
        self.assertEqual(response.status, 200)
        item = response.json()
        expected_keys = {
            "id", "name", "address", "port", "checks", "interval_s", "timeout_s",
            "failure_threshold", "recovery_threshold", "expected_substring",
            "forbidden_substring", "enabled", "created_at", "updated_at", "state",
            "open_incident_id", "last_run_at", "last_run_success", "last_response_ms",
            "last_failure", "consecutive_successes", "consecutive_failures",
        }
        self.assertEqual(set(item.keys()), expected_keys)
        self.assertEqual(item["state"], "UP")
        self.assertEqual(item["checks"], ["tcp", "http"])
        self.assertTrue(item["last_run_success"])
        self.assertIsNone(item["last_failure"])
        down = self.auth_request("GET", "/api/targets/2", self.admin).json()
        self.assertEqual(down["state"], "DOWN")
        self.assertEqual(down["open_incident_id"], 1)
        self.assertEqual(down["last_failure"], {"kind": "http", "status": "http_error"})
        unknown = self.auth_request("GET", "/api/targets/3", self.admin).json()
        self.assertEqual(unknown["state"], "UNKNOWN")
        self.assertIsNone(unknown["last_run_at"])
        self.assertIsNone(unknown["last_run_success"])
        self.assertIsNone(unknown["last_response_ms"])
        self.assertIsNone(unknown["last_failure"])

    def test_admin_target_crud_flow(self):
        created = self.auth_request("POST", "/api/targets", self.admin, json_body=VALID_TARGET)
        self.assertEqual(created.status, 201, created.text)
        self.assertEqual(created.header("Location"), "/api/targets/4")
        item = created.json()
        self.assertEqual(item["id"], 4)
        self.assertEqual(item["name"], VALID_TARGET["name"])
        self.assertEqual(item["checks"], ["tcp", "http"])
        self.assertEqual(item["state"], "UNKNOWN")
        self.assertIsNone(item["last_run_at"])

        fetched = self.auth_request("GET", "/api/targets/4", self.admin)
        self.assertEqual(fetched.status, 200)
        self.assertEqual(fetched.json()["id"], 4)

        updated_body = dict(VALID_TARGET)
        updated_body.update(
            {
                "name": "Изменённая цель",
                "address": "127.0.0.1",
                "port": 80,
                "checks": ["http", "tcp"],
                "interval_s": 20,
                "timeout_s": 4,
                "failure_threshold": 5,
                "recovery_threshold": 3,
                "expected_substring": None,
                "forbidden_substring": None,
                "enabled": False,
            }
        )
        updated = self.auth_request("PUT", "/api/targets/4", self.admin, json_body=updated_body)
        self.assertEqual(updated.status, 200, updated.text)
        updated_item = updated.json()
        self.assertEqual(updated_item["name"], "Изменённая цель")
        self.assertEqual(updated_item["checks"], ["tcp", "http"])
        self.assertFalse(updated_item["enabled"])
        self.assertEqual(updated_item["created_at"], item["created_at"])
        self.assertEqual(updated_item["state"], "UNKNOWN")

        enabled = self.auth_request("POST", "/api/targets/4/enable", self.admin, json_body={})
        self.assertEqual(enabled.status, 200, enabled.text)
        self.assertTrue(enabled.json()["enabled"])
        enabled_again = self.auth_request("POST", "/api/targets/4/enable", self.admin)
        self.assertEqual(enabled_again.status, 200)
        self.assertTrue(enabled_again.json()["enabled"])

        disabled = self.auth_request("POST", "/api/targets/4/disable", self.admin, json_body={})
        self.assertEqual(disabled.status, 200)
        self.assertFalse(disabled.json()["enabled"])
        disabled_again = self.auth_request("POST", "/api/targets/4/disable", self.admin)
        self.assertEqual(disabled_again.status, 200)
        self.assertFalse(disabled_again.json()["enabled"])

        deleted = self.auth_request("DELETE", "/api/targets/4", self.admin)
        self.assertEqual(deleted.status, 204)
        self.assertEqual(deleted.body, b"")
        self.assertIsNone(deleted.header("Content-Type"))
        self.assertIn(deleted.header("Cache-Control"), ("no-store", None))
        after = self.auth_request("GET", "/api/targets/4", self.admin)
        self.assertEqual(after.status, 404)
        self.assertEqual(after.json()["error"]["code"], "not_found")
        again = self.auth_request("DELETE", "/api/targets/4", self.admin)
        self.assertEqual(again.status, 404)

    def test_target_defaults_when_only_name_and_address(self):
        response = self.auth_request(
            "POST",
            "/api/targets",
            self.admin,
            json_body={"name": "Только имя и адрес", "address": "127.0.0.1"},
        )
        self.assertEqual(response.status, 201, response.text)
        item = response.json()
        self.assertEqual(item["port"], 80)
        self.assertEqual(item["checks"], ["http"])
        self.assertEqual(item["interval_s"], 30.0)
        self.assertEqual(item["timeout_s"], 5.0)
        self.assertEqual(item["failure_threshold"], 3)
        self.assertEqual(item["recovery_threshold"], 2)
        self.assertIsNone(item["expected_substring"])
        self.assertIsNone(item["forbidden_substring"])
        self.assertTrue(item["enabled"])

    def test_target_validation_errors_have_field_and_message(self):
        base = {"name": "Цель", "address": "127.0.0.1"}

        def send(overrides):
            body = dict(base)
            body.update(overrides)
            return self.auth_request("POST", "/api/targets", self.admin, json_body=body)

        cases = [
            ({"name": ""}, "name"),
            ({"name": "   "}, "name"),
            ({"name": "x" * 101}, "name"),
            ({"name": "bad\x01name"}, "name"),
            ({"name": None}, "name"),
            ({"name": 123}, "name"),
            ({"address": ""}, "address"),
            ({"address": "ftp://example.local/"}, "address"),
            ({"address": "http://user:pass@example.local/"}, "address"),
            ({"address": "http://127.0.0.1:8081/"}, "address"),
            ({"address": "http://"}, "address"),
            ({"address": "bad host"}, "address"),
            ({"address": "http://example.local:99999/"}, "address"),
            ({"address": "x" * 256}, "address"),
            ({"address": "127.0.0.1/path"}, "address"),
            ({"port": 0}, "port"),
            ({"port": 65536}, "port"),
            ({"port": "80"}, "port"),
            ({"port": True}, "port"),
            ({"checks": []}, "checks"),
            ({"checks": ["ftp"]}, "checks"),
            ({"checks": ["http", "http"]}, "checks"),
            ({"checks": "http"}, "checks"),
            ({"checks": [1]}, "checks"),
            ({"interval_s": 4.9}, "interval_s"),
            ({"interval_s": 86401}, "interval_s"),
            ({"interval_s": True}, "interval_s"),
            ({"interval_s": "10"}, "interval_s"),
            ({"timeout_s": 0}, "timeout_s"),
            ({"timeout_s": -1}, "timeout_s"),
            ({"timeout_s": 301}, "timeout_s"),
            ({"timeout_s": True}, "timeout_s"),
            ({"failure_threshold": 0}, "failure_threshold"),
            ({"failure_threshold": 101}, "failure_threshold"),
            ({"failure_threshold": True}, "failure_threshold"),
            ({"failure_threshold": 3.0}, "failure_threshold"),
            ({"recovery_threshold": 0}, "recovery_threshold"),
            ({"recovery_threshold": 101}, "recovery_threshold"),
            ({"expected_substring": ""}, "expected_substring"),
            ({"expected_substring": "x" * 257}, "expected_substring"),
            ({"expected_substring": 123}, "expected_substring"),
            ({"forbidden_substring": ""}, "forbidden_substring"),
            ({"forbidden_substring": "x" * 257}, "forbidden_substring"),
            ({"enabled": "true"}, "enabled"),
            ({"enabled": 1}, "enabled"),
        ]
        for overrides, expected_field in cases:
            with self.subTest(overrides=overrides):
                response = send(overrides)
                self.assertEqual(response.status, 400, response.text)
                payload = response.json()
                self.assertEqual(payload["error"]["code"], "validation_error")
                self.assertEqual(payload["error"].get("field"), expected_field, payload)
                self.assertTrue(payload["error"]["message"].startswith("Поле "))

        interval = send({"interval_s": 4.9})
        self.assertEqual(
            interval.json()["error"]["message"],
            "Поле interval_s: интервал должен быть не меньше 5 с",
        )
        checks = send({"checks": ["ftp"]})
        self.assertEqual(
            checks.json()["error"]["message"],
            "Поле checks: допустимые виды проверок: dns, icmp, tcp, http",
        )

    def test_target_validation_accepts_url_ip_and_domain_forms(self):
        variants = [
            {"name": "URL", "address": "https://127.0.0.1:8443/health", "port": 8443},
            {"name": "URL без порта", "address": "http://example.local/path"},
            {"name": "IPv4", "address": "127.0.0.1"},
            {"name": "IPv6", "address": "::1"},
            {"name": "Домен", "address": "example-1.local"},
        ]
        for body in variants:
            with self.subTest(body=body):
                response = self.auth_request("POST", "/api/targets", self.admin, json_body=body)
                self.assertEqual(response.status, 201, response.text)

    def test_target_checks_canonical_order(self):
        body = {"name": "Порядок", "address": "127.0.0.1", "checks": ["http", "dns", "tcp"]}
        response = self.auth_request("POST", "/api/targets", self.admin, json_body=body)
        self.assertEqual(response.status, 201, response.text)
        self.assertEqual(response.json()["checks"], ["dns", "tcp", "http"])

    def test_sql_injection_string_is_stored_and_returned_literally(self):
        payload = "Robert'); DROP TABLE targets;--"
        body = {
            "name": payload,
            "address": "127.0.0.1",
            "expected_substring": "'; DELETE FROM users; --",
        }
        created = self.auth_request("POST", "/api/targets", self.admin, json_body=body)
        self.assertEqual(created.status, 201, created.text)
        target_id = created.json()["id"]
        self.assertEqual(created.json()["name"], payload)
        fetched = self.auth_request("GET", f"/api/targets/{target_id}", self.admin)
        self.assertEqual(fetched.status, 200)
        self.assertEqual(fetched.json()["name"], payload)
        self.assertEqual(fetched.json()["expected_substring"], "'; DELETE FROM users; --")
        listing = self.auth_request("GET", "/api/targets", self.admin).json()
        self.assertIn(payload, [item["name"] for item in listing["items"]])
        self.assertEqual(len(self.fake.list_targets()), 4)

    def test_get_and_operations_on_missing_or_invalid_target_return_404(self):
        for path in (
            "/api/targets/9999",
            "/api/targets/abc",
            "/api/targets/0",
            "/api/targets/9999/history",
            "/api/targets/9999/availability",
            "/api/targets/9999/chart",
            "/api/targets/9999/history.csv",
        ):
            response = self.auth_request("GET", path, self.admin)
            self.assertEqual(response.status, 404, msg=path + " -> " + response.text)
            self.assertEqual(response.json()["error"]["code"], "not_found")
        for method, path, body in (
            ("PUT", "/api/targets/9999", VALID_TARGET),
            ("DELETE", "/api/targets/9999", None),
            ("POST", "/api/targets/9999/enable", None),
            ("POST", "/api/targets/9999/disable", None),
        ):
            response = self.auth_request(method, path, self.admin, json_body=body)
            self.assertEqual(response.status, 404, msg=f"{method} {path}")

    def test_validation_happens_before_lookup_on_update(self):
        response = self.auth_request(
            "PUT", "/api/targets/9999", self.admin, json_body={"name": "", "address": "127.0.0.1"}
        )
        self.assertEqual(response.status, 400)
        self.assertEqual(response.json()["error"]["field"], "name")

    def test_include_disabled_filter_and_invalid_value(self):
        disable = self.auth_request("POST", "/api/targets/1/disable", self.admin)
        self.assertEqual(disable.status, 200)
        default = self.auth_request("GET", "/api/targets", self.admin).json()
        self.assertIn(1, [item["id"] for item in default["items"]])
        disabled_item = [item for item in default["items"] if item["id"] == 1][0]
        self.assertFalse(disabled_item["enabled"])
        self.assertEqual(disabled_item["state"], "UP")

        only_enabled = self.auth_request("GET", "/api/targets?include_disabled=false", self.admin)
        self.assertEqual(only_enabled.status, 200)
        ids = [item["id"] for item in only_enabled.json()["items"]]
        self.assertNotIn(1, ids)
        self.assertEqual(ids, [2, 3])

        invalid = self.auth_request("GET", "/api/targets?include_disabled=maybe", self.admin)
        self.assertEqual(invalid.status, 400)
        self.assertEqual(invalid.json()["error"]["field"], "include_disabled")

    def test_history_pagination_sorting_and_keys(self):
        from_24, to = period(1)
        response = self.auth_request(
            "GET",
            f"/api/targets/1/history?from={quote(from_24)}&to={quote(to)}&limit=5&offset=2",
            self.admin,
        )
        self.assertEqual(response.status, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["target_id"], 1)
        self.assertEqual(payload["from"], from_24)
        self.assertEqual(payload["to"], to)
        self.assertEqual(payload["total"], 30)
        self.assertEqual(payload["limit"], 5)
        self.assertEqual(payload["offset"], 2)
        self.assertEqual(len(payload["items"]), 5)
        started = [item["started_at"] for item in payload["items"]]
        self.assertEqual(started, sorted(started))
        self.assertEqual(payload["items"][0]["run_id"], 1003)
        run = payload["items"][0]
        self.assertEqual(
            set(run.keys()),
            {
                "run_id", "target_id", "started_at", "duration_ms", "success",
                "failure_kind", "failure_status", "probes",
            },
        )
        self.assertIn("kind", run["probes"][0])
        self.assertEqual([probe["kind"] for probe in run["probes"]], ["tcp", "http"])

        defaults = self.auth_request("GET", "/api/targets/1/history", self.admin)
        self.assertEqual(defaults.status, 200)
        self.assertEqual(defaults.json()["limit"], 100)
        self.assertEqual(defaults.json()["offset"], 0)

    def test_history_and_period_validation_errors(self):
        from_24, to = period(1)
        cases = [
            ("limit=1001", "limit"),
            ("limit=0", "limit"),
            ("limit=abc", "limit"),
            ("offset=-1", "offset"),
            ("offset=abc", "offset"),
            ("from=bad", "from"),
            ("from=2026-13-40T00:00:00Z", "from"),
            ("to=" + quote("2026-12-17 10:00:00"), "to"),
            (f"from={quote(to)}&to={quote(from_24)}", "from"),
            ("from=2025-01-01T00:00:00Z&to=2026-12-17T00:00:00Z", "from"),
        ]
        for query, field in cases:
            with self.subTest(query=query):
                response = self.auth_request("GET", f"/api/targets/1/history?{query}", self.admin)
                self.assertEqual(response.status, 400, response.text)
                self.assertEqual(response.json()["error"]["code"], "validation_error")
                self.assertEqual(response.json()["error"].get("field"), field, response.text)
        too_long = self.auth_request(
            "GET", "/api/targets/1/history?from=2025-01-01T00:00:00Z&to=2026-12-17T00:00:00Z", self.admin
        )
        self.assertIn("период", too_long.json()["error"]["message"])

        only_from = self.auth_request(
            "GET", f"/api/targets/1/history?from={quote(from_24)}", self.admin
        )
        self.assertEqual(only_from.status, 200)
        only_to = self.auth_request("GET", f"/api/targets/1/history?to={quote(to)}", self.admin)
        self.assertEqual(only_to.status, 200)

    def test_availability_shape_values_and_kind(self):
        from_24, to = period(1)
        response = self.auth_request(
            "GET",
            f"/api/targets/1/availability?from={quote(from_24)}&to={quote(to)}",
            self.admin,
        )
        self.assertEqual(response.status, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["target_id"], 1)
        self.assertEqual(payload["from"], from_24)
        self.assertEqual(payload["to"], to)
        self.assertEqual(payload["total_runs"], 30)
        self.assertEqual(payload["successful_runs"], 27)
        self.assertEqual(payload["failed_runs"], 3)
        self.assertEqual(payload["availability_pct"], 90.0)
        self.assertFalse(payload["no_data"])
        self.assertIsInstance(payload["no_data_intervals"], list)
        self.assertEqual(payload["kind_used"], "http")
        self.assertEqual(set(payload["by_kind"].keys()), {"run", "dns", "icmp", "tcp", "http"})
        self.assertEqual(payload["response_time"], payload["by_kind"]["http"])
        self.assertEqual(payload["by_kind"]["http"]["count"], 27)
        self.assertEqual(payload["by_kind"]["run"]["count"], 27)
        self.assertEqual(payload["by_kind"]["tcp"]["count"], 30)
        self.assertEqual(payload["by_kind"]["dns"]["count"], 0)
        self.assertIsNone(payload["by_kind"]["dns"]["avg_ms"])
        self.assertEqual(payload["slo_target_pct"], 99.0)
        self.assertFalse(payload["meets_slo"])

        dns_kind = self.auth_request(
            "GET",
            f"/api/targets/1/availability?from={quote(from_24)}&to={quote(to)}&kind=dns",
            self.admin,
        )
        self.assertEqual(dns_kind.status, 200)
        self.assertEqual(dns_kind.json()["kind_used"], "dns")
        self.assertEqual(dns_kind.json()["response_time"]["count"], 0)
        self.assertIsNone(dns_kind.json()["response_time"]["avg_ms"])

        bad_kind = self.auth_request("GET", "/api/targets/1/availability?kind=quic", self.admin)
        self.assertEqual(bad_kind.status, 400)
        self.assertEqual(bad_kind.json()["error"]["field"], "kind")

    def test_availability_no_data_for_unknown_target_and_old_period(self):
        from_24, to = period(1)
        response = self.auth_request(
            "GET",
            f"/api/targets/3/availability?from={quote(from_24)}&to={quote(to)}",
            self.admin,
        )
        self.assertEqual(response.status, 200)
        payload = response.json()
        self.assertEqual(payload["total_runs"], 0)
        self.assertEqual(payload["successful_runs"], 0)
        self.assertEqual(payload["failed_runs"], 0)
        self.assertIsNone(payload["availability_pct"])
        self.assertTrue(payload["no_data"])
        self.assertFalse(payload["meets_slo"])

        old_from, old_to = period(40)
        old_to = utc_iso(
            datetime.strptime(old_to, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            - timedelta(days=35)
        )
        old_from = utc_iso(
            datetime.strptime(old_from, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            - timedelta(days=35)
        )
        empty = self.auth_request(
            "GET",
            f"/api/targets/1/availability?from={quote(old_from)}&to={quote(old_to)}",
            self.admin,
        )
        self.assertEqual(empty.status, 200)
        self.assertIsNone(empty.json()["availability_pct"])
        self.assertTrue(empty.json()["no_data"])

    def test_chart_series_and_validation(self):
        from_30, to = period(30)
        response = self.auth_request(
            "GET",
            f"/api/targets/1/chart?from={quote(from_30)}&to={quote(to)}",
            self.admin,
        )
        self.assertEqual(response.status, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["target_id"], 1)
        self.assertIn(payload["bucket_s"], BUCKET_SIZES)
        self.assertTrue(payload["points"])
        self.assertLessEqual(len(payload["points"]), int(self.config.reporting.chart_max_points))
        total = 0
        for point in payload["points"]:
            self.assertEqual(
                set(point.keys()),
                {"t", "total_runs", "failed_runs", "avg_ms", "min_ms", "max_ms", "p95_ms"},
            )
            self.assertTrue(point["t"].endswith("Z"))
            total += point["total_runs"]
        self.assertEqual(total, 30)
        self.assertTrue(any(point["total_runs"] > 0 for point in payload["points"]))

        limited = self.auth_request(
            "GET",
            f"/api/targets/1/chart?from={quote(from_30)}&to={quote(to)}&points=10",
            self.admin,
        )
        self.assertEqual(limited.status, 200)
        self.assertLessEqual(len(limited.json()["points"]), 10)

        for bad in ("points=5", "points=2001", "points=abc", "points="):
            invalid = self.auth_request(
                "GET", f"/api/targets/1/chart?from={quote(from_30)}&to={quote(to)}&{bad}", self.admin
            )
            self.assertEqual(invalid.status, 400, msg=bad)
            self.assertEqual(invalid.json()["error"].get("field"), "points", msg=bad)

        bad_date = self.auth_request("GET", "/api/targets/1/chart?from=bad&to=" + quote(to), self.admin)
        self.assertEqual(bad_date.status, 400)
        self.assertEqual(bad_date.json()["error"]["field"], "from")

    def test_csv_export_headers_and_rows(self):
        from_24, to = period(1)
        response = self.auth_request(
            "GET",
            f"/api/targets/1/history.csv?from={quote(from_24)}&to={quote(to)}",
            self.admin,
        )
        self.assertEqual(response.status, 200, response.text)
        self.assertEqual(response.header("Content-Type"), "text/csv; charset=utf-8")
        self.assertEqual(
            response.header("Content-Disposition"),
            'attachment; filename="target_1_history.csv"',
        )
        self.assertEqual(response.header("Cache-Control"), "no-store")
        self.assertFalse(response.body.startswith(b"\xef\xbb\xbf"))
        text = response.body.decode("utf-8")
        self.assertNotIn("\r", text)
        self.assertTrue(text.endswith("\n"))
        lines = text.split("\n")
        self.assertEqual(lines[-1], "")
        data_lines = lines[:-1]
        self.assertEqual(data_lines[0], CSV_HEADER)
        self.assertEqual(len(data_lines), 31)
        rows = list(csv.reader(io.StringIO(text)))
        self.assertEqual(len(rows), 31)
        self.assertTrue(all(len(row) == 11 for row in rows))
        self.assertEqual(sum(1 for row in rows[1:] if row[4] == "1"), 27)
        self.assertEqual(sum(1 for row in rows[1:] if row[4] == "0"), 3)
        self.assertTrue(all(row[1] == "1" for row in rows[1:]))
        starts = [row[2] for row in rows[1:]]
        self.assertEqual(starts, sorted(starts))
        failed_row = [row for row in rows[1:] if row[4] == "0"][0]
        self.assertEqual(failed_row[5], "http")
        self.assertEqual(failed_row[6], "http_error")
        self.assertEqual(failed_row[10], "http_error")

    def test_csv_quotes_fields_with_commas_and_quotes(self):
        now = datetime.now(timezone.utc).replace(microsecond=0)
        started = utc_iso(now)
        self.fake.add_run(
            1,
            started_at=started,
            success=False,
            duration_ms=5.0123,
            failure_kind='http,"custom"',
            failure_status='error, "quoted"',
            probe_statuses={"http": "error"},
        )
        from_ = utc_iso(now - timedelta(seconds=60))
        to_ = utc_iso(now + timedelta(seconds=60))
        response = self.auth_request(
            "GET",
            f"/api/targets/1/history.csv?from={quote(from_)}&to={quote(to_)}",
            self.admin,
        )
        self.assertEqual(response.status, 200)
        self.assertIn('"http,""custom"""', response.text)
        self.assertIn('"error, ""quoted"""', response.text)
        rows = list(csv.reader(io.StringIO(response.text)))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][5], 'http,"custom"')
        self.assertEqual(rows[1][6], 'error, "quoted"')
        self.assertEqual(rows[1][3], "5.012")
        self.assertEqual(rows[1][4], "0")

        no_target = self.auth_request("GET", "/api/targets/999/history.csv", self.admin)
        self.assertEqual(no_target.status, 404)

    def test_incidents_filters_sorting_pagination_and_errors(self):
        from_24, to = period(1)
        base = f"from={quote(from_24)}&to={quote(to)}"
        response = self.auth_request("GET", f"/api/incidents?{base}", self.admin)
        self.assertEqual(response.status, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["total"], 2)
        self.assertEqual(payload["limit"], 100)
        self.assertEqual(payload["offset"], 0)
        self.assertEqual([item["id"] for item in payload["items"]], [1, 2])
        open_item, closed_item = payload["items"]
        self.assertTrue(open_item["is_open"])
        self.assertEqual(open_item["target_id"], 2)
        self.assertEqual(open_item["target_name"], "Недоступный узел")
        self.assertIsNone(open_item["closed_at"])
        self.assertIsNone(open_item["duration_s"])
        self.assertEqual(open_item["reason_kind"], "http")
        self.assertEqual(open_item["reason_status"], "http_error")
        self.assertFalse(closed_item["is_open"])
        self.assertEqual(closed_item["target_id"], 1)
        self.assertEqual(closed_item["duration_s"], 300.0)
        self.assertIsNotNone(closed_item["closed_at"])

        default = self.auth_request("GET", "/api/incidents", self.admin)
        self.assertEqual(default.status, 200)
        self.assertEqual(default.json()["total"], 2)

        open_only = self.auth_request("GET", "/api/incidents?status=open", self.admin).json()
        self.assertEqual(open_only["total"], 1)
        self.assertTrue(open_only["items"][0]["is_open"])
        closed_only = self.auth_request("GET", "/api/incidents?status=closed", self.admin).json()
        self.assertEqual(closed_only["total"], 1)
        self.assertFalse(closed_only["items"][0]["is_open"])

        by_target = self.auth_request("GET", "/api/incidents?target_id=2", self.admin).json()
        self.assertEqual(by_target["total"], 1)
        empty_target = self.auth_request("GET", "/api/incidents?target_id=999", self.admin)
        self.assertEqual(empty_target.status, 200)
        self.assertEqual(empty_target.json()["total"], 0)
        self.assertEqual(empty_target.json()["items"], [])
        unknown_created = self.auth_request("GET", "/api/incidents?target_id=3", self.admin)
        self.assertEqual(unknown_created.status, 200)
        self.assertEqual(unknown_created.json()["total"], 0)

        page = self.auth_request("GET", "/api/incidents?limit=1&offset=1", self.admin).json()
        self.assertEqual(page["total"], 2)
        self.assertEqual(len(page["items"]), 1)
        self.assertEqual(page["items"][0]["id"], 2)

        error_cases = [
            ("status=bogus", "status"),
            ("target_id=abc", "target_id"),
            ("target_id=0", "target_id"),
            ("target_id=-5", "target_id"),
            ("limit=0", "limit"),
            ("limit=1001", "limit"),
            ("offset=-1", "offset"),
            ("from=bad", "from"),
            (f"from={quote(to)}&to={quote(from_24)}", "from"),
        ]
        for query, field in error_cases:
            with self.subTest(query=query):
                bad = self.auth_request("GET", f"/api/incidents?{query}", self.admin)
                self.assertEqual(bad.status, 400, msg=query + " -> " + bad.text)
                self.assertEqual(bad.json()["error"]["code"], "validation_error")
                self.assertEqual(bad.json()["error"].get("field"), field, msg=query)

    def test_users_list_create_duplicates_and_validation(self):
        listed = self.auth_request("GET", "/api/users", self.admin)
        self.assertEqual(listed.status, 200)
        payload = listed.json()
        self.assertEqual(payload["total"], 2)
        self.assertEqual([item["id"] for item in payload["items"]], [1, 2])
        self.assertEqual([item["username"] for item in payload["items"]], ["admin", "viewer"])
        for item in payload["items"]:
            self.assertEqual(set(item.keys()), {"id", "username", "role", "created_at"})
            self.assertNotIn("password", item)
            self.assertNotIn("password_hash", item)

        created = self.auth_request(
            "POST",
            "/api/users",
            self.admin,
            json_body={"username": "operator", "password": "strong-pass-1", "role": "viewer"},
        )
        self.assertEqual(created.status, 201, created.text)
        self.assertEqual(created.header("Location"), "/api/users/3")
        user = created.json()
        self.assertEqual(user["id"], 3)
        self.assertEqual(user["username"], "operator")
        self.assertEqual(user["role"], "viewer")
        self.assertEqual(set(user.keys()), {"id", "username", "role", "created_at"})
        self.assertEqual(self.auth_request("GET", "/api/users", self.admin).json()["total"], 3)

        duplicate = self.auth_request(
            "POST",
            "/api/users",
            self.admin,
            json_body={"username": "Operator", "password": "strong-pass-1", "role": "viewer"},
        )
        self.assertEqual(duplicate.status, 409)
        self.assertEqual(duplicate.json()["error"]["code"], "conflict")
        self.assertEqual(
            duplicate.json()["error"]["message"],
            "Пользователь с таким именем уже существует",
        )

        invalid_cases = [
            ({"username": "ab", "password": "strong-pass-1", "role": "viewer"}, "username"),
            ({"username": "a b c", "password": "strong-pass-1", "role": "viewer"}, "username"),
            ({"username": "goodname", "password": "short", "role": "viewer"}, "password"),
            ({"username": "goodname", "password": "x" * 129, "role": "viewer"}, "password"),
            ({"username": "goodname", "password": "strong-pass-1", "role": "root"}, "role"),
            ({"username": "goodname", "password": "strong-pass-1", "role": None}, "role"),
        ]
        for body, field in invalid_cases:
            with self.subTest(body=body):
                response = self.auth_request("POST", "/api/users", self.admin, json_body=body)
                self.assertEqual(response.status, 400, response.text)
                self.assertEqual(response.json()["error"]["code"], "validation_error")
                self.assertEqual(response.json()["error"].get("field"), field)

    def test_user_password_change_validates_and_revokes_sessions(self):
        viewer = self.viewer_session()
        viewer_id = 2

        short = self.auth_request(
            "POST", f"/api/users/{viewer_id}/password", self.admin, json_body={"new_password": "short"}
        )
        self.assertEqual(short.status, 400)
        self.assertEqual(short.json()["error"]["field"], "new_password")

        missing = self.auth_request(
            "POST", "/api/users/999/password", self.admin, json_body={"new_password": "valid-password"}
        )
        self.assertEqual(missing.status, 404)
        self.assertEqual(missing.json()["error"]["code"], "not_found")

        changed = self.auth_request(
            "POST",
            f"/api/users/{viewer_id}/password",
            self.admin,
            json_body={"new_password": "new-viewer-pass"},
        )
        self.assertEqual(changed.status, 200, changed.text)
        self.assertEqual(changed.json(), {"status": "ok"})

        old_session = self.auth_request("GET", "/api/auth/session", viewer)
        self.assertEqual(old_session.status, 401)
        old_login = self.login(fakes.VIEWER_USERNAME, fakes.VIEWER_PASSWORD)
        self.assertEqual(old_login.status, 401)
        new_login = self.login(fakes.VIEWER_USERNAME, "new-viewer-pass")
        self.assertEqual(new_login.status, 200, new_login.text)

    def test_user_delete_and_last_admin_protection(self):
        viewer = self.viewer_session()
        deleted = self.auth_request("DELETE", "/api/users/2", self.admin)
        self.assertEqual(deleted.status, 204)
        self.assertEqual(deleted.body, b"")
        self.assertEqual(self.auth_request("GET", "/api/auth/session", viewer).status, 401)
        missing = self.auth_request("DELETE", "/api/users/2", self.admin)
        self.assertEqual(missing.status, 404)
        self.assertEqual(missing.json()["error"]["code"], "not_found")

        last_admin = self.auth_request("DELETE", "/api/users/1", self.admin)
        self.assertEqual(last_admin.status, 409)
        self.assertEqual(last_admin.json()["error"]["code"], "conflict")
        self.assertEqual(
            last_admin.json()["error"]["message"],
            "Нельзя удалить последнего администратора",
        )

        second_admin = self.auth_request(
            "POST",
            "/api/users",
            self.admin,
            json_body={"username": "admin2", "password": "admin2-pass-123", "role": "admin"},
        )
        self.assertEqual(second_admin.status, 201, second_admin.text)
        delete_first = self.auth_request("DELETE", "/api/users/1", self.admin)
        self.assertEqual(delete_first.status, 204)
        remaining = self.fake.list_users()
        self.assertEqual([user.username for user in remaining], ["admin2"])


if __name__ == "__main__":
    unittest.main()
