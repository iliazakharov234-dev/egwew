# -*- coding: utf-8 -*-
"""Тесты сервера, маршрутизации, заголовков и обработки ошибок."""
from __future__ import annotations

import json
import logging
import os
import sys
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from test_web_base import WebClientMixin

SECURITY_EXPECTED = {
    "Content-Security-Policy": "default-src 'self'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}


class RoutingAndErrorsTest(WebClientMixin, unittest.TestCase):
    def assert_security_headers(self, response, cache_control="no-store"):
        for name, value in SECURITY_EXPECTED.items():
            self.assertEqual(response.header(name), value, msg=f"заголовок {name}")
        if cache_control is not None:
            self.assertEqual(response.header("Cache-Control"), cache_control)

    def test_root_redirects_to_login_without_session(self):
        response = self.request("GET", "/")
        self.assertEqual(response.status, 302)
        self.assertEqual(response.header("Location"), "/login")
        self.assert_security_headers(response)

    def test_root_redirects_to_summary_with_session(self):
        session = self.admin_session()
        response = self.request("GET", "/", cookies=session["cookies"])
        self.assertEqual(response.status, 302)
        self.assertEqual(response.header("Location"), "/summary")
        self.assert_security_headers(response)

    def test_unknown_api_path_returns_json_404(self):
        response = self.request("GET", "/api/does-not-exist")
        self.assertEqual(response.status, 404)
        self.assertEqual(response.header("Content-Type"), "application/json; charset=utf-8")
        self.assertEqual(response.json()["error"]["code"], "not_found")
        self.assert_security_headers(response)

    def test_unknown_page_returns_html_404(self):
        response = self.request("GET", "/no-such-page")
        self.assertEqual(response.status, 404)
        self.assertEqual(response.header("Content-Type"), "text/html; charset=utf-8")
        self.assertIn("Страница не найдена", response.text)
        self.assert_security_headers(response)

    def test_known_api_path_wrong_method_returns_405_with_allow(self):
        response = self.request("PATCH", "/api/targets")
        self.assertEqual(response.status, 405)
        self.assertEqual(response.header("Content-Type"), "application/json; charset=utf-8")
        self.assertEqual(response.json()["error"]["code"], "method_not_allowed")
        allow = response.header("Allow") or ""
        self.assertIn("GET", allow)
        self.assertIn("POST", allow)
        self.assertNotIn("PATCH", allow)
        self.assert_security_headers(response)

    def test_known_page_wrong_method_returns_405_html(self):
        response = self.request("POST", "/login")
        self.assertEqual(response.status, 405)
        self.assertEqual(response.header("Content-Type"), "text/html; charset=utf-8")
        self.assertIn("Метод не поддерживается", response.text)
        self.assertEqual(response.header("Allow"), "GET")
        self.assert_security_headers(response)

    def test_malformed_json_returns_400_validation_error(self):
        session = self.admin_session()
        response = self.auth_request(
            "POST",
            "/api/targets",
            session,
            data=b"{not a json",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(response.status, 400)
        payload = response.json()
        self.assertEqual(payload["error"]["code"], "validation_error")
        self.assertEqual(payload["error"]["message"], "Некорректный JSON в теле запроса")
        self.assertNotIn("field", payload["error"])
        self.assert_security_headers(response)

    def test_non_object_json_returns_400(self):
        session = self.admin_session()
        for body in (b"[]", b'"text"', b"42", b"null"):
            response = self.auth_request(
                "POST",
                "/api/targets",
                session,
                data=body,
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(response.status, 400, msg=body)
            self.assertEqual(response.json()["error"]["code"], "validation_error")
            self.assertEqual(response.json()["error"]["message"], "Некорректный JSON в теле запроса")

    def test_unsupported_media_type_returns_415(self):
        session = self.admin_session()
        response = self.auth_request(
            "POST",
            "/api/targets",
            session,
            data=b'{"name":"x","address":"127.0.0.1"}',
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(response.status, 415)
        self.assertEqual(response.json()["error"]["code"], "unsupported_media_type")
        self.assert_security_headers(response)

    def test_json_content_type_parameters_allowed(self):
        session = self.admin_session()
        response = self.auth_request(
            "POST",
            "/api/targets",
            session,
            data=b'{"name":"media type","address":"127.0.0.1"}',
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
        self.assertEqual(response.status, 201, response.text)

    def test_internal_error_returns_generic_500_and_logs_details(self):
        session = self.admin_session()

        def boom(*args, **kwargs):
            raise RuntimeError("secret-detail-marker")

        self.fake.list_statuses = boom
        records: list[str] = []

        class Collector(logging.Handler):
            def emit(self, record):
                records.append(self.format(record))

        handler = Collector()
        handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        logger = logging.getLogger("monitor.web.server")
        logger.addHandler(handler)
        old_level = logger.level
        logger.setLevel(logging.ERROR)
        try:
            response = self.auth_request("GET", "/api/targets", session)
        finally:
            logger.removeHandler(handler)
            logger.setLevel(old_level)
        self.assertEqual(response.status, 500)
        payload = response.json()
        self.assertEqual(payload["error"]["code"], "internal_error")
        self.assertEqual(payload["error"]["message"], "Внутренняя ошибка сервера")
        self.assertNotIn("secret-detail-marker", response.text)
        self.assertNotIn("Traceback", response.text)
        self.assert_security_headers(response)
        joined = "\n".join(records)
        self.assertIn("secret-detail-marker", joined)
        self.assertIn("Traceback", joined)

    def test_security_headers_and_cache_control_on_all_kinds(self):
        csrf_response = self.request("GET", "/api/auth/csrf")
        self.assert_security_headers(csrf_response, "no-store")
        login_page = self.request("GET", "/login")
        self.assert_security_headers(login_page, "no-store")
        static_response = self.request("GET", "/static/style.css")
        self.assert_security_headers(static_response, "no-cache")
        error_response = self.request("GET", "/api/unknown")
        self.assert_security_headers(error_response, "no-store")

    def test_server_header_hides_python_version(self):
        for path in ("/login", "/api/auth/csrf", "/static/style.css"):
            response = self.request("GET", path)
            server_header = response.header("Server") or ""
            self.assertEqual(server_header.strip(), "MonitorWeb", msg=path)
            self.assertNotIn("Python", server_header)
            self.assertNotIn("BaseHTTP", server_header)

    def test_json_error_utf8_and_russian_message(self):
        response = self.request("POST", "/api/auth/login", json_body={"username": "a", "password": "b"})
        self.assertEqual(response.status, 403)
        self.assertEqual(response.header("Content-Type"), "application/json; charset=utf-8")
        payload = json.loads(response.body.decode("utf-8"))
        self.assertEqual(payload["error"]["code"], "csrf_failed")
        self.assertTrue(any("а" <= ch <= "я" or ch == "ё" for ch in payload["error"]["message"]))

    def test_patch_unknown_path_returns_404(self):
        response = self.request("PATCH", "/api/targets/1/unknown")
        self.assertEqual(response.status, 404)
        self.assertEqual(response.json()["error"]["code"], "not_found")

    def test_unsupported_unknown_method_on_known_path_is_405(self):
        response = self.request("OPTIONS", "/api/targets")
        self.assertEqual(response.status, 405)
        self.assertEqual(response.json()["error"]["code"], "method_not_allowed")
        self.assertIn("GET", response.header("Allow") or "")


class PayloadTooLargeTest(WebClientMixin, unittest.TestCase):
    server_overrides = {"max_body_bytes": 1024}

    def test_payload_too_large_returns_413(self):
        session = self.admin_session()
        big_body = json.dumps(
            {"name": "x" * 2000, "address": "127.0.0.1"}
        ).encode("utf-8")
        self.assertGreater(len(big_body), 1024)
        response = self.auth_request(
            "POST",
            "/api/targets",
            session,
            data=big_body,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(response.status, 413)
        self.assertEqual(response.json()["error"]["code"], "payload_too_large")
        self.assertEqual(response.header("X-Content-Type-Options"), "nosniff")


if __name__ == "__main__":
    unittest.main()
