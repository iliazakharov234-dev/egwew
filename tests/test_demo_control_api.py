"""Тесты контрольного API стенда: status, mode, stop, ошибки 400/404/405."""

import http.client
import io
import json
import socket
import sys
import time
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from demo import target_app


def http_call(port, method, path, body=None, headers=None, timeout=0.5):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        hdrs = dict(headers or {})
        if body is not None and "Content-Type" not in hdrs:
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {key.lower(): value for key, value in resp.getheaders()}
        return resp.status, resp_headers, data
    finally:
        conn.close()


def put_mode(port, payload=None, raw=None):
    if raw is None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return http_call(
        port,
        "PUT",
        "/control/mode",
        body=raw,
        headers={"Content-Type": "application/json"},
    )


def get_status(case, control_port):
    status, headers, body = http_call(control_port, "GET", "/control/status")
    case.assertEqual(status, 200)
    return json.loads(body)


def start_stand(case, **kwargs):
    params = {
        "host": "127.0.0.1",
        "port": 0,
        "control_port": 0,
        "log_stream": io.StringIO(),
    }
    params.update(kwargs)
    stand = target_app.DemoStand(**params)
    case.addCleanup(stand.stop, 1.0)
    stand.start()
    return stand


def assert_port_free(case, port, host="127.0.0.1"):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((host, port))
    except OSError as exc:
        case.fail(f"port {port} is still in use: {exc}")
    finally:
        sock.close()


