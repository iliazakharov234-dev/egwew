"""Тесты режимов down и alternating: закрытие порта, фазы, переключения."""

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


def put_mode(port, payload, raw=None):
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
    """Порт свободен для привязки (целевой сокет стенда закрыт)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((host, port))
    except OSError as exc:
        case.fail(f"port {port} is still in use: {exc}")
    finally:
        sock.close()


def assert_connection_refused(case, port, host="127.0.0.1", timeout=3.0):
    """На закрытом порту TCP-соединение отклоняется (ConnectionRefusedError)."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        with case.assertRaises(ConnectionRefusedError):
            sock.connect((host, port))
    finally:
        sock.close()


def wait_for_phase(case, control_port, expected, deadline_s=0.5):
    deadline = time.monotonic() + deadline_s
    data = None
    while time.monotonic() < deadline:
        data = get_status(case, control_port)
        if data["mode"] != "alternating":
            case.fail(f"mode changed unexpectedly to {data['mode']}")
        if data["alternating"]["phase"] == expected:
            return data
        time.sleep(0.01)
    case.fail(f"phase {expected!r} not reached within {deadline_s}s; last={data}")


class DownAndAlternatingTest(unittest.TestCase):
    def setUp(self):
        self.stand = start_stand(self)
        self.cport = self.stand.control_port
        self.tport = self.stand.target_port

    def test_down_closes_target_and_normal_reopens(self):
        status, headers, body = http_call(self.tport, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"OK")

        status, headers, body = put_mode(
            self.cport, {"mode": "down", "content": "NEW"}
        )
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["mode"], "down")
        self.assertFalse(data["target_listening"])
        self.assertEqual(data["target_port"], self.tport)
        self.assertEqual(data["content"], "NEW")
        self.assertIsNone(data["alternating"]["phase"])
        self.assertIsNone(data["alternating"]["phase_remaining_s"])
        self.assertEqual(data["requests_total"], 1)

        assert_connection_refused(self, self.tport)

        data = get_status(self, self.cport)
        self.assertEqual(data["mode"], "down")
        self.assertFalse(data["target_listening"])
        self.assertEqual(data["requests_total"], 1)

        status, headers, body = put_mode(self.cport, {"mode": "normal"})
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["mode"], "normal")
        self.assertTrue(data["target_listening"])
        self.assertEqual(data["target_port"], self.tport)
        status, headers, body = http_call(self.tport, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"NEW")
        status, headers, body = http_call(self.tport, "GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("NEW", body.decode("utf-8"))

    def test_down_parameters_apply_on_reopen(self):
        status, headers, body = put_mode(
            self.cport, {"mode": "down", "error_code": 500, "content": "E"}
        )
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)["target_listening"])
        self.assertEqual(get_status(self, self.cport)["mode"], "down")

        status, headers, body = put_mode(self.cport, {"mode": "error"})
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["mode"], "error")
        self.assertTrue(data["target_listening"])
        status, headers, body = http_call(self.tport, "GET", "/health")
        self.assertEqual(status, 500)
        self.assertEqual(body, b"Error 500")

        put_mode(self.cport, {"mode": "down"})
        status, headers, body = put_mode(
            self.cport, {"mode": "delay", "delay_ms": 50}
        )
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["mode"], "delay")
        self.assertTrue(data["target_listening"])
        started = time.monotonic()
        status, headers, body = http_call(self.tport, "GET", "/health")
        elapsed = time.monotonic() - started
        self.assertEqual(status, 200)
        self.assertEqual(body, b"E")
        self.assertGreaterEqual(elapsed, 0.045)

    def test_alternating_phases(self):
        status, headers, body = put_mode(
            self.cport,
            {"mode": "alternating", "alternating_fail_s": 0.25, "alternating_ok_s": 0.15},
        )
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["mode"], "alternating")
        self.assertFalse(data["target_listening"])
        self.assertEqual(data["alternating"]["phase"], "down")
        self.assertIsInstance(data["alternating"]["phase_remaining_s"], float)
        self.assertGreater(data["alternating"]["phase_remaining_s"], 0.0)
        self.assertLessEqual(data["alternating"]["phase_remaining_s"], 0.3)
        assert_port_free(self, self.tport)

        ok_data = wait_for_phase(self, self.cport, "ok", 0.5)
        self.assertTrue(ok_data["target_listening"])
        self.assertGreaterEqual(ok_data["alternating"]["phase_remaining_s"], 0.0)
        self.assertLessEqual(ok_data["alternating"]["phase_remaining_s"], 0.2)
        port = ok_data["target_port"]
        status, headers, body = http_call(port, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"OK")

        down_data = wait_for_phase(self, self.cport, "down", 0.5)
        self.assertFalse(down_data["target_listening"])
        assert_port_free(self, self.tport)

        status, headers, body = put_mode(self.cport, {"mode": "normal"})
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["mode"], "normal")
        self.assertTrue(data["target_listening"])
        self.assertIsNone(data["alternating"]["phase"])
        self.assertIsNone(data["alternating"]["phase_remaining_s"])
        status, headers, body = http_call(self.tport, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"OK")

    def test_alternating_closes_target_and_restarts_from_down(self):
        status, headers, body = put_mode(
            self.cport,
            {"mode": "alternating", "alternating_fail_s": 0.2, "alternating_ok_s": 0.5},
        )
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["mode"], "alternating")
        self.assertEqual(data["alternating"]["phase"], "down")
        self.assertFalse(data["target_listening"])
        assert_port_free(self, self.tport)

        wait_for_phase(self, self.cport, "ok", 0.5)
        status, headers, body = http_call(self.tport, "GET", "/health")
        self.assertEqual(status, 200)

        # Повторный перевод в alternating всегда начинает новый цикл с down.
        status, headers, body = put_mode(
            self.cport,
            {"mode": "alternating", "alternating_fail_s": 0.3, "alternating_ok_s": 0.4},
        )
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["mode"], "alternating")
        self.assertEqual(data["alternating"]["phase"], "down")
        self.assertFalse(data["target_listening"])
        self.assertGreater(data["alternating"]["phase_remaining_s"], 0.0)
        self.assertLessEqual(data["alternating"]["phase_remaining_s"], 0.35)
        assert_port_free(self, self.tport)

    def test_alternating_parameter_validation(self):
        field_cases = [
            ("alternating_fail_s", 0.01),
            ("alternating_fail_s", 3600.1),
            ("alternating_fail_s", True),
            ("alternating_fail_s", "0.1"),
            ("alternating_fail_s", None),
            ("alternating_fail_s", -1),
            ("alternating_ok_s", 0.01),
            ("alternating_ok_s", 3600.1),
            ("alternating_ok_s", True),
            ("alternating_ok_s", "0.1"),
        ]
        for field, bad in field_cases:
            with self.subTest(field=field, value=bad):
                status, headers, body = put_mode(
                    self.cport,
                    {"mode": "normal", "content": "SHOULD_NOT", field: bad},
                )
                self.assertEqual(status, 400)
                err = json.loads(body)["error"]
                self.assertEqual(err["code"], "validation_error")
                self.assertEqual(err["field"], field)
                data = get_status(self, self.cport)
                self.assertEqual(data["mode"], "normal")
                self.assertEqual(data["content"], "OK")
                self.assertEqual(data["alternating"]["fail_s"], 5.0)
                self.assertEqual(data["alternating"]["ok_s"], 5.0)

        for raw, field in (
            (b'{"mode": "normal", "alternating_fail_s": NaN}', "alternating_fail_s"),
            (b'{"mode": "normal", "alternating_ok_s": Infinity}', "alternating_ok_s"),
        ):
            with self.subTest(raw=raw):
                status, headers, body = put_mode(self.cport, None, raw=raw)
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(body)["error"]["field"], field)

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
        self.assertEqual(data["alternating"]["ok_s"], 3600.0)
        self.assertEqual(data["mode"], "normal")

        status, headers, body = put_mode(
            self.cport,
            {
                "mode": "normal",
                "alternating_fail_s": 3600,
                "alternating_ok_s": 0.05,
            },
        )
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["alternating"]["fail_s"], 3600.0)
        self.assertEqual(data["alternating"]["ok_s"], 0.05)


if __name__ == "__main__":
    unittest.main()
