# -*- coding: utf-8 -*-
"""Тесты HTML-страниц: анонимный доступ, оболочки, экранирование, отсутствие inline-кода."""
from __future__ import annotations

import os
import re
import sys
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from test_web_base import WebClientMixin  # noqa: E402

PAGE_PATHS = [
    "/summary",
    "/targets/1",
    "/targets/new",
    "/targets/1/edit",
    "/incidents",
]

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}

INLINE_SCRIPT_RE = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>", re.IGNORECASE)
EVENT_HANDLER_RE = re.compile(r"\son[a-z]+\s*=\s*[\"']", re.IGNORECASE)


class PagesAccessTest(WebClientMixin, unittest.TestCase):
    def assert_html_headers(self, response, cache_control="no-store"):
        self.assertEqual(response.header("Content-Type"), "text/html; charset=utf-8")
        for name, value in SECURITY_HEADERS.items():
            self.assertEqual(response.header(name), value, msg=name)
        if cache_control is not None:
            self.assertEqual(response.header("Cache-Control"), cache_control)
        self.assertEqual(response.headers_all("Set-Cookie"), [])

    def test_pages_open_without_session(self):
        for path in PAGE_PATHS:
            with self.subTest(path=path):
                response = self.request("GET", path)
                self.assertEqual(response.status, 200, msg=path + " -> " + response.text[:200])
                self.assert_html_headers(response)

    def test_root_redirects_to_summary_without_login(self):
        redirect = self.request("GET", "/")
        self.assertEqual(redirect.status, 302)
        self.assertEqual(redirect.header("Location"), "/summary")
        self.assertEqual(redirect.header("Cache-Control"), "no-store")
        for name, value in SECURITY_HEADERS.items():
            self.assertEqual(redirect.header(name), value, msg=name)
        self.assertEqual(redirect.headers_all("Set-Cookie"), [])

    def test_missing_target_and_unknown_paths_return_404_html(self):
        missing = self.request("GET", "/targets/999")
        self.assertEqual(missing.status, 404)
        self.assert_html_headers(missing)
        self.assertIn("Цель не найдена", missing.text)
        self.assertIn('href="/summary"', missing.text)
        for path in ("/targets/abc", "/targets/0", "/unknown/path", "/login", "/users", "/help"):
            response = self.request("GET", path)
            self.assertEqual(response.status, 404, msg=path)
            self.assert_html_headers(response)
            self.assertIn("Страница не найдена", response.text)

    def test_wrong_method_on_page_returns_405_html(self):
        response = self.request("POST", "/summary")
        self.assertEqual(response.status, 405)
        self.assert_html_headers(response)
        self.assertIn("Метод не поддерживается", response.text)
        self.assertEqual(response.header("Allow"), "GET")


