# -*- coding: utf-8 -*-
"""Общая основа HTTP-тестов веб-части (не содержит тестовых методов)."""
from __future__ import annotations

import http.client
import json
import os
import sys
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
_ROOT_DIR = os.path.dirname(_TESTS_DIR)
for _path in (_ROOT_DIR, _TESTS_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import fakes  # noqa: E402
from monitor.web.server import WebServer  # noqa: E402


class HttpResult:
    """Результат HTTP-запроса с удобным доступом к заголовкам и cookie."""

    def __init__(self, status: int, reason: str, headers: list[tuple[str, str]], body: bytes) -> None:
        self.status = status
        self.reason = reason
        self.headers = headers
        self.body = body

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.text)

    def header(self, name: str, default=None):
        target = name.lower()
        for key, value in self.headers:
            if key.lower() == target:
                return value
        return default

    def headers_all(self, name: str) -> list[str]:
        target = name.lower()
        return [value for key, value in self.headers if key.lower() == target]

    def cookies(self) -> dict[str, str]:
        result: dict[str, str] = {}
        for value in self.headers_all("Set-Cookie"):
            first = value.split(";", 1)[0]
            if "=" in first:
                key, val = first.split("=", 1)
                result[key.strip()] = val.strip()
        return result


class WebClientMixin:
    """Поднимает реальный WebServer на 127.0.0.1:0 с подменным сервисом."""

    server_overrides: dict = {}

    def create_config(self):
        return fakes.make_config(server=dict(self.server_overrides))

    def setUp(self) -> None:
        self.config = self.create_config()
        self.fake = fakes.FakeService(self.config)
        self.server = WebServer(self.fake, self.config, host="127.0.0.1", port=0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.host = "127.0.0.1"
        self.port = self.server.port
        self.max_body_bytes = int(self.config.server.max_body_bytes)

    def raw_request(
        self,
        method: str,
        path: str,
        body=None,
        headers: dict[str, str] | None = None,
    ) -> HttpResult:
        if isinstance(body, str):
            body = body.encode("utf-8")
        connection = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            connection.request(method, path, body=body, headers=dict(headers or {}))
            response = connection.getresponse()
            data = response.read()
            return HttpResult(response.status, response.reason, response.getheaders(), data)
        finally:
            connection.close()

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body=None,
        data=None,
        headers: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
    ) -> HttpResult:
        request_headers = dict(headers or {})
        body = data
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/json")
        if cookies:
            cookie_text = "; ".join(f"{key}={value}" for key, value in cookies.items())
            if "Cookie" in request_headers:
                request_headers["Cookie"] = request_headers["Cookie"] + "; " + cookie_text
            else:
                request_headers["Cookie"] = cookie_text
        return self.raw_request(method, path, body=body, headers=request_headers)

    def fetch_preauth_csrf(self):
        response = self.request("GET", "/api/auth/csrf")
        self.assertEqual(response.status, 200, response.text)
        token = response.json()["csrf_token"]
        cookie = response.cookies().get("monitor_csrf", token)
        return token, cookie, response

    def login(self, username: str = fakes.ADMIN_USERNAME, password: str = fakes.ADMIN_PASSWORD) -> HttpResult:
        token, cookie, _response = self.fetch_preauth_csrf()
        return self.request(
            "POST",
            "/api/auth/login",
            json_body={"username": username, "password": password},
            headers={"X-CSRF-Token": token},
            cookies={"monitor_csrf": cookie},
        )

    def login_session(
        self,
        username: str = fakes.ADMIN_USERNAME,
        password: str = fakes.ADMIN_PASSWORD,
    ) -> dict:
        response = self.login(username, password)
        self.assertEqual(response.status, 200, response.text)
        payload = response.json()
        session_token = response.cookies()["monitor_session"]
        csrf_token = payload["csrf_token"]
        return {
            "session": session_token,
            "csrf": csrf_token,
            "cookies": {"monitor_session": session_token, "monitor_csrf": csrf_token},
            "user": payload["user"],
        }

    def admin_session(self) -> dict:
        return self.login_session(fakes.ADMIN_USERNAME, fakes.ADMIN_PASSWORD)

    def viewer_session(self) -> dict:
        return self.login_session(fakes.VIEWER_USERNAME, fakes.VIEWER_PASSWORD)

    def auth_request(
        self,
        method: str,
        path: str,
        session: dict | None,
        *,
        json_body=None,
        data=None,
        headers: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
        include_csrf: bool = True,
    ) -> HttpResult:
        request_headers = dict(headers or {})
        cookie_map = dict(session["cookies"]) if session else {}
        if cookies:
            cookie_map.update(cookies)
        upper = method.upper()
        if include_csrf and session and upper not in ("GET", "HEAD"):
            request_headers.setdefault("X-CSRF-Token", session["csrf"])
        return self.request(
            method,
            path,
            json_body=json_body,
            data=data,
            headers=request_headers,
            cookies=cookie_map,
        )


if __name__ == "__main__":
    unittest.main()
