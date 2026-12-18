# -*- coding: utf-8 -*-
"""Тесты аутентификации, сессий, cookie, CSRF и ограничения попыток входа."""
from __future__ import annotations

import dataclasses
import logging
import os
import re
import sys
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

import fakes  # noqa: E402
from monitor.web.auth import LoginAttemptLimiter  # noqa: E402
from test_web_base import WebClientMixin  # noqa: E402

HEX64 = re.compile(r"^[0-9a-f]{64}$")
TARGET_BODY = {"name": "Цель для проверки CSRF", "address": "127.0.0.1"}


class AuthAndCsrfTest(WebClientMixin, unittest.TestCase):
    def test_csrf_endpoint_creates_hex64_cookie_and_returns_token(self):
        response = self.request("GET", "/api/auth/csrf")
        self.assertEqual(response.status, 200)
        token = response.json()["csrf_token"]
        self.assertTrue(HEX64.match(token))
        cookie_headers = response.headers_all("Set-Cookie")
        self.assertEqual(len(cookie_headers), 1)
        header = cookie_headers[0]
        self.assertTrue(header.startswith("monitor_csrf=" + token))
        self.assertIn("Path=/", header)
        self.assertIn("HttpOnly", header)
        self.assertIn("SameSite=Strict", header)
        self.assertNotIn("Max-Age", header)
        self.assertEqual(response.header("Cache-Control"), "no-store")

    def test_csrf_endpoint_reuses_valid_cookie_and_replaces_invalid(self):
        fixed = "a" * 64
        response = self.request("GET", "/api/auth/csrf", cookies={"monitor_csrf": fixed})
        self.assertEqual(response.status, 200)
        self.assertEqual(response.json()["csrf_token"], fixed)
        self.assertEqual(response.headers_all("Set-Cookie"), [])

        bad = self.request("GET", "/api/auth/csrf", cookies={"monitor_csrf": "not-valid"})
        self.assertEqual(bad.status, 200)
        new_token = bad.json()["csrf_token"]
        self.assertTrue(HEX64.match(new_token))
        self.assertNotEqual(new_token, "not-valid")
        self.assertTrue(bad.headers_all("Set-Cookie"))

    def test_login_requires_csrf_header_and_cookie(self):
        token, cookie, _ = self.fetch_preauth_csrf()
        body = {"username": fakes.ADMIN_USERNAME, "password": fakes.ADMIN_PASSWORD}

        no_header = self.request("POST", "/api/auth/login", json_body=body, cookies={"monitor_csrf": cookie})
        self.assertEqual(no_header.status, 403)
        self.assertEqual(no_header.json()["error"]["code"], "csrf_failed")

        wrong_header = self.request(
            "POST",
            "/api/auth/login",
            json_body=body,
            headers={"X-CSRF-Token": "0" * 64},
            cookies={"monitor_csrf": cookie},
        )
        self.assertEqual(wrong_header.status, 403)
        self.assertEqual(wrong_header.json()["error"]["code"], "csrf_failed")

        no_cookie = self.request(
            "POST", "/api/auth/login", json_body=body, headers={"X-CSRF-Token": token}
        )
        self.assertEqual(no_cookie.status, 403)
        self.assertEqual(no_cookie.json()["error"]["code"], "csrf_failed")

        bad_cookie_value = self.request(
            "POST",
            "/api/auth/login",
            json_body=body,
            headers={"X-CSRF-Token": "x"},
            cookies={"monitor_csrf": "x"},
        )
        self.assertEqual(bad_cookie_value.status, 403)

    def test_login_success_response_and_cookie_attributes(self):
        response = self.login()
        self.assertEqual(response.status, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["user"]["username"], "admin")
        self.assertEqual(payload["user"]["role"], "admin")
        self.assertIn("created_at", payload["user"])
        self.assertTrue(HEX64.match(payload["csrf_token"]))
        self.assertTrue(payload["expires_at"].endswith("Z"))
        for forbidden_key in ("password", "password_hash", "salt"):
            self.assertNotIn(forbidden_key, payload["user"])
            self.assertNotIn(forbidden_key, payload)

        cookie_headers = response.headers_all("Set-Cookie")
        self.assertEqual(len(cookie_headers), 2)
        session_headers = [h for h in cookie_headers if h.startswith("monitor_session=")]
        csrf_headers = [h for h in cookie_headers if h.startswith("monitor_csrf=")]
        self.assertEqual(len(session_headers), 1)
        self.assertEqual(len(csrf_headers), 1)
        session_header = session_headers[0]
        self.assertIn("Path=/", session_header)
        self.assertIn("HttpOnly", session_header)
        self.assertIn("SameSite=Strict", session_header)
        self.assertIn("Max-Age=28800", session_header)
        self.assertNotIn("Secure", session_header)
        session_token = response.cookies()["monitor_session"]
        self.assertGreaterEqual(len(session_token), 32)
        self.assertNotIn(session_token, response.text)
        csrf_header = csrf_headers[0]
        self.assertTrue(csrf_header.startswith("monitor_csrf=" + payload["csrf_token"]))
        self.assertIn("Path=/", csrf_header)
        self.assertIn("HttpOnly", csrf_header)
        self.assertIn("SameSite=Strict", csrf_header)
        self.assertNotIn("Max-Age", csrf_header)

    def test_wrong_password_and_unknown_user_have_identical_401_response(self):
        wrong_password = self.login(fakes.ADMIN_USERNAME, "wrong-password")
        unknown_user = self.login("no-such-user", "wrong-password")
        self.assertEqual(wrong_password.status, 401)
        self.assertEqual(unknown_user.status, 401)
        self.assertEqual(wrong_password.text, unknown_user.text)
        payload = wrong_password.json()
        self.assertEqual(payload["error"]["code"], "invalid_credentials")
        self.assertEqual(payload["error"]["message"], "Неверный логин или пароль")
        self.assertNotIn("field", payload["error"])

    def test_login_validation_errors_name_field(self):
        token, cookie, _ = self.fetch_preauth_csrf()
        headers = {"X-CSRF-Token": token}
        cookies = {"monitor_csrf": cookie}

        bad_username = self.request(
            "POST",
            "/api/auth/login",
            json_body={"username": 123, "password": "secret"},
            headers=headers,
            cookies=cookies,
        )
        self.assertEqual(bad_username.status, 400)
        self.assertEqual(bad_username.json()["error"]["code"], "validation_error")
        self.assertEqual(bad_username.json()["error"]["field"], "username")

        missing_password = self.request(
            "POST",
            "/api/auth/login",
            json_body={"username": "admin"},
            headers=headers,
            cookies=cookies,
        )
        self.assertEqual(missing_password.status, 400)
        self.assertEqual(missing_password.json()["error"]["field"], "password")

        non_string_password = self.request(
            "POST",
            "/api/auth/login",
            json_body={"username": "admin", "password": 12345},
            headers=headers,
            cookies=cookies,
        )
        self.assertEqual(non_string_password.status, 400)
        self.assertEqual(non_string_password.json()["error"]["field"], "password")

    def test_failed_login_does_not_log_password(self):
        records: list[str] = []

        class Collector(logging.Handler):
            def emit(self, record):
                records.append(self.format(record))

        handler = Collector()
        logger = logging.getLogger("monitor.web.api")
        logger.addHandler(handler)
        old_level = logger.level
        logger.setLevel(logging.DEBUG)
        secret = "very-secret-password-XYZ"
        try:
            response = self.login(fakes.ADMIN_USERNAME, secret)
        finally:
            logger.removeHandler(handler)
            logger.setLevel(old_level)
        self.assertEqual(response.status, 401)
        joined = "\n".join(records)
        self.assertNotIn(secret, joined)
        self.assertNotIn("monitor_session", joined)

    def test_protected_endpoints_require_valid_session(self):
        no_cookie = self.request("GET", "/api/targets")
        self.assertEqual(no_cookie.status, 401)
        self.assertEqual(no_cookie.json()["error"]["code"], "authentication_required")

        forged = self.request("GET", "/api/targets", cookies={"monitor_session": "forged-token"})
        self.assertEqual(forged.status, 401)
        self.assertEqual(forged.json()["error"]["code"], "authentication_required")

        session_endpoint = self.request("GET", "/api/auth/session")
        self.assertEqual(session_endpoint.status, 401)
        self.assertEqual(session_endpoint.json()["error"]["code"], "authentication_required")

    def test_logout_invalidates_session_and_clears_cookies(self):
        session = self.admin_session()
        response = self.auth_request("POST", "/api/auth/logout", session)
        self.assertEqual(response.status, 200, response.text)
        self.assertEqual(response.json(), {"status": "ok"})
        cookie_headers = response.headers_all("Set-Cookie")
        self.assertEqual(len(cookie_headers), 2)
        session_clear = [h for h in cookie_headers if h.startswith("monitor_session=")][0]
        csrf_clear = [h for h in cookie_headers if h.startswith("monitor_csrf=")][0]
        for header in (session_clear, csrf_clear):
            self.assertIn("Max-Age=0", header)
            self.assertIn("Path=/", header)
            self.assertIn("HttpOnly", header)
            self.assertIn("SameSite=Strict", header)
        after = self.auth_request("GET", "/api/auth/session", session)
        self.assertEqual(after.status, 401)
        self.assertEqual(after.json()["error"]["code"], "authentication_required")
        self.assertIsNone(self.fake.get_session(session["session"]))

    def test_logout_requires_csrf(self):
        session = self.admin_session()
        missing = self.auth_request("POST", "/api/auth/logout", session, include_csrf=False)
        self.assertEqual(missing.status, 403)
        self.assertEqual(missing.json()["error"]["code"], "csrf_failed")
        wrong = self.auth_request(
            "POST",
            "/api/auth/logout",
            session,
            headers={"X-CSRF-Token": "0" * 64},
            include_csrf=False,
        )
        self.assertEqual(wrong.status, 403)
        self.assertEqual(wrong.json()["error"]["code"], "csrf_failed")
        still_valid = self.auth_request("GET", "/api/auth/session", session)
        self.assertEqual(still_valid.status, 200)

    def test_session_endpoint_returns_user_and_csrf_for_both_roles(self):
        for login_func, username, role in (
            (self.admin_session, "admin", "admin"),
            (self.viewer_session, "viewer", "viewer"),
        ):
            session = login_func()
            response = self.auth_request("GET", "/api/auth/session", session)
            self.assertEqual(response.status, 200)
            payload = response.json()
            self.assertEqual(payload["user"]["username"], username)
            self.assertEqual(payload["user"]["role"], role)
            self.assertEqual(payload["csrf_token"], session["csrf"])
            self.assertIn("expires_at", payload)

    def test_expired_session_returns_401(self):
        session = self.admin_session()
        stored = self.fake._sessions[session["session"]]
        expired = dataclasses.replace(stored, expires_at="2000-01-01T00:00:00Z")
        self.fake._sessions[session["session"]] = expired
        response = self.auth_request("GET", "/api/auth/session", session)
        self.assertEqual(response.status, 401)
        self.assertEqual(response.json()["error"]["code"], "authentication_required")

    def test_mutating_request_requires_session_csrf_and_matching_cookie(self):
        admin = self.admin_session()
        viewer = self.viewer_session()

        no_header = self.auth_request(
            "POST", "/api/targets", admin, json_body=TARGET_BODY, include_csrf=False
        )
        self.assertEqual(no_header.status, 403)
        self.assertEqual(no_header.json()["error"]["code"], "csrf_failed")

        wrong_header = self.auth_request(
            "POST",
            "/api/targets",
            admin,
            json_body=TARGET_BODY,
            headers={"X-CSRF-Token": "f" * 64},
            include_csrf=False,
        )
        self.assertEqual(wrong_header.status, 403)
        self.assertEqual(wrong_header.json()["error"]["code"], "csrf_failed")

        foreign_token = self.auth_request(
            "POST",
            "/api/targets",
            admin,
            json_body=TARGET_BODY,
            headers={"X-CSRF-Token": viewer["csrf"]},
            include_csrf=False,
        )
        self.assertEqual(foreign_token.status, 403)
        self.assertEqual(foreign_token.json()["error"]["code"], "csrf_failed")

        cookie_mismatch = self.auth_request(
            "POST",
            "/api/targets",
            admin,
            json_body=TARGET_BODY,
            cookies={"monitor_csrf": viewer["csrf"]},
        )
        self.assertEqual(cookie_mismatch.status, 403)
        self.assertEqual(cookie_mismatch.json()["error"]["code"], "csrf_failed")

        self.assertEqual(len(self.fake.list_targets()), 3)
        valid = self.auth_request("POST", "/api/targets", admin, json_body=TARGET_BODY)
        self.assertEqual(valid.status, 201, valid.text)
        self.assertEqual(len(self.fake.list_targets()), 4)

    def test_csrf_works_when_cookie_omitted_but_header_matches_session(self):
        admin = self.admin_session()
        cookies = {"monitor_session": admin["session"]}
        response = self.request(
            "POST",
            "/api/targets",
            json_body=TARGET_BODY,
            headers={"X-CSRF-Token": admin["csrf"]},
            cookies=cookies,
        )
        self.assertEqual(response.status, 201, response.text)

    def test_csrf_failure_does_not_modify_data(self):
        admin = self.admin_session()
        response = self.auth_request(
            "POST", "/api/targets", admin, json_body=TARGET_BODY, include_csrf=False
        )
        self.assertEqual(response.status, 403)
        names = [target.name for target in self.fake.list_targets()]
        self.assertNotIn(TARGET_BODY["name"], names)


