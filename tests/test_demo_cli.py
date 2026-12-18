"""Тесты командной строки демонстрационного стенда и файла настроек."""

import contextlib
import http.client
import io
import json
import queue
import re
import socket
import subprocess
import sys
import tempfile
import threading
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


def free_port():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


def assert_port_free(case, port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", port))
    except OSError as exc:
        case.fail(f"port {port} is still in use: {exc}")
    finally:
        sock.close()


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


def run_cli_in_process(args):
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = target_app.main(args)
    return code, stdout.getvalue(), stderr.getvalue()


class CliProcess:
    def __init__(self, args):
        self.proc = subprocess.Popen(
            [sys.executable, str(SCRIPT), *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(PROJECT_ROOT),
        )
        self.lines = []
        self._queue = queue.Queue()
        self.control_port = None
        self._reader = threading.Thread(target=self._read_lines, daemon=True)
        self._reader.start()

    def _read_lines(self):
        try:
            for line in self.proc.stderr:
                self.lines.append(line)
                self._queue.put(line)
        except Exception:
            pass

    def wait_line(self, pattern, timeout=0.5):
        deadline = time.monotonic() + timeout
        regex = re.compile(pattern)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError(
                    f"log line not found: {pattern!r}; captured={self.lines!r}"
                )
            try:
                line = self._queue.get(timeout=min(remaining, 0.1))
            except queue.Empty:
                continue
            match = regex.search(line)
            if match:
                return match

    def cleanup(self):
        if self.proc.poll() is None:
            if self.control_port:
                try:
                    http_call(self.control_port, "POST", "/control/stop", timeout=0.3)
                except Exception:
                    pass
                try:
                    self.proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    pass
            if self.proc.poll() is None:
                self.proc.kill()
                try:
                    self.proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    pass
        for stream in (self.proc.stdout, self.proc.stderr):
            try:
                stream.close()
            except Exception:
                pass


def start_cli(case, args):
    cli = CliProcess(args)
    case.addCleanup(cli.cleanup)
    return cli


def stop_cli(case, cli, control_port):
    status, headers, body = http_call(control_port, "POST", "/control/stop")
    case.assertEqual(status, 200)
    case.assertEqual(json.loads(body), {"status": "stopping"})
    returncode = cli.proc.wait(timeout=0.5)
    case.assertEqual(returncode, 0)


class CliTest(unittest.TestCase):
    def test_cli_ephemeral_ports_start_and_stop(self):
        cli = start_cli(self, ["--port", "0", "--control-port", "0"])
        control_match = cli.wait_line(
            r"INFO demo stand control listening on 127\.0\.0\.1:(\d+)", 0.5
        )
        control_port = int(control_match.group(1))
        cli.control_port = control_port
        target_match = cli.wait_line(
            r"INFO demo target listening on 127\.0\.0\.1:(\d+) mode=normal", 0.5
        )
        target_port = int(target_match.group(1))
        self.assertGreater(control_port, 0)
        self.assertGreater(target_port, 0)
        self.assertNotEqual(control_port, target_port)

        status, headers, body = http_call(control_port, "GET", "/control/status")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["mode"], "normal")
        self.assertEqual(data["target_port"], target_port)
        self.assertTrue(data["target_listening"])
        status, headers, body = http_call(target_port, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"OK")

        stop_cli(self, cli, control_port)
        assert_port_free(self, target_port)
        assert_port_free(self, control_port)
        joined = "".join(cli.lines)
        self.assertIn("demo stand control listening on 127.0.0.1:", joined)
        self.assertNotIn("ERROR", joined)

    def test_cli_initial_mode_down_with_ephemeral_ports(self):
        cli = start_cli(
            self, ["--port", "0", "--control-port", "0", "--mode", "down"]
        )
        match = cli.wait_line(
            r"INFO demo stand control listening on 127\.0\.0\.1:(\d+)", 0.5
        )
        control_port = int(match.group(1))
        cli.control_port = control_port
        status, headers, body = http_call(control_port, "GET", "/control/status")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["mode"], "down")
        self.assertFalse(data["target_listening"])
        self.assertEqual(data["target_port"], 0)

        status, headers, body = put_mode(control_port, {"mode": "normal"})
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["mode"], "normal")
        self.assertTrue(data["target_listening"])
        target_port = data["target_port"]
        self.assertGreater(target_port, 0)
        status, headers, body = http_call(target_port, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"OK")

        stop_cli(self, cli, control_port)
        assert_port_free(self, target_port)
        assert_port_free(self, control_port)

    def test_cli_initial_mode_alternating(self):
        cli = start_cli(
            self,
            [
                "--port",
                "0",
                "--control-port",
                "0",
                "--mode",
                "alternating",
                "--alternating-fail-s",
                "0.15",
                "--alternating-ok-s",
                "0.15",
            ],
        )
        match = cli.wait_line(
            r"INFO demo stand control listening on 127\.0\.0\.1:(\d+)", 0.5
        )
        control_port = int(match.group(1))
        cli.control_port = control_port
        status, headers, body = http_call(control_port, "GET", "/control/status")
        data = json.loads(body)
        self.assertEqual(data["mode"], "alternating")
        self.assertEqual(data["alternating"]["phase"], "down")
        self.assertFalse(data["target_listening"])

        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            status, headers, body = http_call(control_port, "GET", "/control/status")
            data = json.loads(body)
            if data["alternating"]["phase"] == "ok":
                break
            time.sleep(0.01)
        else:
            self.fail("alternating did not reach ok phase within 0.5s")
        self.assertTrue(data["target_listening"])
        self.assertGreater(data["target_port"], 0)
        status, headers, body = http_call(data["target_port"], "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"OK")
        stop_cli(self, cli, control_port)

    def test_cli_config_file_and_overrides(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.json"
            config = {
                "server": {"port": 8080},
                "demo": {
                    "bind_host": "127.0.0.1",
                    "port": 8081,
                    "control_port": 8082,
                    "initial_mode": "error",
                    "delay_ms": 75,
                    "error_code": 501,
                    "content": "CFG",
                    "alternating_fail_s": 0.2,
                    "alternating_ok_s": 0.3,
                },
            }
            config_path.write_text(json.dumps(config), encoding="utf-8")

            cli = start_cli(
                self,
                [
                    "--config",
                    str(config_path),
                    "--port",
                    "0",
                    "--control-port",
                    "0",
                    "--content",
                    "CLI",
                ],
            )
            match = cli.wait_line(
                r"INFO demo stand control listening on 127\.0\.0\.1:(\d+)", 0.5
            )
            control_port = int(match.group(1))
            cli.control_port = control_port
            target_match = cli.wait_line(
                r"INFO demo target listening on 127\.0\.0\.1:(\d+)", 0.5
            )
            target_port = int(target_match.group(1))
            status, headers, body = http_call(control_port, "GET", "/control/status")
            self.assertEqual(status, 200)
            data = json.loads(body)
            self.assertEqual(data["mode"], "error")
            self.assertEqual(data["error_code"], 501)
            self.assertEqual(data["delay_ms"], 75)
            self.assertEqual(data["content"], "CLI")
            self.assertEqual(data["alternating"]["fail_s"], 0.2)
            self.assertEqual(data["alternating"]["ok_s"], 0.3)
            self.assertEqual(data["target_port"], target_port)
            status, headers, body = http_call(target_port, "GET", "/health")
            self.assertEqual(status, 501)
            self.assertEqual(body, b"Error 501")
            stop_cli(self, cli, control_port)

            # Полностью конфигурационный запуск без CLI-переопределений портов.
            p_target = free_port()
            p_control = free_port()
            while p_control == p_target:
                p_control = free_port()
            config["demo"]["port"] = p_target
            config["demo"]["control_port"] = p_control
            config["demo"]["initial_mode"] = "normal"
            config["demo"]["content"] = "CFGONLY"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            cli2 = start_cli(self, ["--config", str(config_path)])
            match = cli2.wait_line(
                r"INFO demo stand control listening on 127\.0\.0\.1:(\d+)", 0.5
            )
            self.assertEqual(int(match.group(1)), p_control)
            cli2.control_port = p_control
            status, headers, body = http_call(p_control, "GET", "/control/status")
            self.assertEqual(status, 200)
            data = json.loads(body)
            self.assertEqual(data["target_port"], p_target)
            self.assertEqual(data["content"], "CFGONLY")
            self.assertEqual(data["mode"], "normal")
            status, headers, body = http_call(p_target, "GET", "/health")
            self.assertEqual(status, 200)
            self.assertEqual(body, b"CFGONLY")
            stop_cli(self, cli2, p_control)

    def test_cli_invalid_arguments_exit_2(self):
        cases = [
            ["--mode", "bogus"],
            ["--port", "70000"],
            ["--port", "-1"],
            ["--control-port", "70000"],
            ["--control-port", "-5"],
            ["--host", "0.0.0.0"],
            ["--host", "example.com"],
            ["--port", "8081", "--control-port", "8081"],
            ["--delay-ms", "0"],
            ["--delay-ms", "600001"],
            ["--error-code", "499"],
            ["--error-code", "600"],
            ["--alternating-fail-s", "0.01"],
            ["--alternating-ok-s", "3601"],
            ["--port", "not-an-int"],
            ["--unknown-option"],
        ]
        for args in cases:
            with self.subTest(args=args, mode="in-process"):
                code, stdout, stderr = run_cli_in_process(args)
                self.assertEqual(code, 2, msg=stderr)
                self.assertTrue(stderr.strip())
        # Реальный процесс: argparse/валидация завершают его с кодом 2.
        for args in (
            ["--mode", "bogus"],
            ["--host", "0.0.0.0"],
            ["--port", "8081", "--control-port", "8081"],
        ):
            with self.subTest(args=args, mode="subprocess"):
                result = run_cli(args)
                self.assertEqual(result.returncode, 2, msg=result.stderr)
                self.assertTrue(result.stderr.strip())

    def test_cli_invalid_config_files_exit_2(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            good = {
                "demo": {
                    "bind_host": "127.0.0.1",
                    "port": 8081,
                    "control_port": 8082,
                    "initial_mode": "normal",
                    "delay_ms": 1000,
                    "error_code": 503,
                    "content": "OK",
                    "alternating_fail_s": 5.0,
                    "alternating_ok_s": 5.0,
                }
            }
            bad_files = {}
            bad_files["missing.json"] = None
            bad_files["bad_json.json"] = "{not json"
            bad_files["top_list.json"] = "[]"

            def variant(name, mutate):
                data = json.loads(json.dumps(good))
                mutate(data)
                bad_files[name] = json.dumps(data)

            variant("demo_not_object.json", lambda d: d.__setitem__("demo", []))
            variant("unknown_key.json", lambda d: d["demo"].__setitem__("foo", 1))
            variant(
                "bad_mode.json", lambda d: d["demo"].__setitem__("initial_mode", "bogus")
            )
            variant("port_zero.json", lambda d: d["demo"].__setitem__("port", 0))
            variant(
                "same_ports.json",
                lambda d: d["demo"].update({"port": 8081, "control_port": 8081}),
            )
            variant("bad_delay.json", lambda d: d["demo"].__setitem__("delay_ms", 0))
            variant("bad_content.json", lambda d: d["demo"].__setitem__("content", 123))
            variant(
                "bad_alt_fail.json",
                lambda d: d["demo"].__setitem__("alternating_fail_s", 0.01),
            )
            variant(
                "bad_host.json", lambda d: d["demo"].__setitem__("bind_host", "0.0.0.0")
            )

            for name, content in bad_files.items():
                path = base / name
                if content is not None:
                    path.write_text(content, encoding="utf-8")
                with self.subTest(config=name, mode="in-process"):
                    code, stdout, stderr = run_cli_in_process(
                        ["--config", str(path)]
                    )
                    self.assertEqual(code, 2, msg=stderr)
                    self.assertIn("ERROR", stderr)
            # Реальный процесс: ошибка конфигурации => код 2.
            for name in ("missing.json", "port_zero.json"):
                with self.subTest(config=name, mode="subprocess"):
                    result = run_cli(["--config", str(base / name)])
                    self.assertEqual(result.returncode, 2, msg=result.stderr)
                    self.assertIn("ERROR", result.stderr)

    def test_cli_help_exits_zero(self):
        result = run_cli(["--help"])
        self.assertEqual(result.returncode, 0)
        self.assertIn("usage", result.stdout.lower())


if __name__ == "__main__":
    unittest.main()
