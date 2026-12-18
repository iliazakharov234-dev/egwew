# -*- coding: utf-8 -*-
"""Тесты раздачи статики, защиты от обхода пути и ограничений JS/CSS."""
from __future__ import annotations

import os
import re
import sys
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from test_web_base import WebClientMixin

WEB_DIR = os.path.join(os.path.dirname(_TESTS_DIR), "monitor", "web")
STATIC_DIR = os.path.join(WEB_DIR, "static")


class StaticFilesTest(WebClientMixin, unittest.TestCase):
    def test_css_served_with_correct_type_and_no_cache(self):
        response = self.request("GET", "/static/style.css")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.header("Content-Type"), "text/css; charset=utf-8")
        self.assertEqual(response.header("Cache-Control"), "no-cache")
        self.assertEqual(response.header("Content-Security-Policy"), "default-src 'self'")
        self.assertIn("body", response.text)
        self.assertGreater(len(response.body), 100)

    def test_js_files_served_with_javascript_content_type(self):
        for name in ("api.js", "charts.js", "pages.js"):
            response = self.request("GET", "/static/" + name)
            self.assertEqual(response.status, 200, msg=name)
            self.assertEqual(
                response.header("Content-Type"), "text/javascript; charset=utf-8", msg=name
            )
            self.assertEqual(response.header("Cache-Control"), "no-cache", msg=name)
            self.assertIn('"use strict"', response.text)

    def test_static_head_returns_headers_without_body(self):
        get_response = self.request("GET", "/static/pages.js")
        head_response = self.request("HEAD", "/static/pages.js")
        self.assertEqual(head_response.status, 200)
        self.assertEqual(head_response.header("Content-Type"), "text/javascript; charset=utf-8")
        self.assertEqual(head_response.header("Content-Length"), str(len(get_response.body)))
        self.assertEqual(head_response.body, b"")

    def test_missing_static_file_returns_404(self):
        response = self.request("GET", "/static/not-found.css")
        self.assertEqual(response.status, 404)
        self.assertEqual(response.header("Content-Type"), "text/html; charset=utf-8")
        self.assertIn("не найден", response.text.lower())

    def test_static_directory_requests_rejected(self):
        for path in ("/static/", "/static", "/static//", "/static/subdir/"):
            response = self.request("GET", path)
            self.assertEqual(response.status, 404, msg=path)

    def test_static_path_traversal_attempts_rejected(self):
        attempts = [
            "/static/../server.py",
            "/static/../pages.py",
            "/static/%2e%2e/%2e%2e/server.py",
            "/static/%2E%2E/server.py",
            "/static/..%2fserver.py",
            "/static/..%5cserver.py",
            "/static/..\\server.py",
            "/static/%252e%252e/server.py",
            "/static/./style.css",
            "/static/subdir/../style.css",
            "/static/style.css%00.png",
            "/static/foo%00.css",
        ]
        for path in attempts:
            response = self.request("GET", path)
            self.assertEqual(response.status, 404, msg=path)
            self.assertNotIn("ThreadingHTTPServer", response.text)
            self.assertNotIn("def serve_static", response.text)

    def test_static_disallowed_extensions_and_hidden_files_rejected(self):
        for path in (
            "/static/foo.txt",
            "/static/notes.py",
            "/static/index.html",
            "/static/.hidden.css",
            "/static/style.css.bak",
            "/static/style.css/extra",
        ):
            response = self.request("GET", path)
            self.assertEqual(response.status, 404, msg=path)

    def test_static_wrong_method_returns_405_with_allow(self):
        response = self.request("POST", "/static/style.css")
        self.assertEqual(response.status, 405)
        allow = response.header("Allow") or ""
        self.assertIn("GET", allow)
        self.assertIn("HEAD", allow)

    def test_static_has_no_external_urls_or_dangerous_constructs(self):
        forbidden = [
            "http://",
            "https://",
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write",
            "eval(",
            "new Function",
            "onclick=",
            "onchange=",
            "onerror=",
            "onload=",
        ]
        for name in sorted(os.listdir(STATIC_DIR)):
            path = os.path.join(STATIC_DIR, name)
            if not os.path.isfile(path):
                continue
            with open(path, "r", encoding="utf-8") as handle:
                text = handle.read()
            for token in forbidden:
                self.assertNotIn(token, text, msg=f"{name}: найдено {token!r}")
            if name.endswith(".css"):
                self.assertNotIn("@import", text)
                self.assertNotIn("url(", text)

    def test_refresh_interval_constant_and_visibility_pause(self):
        with open(os.path.join(STATIC_DIR, "pages.js"), "r", encoding="utf-8") as handle:
            pages_js = handle.read()
        self.assertIn("REFRESH_INTERVAL_MS = 5000", pages_js)
        self.assertEqual(pages_js.count("REFRESH_INTERVAL_MS = "), 1)
        self.assertIn("document.hidden", pages_js)
        self.assertIn("visibilitychange", pages_js)
        self.assertIn("Нет связи с сервером. Повторная попытка…", pages_js)

    def test_charts_uses_svg_and_required_series_and_no_data(self):
        with open(os.path.join(STATIC_DIR, "charts.js"), "r", encoding="utf-8") as handle:
            charts_js = handle.read()
        self.assertIn("createElementNS", charts_js)
        self.assertIn("avg_ms", charts_js)
        self.assertIn("p95_ms", charts_js)
        self.assertIn("max_ms", charts_js)
        self.assertIn("Нет данных", charts_js)
        self.assertIn("svg", charts_js)

    def test_ui_assets_have_required_state_texts_and_no_auth_code(self):
        with open(os.path.join(STATIC_DIR, "pages.js"), "r", encoding="utf-8") as handle:
            pages_js = handle.read()
        with open(os.path.join(STATIC_DIR, "api.js"), "r", encoding="utf-8") as handle:
            api_js = handle.read()
        with open(os.path.join(STATIC_DIR, "style.css"), "r", encoding="utf-8") as handle:
            style_css = handle.read()
        for text in (
            "Загрузка…",
            "Нет данных",
            "Целей пока нет",
            "Инцидентов не найдено",
            "Прогонов пока нет",
            "Нет связи с сервером. Повторная попытка…",
            "Успех",
            "Неудача",
        ):
            self.assertIn(text, pages_js, msg=text)
        for text in ("Доступна", "Недоступна", "Нет данных"):
            self.assertIn(text, api_js, msg=text)
        self.assertIn("Intl.DateTimeFormat", api_js)
        self.assertIn('"ru-RU"', api_js)
        for text in (
            "csrf",
            "CSRF",
            "/api/auth",
            "/api/users",
            "/login",
            "logout",
            "data-admin-only",
            "Недостаточно прав",
            "roleLabel",
            "users-body",
        ):
            self.assertNotIn(text, api_js, msg="api.js: " + text)
            self.assertNotIn(text, pages_js, msg="pages.js: " + text)
        for text in ("login-body", "login-page", "login-card", "userbox", "current-user", "state-forbidden"):
            self.assertNotIn(text, style_css, msg="style.css: " + text)

    def test_html_shell_sources_contain_no_inline_scripts_or_styles(self):
        with open(os.path.join(WEB_DIR, "pages.py"), "r", encoding="utf-8") as handle:
            pages_py = handle.read()
        self.assertNotIn("style=", pages_py)
        self.assertNotIn("<style", pages_py)
        self.assertIsNone(re.search(r"<script(?![^>]*\bsrc=)", pages_py))


if __name__ == "__main__":
    unittest.main()