class LoginRateLimitTest(WebClientMixin, unittest.TestCase):
    server_overrides = {"login_max_attempts": 2, "login_window_s": 300.0}

    def test_rate_limit_returns_429_with_retry_after(self):
        # Первая пара (admin): две неудачные попытки.
        for _ in range(2):
            failed = self.login(fakes.ADMIN_USERNAME, "wrong-password")
            self.assertEqual(failed.status, 401)
        blocked = self.login(fakes.ADMIN_USERNAME, fakes.ADMIN_PASSWORD)
        self.assertEqual(blocked.status, 429)
        payload = blocked.json()
        self.assertEqual(payload["error"]["code"], "too_many_attempts")
        retry_after = blocked.header("Retry-After")
        self.assertIsNotNone(retry_after)
        self.assertGreaterEqual(int(retry_after), 1)
        self.assertLessEqual(int(retry_after), 300)

        # Логин в другом регистре — та же пара.
        blocked_upper = self.login(fakes.ADMIN_USERNAME.upper(), fakes.ADMIN_PASSWORD)
        self.assertEqual(blocked_upper.status, 429)

        # Другой логин не блокируется.
        other = self.login(fakes.VIEWER_USERNAME, "wrong-password")
        self.assertEqual(other.status, 401)

    def test_successful_login_resets_failure_counter(self):
        first = self.login(fakes.ADMIN_USERNAME, "wrong-password")
        self.assertEqual(first.status, 401)
        success = self.login(fakes.ADMIN_USERNAME, fakes.ADMIN_PASSWORD)
        self.assertEqual(success.status, 200)
        second = self.login(fakes.ADMIN_USERNAME, "wrong-password")
        self.assertEqual(second.status, 401)
        success_again = self.login(fakes.ADMIN_USERNAME, fakes.ADMIN_PASSWORD)
        self.assertEqual(success_again.status, 200, success_again.text)

    def test_rate_limit_window_expires_with_virtual_time(self):
        now = [100.0]
        limiter = LoginAttemptLimiter(2, 5.0, now_fn=lambda: now[0])
        key = LoginAttemptLimiter.make_key("Admin", "127.0.0.1")
        self.assertIsNone(limiter.retry_after(key))
        limiter.record_failure(key)
        self.assertIsNone(limiter.retry_after(key))
        limiter.record_failure(key)
        self.assertEqual(limiter.retry_after(key), 5)
        now[0] += 5.01
        self.assertIsNone(limiter.retry_after(key))
        limiter.record_failure(key)
        self.assertIsNone(limiter.retry_after(key))
        limiter.reset(key)
        self.assertIsNone(limiter.retry_after(key))
        # Ключ зависит от логина в нижнем регистре и IP.
        self.assertEqual(
            LoginAttemptLimiter.make_key("Admin", "127.0.0.1"),
            LoginAttemptLimiter.make_key("ADMIN", "127.0.0.1"),
        )
        self.assertNotEqual(
            LoginAttemptLimiter.make_key("admin", "127.0.0.1"),
            LoginAttemptLimiter.make_key("admin", "127.0.0.2"),
        )


if __name__ == "__main__":
    unittest.main()
