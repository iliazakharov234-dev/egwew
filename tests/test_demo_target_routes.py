"""Тесты целевого HTTP-сервера стенда: маршруты, заголовки, тело, методы."""

import http.client
import io
import json
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from demo import target_app


def http_call(port, method, path, timeout=0.5, host="127.0.0.1"):
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request(method, path)
        resp = conn.getresponse()
        body = resp.read()
        headers = {key.lower(): value for key, value in resp.getheaders()}
        return resp.status, headers, body
    finally:
        conn.close()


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


class TargetRoutesTest(unittest.TestCase):
    def setUp(self):
        self.stand = start_stand(self)
        self.port = self.stand.target_port

    def test_get_root_returns_html_page_and_headers(self):
        status, headers, body = http_call(self.port, "GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "text/html; charset=utf-8")
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertEqual(int(headers["content-length"]), len(body))
        text = body.decode("utf-8")
        self.assertIn("Демо-стенд", text)
        self.assertIn('<p id="content">OK</p>', text)

    def test_get_health_returns_exact_content(self):
        status, headers, body = http_call(self.port, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "text/plain; charset=utf-8")
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertEqual(int(headers["content-length"]), 2)
        self.assertEqual(body, b"OK")
        self.assertFalse(body.endswith(b"\n"))

    def test_head_root_and_health_have_no_body_but_content_length(self):
        get_status, get_headers, get_body = http_call(self.port, "GET", "/")
        self.assertEqual(get_status, 200)
        status, headers, body = http_call(self.port, "HEAD", "/")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")
        self.assertEqual(int(headers["content-length"]), len(get_body))
        self.assertEqual(headers["content-type"], "text/html; charset=utf-8")
        self.assertEqual(headers["cache-control"], "no-store")

        status, headers, body = http_call(self.port, "HEAD", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")
        self.assertEqual(headers["content-type"], "text/plain; charset=utf-8")
        self.assertEqual(headers["content-length"], "2")
        self.assertEqual(headers["cache-control"], "no-store")

    def test_unknown_path_returns_404(self):
        status, headers, body = http_call(self.port, "GET", "/missing")
        self.assertEqual(status, 404)
        self.assertEqual(body, b"Not Found")
        self.assertEqual(headers["content-type"], "text/plain; charset=utf-8")
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertEqual(int(headers["content-length"]), len(b"Not Found"))

    def test_head_unknown_path_404_without_body(self):
        status, headers, body = http_call(self.port, "HEAD", "/missing")
        self.assertEqual(status, 404)
        self.assertEqual(body, b"")
        self.assertEqual(headers["content-length"], "9")
        self.assertEqual(headers["content-type"], "text/plain; charset=utf-8")

    def test_other_methods_return_405_with_allow(self):
        for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS"):
            for path in ("/", "/health", "/missing"):
                with self.subTest(method=method, path=path):
                    status, headers, body = http_call(self.port, method, path)
                    self.assertEqual(status, 405)
                    self.assertEqual(body, b"Method Not Allowed")
                    self.assertEqual(headers["allow"], "GET, HEAD")
                    self.assertEqual(
                        headers["content-type"], "text/plain; charset=utf-8"
                    )
                    self.assertEqual(headers["cache-control"], "no-store")
                    self.assertEqual(
                        int(headers["content-length"]), len(b"Method Not Allowed")
                    )

    def test_query_string_is_ignored_for_routing(self):
        status, headers, body = http_call(self.port, "GET", "/health?probe=1&x=2")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"OK")
        status, headers, body = http_call(self.port, "GET", "/?page=1")
        self.assertEqual(status, 200)
        self.assertIn("Демо-стенд", body.decode("utf-8"))
        status, headers, body = http_call(self.port, "GET", "/nope?x=1")
        self.assertEqual(status, 404)

    def test_content_is_escaped_on_page_and_raw_on_health(self):
        text = '<b>Привет & "мир"</b>'
        stand = start_stand(self, content=text)
        port = stand.target_port
        status, headers, body = http_call(port, "GET", "/health")
        self.assertEqual(status, 200)
        raw = text.encode("utf-8")
        self.assertEqual(body, raw)
        self.assertEqual(int(headers["content-length"]), len(raw))
        status, headers, body = http_call(port, "GET", "/")
        self.assertEqual(status, 200)
        page = body.decode("utf-8")
        self.assertIn("Демо-стенд", page)
        self.assertNotIn("<b>", page)
        self.assertIn("&lt;b&gt;Привет &amp; &quot;мир&quot;&lt;/b&gt;", page)
        self.assertEqual(int(headers["content-length"]), len(body))

    def test_empty_content_is_allowed(self):
        stand = start_stand(self, content="")
        port = stand.target_port
        status, headers, body = http_call(port, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")
        self.assertEqual(headers["content-length"], "0")
        status, headers, body = http_call(port, "GET", "/")
        self.assertEqual(status, 200)
        self.assertIn('<p id="content"></p>', body.decode("utf-8"))

    def test_requests_total_counts_target_requests_only(self):
        status, headers, body = http_call(self.stand.control_port, "GET", "/control/status")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["requests_total"], 0)

        http_call(self.port, "GET", "/")
        http_call(self.port, "GET", "/health")
        http_call(self.port, "GET", "/missing")
        http_call(self.port, "POST", "/health")
        http_call(self.port, "HEAD", "/health")

        status, headers, body = http_call(self.stand.control_port, "GET", "/control/status")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["requests_total"], 5)


if __name__ == "__main__":
    unittest.main()
