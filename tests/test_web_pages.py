# -*- coding: utf-8 -*-
"""Тесты HTML-страниц: доступ, оболочки, экранирование, отсутствие inline-кода."""
from __future__ import annotations

import dataclasses
import os
import re
import sys
import unittest

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

import fakes  # noqa: E402
from test_web_base import WebClientMixin  # noqa: E402

PROTECTED_PAGES = [
    "/summary",
    "/targets/1",
    "/targets/new",
    "/targets/1/edit",
    "/incidents",
    "/users",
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

    def test_protected_pages_without_session_return_401_html(self):
        for path in PROTECTED_PAGES:
            with self.subTest(path=path):
                response = self.request("GET", path)
                self.assertEqual(response.status, 401)
                self.assert_html_headers(response)
                self.assertIn("Требуется вход", response.text)
                self.assertIn('href="/login"', response.text)

    def test_viewer_admin_pages_return_403_and_reading_pages_200(self):
        viewer = self.viewer_session()
        for path in ("/targets/new", "/targets/1/edit", "/users"):
            response = self.request("GET", path, cookies=viewer["cookies"])
            self.assertEqual(response.status, 403, msg=path)
            self.assert_html_headers(response)
            self.assertIn("Недостаточно прав", response.text)
        for path in ("/summary", "/targets/1", "/incidents"):
            response = self.request("GET", path, cookies=viewer["cookies"])
            self.assertEqual(response.status, 200, msg=path)
            self.assert_html_headers(response)

    def test_admin_pages_redirect_or_render(self):
        admin = self.admin_session()
        redirect = self.request("GET", "/", cookies=admin["cookies"])
        self.assertEqual(redirect.status, 302)
        self.assertEqual(redirect.header("Location"), "/summary")
        for path in PROTECTED_PAGES:
            response = self.request("GET", path, cookies=admin["cookies"])
            self.assertEqual(response.status, 200, msg=path + " -> " + response.text[:200])
            self.assert_html_headers(response)

    def test_missing_target_and_unknown_paths_return_404_html(self):
        admin = self.admin_session()
        viewer = self.viewer_session()
        for session in (admin, viewer):
            missing = self.request("GET", "/targets/999", cookies=session["cookies"])
            self.assertEqual(missing.status, 404)
            self.assert_html_headers(missing)
            self.assertIn("Цель не найдена", missing.text)
            self.assertIn('href="/summary"', missing.text)
        for path in ("/targets/abc", "/targets/0", "/unknown/path"):
            response = self.request("GET", path, cookies=admin["cookies"])
            self.assertEqual(response.status, 404, msg=path)
            self.assert_html_headers(response)
            self.assertIn("Страница не найдена", response.text)

    def test_wrong_method_on_page_returns_405_html(self):
        admin = self.admin_session()
        response = self.request("POST", "/summary", cookies=admin["cookies"])
        self.assertEqual(response.status, 405)
        self.assert_html_headers(response)
        self.assertIn("Метод не поддерживается", response.text)
        self.assertEqual(response.header("Allow"), "GET")


class PagesContentTest(WebClientMixin, unittest.TestCase):
    def test_login_page_form_meta_csrf_and_cookie(self):
        response = self.request("GET", "/login")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.header("Content-Type"), "text/html; charset=utf-8")
        self.assertEqual(response.header("Cache-Control"), "no-store")
        self.assertEqual(response.header("Content-Security-Policy"), "default-src 'self'")
        html = response.text
        self.assertIn('<form id="login-form"', html)
        self.assertIn('id="username"', html)
        self.assertIn('id="password"', html)
        self.assertIn("Логин", html)
        self.assertIn("Пароль", html)
        self.assertIn("Войти", html)
        match = re.search(r'<meta name="csrf-token" content="([0-9a-f]{64})">', html)
        self.assertIsNotNone(match)
        token = match.group(1)
        cookie_header = response.headers_all("Set-Cookie")[0]
        self.assertTrue(cookie_header.startswith("monitor_csrf=" + token))
        self.assertIn("HttpOnly", cookie_header)
        self.assertIn("SameSite=Strict", cookie_header)
        self.assertIn("Path=/", cookie_header)
        self.assertIn('href="/static/style.css"', html)
        self.assertIn('src="/static/api.js"', html)
        self.assertIn('src="/static/pages.js"', html)

        again = self.request("GET", "/login", cookies={"monitor_csrf": token})
        self.assertEqual(again.status, 200)
        self.assertIn(f'content="{token}"', again.text)
        self.assertEqual(again.headers_all("Set-Cookie"), [])

        admin = self.admin_session()
        redirect = self.request("GET", "/login", cookies=admin["cookies"])
        self.assertEqual(redirect.status, 302)
        self.assertEqual(redirect.header("Location"), "/summary")

    def test_shell_pages_use_meta_csrf_and_scripts_without_target_data(self):
        admin = self.admin_session()
        for path in PROTECTED_PAGES:
            response = self.request("GET", path, cookies=admin["cookies"])
            self.assertEqual(response.status, 200, msg=path)
            html = response.text
            self.assertIn(
                f'<meta name="csrf-token" content="{admin["csrf"]}">', html, msg=path
            )
            self.assertIn('class="current-user"', html)
            self.assertIn(">admin<", html)
            self.assertIn('src="/static/api.js"', html)
            self.assertIn('src="/static/pages.js"', html)
            self.assertIn('href="/static/style.css"', html)
            self.assertNotIn("Демо-стенд", html, msg=path)
            self.assertNotIn("127.0.0.1:8081", html, msg=path)
            self.assertNotIn("Недоступный узел", html, msg=path)
            self.assertNotIn(admin["session"], html, msg=path)
        target_page = self.request("GET", "/targets/1", cookies=admin["cookies"]).text
        self.assertIn('src="/static/charts.js"', target_page)
        self.assertIn('data-target-id="1"', target_page)
        self.assertIn('data-page="target"', target_page)

    def test_page_states_texts_present_in_shells(self):
        admin = self.admin_session()
        summary = self.request("GET", "/summary", cookies=admin["cookies"]).text
        self.assertIn("Загрузка…", summary)
        self.assertIn("Недостаточно прав", summary)
        self.assertIn("Целей пока нет", summary)
        self.assertIn('id="state-error"', summary)
        self.assertIn('id="banner"', summary)
        incidents = self.request("GET", "/incidents", cookies=admin["cookies"]).text
        self.assertIn("Инцидентов не найдено", incidents)
        self.assertIn('id="filter-status"', incidents)
        self.assertIn('id="filter-from"', incidents)
        self.assertIn('id="filter-to"', incidents)
        users = self.request("GET", "/users", cookies=admin["cookies"]).text
        self.assertIn("Пользователей нет", users)
        target = self.request("GET", "/targets/1", cookies=admin["cookies"]).text
        self.assertIn("Прогонов пока нет", target)
        self.assertIn("Инцидентов нет", target)
        self.assertIn('id="chart-container"', target)

    def test_target_form_shell_fields(self):
        admin = self.admin_session()
        new_form = self.request("GET", "/targets/new", cookies=admin["cookies"])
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

        edit_form = self.request("GET", "/targets/1/edit", cookies=admin["cookies"])
        self.assertEqual(edit_form.status, 200)
        self.assertIn('data-mode="edit"', edit_form.text)
        self.assertIn('data-target-id="1"', edit_form.text)
        self.assertIn('href="/targets/1"', edit_form.text)

        missing_edit = self.request("GET", "/targets/999/edit", cookies=admin["cookies"])
        self.assertEqual(missing_edit.status, 404)
        self.assertIn("Цель не найдена", missing_edit.text)

    def test_admin_buttons_visible_only_for_admin_shells(self):
        admin = self.admin_session()
        viewer = self.viewer_session()
        admin_summary = self.request("GET", "/summary", cookies=admin["cookies"]).text
        self.assertIn("Добавить цель", admin_summary)
        self.assertIn('href="/targets/new"', admin_summary)
        self.assertIn('href="/users"', admin_summary)
        admin_target = self.request("GET", "/targets/1", cookies=admin["cookies"]).text
        for text in ("Изменить", "Отключить", "Удалить", "Экспорт CSV"):
            self.assertIn(text, admin_target, msg=text)

        viewer_summary = self.request("GET", "/summary", cookies=viewer["cookies"]).text
        self.assertNotIn("Добавить цель", viewer_summary)
        self.assertNotIn("/targets/new", viewer_summary)
        self.assertNotIn('href="/users"', viewer_summary)
        viewer_target = self.request("GET", "/targets/1", cookies=viewer["cookies"]).text
        for text in ("Изменить", "Отключить", "Удалить", "Экспорт CSV"):
            self.assertNotIn(text, viewer_target, msg=text)
        self.assertIn("Цель мониторинга", viewer_target)

    def test_username_is_html_escaped_in_shell(self):
        admin = self.admin_session()
        real_session = self.fake.get_session(admin["session"])
        bad_username = '<img src=x onerror=alert(1)>&"test"'
        bad_user = dataclasses.replace(real_session.user, username=bad_username)
        bad_session = dataclasses.replace(real_session, user=bad_user)
        original_get_session = self.fake.get_session

        def patched_get_session(token):
            if token == real_session.token:
                return bad_session
            return original_get_session(token)

        self.fake.get_session = patched_get_session
        response = self.request("GET", "/summary", cookies=admin["cookies"])
        self.assertEqual(response.status, 200)
        html = response.text
        self.assertNotIn("<img src=x", html)
        self.assertNotIn("<img", html)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;&amp;&quot;test&quot;", html)

    def test_pages_have_no_inline_code_or_external_urls(self):
        admin = self.admin_session()
        texts = [self.request("GET", "/login").text]
        texts.append(self.request("GET", "/summary").text)
        texts.append(self.request("GET", "/summary", cookies=admin["cookies"]).text)
        for path in PROTECTED_PAGES:
            texts.append(self.request("GET", path, cookies=admin["cookies"]).text)
        texts.append(self.request("GET", "/no-such-page").text)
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
        admin = self.admin_session()
        payload = '<script>alert("xss")</script>'
        created = self.auth_request(
            "POST",
            "/api/targets",
            admin,
            json_body={"name": payload, "address": "127.0.0.1"},
        )
        self.assertEqual(created.status, 201, created.text)
        listing = self.auth_request("GET", "/api/targets", admin)
        self.assertEqual(listing.status, 200)
        self.assertEqual(listing.json()["items"][-1]["name"], payload)
        summary = self.request("GET", "/summary", cookies=admin["cookies"])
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