class ControlApiTest(unittest.TestCase):
    def setUp(self):
        self.stand = start_stand(self)
        self.cport = self.stand.control_port
        self.tport = self.stand.target_port

    def test_status_contract_fields_and_content_type(self):
        status, headers, body = http_call(self.cport, "GET", "/control/status")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "application/json; charset=utf-8")
        self.assertEqual(int(headers["content-length"]), len(body))
        data = json.loads(body)
        self.assertEqual(
            set(data.keys()),
            {
                "mode",
                "target_host",
                "target_port",
                "target_listening",
                "delay_ms",
                "error_code",
                "content",
                "alternating",
                "requests_total",
            },
        )
        self.assertEqual(data["mode"], "normal")
        self.assertEqual(data["target_host"], "127.0.0.1")
        self.assertIsInstance(data["target_port"], int)
        self.assertEqual(data["target_port"], self.tport)
        self.assertIs(data["target_listening"], True)
        self.assertEqual(data["delay_ms"], 1000)
        self.assertEqual(data["error_code"], 503)
        self.assertEqual(data["content"], "OK")
        self.assertEqual(
            data["alternating"],
            {"fail_s": 5.0, "ok_s": 5.0, "phase": None, "phase_remaining_s": None},
        )
        self.assertIsInstance(data["requests_total"], int)
        second = get_status(self, self.cport)
        self.assertEqual(second["requests_total"], 0)

    def test_wrong_methods_405_with_allow_and_unknown_paths_404(self):
        cases = [
            ("POST", "/control/status", "GET"),
            ("PUT", "/control/status", "GET"),
            ("DELETE", "/control/status", "GET"),
            ("GET", "/control/mode", "PUT"),
            ("POST", "/control/mode", "PUT"),
            ("DELETE", "/control/mode", "PUT"),
            ("GET", "/control/stop", "POST"),
            ("PUT", "/control/stop", "POST"),
        ]
        for method, path, allow in cases:
            with self.subTest(method=method, path=path):
                status, headers, body = http_call(self.cport, method, path)
                self.assertEqual(status, 405)
                self.assertEqual(headers["allow"], allow)
                self.assertEqual(
                    headers["content-type"], "application/json; charset=utf-8"
                )
                err = json.loads(body)["error"]
                self.assertEqual(err["code"], "method_not_allowed")
                self.assertTrue(err["message"])

        for method, path in (
            ("GET", "/unknown"),
            ("POST", "/control/unknown"),
            ("PUT", "/control/mode/extra"),
            ("GET", "/"),
        ):
            with self.subTest(method=method, path=path):
                status, headers, body = http_call(self.cport, method, path)
                self.assertEqual(status, 404)
                err = json.loads(body)["error"]
                self.assertEqual(err["code"], "not_found")
                self.assertTrue(err["message"])

    def test_invalid_bodies_return_400(self):
        raw_cases = [
            b"",
            b"{bad",
            b"[]",
            b'"text"',
            b"null",
            b"123",
            b'{\"mode\": \"normal\",}',
            b"\xff\xfe",
        ]
        for raw in raw_cases:
            with self.subTest(raw=raw):
                status, headers, body = put_mode(self.cport, raw=raw)
                self.assertEqual(status, 400)
                self.assertEqual(
                    headers["content-type"], "application/json; charset=utf-8"
                )
                err = json.loads(body)["error"]
                self.assertEqual(err["code"], "validation_error")
                self.assertTrue(err["message"])
                data = get_status(self, self.cport)
                self.assertEqual(data["mode"], "normal")
                self.assertEqual(data["content"], "OK")

    def test_body_must_be_json_object(self):
        for value in ([], "normal", 123, None, True):
            with self.subTest(value=value):
                status, headers, body = put_mode(self.cport, value)
                self.assertEqual(status, 400)
                err = json.loads(body)["error"]
                self.assertEqual(err["code"], "validation_error")

    def test_missing_or_invalid_mode_returns_400_field_mode(self):
        payloads = [
            {"foo": 1},
            {"mode": "bogus"},
            {"mode": ""},
            {"mode": "NORMAL"},
            {"mode": 123},
            {"mode": None},
            {"mode": True},
            {"mode": ["normal"]},
        ]
        for payload in payloads:
            with self.subTest(payload=payload):
                status, headers, body = put_mode(self.cport, payload)
                self.assertEqual(status, 400)
                err = json.loads(body)["error"]
                self.assertEqual(err["code"], "validation_error")
                self.assertEqual(err["field"], "mode")
                self.assertTrue(err["message"])
                data = get_status(self, self.cport)
                self.assertEqual(data["mode"], "normal")

    def test_field_validation_errors_and_atomicity(self):
        put_mode(
            self.cport,
            {
                "mode": "normal",
                "content": "BASE",
                "delay_ms": 100,
                "error_code": 503,
                "alternating_fail_s": 5.0,
                "alternating_ok_s": 5.0,
            },
        )
        bad_cases = []
        for bad in (0, 600001, -1, True, "100", 100.0, None):
            bad_cases.append(("delay_ms", bad))
        for bad in (499, 600, True, "500", 500.0, None):
            bad_cases.append(("error_code", bad))
        for bad in ("x" * 2001, 123, True, None, ["x"]):
            bad_cases.append(("content", bad))
        for bad in (0.04, 3600.1, -1, True, "0.1", None):
            bad_cases.append(("alternating_fail_s", bad))
            bad_cases.append(("alternating_ok_s", bad))

        for field, bad in bad_cases:
            with self.subTest(field=field, value=bad):
                payload = {
                    "mode": "error",
                    "delay_ms": 50,
                    "error_code": 501,
                    "content": "SHOULD_NOT_APPLY",
                    "alternating_fail_s": 0.5,
                    "alternating_ok_s": 0.5,
                    field: bad,
                }
                status, headers, body = put_mode(self.cport, payload)
                self.assertEqual(status, 400)
                self.assertEqual(
                    headers["content-type"], "application/json; charset=utf-8"
                )
                err = json.loads(body)["error"]
                self.assertEqual(err["code"], "validation_error")
                self.assertEqual(err["field"], field)
                self.assertTrue(err["message"])
                data = get_status(self, self.cport)
                self.assertEqual(data["mode"], "normal")
                self.assertEqual(data["content"], "BASE")
                self.assertEqual(data["delay_ms"], 100)
                self.assertEqual(data["error_code"], 503)
                self.assertEqual(data["alternating"]["fail_s"], 5.0)
                self.assertEqual(data["alternating"]["ok_s"], 5.0)

        for raw, field in (
            (b'{"mode":"normal","alternating_fail_s":NaN}', "alternating_fail_s"),
            (b'{"mode":"normal","alternating_ok_s":Infinity}', "alternating_ok_s"),
        ):
            with self.subTest(raw=raw):
                status, headers, body = put_mode(self.cport, raw=raw)
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(body)["error"]["field"], field)

    def test_valid_boundaries_accepted(self):
        status, headers, body = put_mode(
            self.cport, {"mode": "delay", "delay_ms": 600000}
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["delay_ms"], 600000)
        status, headers, body = put_mode(
            self.cport, {"mode": "normal", "delay_ms": 1}
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["delay_ms"], 1)

        status, headers, body = put_mode(
            self.cport, {"mode": "error", "error_code": 500}
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["error_code"], 500)
        status, headers, body = put_mode(
            self.cport, {"mode": "normal", "error_code": 599}
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["error_code"], 599)

        status, headers, body = put_mode(self.cport, {"mode": "normal", "content": ""})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["content"], "")
        content_2000 = "z" * 2000
        status, headers, body = put_mode(
            self.cport, {"mode": "normal", "content": content_2000}
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["content"], content_2000)

        status, headers, body = put_mode(
            self.cport,
            {
                "mode": "normal",
                "alternating_fail_s": 0.05,
                "alternating_ok_s": 3600,
            },
        )
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["alternating"]["fail_s"], 0.05)
        self.assertIsInstance(data["alternating"]["fail_s"], float)
        self.assertEqual(data["alternating"]["ok_s"], 3600.0)
        self.assertIsInstance(data["alternating"]["ok_s"], float)

    def test_stop_via_control_api_and_ports_released(self):
        started = time.monotonic()
        status, headers, body = http_call(self.cport, "POST", "/control/stop")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "application/json; charset=utf-8")
        self.assertEqual(json.loads(body), {"status": "stopping"})
        self.assertTrue(self.stand.wait_stopped(1.0))
        elapsed = time.monotonic() - started
        self.assertLessEqual(elapsed, 1.0)
        assert_port_free(self, self.tport)
        assert_port_free(self, self.cport)

        try:
            status, headers, body = http_call(
                self.cport, "POST", "/control/stop", timeout=0.3
            )
        except (OSError, http.client.HTTPException):
            pass
        else:
            self.assertEqual(status, 503)
        self.stand.stop()
        self.stand.stop()

    def test_stop_accepts_empty_or_object_body(self):
        for body, headers in ((None, None), (b"{}", {"Content-Type": "application/json"})):
            with self.subTest(body=body):
                stand = start_stand(self)
                status, resp_headers, resp_body = http_call(
                    stand.control_port,
                    "POST",
                    "/control/stop",
                    body=body,
                    headers=headers,
                )
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(resp_body), {"status": "stopping"})
                self.assertTrue(stand.wait_stopped(1.0))
                assert_port_free(self, stand.target_port)
                assert_port_free(self, stand.control_port)


if __name__ == "__main__":
    unittest.main()