class PagesContentTest(WebClientMixin, unittest.TestCase):
    def test_shell_pages_have_navigation_and_no_user_elements(self):
        for path in PAGE_PATHS:
            response = self.request("GET", path)
            self.assertEqual(response.status, 200, msg=path)
            html = response.text
            for forbidden in (
                "csrf-token",
                "current-user",
                "logout-button",
                "/logout",
                "/login",
                "/users",
                "/help",
                "Пользователи",
                "Войти",
                "Выйти",
                "Недостаточно прав",
            ):
                self.assertNotIn(forbidden, html, msg=f"{path}: {forbidden}")
            self.assertIn('href="/summary"', html)
            self.assertIn('href="/incidents"', html)
            self.assertIn('src="/static/api.js"', html)
            self.assertIn('src="/static/pages.js"', html)
            self.assertIn('href="/static/style.css"', html)
            self.assertNotIn("Демо-стенд", html, msg=path)
            self.assertNotIn("127.0.0.1:8081", html, msg=path)
            self.assertNotIn("Недоступный узел", html, msg=path)
        target_page = self.request("GET", "/targets/1").text
        self.assertIn('src="/static/charts.js"', target_page)
        self.assertIn('data-target-id="1"', target_page)
        self.assertIn('data-page="target"', target_page)

    def test_page_states_texts_present_in_shells(self):
        summary = self.request("GET", "/summary").text
        self.assertIn("Загрузка…", summary)
        self.assertIn("Целей пока нет", summary)
        self.assertIn('id="state-error"', summary)
        self.assertIn('id="banner"', summary)
        incidents = self.request("GET", "/incidents").text
        self.assertIn("Инцидентов не найдено", incidents)
        self.assertIn('id="filter-status"', incidents)
        self.assertIn('id="filter-from"', incidents)
        self.assertIn('id="filter-to"', incidents)
        target = self.request("GET", "/targets/1").text
        self.assertIn("Прогонов пока нет", target)
        self.assertIn("Инцидентов нет", target)
        self.assertIn('id="chart-container"', target)

    def test_target_form_shell_fields(self):
        new_form = self.request("GET", "/targets/new")
        self.assertEqual(new_form.status, 200)
        html = new_form.text
        self.assertIn('data-page="target-form"', html)
        self.assertIn('data-mode="new"', html)
        for field_id in (
            "name", "address", "port", "check-dns", "check-icmp", "check-tcp", "check-http",
            "interval_s", "timeout_s", "failure_threshold", "recovery_threshold",
            "expected_substring", "forbidden_substring", "enabled",
        ):
            self.assertIn(f'id="{field_id}"', html, msg=field_id)
        for field_name in (
            "name", "address", "port", "checks", "interval_s", "timeout_s",
            "failure_threshold", "recovery_threshold", "expected_substring",
            "forbidden_substring", "enabled",
        ):
            self.assertIn(f'data-error-for="{field_name}"', html, msg=field_name)
        self.assertIn('href="/summary"', html)

        edit_form = self.request("GET", "/targets/1/edit")
        self.assertEqual(edit_form.status, 200)
        self.assertIn('data-mode="edit"', edit_form.text)
        self.assertIn('data-target-id="1"', edit_form.text)
        self.assertIn('href="/targets/1"', edit_form.text)

        missing_edit = self.request("GET", "/targets/999/edit")
        self.assertEqual(missing_edit.status, 404)
        self.assertIn("Цель не найдена", missing_edit.text)

    def test_target_controls_always_available(self):
        summary = self.request("GET", "/summary").text
        self.assertIn("Добавить цель", summary)
        self.assertIn('href="/targets/new"', summary)
        self.assertNotIn("data-admin-only", summary)
        target_html = self.request("GET", "/targets/1").text
        for text in ("Изменить", "Отключить", "Удалить", "Экспорт CSV"):
            self.assertIn(text, target_html, msg=text)
        self.assertNotIn("data-admin-only", target_html)
        self.assertIn('href="/targets/1/edit"', target_html)

    def test_pages_have_no_inline_code_or_external_urls(self):
        texts = [self.request("GET", "/").text]
        texts.append(self.request("GET", "/summary").text)
        for path in PAGE_PATHS:
            texts.append(self.request("GET", path).text)
        texts.append(self.request("GET", "/no-such-page").text)
        texts.append(self.request("GET", "/login").text)
        for html in texts:
            self.assertIsNone(INLINE_SCRIPT_RE.search(html))
            self.assertIsNone(re.search(r"<style", html, re.IGNORECASE))
            self.assertIsNone(re.search(r"\sstyle\s*=", html, re.IGNORECASE))
            self.assertIsNone(EVENT_HANDLER_RE.search(html))
            self.assertNotIn("http://", html)
            self.assertNotIn("https://", html)
            self.assertNotIn("javascript:", html)
            self.assertNotIn("eval(", html)
            for src in re.findall(r'<script[^>]*src="([^"]+)"', html):
                self.assertTrue(src.startswith("/static/"), msg=src)
            for href in re.findall(r'<link[^>]*href="([^"]+)"', html):
                self.assertTrue(href.startswith("/static/"), msg=href)

    def test_xss_payload_from_api_not_embedded_in_shell(self):
        payload = '<script>alert("xss")</script>'
        created = self.request(
            "POST",
            "/api/targets",
            json_body={"name": payload, "address": "127.0.0.1"},
        )
        self.assertEqual(created.status, 201, created.text)
        listing = self.request("GET", "/api/targets")
        self.assertEqual(listing.status, 200)
        self.assertEqual(listing.json()["items"][-1]["name"], payload)
        summary = self.request("GET", "/summary")
        self.assertEqual(summary.status, 200)
        self.assertNotIn('<script>alert("xss")</script>', summary.text)
        self.assertNotIn("alert(", summary.text)
        with open(
            os.path.join(os.path.dirname(_TESTS_DIR), "monitor", "web", "static", "pages.js"),
            "r",
            encoding="utf-8",
        ) as handle:
            pages_js = handle.read()
        self.assertIn(".textContent", pages_js)
        self.assertIn("createTextNode", pages_js)
        self.assertNotIn(".innerHTML", pages_js)


if __name__ == "__main__":
    unittest.main()
