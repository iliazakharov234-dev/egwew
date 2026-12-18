"""Тесты режимов normal/delay/error и переключений через контрольный API."""

import http.client
import io
import json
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


class ModesTest(unittest.TestCase):
    def setUp(self):
        self.stand = start_stand(self)
        self.cport = self.stand.control_port
        self.tport = self.stand.target_port

    def test_normal_mode_status_and_response(self):
        data = get_status(self, self.cport)
        self.assertEqual(data["mode"], "normal")
        self.assertEqual(data["target_host"], "127.0.0.1")
        self.assertEqual(data["target_port"], self.tport)
        self.assertTrue(data["target_listening"])
        self.assertEqual(data["delay_ms"], 1000)
        self.assertEqual(data["error_code"], 503)
        self.assertEqual(data["content"], "OK")
        self.assertEqual(
            data["alternating"],
            {"fail_s": 5.0, "ok_s": 5.0, "phase": None, "phase_remaining_s": None},
        )
        self.assertIsInstance(data["requests_total"], int)
        started = time.monotonic()
        status, headers, body = http_call(self.tport, "GET", "/health")
        elapsed = time.monotonic() - started
        self.assertEqual(status, 200)
        self.assertEqual(body, b"OK")
        self.assertLess(elapsed, 0.3)

    def test_delay_mode_applies_delay_and_reports_status(self):
        status, headers, body = put_mode(
            self.cport, {"mode": "delay", "delay_ms": 200}
        )
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["mode"], "delay")
        self.assertEqual(data["delay_ms"], 200)
        self.assertTrue(data["target_listening"])

        started = time.monotonic()
        status, headers, body = http_call(self.tport, "GET", "/health")
        elapsed = time.monotonic() - started
        self.assertEqual(status, 200)
        self.assertEqual(body, b"OK")
        self.assertGreaterEqual(elapsed, 0.19)

        started = time.monotonic()
        status, headers, body = http_call(self.tport, "GET", "/")
        elapsed = time.monotonic() - started
        self.assertEqual(status, 200)
        self.assertIn("Демо-стенд", body.decode("utf-8"))
        self.assertGreaterEqual(elapsed, 0.19)

    def test_delay_mode_does_not_delay_404_or_405(self):
        put_mode(self.cport, {"mode": "delay", "delay_ms": 250})
        started = time.monotonic()
        status, headers, body = http_call(self.tport, "GET", "/missing")
        elapsed_404 = time.monotonic() - started
        self.assertEqual(status, 404)
        self.assertEqual(body, b"Not Found")
        self.assertLess(elapsed_404, 0.2)

        started = time.monotonic()
        status, headers, body = http_call(self.tport, "POST", "/health")
        elapsed_405 = time.monotonic() - started
        self.assertEqual(status, 405)
        self.assertEqual(body, b"Method Not Allowed")
        self.assertLess(elapsed_405, 0.2)

    def test_change_delay_ms_without_leaving_mode(self):
        put_mode(self.cport, {"mode": "delay", "delay_ms": 250})
        status, headers, body = put_mode(
            self.cport, {"mode": "delay", "delay_ms": 60}
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["delay_ms"], 60)
        self.assertEqual(json.loads(body)["mode"], "delay")
        started = time.monotonic()
        status, headers, body = http_call(self.tport, "GET", "/health")
        elapsed = time.monotonic() - started
        self.assertEqual(status, 200)
        self.assertGreaterEqual(elapsed, 0.055)
        self.assertLess(elapsed, 0.4)

    def test_error_mode_returns_error_code_and_body(self):
        put_mode(self.cport, {"mode": "error", "error_code": 503, "delay_ms": 400})
        data = get_status(self, self.cport)
        self.assertEqual(data["mode"], "error")
        self.assertEqual(data["error_code"], 503)
        self.assertTrue(data["target_listening"])

        started = time.monotonic()
        status, headers, body = http_call(self.tport, "GET", "/health")
        elapsed = time.monotonic() - started
        self.assertEqual(status, 503)
        self.assertEqual(body, b"Error 503")
        self.assertLess(elapsed, 0.2)
        self.assertEqual(headers["content-type"], "text/plain; charset=utf-8")
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertEqual(int(headers["content-length"]), len(b"Error 503"))

        status, headers, body = http_call(self.tport, "GET", "/")
        self.assertEqual(status, 503)
        self.assertEqual(body, b"Error 503")

        status, headers, body = http_call(self.tport, "HEAD", "/health")
        self.assertEqual(status, 503)
        self.assertEqual(body, b"")
        self.assertEqual(headers["content-length"], str(len(b"Error 503")))

        status, headers, body = http_call(self.tport, "GET", "/missing")
        self.assertEqual(status, 404)
        self.assertEqual(body, b"Not Found")
        status, headers, body = http_call(self.tport, "POST", "/health")
        self.assertEqual(status, 405)
        self.assertEqual(body, b"Method Not Allowed")

    def test_custom_error_code_boundaries(self):
        for code, expect_text in ((500, b"Error 500"), (599, b"Error 599")):
            with self.subTest(code=code):
                status, headers, body = put_mode(
                    self.cport, {"mode": "error", "error_code": code}
                )
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body)["error_code"], code)
                status, headers, body = http_call(self.tport, "GET", "/health")
                self.assertEqual(status, code)
                self.assertEqual(body, expect_text)
                status, headers, body = http_call(self.tport, "GET", "/")
                self.assertEqual(status, code)
                self.assertEqual(body, expect_text)

    def test_invalid_error_code_is_rejected_atomically(self):
        put_mode(self.cport, {"mode": "normal", "content": "BASE"})
        bad_values = [404, 499, 600, True, "503", 503.0, None]
        for bad in bad_values:
            with self.subTest(error_code=bad):
                status, headers, body = put_mode(
                    self.cport,
                    {
                        "mode": "error",
                        "error_code": bad,
                        "content": "SHOULD_NOT_APPLY",
                    },
                )
                self.assertEqual(status, 400)
                self.assertEqual(
                    headers["content-type"], "application/json; charset=utf-8"
                )
                err = json.loads(body)["error"]
                self.assertEqual(err["code"], "validation_error")
                self.assertEqual(err["field"], "error_code")
                self.assertTrue(err["message"])
                data = get_status(self, self.cport)
                self.assertEqual(data["mode"], "normal")
                self.assertEqual(data["content"], "BASE")
                self.assertEqual(data["error_code"], 503)

    def test_switch_chain_normal_delay_error_normal(self):
        status, headers, body = put_mode(
            self.cport, {"mode": "delay", "delay_ms": 40}
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["mode"], "delay")
        self.assertTrue(json.loads(body)["target_listening"])
        started = time.monotonic()
        status, headers, body = http_call(self.tport, "GET", "/health")
        self.assertGreaterEqual(time.monotonic() - started, 0.035)
        self.assertEqual(status, 200)

        status, headers, body = put_mode(
            self.cport, {"mode": "error", "error_code": 503}
        )
        self.assertEqual(status, 200)
        status, headers, body = http_call(self.tport, "GET", "/health")
        self.assertEqual(status, 503)
        self.assertEqual(body, b"Error 503")

        status, headers, body = put_mode(
            self.cport, {"mode": "normal", "content": "Готово"}
        )
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["mode"], "normal")
        self.assertEqual(data["content"], "Готово")
        self.assertEqual(data["target_port"], self.tport)
        status, headers, body = http_call(self.tport, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, "Готово".encode("utf-8"))
        self.assertEqual(int(headers["content-length"]), len("Готово".encode("utf-8")))

    def test_unknown_fields_are_ignored(self):
        status, headers, body = put_mode(
            self.cport, {"mode": "normal", "unknown_field": 123, "extra": {"a": 1}}
        )
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["mode"], "normal")
        self.assertNotIn("unknown_field", data)

    def test_content_escaped_in_page_but_raw_in_health(self):
        put_mode(self.cport, {"mode": "normal", "content": "<i>X</i>"})
        status, headers, body = http_call(self.tport, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"<i>X</i>")
        status, headers, body = http_call(self.tport, "GET", "/")
        self.assertEqual(status, 200)
        page = body.decode("utf-8")
        self.assertIn("&lt;i&gt;X&lt;/i&gt;", page)
        self.assertNotIn("<i>X</i>", page)


if __name__ == "__main__":
    unittest.main()
