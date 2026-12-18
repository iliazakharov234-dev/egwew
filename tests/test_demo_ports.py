"""Тесты жизненного цикла стенда: порты, два экземпляра, занятый порт, остановка."""

import http.client
import io
import json
import socket
import subprocess
import sys
import time
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from demo import target_app

SCRIPT = PROJECT_ROOT / "demo" / "target_app.py"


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


def put_mode(port, payload):
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return http_call(
        port,
        "PUT",
        "/control/mode",
        body=raw,
        headers={"Content-Type": "application/json"},
    )


def run_cli(args, timeout=3.0):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        cwd=str(PROJECT_ROOT),
    )


def free_port():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


def two_free_ports():
    first = free_port()
    second = free_port()
    while second == first:
        second = free_port()
    return first, second


def assert_port_free(case, port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", port))
    except OSError as exc:
        case.fail(f"port {port} is still in use: {exc}")
    finally:
        sock.close()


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


class PortsLifecycleTest(unittest.TestCase):
    def test_two_instances_and_busy_ports_in_process(self):
        target_port, control_port = two_free_ports()
        stand1 = start_stand(self, port=target_port, control_port=control_port)
        status, headers, body = http_call(target_port, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"OK")

        failed_target = target_app.DemoStand(
            port=target_port,
            control_port=0,
            log_stream=io.StringIO(),
        )
        with self.assertRaises(OSError):
            failed_target.start()
        self.assertIsNone(failed_target._control_server)

        failed_control = target_app.DemoStand(
            port=0,
            control_port=control_port,
            log_stream=io.StringIO(),
        )
        with self.assertRaises(OSError):
            failed_control.start()
        self.assertIsNone(failed_control._control_server)

        failed_both = target_app.DemoStand(
            port=target_port,
            control_port=control_port,
            log_stream=io.StringIO(),
        )
        with self.assertRaises(OSError):
            failed_both.start()

        status, headers, body = http_call(control_port, "GET", "/control/status")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["target_port"], target_port)

        stand2 = start_stand(self)
        self.assertNotEqual(stand2.target_port, target_port)
        self.assertNotEqual(stand2.control_port, control_port)
        status, headers, body = http_call(stand2.target_port, "GET", "/health")
        self.assertEqual(status, 200)
        status, headers, body = http_call(target_port, "GET", "/health")
        self.assertEqual(status, 200)

        stand2.stop()
        status, headers, body = http_call(target_port, "GET", "/health")
        self.assertEqual(status, 200)

        stand1.stop()
        assert_port_free(self, target_port)
        assert_port_free(self, control_port)

    def test_failed_start_releases_partially_bound_ports(self):
        target_port, control_port = two_free_ports()
        occupier = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        occupier.bind(("127.0.0.1", target_port))
        occupier.listen(1)
        self.addCleanup(occupier.close)

        stand = target_app.DemoStand(
            port=target_port,
            control_port=control_port,
            log_stream=io.StringIO(),
        )
        with self.assertRaises(OSError):
            stand.start()
        self.assertIsNone(stand._control_server)
        assert_port_free(self, control_port)

        target_port2, control_port2 = two_free_ports()
        while (
            target_port2 in (target_port, control_port)
            or control_port2 in (target_port, control_port, target_port2)
        ):
            target_port2, control_port2 = two_free_ports()
        occupier2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        occupier2.bind(("127.0.0.1", control_port2))
        occupier2.listen(1)
        self.addCleanup(occupier2.close)
        stand2 = target_app.DemoStand(
            port=target_port2,
            control_port=control_port2,
            log_stream=io.StringIO(),
        )
        with self.assertRaises(OSError):
            stand2.start()
        self.assertIsNone(stand2._control_server)
        assert_port_free(self, target_port2)

    def test_cli_second_instance_busy_ports_exit_1(self):
        target_port, control_port = two_free_ports()
        stand = start_stand(self, port=target_port, control_port=control_port)

        result = run_cli(["--port", str(target_port), "--control-port", "0"])
        self.assertEqual(result.returncode, 1, msg=result.stderr)
        self.assertIn("ERROR", result.stderr)

        result = run_cli(["--port", "0", "--control-port", str(control_port)])
        self.assertEqual(result.returncode, 1, msg=result.stderr)
        self.assertIn("ERROR", result.stderr)

        status, headers, body = http_call(target_port, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"OK")
        status, headers, body = http_call(control_port, "GET", "/control/status")
        self.assertEqual(status, 200)
        stand.stop()
        assert_port_free(self, target_port)
        assert_port_free(self, control_port)

    def test_cli_busy_port_occupied_by_socket_exit_1(self):
        occupier = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        occupier.bind(("127.0.0.1", 0))
        occupier.listen(1)
        self.addCleanup(occupier.close)
        busy_port = occupier.getsockname()[1]

        result = run_cli(["--port", str(busy_port), "--control-port", "0"])
        self.assertEqual(result.returncode, 1, msg=result.stderr)
        self.assertIn("ERROR", result.stderr)

        occupier2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        occupier2.bind(("127.0.0.1", 0))
        occupier2.listen(1)
        self.addCleanup(occupier2.close)
        busy_control = occupier2.getsockname()[1]

        result = run_cli(["--port", "0", "--control-port", str(busy_control)])
        self.assertEqual(result.returncode, 1, msg=result.stderr)
        self.assertIn("ERROR", result.stderr)

    def test_port_in_use_on_switch_from_down_returns_409(self):
        stand = start_stand(self)
        target_port = stand.target_port
        control_port = stand.control_port
        status, headers, body = put_mode(control_port, {"mode": "down"})
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)["target_listening"])

        occupier = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        occupier.bind(("127.0.0.1", target_port))
        occupier.listen(1)
        self.addCleanup(occupier.close)

        status, headers, body = put_mode(
            control_port,
            {
                "mode": "normal",
                "content": "SHOULD_NOT_APPLY",
                "delay_ms": 50,
                "error_code": 500,
            },
        )
        self.assertEqual(status, 409)
        self.assertEqual(headers["content-type"], "application/json; charset=utf-8")
        err = json.loads(body)["error"]
        self.assertEqual(err["code"], "port_in_use")
        self.assertIn(str(target_port), err["message"])
        self.assertNotIn("field", err)

        status, headers, body = http_call(control_port, "GET", "/control/status")
        data = json.loads(body)
        self.assertEqual(data["mode"], "down")
        self.assertFalse(data["target_listening"])
        self.assertEqual(data["content"], "OK")
        self.assertEqual(data["delay_ms"], 1000)
        self.assertEqual(data["error_code"], 503)

        occupier.close()
        status, headers, body = put_mode(control_port, {"mode": "normal"})
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["mode"], "normal")
        self.assertTrue(data["target_listening"])
        self.assertEqual(data["content"], "OK")
        status, headers, body = http_call(target_port, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"OK")

    def test_stop_releases_ports_and_is_idempotent(self):
        target_port, control_port = two_free_ports()
        logs = io.StringIO()
        stand = start_stand(
            self,
            port=target_port,
            control_port=control_port,
            log_stream=logs,
        )
        status, headers, body = http_call(target_port, "GET", "/health")
        self.assertEqual(status, 200)

        started = time.monotonic()
        status, headers, body = http_call(control_port, "POST", "/control/stop")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"status": "stopping"})
        self.assertTrue(stand.wait_stopped(1.0))
        elapsed = time.monotonic() - started
        self.assertLessEqual(elapsed, 1.0)
        assert_port_free(self, target_port)
        assert_port_free(self, control_port)

        log_text = logs.getvalue()
        self.assertIn("INFO stop requested", log_text)
        self.assertIn("INFO demo stand stopped", log_text)

        stand.stop()
        stand.stop()
        try:
            status, headers, body = http_call(
                control_port, "POST", "/control/stop", timeout=0.3
            )
        except (OSError, http.client.HTTPException):
            pass
        else:
            self.assertEqual(status, 503)

    def test_ephemeral_ports_are_distinct(self):
        stand = start_stand(self)
        self.assertGreater(stand.target_port, 0)
        self.assertGreater(stand.control_port, 0)
        self.assertNotEqual(stand.target_port, stand.control_port)
        status, headers, body = http_call(stand.control_port, "GET", "/control/status")
        data = json.loads(body)
        self.assertEqual(data["target_port"], stand.target_port)
        self.assertTrue(data["target_listening"])
        target_port = stand.target_port
        control_port = stand.control_port
        stand.stop()
        assert_port_free(self, target_port)
        assert_port_free(self, control_port)

    def test_localhost_host_normalized_and_invalid_hosts_rejected(self):
        stand = start_stand(self, host="localhost")
        status, headers, body = http_call(stand.control_port, "GET", "/control/status")
        data = json.loads(body)
        self.assertEqual(data["target_host"], "127.0.0.1")
        status, headers, body = http_call(stand.target_port, "GET", "/health")
        self.assertEqual(status, 200)

        for bad_host in ("0.0.0.0", "192.168.1.10", "example.com", "", "   "):
            with self.subTest(host=bad_host):
                with self.assertRaises(ValueError):
                    target_app.DemoStand(
                        host=bad_host, port=0, control_port=0, log_stream=io.StringIO()
                    )

        with self.assertRaises(ValueError):
            target_app.DemoStand(port=70000, control_port=0, log_stream=io.StringIO())
        with self.assertRaises(ValueError):
            target_app.DemoStand(port=8081, control_port=8081, log_stream=io.StringIO())
        with self.assertRaises(ValueError):
            target_app.DemoStand(
                port=0, control_port=0, delay_ms=0, log_stream=io.StringIO()
            )


if __name__ == "__main__":
    unittest.main()
