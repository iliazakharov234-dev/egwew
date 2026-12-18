# -*- coding: utf-8 -*-
"""Тесты отсутствия входа, сессий, CSRF и управления пользователями."""
from __future__ import annotations

import os
import sys
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from test_web_base import WebClientMixin  # noqa: E402

TARGET_BODY = {
    "name": "Цель без входа",
    "address": "127.0.0.1",
    "port": 80,
    "checks": ["http"],
    "interval_s": 5.0,
    "timeout_s": 2.0,
    "failure_threshold": 3,
    "recovery_threshold": 2,
}


class NoAuthTest(WebClientMixin, unittest.TestCase):
    def test_root_redirects_to_summary_without_cookie_or_login(self):
        response = self.request("GET", "/")
        self.assertEqual(response.status, 302)
        self.assertEqual(response.header("Location"), "/summary")
        self.assertEqual(response.header("Cache-Control"), "no-store")
        self.assertEqual(response.headers_all("Set-Cookie"), [])

    def test_summary_opens_without_session_and_has_no_login_ui(self):
        response = self.request("GET", "/summary")
        self.assertEqual(response.status, 200, response.text)
        self.assertEqual(response.headers_all("Set-Cookie"), [])
        html = response.text
        for forbidden in (
            "Войти",
            "Выйти",
            "Пользователи",
            "/login",
            "/users",
            "/api/auth",
            "csrf-token",
            "current-user",
            "logout-button",
        ):
            self.assertNotIn(forbidden, html, msg=forbidden)
        self.assertIn('href="/targets/new"', html)
        self.assertIn('href="/summary"', html)
        self.assertIn('href="/incidents"', html)

    def test_removed_auth_and_users_routes_return_404(self):
        api_paths = (
            ("GET", "/api/auth/csrf"),
            ("POST", "/api/auth/login"),
            ("POST", "/api/auth/logout"),
            ("GET", "/api/auth/session"),
            ("GET", "/api/users"),
            ("POST", "/api/users"),
            ("POST", "/api/users/1/password"),
            ("DELETE", "/api/users/1"),
        )
        for method, path in api_paths:
            with self.subTest(method=method, path=path):
                response = self.request(method, path)
                self.assertEqual(response.status, 404, response.text)
                self.assertEqual(
                    response.header("Content-Type"), "application/json; charset=utf-8"
                )
                self.assertEqual(response.json()["error"]["code"], "not_found")
                self.assertEqual(response.headers_all("Set-Cookie"), [])
        for path in ("/login", "/users", "/help"):
            with self.subTest(path=path):
                response = self.request("GET", path)
                self.assertEqual(response.status, 404, response.text)
                self.assertEqual(
                    response.header("Content-Type"), "text/html; charset=utf-8"
                )
                self.assertIn("Страница не найдена", response.text)
                self.assertEqual(response.headers_all("Set-Cookie"), [])
                self.assertNotIn("Войти", response.text)
                self.assertNotIn("Пользователи", response.text)

    def test_anonymous_crud_works_without_cookies_or_csrf_header(self):
        created = self.request("POST", "/api/targets", json_body=TARGET_BODY)
        self.assertEqual(created.status, 201, created.text)
        self.assertEqual(created.headers_all("Set-Cookie"), [])
        target_id = created.json()["id"]

        fetched = self.request("GET", f"/api/targets/{target_id}")
        self.assertEqual(fetched.status, 200)
        self.assertEqual(fetched.json()["name"], TARGET_BODY["name"])

        updated = self.request(
            "PUT",
            f"/api/targets/{target_id}",
            json_body=dict(TARGET_BODY, name="Изменено без CSRF"),
        )
        self.assertEqual(updated.status, 200, updated.text)
        self.assertEqual(updated.json()["name"], "Изменено без CSRF")

        disabled = self.request("POST", f"/api/targets/{target_id}/disable")
        self.assertEqual(disabled.status, 200, disabled.text)
        self.assertFalse(disabled.json()["enabled"])

        enabled = self.request("POST", f"/api/targets/{target_id}/enable")
        self.assertEqual(enabled.status, 200, enabled.text)
        self.assertTrue(enabled.json()["enabled"])

        deleted = self.request("DELETE", f"/api/targets/{target_id}")
        self.assertEqual(deleted.status, 204)
        self.assertEqual(deleted.headers_all("Set-Cookie"), [])
        after = self.request("GET", f"/api/targets/{target_id}")
        self.assertEqual(after.status, 404)

    def test_forged_cookies_do_not_affect_responses_or_codes(self):
        cookies = {"monitor_session": "forged", "monitor_csrf": "x" * 64}
        for method, path, body in (
            ("GET", "/api/targets", None),
            ("GET", "/api/targets/1", None),
            ("GET", "/api/incidents", None),
        ):
            with self.subTest(path=path):
                response = self.request(
                    method, path, json_body=body, cookies=cookies
                )
                self.assertEqual(response.status, 200, response.text)
                self.assertNotIn(response.status, (401, 403))
                self.assertEqual(response.headers_all("Set-Cookie"), [])
        created = self.request(
            "POST",
            "/api/targets",
            json_body=dict(TARGET_BODY, name="С чужими cookie"),
            cookies=cookies,
        )
        self.assertEqual(created.status, 201, created.text)
        self.assertEqual(created.headers_all("Set-Cookie"), [])

    def test_pages_never_set_cookies(self):
        for path in (
            "/",
            "/summary",
            "/incidents",
            "/targets/1",
            "/targets/new",
            "/targets/1/edit",
        ):
            with self.subTest(path=path):
                response = self.request("GET", path, cookies={"monitor_session": "x"})
                self.assertIn(response.status, (200, 302), response.text)
                self.assertEqual(response.headers_all("Set-Cookie"), [])


if __name__ == "__main__":
    unittest.main()
