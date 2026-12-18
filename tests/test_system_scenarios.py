# -*- coding: utf-8 -*-
"""Системные тесты S-01…S-20: настоящая система на временной БД и свободных портах.

Каждый тест поднимает MonitorService, WebServer и demo\\target_app.py отдельным
процессом; база, журнал и временные файлы создаются в tempfile-каталоге и
удаляются после теста. Внешние адреса в интернет не используются.
"""
from __future__ import annotations

import csv
import io
import sqlite3
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import test_system_support as sup
from monitor.models import (
    NotificationsConfig,
    TargetInput,
    WebhookConfig,
)


class SystemScenariosTest(unittest.TestCase):
    maxDiff = None

    def harness(self, **kwargs):
        h = sup.SystemHarness(**kwargs)
        self.addCleanup(h.close)
        return h

    def started_harness_with_admin(self, **kwargs):
        h = self.harness(auto_start=False)
        h.create_admin()
        h.create_viewer()
        h.start()
        return h

    # ------------------------------------------------------------------
    # S-01 — цель доступна
    # ------------------------------------------------------------------
    def test_s01_available_target_up_and_db_records(self):
        h = self.harness()
        target = h.create_target()
        status = h.wait_for(
            lambda: (
                (lambda st: st if st.state == "UP" and st.last_run_at else None)(
                    h.service.get_status(target.id)
                )
            ),
            5.0,
            "цель должна перейти в состояние UP после первого успешного прогона",
        )
        self.assertEqual(status.state, "UP")
        self.assertTrue(status.last_run_success)
        runs = h.query(
            "SELECT id, success, started_at, duration_ms FROM runs WHERE target_id = ? ORDER BY id",
            (target.id,),
        )
        self.assertGreaterEqual(len(runs), 1)
        self.assertTrue(all(int(row["success"]) == 1 for row in runs))
        self.assertRegex(runs[0]["started_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        probes = h.query(
            "SELECT run_id, kind, status, response_time_ms FROM probe_results "
            "WHERE target_id = ? ORDER BY run_id, CASE kind WHEN 'tcp' THEN 1 WHEN 'http' THEN 2 ELSE 9 END",
            (target.id,),
        )
        self.assertEqual(len(probes), len(runs) * 2)
        for row in probes:
            self.assertEqual(row["status"], "success")
            self.assertGreaterEqual(float(row["response_time_ms"]), 0.0)
        kinds = [row["kind"] for row in probes[:2]]
        self.assertEqual(kinds, ["tcp", "http"])
        # Состояние цели в БД совпадает с состоянием через фасад.
        state = h.scalar("SELECT state FROM target_state WHERE target_id = ?", (target.id,))
        self.assertEqual(state, "UP")

    # ------------------------------------------------------------------
    # S-02 — стенд возвращает 503: инцидент не позднее N×I+T, причина записана
    # ------------------------------------------------------------------
    def test_s02_error_503_opens_incident_within_bound_and_reason(self):
        h = self.harness()
        target = h.create_target(interval_s=0.3, timeout_s=0.5, failure_threshold=3)
        h.wait_for(
            lambda: h.service.get_status(target.id).state == "UP",
            5.0,
            "исходное состояние UP перед переводом стенда в error",
        )
        bound = 3 * 0.3 + 0.5
        started = time.monotonic()
        h.stand.set_mode({"mode": "error", "error_code": 503})
        h.wait_for(
            lambda: h.service.get_status(target.id).state == "DOWN",
            bound + 0.4,
            "инцидент должен открыться после N=3 неудачных прогонов",
        )
        elapsed = time.monotonic() - started
        self.assertLessEqual(
            elapsed,
            bound,
            f"обнаружение отказа {elapsed:.3f} с превышает N×I+T={bound:.3f} с",
        )
        status = h.service.get_status(target.id)
        self.assertEqual(status.state, "DOWN")
        self.assertIsNotNone(status.open_incident_id)
        page = h.service.list_incidents(target_id=target.id, status="open")
        self.assertEqual(page.total, 1)
        incident = page.items[0]
        self.assertEqual(incident.reason_kind, "http")
        self.assertEqual(incident.reason_status, "http_error")
        self.assertIn("503", incident.reason_details)
        self.assertIsNone(incident.closed_at)
        failed = h.query(
            "SELECT id, failure_kind, failure_status FROM runs WHERE target_id = ? "
            "AND success = 0 ORDER BY id DESC LIMIT 3",
            (target.id,),
        )
        self.assertEqual(len(failed), 3)
        self.assertTrue(all(r["failure_kind"] == "http" for r in failed))
        self.assertTrue(all(r["failure_status"] == "http_error" for r in failed))
        latest_probe = h.query(
            "SELECT status, details FROM probe_results WHERE target_id = ? AND kind = 'http' "
            "ORDER BY id DESC LIMIT 1",
            (target.id,),
        )[0]
        self.assertEqual(latest_probe["status"], "http_error")
        self.assertIn("503", latest_probe["details"])

    # ------------------------------------------------------------------
    # S-03 — стенд восстанавливается: закрытие после M успешных, closed_at
    # ------------------------------------------------------------------
    def test_s03_recovery_closes_incident_after_m_successes_with_closed_at(self):
        h = self.harness()
        target = h.create_target(interval_s=0.4, timeout_s=0.5, failure_threshold=3, recovery_threshold=2)
        h.wait_for(
            lambda: h.service.get_status(target.id).state == "UP",
            5.0,
            "исходное состояние UP",
        )
        h.stand.set_mode({"mode": "error", "error_code": 503})
        h.wait_for(
            lambda: h.service.get_status(target.id).state == "DOWN",
            4.0,
            "инцидент должен открыться",
        )
        opened = h.service.list_incidents(target_id=target.id, status="open")
        self.assertEqual(opened.total, 1)
        incident_id = opened.items[0].id
        opened_at = opened.items[0].opened_at
        switched = time.monotonic()
        h.stand.set_mode({"mode": "normal"})
        deadline = time.monotonic() + 4.0
        saw_one_success_still_down = False
        while time.monotonic() < deadline:
            status = h.service.get_status(target.id)
            if status.state == "DOWN" and status.consecutive_successes == 1:
                saw_one_success_still_down = True
            if status.state == "UP":
                break
            time.sleep(0.01)
        final = h.service.get_status(target.id)
        self.assertEqual(final.state, "UP", "после M=2 успешных прогонов цель должна стать UP")
        self.assertLessEqual(time.monotonic() - switched, 4.0)
        self.assertTrue(
            saw_one_success_still_down,
            "после первого успешного прогона инцидент должен оставаться открытым",
        )
        page = h.service.list_incidents(target_id=target.id, status="all")
        self.assertEqual(page.total, 1)
        incident = page.items[0]
        self.assertEqual(incident.id, incident_id)
        self.assertIsNotNone(incident.closed_at)
        self.assertGreaterEqual(incident.closed_at, opened_at)
        self.assertIsNotNone(incident.duration_s)
        self.assertGreaterEqual(incident.duration_s, 0.0)
        successes = h.query(
            "SELECT started_at FROM runs WHERE target_id = ? AND success = 1 "
            "AND started_at >= ? ORDER BY started_at, id",
            (target.id, opened_at),
        )
        self.assertGreaterEqual(len(successes), 2)
        self.assertEqual(
            incident.closed_at,
            successes[1]["started_at"],
            "closed_at должен соответствовать второму успешному прогону (M=2)",
        )

    # ------------------------------------------------------------------
    # S-04 — стенд отвечает медленнее таймаута: timeout и недоступность
    # ------------------------------------------------------------------
    def test_s04_delay_beyond_timeout_gives_timeout_and_down(self):
        h = self.harness()
        h.stand.set_mode({"mode": "delay", "delay_ms": 800})
        target = h.create_target(
            checks=("http",),
            timeout_s=0.35,
            interval_s=0.3,
            failure_threshold=3,
            expected_substring="OK",
        )
        timeout_probe = h.wait_for(
            lambda: (
                h.query(
                    "SELECT run_id, status, response_time_ms, details FROM probe_results "
                    "WHERE target_id = ? AND kind = 'http' AND status = 'timeout' LIMIT 1",
                    (target.id,),
                )
                or None
            ),
            5.0,
            "HTTP-проверка при задержке 800 мс и таймауте 0.35 с должна дать timeout",
        )
        self.assertEqual(timeout_probe[0]["status"], "timeout")
        self.assertGreaterEqual(float(timeout_probe[0]["response_time_ms"]), 300.0)
        h.wait_for(
            lambda: h.service.get_status(target.id).state == "DOWN",
            6.0,
            "цель должна считаться недоступной (DOWN) после N=3 таймаутов",
        )
        incident = h.service.list_incidents(target_id=target.id, status="open").items[0]
        self.assertEqual(incident.reason_kind, "http")
        self.assertEqual(incident.reason_status, "timeout")
        failed = h.scalar(
            "SELECT COUNT(*) FROM runs WHERE target_id = ? AND success = 0", (target.id,)
        )
        self.assertGreaterEqual(int(failed), 3)

    # ------------------------------------------------------------------
    # S-05 — стенд остановлен: refused и инцидент
    # ------------------------------------------------------------------
    def test_s05_stopped_stand_gives_refused_and_incident(self):
        h = self.harness()
        # На этой машине TCP к закрытому loopback-порту отказывает ~через 2 с,
        # поэтому таймаут цели взят с запасом 3.0 с (см. заметки фазы 1).
        target = h.create_target(
            checks=("tcp",),
            timeout_s=3.0,
            interval_s=0.3,
            failure_threshold=3,
            expected_substring=None,
        )
        h.wait_for(
            lambda: h.service.get_status(target.id).state == "UP",
            6.0,
            "исходное состояние UP при работающем стенде",
        )
        h.stand.stop()
        refused = h.wait_for(
            lambda: (
                h.query(
                    "SELECT id, status, details FROM probe_results WHERE target_id = ? "
                    "AND kind = 'tcp' AND status = 'refused' LIMIT 1",
                    (target.id,),
                )
                or None
            ),
            15.0,
            "после остановки стенда TCP-проверка должна дать refused",
        )
        self.assertEqual(refused[0]["status"], "refused")
        h.wait_for(
            lambda: h.service.get_status(target.id).state == "DOWN",
            15.0,
            "после N=3 отказов refused должен открыться инцидент",
        )
        incident = h.service.list_incidents(target_id=target.id, status="open").items[0]
        self.assertEqual(incident.reason_kind, "tcp")
        self.assertEqual(incident.reason_status, "refused")
        failed = h.scalar(
            "SELECT COUNT(*) FROM runs WHERE target_id = ? AND success = 0", (target.id,)
        )
        self.assertGreaterEqual(int(failed), 3)

    # ------------------------------------------------------------------
    # S-06 — имя цели не разрешается: dns_error
    # ------------------------------------------------------------------
    def test_s06_unresolvable_name_gives_dns_error_and_incident(self):
        h = self.harness()
        target = h.create_target(
            name="Несуществующее имя S-06",
            address="nonexistent-s06.invalid",
            port=80,
            checks=("dns",),
            timeout_s=0.5,
            interval_s=0.25,
            failure_threshold=3,
            expected_substring=None,
        )
        probe = h.wait_for(
            lambda: (
                h.query(
                    "SELECT status, details FROM probe_results WHERE target_id = ? "
                    "AND kind = 'dns' ORDER BY id LIMIT 1",
                    (target.id,),
                )
                or None
            ),
            5.0,
            "DNS-проверка имени в зоне .invalid должна вернуть dns_error",
        )
        self.assertEqual(probe[0]["status"], "dns_error")
        h.wait_for(
            lambda: h.service.get_status(target.id).state == "DOWN",
            5.0,
            "после N=3 ошибок dns_error цель должна стать DOWN",
        )
        incident = h.service.list_incidents(target_id=target.id, status="open").items[0]
        self.assertEqual(incident.reason_kind, "dns")
        self.assertEqual(incident.reason_status, "dns_error")
        # Все DNS-проверки цели — dns_error (отсутствие успеха исключено).
        statuses = {
            row["status"]
            for row in h.query(
                "SELECT status FROM probe_results WHERE target_id = ? AND kind = 'dns'",
                (target.id,),
            )
        }
        self.assertEqual(statuses, {"dns_error"})

    # ------------------------------------------------------------------
    # S-07 — стенд чередует отказ и восстановление: серии короче N не открывают инцидент
    # ------------------------------------------------------------------
    def test_s07_alternating_short_failure_series_do_not_open_incident(self):
        h = self.harness()
        h.stand.set_mode(
            {
                "mode": "alternating",
                "alternating_fail_s": 0.6,
                "alternating_ok_s": 1.4,
            }
        )
        target = h.create_target(
            checks=("http",),
            timeout_s=0.3,
            interval_s=0.5,
            failure_threshold=3,
            recovery_threshold=2,
        )
        # Окно покрывает несколько циклов: отказ 2 прогона, норма 3 прогона.
        h.wait_for(
            lambda: int(
                h.scalar("SELECT COUNT(*) FROM runs WHERE target_id = ?", (target.id,)) or 0
            )
            >= 7,
            9.0,
            "за несколько циклов alternating должно выполниться не менее 7 прогонов",
        )
        h.service.set_target_enabled(target.id, False)
        time.sleep(0.45)
        rows = h.query(
            "SELECT success FROM runs WHERE target_id = ? ORDER BY id", (target.id,)
        )
        outcomes = [int(row["success"]) == 1 for row in rows]
        self.assertGreaterEqual(len(outcomes), 7)
        self.assertIn(False, outcomes, "в фазах отказа должны быть неуспешные прогоны")
        self.assertIn(True, outcomes, "в фазах нормы должны быть успешные прогоны")
        max_fail_streak = 0
        current = 0
        for ok in outcomes:
            if ok:
                current = 0
            else:
                current += 1
                max_fail_streak = max(max_fail_streak, current)
        self.assertLess(
            max_fail_streak,
            3,
            f"серия неудач не должна достигать N=3, наблюдалось {max_fail_streak}",
        )
        incidents_total = int(
            h.scalar("SELECT COUNT(*) FROM incidents WHERE target_id = ?", (target.id,)) or 0
        )
        self.assertEqual(incidents_total, 0, "инцидент не должен открываться")
        status = h.service.get_status(target.id)
        self.assertNotEqual(status.state, "DOWN")
        self.assertIsNone(status.open_incident_id)

    # ------------------------------------------------------------------
    # S-08 — перезапуск монитора при открытом инциденте
    # ------------------------------------------------------------------
    def test_s08_restart_keeps_single_open_incident(self):
        h = self.started_harness_with_admin()
        h.stand.set_mode({"mode": "error", "error_code": 503})
        target = h.create_target(interval_s=0.25, timeout_s=0.5, failure_threshold=3)
        h.wait_for(
            lambda: h.service.get_status(target.id).state == "DOWN",
            4.0,
            "инцидент должен открыться до перезапуска",
        )
        open_before = h.service.list_incidents(target_id=target.id, status="open")
        self.assertEqual(open_before.total, 1)
        incident_id = open_before.items[0].id
        session = h.login_session(sup.ADMIN_USERNAME, sup.ADMIN_PASSWORD)
        runs_before = int(
            h.scalar("SELECT COUNT(*) FROM runs WHERE target_id = ?", (target.id,)) or 0
        )
        # Остановить веб-сервер и сервис, проверить состояние БД, затем запустить заново.
        h.web.stop(timeout=3.0)
        h.web = None
        h.service.stop(timeout=3.0)
        self.assertFalse(h.service.running)
        state_row = h.query(
            "SELECT state, open_incident_id FROM target_state WHERE target_id = ?",
            (target.id,),
        )[0]
        self.assertEqual(state_row["state"], "DOWN")
        self.assertEqual(int(state_row["open_incident_id"]), incident_id)
        self.assertEqual(
            int(h.scalar("SELECT COUNT(*) FROM incidents WHERE target_id = ?", (target.id,)) or 0),
            1,
        )
        # Перезапуск монитора и веб-сервера с той же конфигурацией и БД.
        h.service = sup.MonitorService(h.cfg)
        h.start()
        h.wait_for(
            lambda: int(
                h.scalar("SELECT COUNT(*) FROM runs WHERE target_id = ?", (target.id,)) or 0
            )
            >= runs_before + 2,
            4.0,
            "после перезапуска должны выполняться новые прогоны",
        )
        incidents = h.service.list_incidents(target_id=target.id, status="all")
        self.assertEqual(incidents.total, 1, "второй инцидент не должен создаваться")
        incident = incidents.items[0]
        self.assertEqual(incident.id, incident_id)
        self.assertIsNone(incident.closed_at)
        status = h.service.get_status(target.id)
        self.assertEqual(status.state, "DOWN")
        self.assertEqual(status.open_incident_id, incident_id)
        open_count = int(
            h.scalar(
                "SELECT COUNT(*) FROM incidents WHERE target_id = ? AND closed_at IS NULL",
                (target.id,),
            )
            or 0
        )
        self.assertEqual(open_count, 1)
        # Веб-сервер после перезапуска обслуживает прежнюю сессию из БД.
        api = h.request("GET", "/api/targets", cookies=session["cookies"])
        self.assertEqual(api.status, 200, api.text)
        items = api.json()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], target.id)
        self.assertEqual(items[0]["state"], "DOWN")

    # ------------------------------------------------------------------
    # S-09 — вход с верными и неверными данными
    # ------------------------------------------------------------------
    def test_s09_login_valid_and_invalid_credentials(self):
        h = self.started_harness_with_admin()
        good = h.login_response(sup.ADMIN_USERNAME, sup.ADMIN_PASSWORD)
        self.assertEqual(good.status, 200, good.text)
        payload = good.json()
        self.assertEqual(payload["user"]["username"], sup.ADMIN_USERNAME)
        self.assertEqual(payload["user"]["role"], "admin")
        self.assertRegex(payload["csrf_token"], r"^[0-9a-f]{64}$")
        session_cookie = good.cookies().get("monitor_session")
        self.assertIsNotNone(session_cookie)
        self.assertGreaterEqual(len(session_cookie or ""), 43)
        self.assertNotIn(session_cookie, good.text)
        set_cookie = [v for v in good.headers_all("Set-Cookie") if v.startswith("monitor_session=")][0]
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Strict", set_cookie)
        self.assertIn("Path=/", set_cookie)
        cookies = {"monitor_session": session_cookie, "monitor_csrf": payload["csrf_token"]}
        current = h.request("GET", "/api/auth/session", cookies=cookies)
        self.assertEqual(current.status, 200, current.text)
        self.assertEqual(current.json()["user"]["username"], sup.ADMIN_USERNAME)
        self.assertEqual(current.json()["csrf_token"], payload["csrf_token"])

        wrong_password = h.login_response(sup.ADMIN_USERNAME, "wrong-password-123")
        self.assertEqual(wrong_password.status, 401)
        error = wrong_password.json()["error"]
        self.assertEqual(error["code"], "invalid_credentials")
        self.assertEqual(error["message"], "Неверный логин или пароль")
        self.assertNotIn("monitor_session", wrong_password.cookies())
        unknown_login = h.login_response("nosuchuser", "whatever-password")
        self.assertEqual(unknown_login.status, 401)
        self.assertEqual(unknown_login.json()["error"]["code"], "invalid_credentials")
        self.assertEqual(
            unknown_login.json()["error"]["message"], error["message"]
        )
        self.assertNotIn("monitor_session", unknown_login.cookies())

    # ------------------------------------------------------------------
    # S-10 — запрос API без входа: 401
    # ------------------------------------------------------------------
    def test_s10_api_without_session_returns_401(self):
        h = self.harness(auto_start=False)
        target = h.create_target(interval_s=5.0, timeout_s=0.5)
        h.create_admin()
        h.start()
        checks = [
            ("GET", "/api/targets", None),
            ("GET", f"/api/targets/{target.id}", None),
            ("GET", f"/api/targets/{target.id}/history", None),
            ("GET", f"/api/targets/{target.id}/availability", None),
            ("GET", f"/api/targets/{target.id}/chart", None),
            ("GET", f"/api/targets/{target.id}/history.csv", None),
            ("GET", "/api/incidents", None),
            ("GET", "/api/users", None),
            ("GET", "/api/auth/session", None),
            (
                "POST",
                "/api/targets",
                {
                    "name": "Без входа",
                    "address": "127.0.0.1",
                    "checks": ["http"],
                    "interval_s": 30,
                    "timeout_s": 5,
                },
            ),
            ("DELETE", f"/api/targets/{target.id}", None),
            ("POST", f"/api/targets/{target.id}/disable", None),
        ]
        for method, path, body in checks:
            with self.subTest(method=method, path=path):
                response = h.request(method, path, json_body=body)
                self.assertEqual(response.status, 401, response.text)
                self.assertEqual(
                    response.header("Content-Type"), "application/json; charset=utf-8"
                )
                payload = response.json()
                self.assertEqual(payload["error"]["code"], "authentication_required")
                self.assertTrue(payload["error"]["message"])
        # Защищённая HTML-страница без входа также даёт 401.
        page = h.request("GET", "/summary")
        self.assertEqual(page.status, 401)
        self.assertIn("Требуется вход", page.text)
        # Данные не изменились: цель по-прежнему одна и включена.
        self.assertEqual(len(h.service.list_targets()), 1)
        self.assertTrue(h.service.get_target(target.id).enabled)

    # ------------------------------------------------------------------
    # S-11 — изменяющий запрос без CSRF-токена: 403, данные не изменены
    # ------------------------------------------------------------------
    def test_s11_mutating_request_without_csrf_forbidden_and_no_changes(self):
        h = self.started_harness_with_admin()
        admin = h.login_session(sup.ADMIN_USERNAME, sup.ADMIN_PASSWORD)
        body = {
            "name": "Цель для CSRF",
            "address": f"http://127.0.0.1:{h.stand.port}/health",
            "port": h.stand.port,
            "checks": ["http"],
            "interval_s": 0.5,
            "timeout_s": 0.5,
            "failure_threshold": 3,
            "recovery_threshold": 2,
            "expected_substring": "OK",
        }
        created = h.auth_request(admin, "POST", "/api/targets", json_body=body)
        self.assertEqual(created.status, 201, created.text)
        target_id = created.json()["id"]

        # POST без заголовка X-CSRF-Token.
        no_csrf_body = dict(body, name="Цель без CSRF")
        denied_create = h.auth_request(
            admin, "POST", "/api/targets", json_body=no_csrf_body, include_csrf=False
        )
        self.assertEqual(denied_create.status, 403, denied_create.text)
        self.assertEqual(denied_create.json()["error"]["code"], "csrf_failed")
        self.assertEqual(
            int(h.scalar("SELECT COUNT(*) FROM targets") or 0), 1,
            "цель без CSRF не должна создаваться",
        )

        # PUT с неверным токеном: имя не меняется.
        wrong_token = h.auth_request(
            admin,
            "PUT",
            f"/api/targets/{target_id}",
            json_body=dict(body, name="Изменено неверным токеном"),
            headers={"X-CSRF-Token": "0" * 64},
            include_csrf=False,
        )
        self.assertEqual(wrong_token.status, 403)
        self.assertEqual(wrong_token.json()["error"]["code"], "csrf_failed")
        self.assertEqual(
            h.scalar("SELECT name FROM targets WHERE id = ?", (target_id,)),
            "Цель для CSRF",
        )

        # PUT/DELETE/disable без токена: данные и включённость не меняются.
        for method, path, payload in [
            ("PUT", f"/api/targets/{target_id}", dict(body, name="Изменено без CSRF")),
            ("POST", f"/api/targets/{target_id}/disable", None),
            ("DELETE", f"/api/targets/{target_id}", None),
        ]:
            with self.subTest(method=method, path=path):
                response = h.auth_request(
                    admin, method, path, json_body=payload, include_csrf=False
                )
                self.assertEqual(response.status, 403, response.text)
                self.assertEqual(response.json()["error"]["code"], "csrf_failed")
        row = h.query(
            "SELECT id, name, enabled FROM targets WHERE id = ?", (target_id,)
        )
        self.assertEqual(len(row), 1, "цель не должна быть удалена без CSRF")
        self.assertEqual(row[0]["name"], "Цель для CSRF")
        self.assertEqual(int(row[0]["enabled"]), 1)
        self.assertEqual(int(h.scalar("SELECT COUNT(*) FROM targets") or 0), 1)

    # ------------------------------------------------------------------
    # S-12 — XSS-строка в имени цели: хранится буквально, в HTML не исполняется
    # ------------------------------------------------------------------
    def test_s12_xss_name_stored_literally_and_not_embedded_in_html(self):
        h = self.started_harness_with_admin()
        admin = h.login_session(sup.ADMIN_USERNAME, sup.ADMIN_PASSWORD)
        payload_name = '<script>alert("xss")</script>'
        body = {
            "name": payload_name,
            "address": f"http://127.0.0.1:{h.stand.port}/health",
            "port": h.stand.port,
            "checks": ["http"],
            "interval_s": 5.0,
            "timeout_s": 0.5,
            "failure_threshold": 3,
            "recovery_threshold": 2,
            "expected_substring": "OK",
        }
        created = h.auth_request(admin, "POST", "/api/targets", json_body=body)
        self.assertEqual(created.status, 201, created.text)
        target_id = created.json()["id"]
        self.assertEqual(created.json()["name"], payload_name)
        self.assertEqual(
            h.scalar("SELECT name FROM targets WHERE id = ?", (target_id,)),
            payload_name,
            "имя цели должно храниться в БД буквально",
        )
        fetched = h.auth_request(admin, "GET", f"/api/targets/{target_id}")
        self.assertEqual(fetched.status, 200)
        self.assertEqual(fetched.json()["name"], payload_name)
        listing = h.auth_request(admin, "GET", "/api/targets")
        self.assertEqual(listing.status, 200)
        self.assertEqual(listing.json()["items"][0]["name"], payload_name)

        for path in ("/summary", f"/targets/{target_id}", f"/targets/{target_id}/edit"):
            with self.subTest(path=path):
                page = h.request("GET", path, cookies=admin["cookies"])
                self.assertEqual(page.status, 200, page.text)
                html = page.text
                self.assertNotIn("<script>alert", html)
                self.assertNotIn('alert("xss")', html)
                self.assertNotIn("alert(", html)
                self.assertEqual(
                    page.header("Content-Security-Policy"), "default-src 'self'"
                )
                self.assertEqual(
                    page.header("Content-Type"), "text/html; charset=utf-8"
                )
        pages_js = (
            sup.ROOT / "monitor" / "web" / "static" / "pages.js"
        ).read_text(encoding="utf-8")
        self.assertIn(".textContent", pages_js)
        self.assertIn("createTextNode", pages_js)
        self.assertNotIn(".innerHTML", pages_js)

    # ------------------------------------------------------------------
    # S-13 — SQL-строка в поле формы: хранится буквально, БД не повреждена
    # ------------------------------------------------------------------
    def test_s13_sql_injection_string_stored_literally_and_db_intact(self):
        h = self.started_harness_with_admin()
        admin = h.login_session(sup.ADMIN_USERNAME, sup.ADMIN_PASSWORD)
        payload_name = "Robert'); DROP TABLE targets;--"
        payload_sub = "'; DELETE FROM users; --"
        body = {
            "name": payload_name,
            "address": f"http://127.0.0.1:{h.stand.port}/health",
            "port": h.stand.port,
            "checks": ["http"],
            "interval_s": 5.0,
            "timeout_s": 0.5,
            "failure_threshold": 3,
            "recovery_threshold": 2,
            "expected_substring": payload_sub,
        }
        created = h.auth_request(admin, "POST", "/api/targets", json_body=body)
        self.assertEqual(created.status, 201, created.text)
        target_id = created.json()["id"]
        self.assertEqual(created.json()["name"], payload_name)
        row = h.query(
            "SELECT name, expected_substring FROM targets WHERE id = ?", (target_id,)
        )
        self.assertEqual(len(row), 1)
        self.assertEqual(row[0]["name"], payload_name)
        self.assertEqual(row[0]["expected_substring"], payload_sub)
        tables = {
            r["name"]
            for r in h.query("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        for required in (
            "targets",
            "target_state",
            "runs",
            "probe_results",
            "hourly_summaries",
            "monitor_intervals",
            "incidents",
            "events",
            "users",
            "sessions",
        ):
            self.assertIn(required, tables, f"таблица {required} должна существовать")
        self.assertEqual(h.scalar("PRAGMA integrity_check"), "ok")
        self.assertEqual(
            int(h.scalar("SELECT COUNT(*) FROM users WHERE role = 'admin'") or 0), 1
        )
        # SQL-подобный логин не обходит аутентификацию.
        bad_login = h.login_response("admin' OR '1'='1", "any-password")
        self.assertEqual(bad_login.status, 401, bad_login.text)
        self.assertEqual(bad_login.json()["error"]["code"], "invalid_credentials")
        self.assertNotIn("monitor_session", bad_login.cookies())
        self.assertEqual(h.scalar("PRAGMA integrity_check"), "ok")
        listing = h.auth_request(admin, "GET", "/api/targets")
        self.assertEqual(listing.status, 200)
        self.assertEqual(listing.json()["items"][0]["name"], payload_name)
        self.assertEqual(int(h.scalar("SELECT COUNT(*) FROM targets") or 0), 1)

    # ------------------------------------------------------------------
    # S-14 — ошибки ввода: 400 validation_error с указанием поля
    # ------------------------------------------------------------------
    def test_s14_validation_errors_return_400_with_field(self):
        h = self.started_harness_with_admin()
        admin = h.login_session(sup.ADMIN_USERNAME, sup.ADMIN_PASSWORD)
        base = {
            "name": "Корректная цель",
            "address": f"http://127.0.0.1:{h.stand.port}/health",
            "port": h.stand.port,
            "checks": ["http"],
            "interval_s": 0.5,
            "timeout_s": 0.5,
            "failure_threshold": 3,
            "recovery_threshold": 2,
            "expected_substring": "OK",
        }
        cases = [
            ("отрицательный интервал", "interval_s", -1, "Ниже минимального"),
            ("неизвестный вид проверки", "checks", ["bogus"], "Неизвестный вид"),
            ("пустое имя", "name", "", "Пустое имя"),
            ("имя из пробелов", "name", "   ", "Пробелы в имени"),
            ("пустой набор проверок", "checks", [], "Пустой список"),
            ("порт вне диапазона", "port", 70000, "Неверный порт"),
            ("нулевой таймаут", "timeout_s", 0, "Нулевой таймаут"),
            ("порог N меньше 1", "failure_threshold", 0, "Неверный порог N"),
            ("порог M меньше 1", "recovery_threshold", 0, "Неверный порог M"),
        ]
        for label, field, value, name in cases:
            with self.subTest(label=label):
                body = dict(base, name=name)
                body[field] = value
                response = h.auth_request(admin, "POST", "/api/targets", json_body=body)
                self.assertEqual(response.status, 400, response.text)
                payload = response.json()
                self.assertEqual(payload["error"]["code"], "validation_error")
                self.assertEqual(
                    payload["error"].get("field"), field,
                    f"ожидалось field={field}: {payload}",
                )
                self.assertTrue(payload["error"]["message"])
                self.assertRegex(
                    payload["error"]["message"], r"[А-Яа-яЁё]",
                    "сообщение об ошибке должно быть на русском",
                )
        created = int(h.scalar("SELECT COUNT(*) FROM targets") or 0)
        self.assertEqual(created, 0, "при ошибках валидации цели не создаются")

    # ------------------------------------------------------------------
    # S-15 — экспорт истории в CSV: число строк = числу прогонов, заголовок верный
    # ------------------------------------------------------------------
    def test_s15_csv_export_row_count_and_header(self):
        h = self.started_harness_with_admin()
        target = h.create_target(
            interval_s=0.25,
            timeout_s=0.5,
            checks=("tcp", "http"),
            failure_threshold=3,
        )
        h.wait_for(
            lambda: int(
                h.scalar("SELECT COUNT(*) FROM runs WHERE target_id = ?", (target.id,)) or 0
            )
            >= 3,
            4.0,
            "нужно не менее 3 прогонов перед экспортом",
        )
        h.service.set_target_enabled(target.id, False)
        time.sleep(0.8)
        runs_db = h.query(
            "SELECT id, target_id, started_at, duration_ms, success FROM runs "
            "WHERE target_id = ? ORDER BY started_at, id",
            (target.id,),
        )
        count1 = len(runs_db)
        time.sleep(0.15)
        count2 = int(
            h.scalar("SELECT COUNT(*) FROM runs WHERE target_id = ?", (target.id,)) or 0
        )
        self.assertEqual(count1, count2)
        self.assertGreaterEqual(count1, 3)
        admin = h.login_session(sup.ADMIN_USERNAME, sup.ADMIN_PASSWORD)
        now = datetime.now(timezone.utc)
        from_s = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        to_s = (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        response = h.auth_request(
            admin,
            "GET",
            f"/api/targets/{target.id}/history.csv?from={from_s}&to={to_s}",
        )
        self.assertEqual(response.status, 200, response.text)
        self.assertEqual(response.header("Content-Type"), "text/csv; charset=utf-8")
        self.assertEqual(
            response.header("Content-Disposition"),
            f'attachment; filename="target_{target.id}_history.csv"',
        )
        self.assertEqual(response.header("Cache-Control"), "no-store")
        self.assertFalse(response.body.startswith(b"\xef\xbb\xbf"), "CSV без BOM")
        text = response.body.decode("utf-8")
        rows = list(csv.reader(io.StringIO(text)))
        expected_header = [
            "run_id",
            "target_id",
            "started_at",
            "duration_ms",
            "success",
            "failure_kind",
            "failure_status",
            "dns_status",
            "icmp_status",
            "tcp_status",
            "http_status",
        ]
        self.assertEqual(rows[0], expected_header)
        data_rows = rows[1:]
        self.assertEqual(len(data_rows), count1, "число строк данных = числу прогонов")
        self.assertEqual([int(r[0]) for r in data_rows], [int(r["id"]) for r in runs_db])
        for row, db_row in zip(data_rows, runs_db):
            self.assertEqual(len(row), len(expected_header))
            self.assertEqual(int(row[1]), target.id)
            self.assertEqual(row[2], db_row["started_at"])
            self.assertEqual(row[4], "1" if int(db_row["success"]) == 1 else "0")
            self.assertEqual(row[7], "")
            self.assertEqual(row[8], "")
            self.assertEqual(row[9], "success")
            self.assertEqual(row[10], "success")
        history = h.auth_request(
            admin,
            "GET",
            f"/api/targets/{target.id}/history?from={from_s}&to={to_s}&limit=1000",
        )
        self.assertEqual(history.status, 200)
        self.assertEqual(int(history.json()["total"]), count1)

    # ------------------------------------------------------------------
    # S-16 — очистка устаревших данных и построение часовых сводок
    # ------------------------------------------------------------------
    def test_s16_maintenance_deletes_old_runs_and_builds_hourly_summaries(self):
        h = self.started_harness_with_admin()
        target = h.create_target(
            name="Цель S-16", enabled=False, interval_s=5.0, timeout_s=0.5
        )
        time.sleep(0.2)  # дать начальному обслуживанию при старте завершиться
        now = datetime.now(timezone.utc)
        old_dt = (now - timedelta(days=31)).replace(minute=0, second=0, microsecond=0)
        recent_dt = (now - timedelta(hours=2)).replace(minute=0, second=0, microsecond=0)
        old_iso = old_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        old_hour = old_dt.strftime("%Y-%m-%dT%H:00:00Z")
        recent_iso = recent_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        recent_hour = recent_dt.strftime("%Y-%m-%dT%H:00:00Z")
        self.assertLess(old_dt, now - timedelta(days=30))
        self.assertGreater(recent_dt, now - timedelta(days=30))
        conn = sqlite3.connect(str(h.db_path), timeout=5.0)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            cur = conn.execute(
                "INSERT INTO runs (target_id, started_at, duration_ms, success, status) "
                "VALUES (?, ?, ?, 1, 'success')",
                (target.id, old_iso, 10.0),
            )
            old_run_id = int(cur.lastrowid)
            conn.executemany(
                "INSERT INTO probe_results (run_id, target_id, kind, checked_at, status, "
                "response_time_ms, details, meta_json) VALUES (?, ?, ?, ?, 'success', ?, '', '{}')",
                [
                    (old_run_id, target.id, "tcp", old_iso, 5.0),
                    (old_run_id, target.id, "http", old_iso, 12.0),
                ],
            )
            cur = conn.execute(
                "INSERT INTO runs (target_id, started_at, duration_ms, success, status, "
                "failure_kind, failure_status) VALUES (?, ?, ?, 0, 'failed', 'http', 'http_error')",
                (target.id, recent_iso, 20.0),
            )
            recent_run_id = int(cur.lastrowid)
            conn.executemany(
                "INSERT INTO probe_results (run_id, target_id, kind, checked_at, status, "
                "response_time_ms, details, meta_json) VALUES (?, ?, ?, ?, ?, ?, ?, '{}')",
                [
                    (recent_run_id, target.id, "tcp", recent_iso, "success", 4.0, "TCP OK"),
                    (recent_run_id, target.id, "http", recent_iso, "http_error", 8.0, "HTTP 500"),
                ],
            )
            conn.commit()
        finally:
            conn.close()

        h.service.run_maintenance()

        self.assertEqual(
            int(h.scalar("SELECT COUNT(*) FROM runs WHERE id = ?", (old_run_id,)) or 0),
            0,
            "устаревший прогон старше 30 суток должен быть удалён",
        )
        self.assertEqual(
            int(
                h.scalar(
                    "SELECT COUNT(*) FROM probe_results WHERE target_id = ? AND checked_at = ?",
                    (target.id, old_iso),
                )
                or 0
            ),
            0,
            "результаты проверок устаревшего прогона удаляются каскадно",
        )
        self.assertEqual(
            int(h.scalar("SELECT COUNT(*) FROM runs WHERE id = ?", (recent_run_id,)) or 0),
            1,
            "свежий прогон должен сохраниться",
        )
        self.assertEqual(
            int(
                h.scalar(
                    "SELECT COUNT(*) FROM probe_results WHERE run_id = ?", (recent_run_id,)
                )
                or 0
            ),
            2,
        )

        summaries = {
            (row["kind"], row["bucket_start"]): row
            for row in h.query(
                "SELECT * FROM hourly_summaries WHERE target_id = ?", (target.id,)
            )
        }
        old_run = summaries[("run", old_hour)]
        self.assertEqual(int(old_run["total_count"]), 1)
        self.assertEqual(int(old_run["failure_count"]), 0)
        self.assertAlmostEqual(float(old_run["rtt_min_ms"]), 10.0, places=3)
        self.assertAlmostEqual(float(old_run["rtt_avg_ms"]), 10.0, places=3)
        self.assertAlmostEqual(float(old_run["rtt_max_ms"]), 10.0, places=3)
        self.assertAlmostEqual(float(old_run["rtt_p95_ms"]), 10.0, places=3)
        old_tcp = summaries[("tcp", old_hour)]
        self.assertEqual(int(old_tcp["total_count"]), 1)
        self.assertAlmostEqual(float(old_tcp["rtt_avg_ms"]), 5.0, places=3)
        old_http = summaries[("http", old_hour)]
        self.assertEqual(int(old_http["total_count"]), 1)
        self.assertAlmostEqual(float(old_http["rtt_avg_ms"]), 12.0, places=3)

        recent_run = summaries[("run", recent_hour)]
        self.assertEqual(int(recent_run["total_count"]), 1)
        self.assertEqual(int(recent_run["failure_count"]), 1)
        self.assertIsNone(recent_run["rtt_avg_ms"])
        recent_tcp = summaries[("tcp", recent_hour)]
        self.assertEqual(int(recent_tcp["total_count"]), 1)
        self.assertEqual(int(recent_tcp["failure_count"]), 0)
        self.assertAlmostEqual(float(recent_tcp["rtt_avg_ms"]), 4.0, places=3)
        recent_http = summaries[("http", recent_hour)]
        self.assertEqual(int(recent_http["total_count"]), 1)
        self.assertEqual(int(recent_http["failure_count"]), 1)
        self.assertIsNone(recent_http["rtt_avg_ms"])

        cleanup_events = h.query(
            "SELECT details_json FROM events WHERE event_type = 'maintenance_cleanup' "
            "ORDER BY id DESC LIMIT 1"
        )
        self.assertGreaterEqual(len(cleanup_events), 1)
        self.assertIn("runs_deleted", cleanup_events[0]["details_json"])
        self.assertEqual(h.scalar("PRAGMA integrity_check"), "ok")
        # Сервис продолжает работать после обслуживания.
        page = h.request("GET", "/login")
        self.assertEqual(page.status, 200)

    # ------------------------------------------------------------------
    # S-17 — webhook при открытии и закрытии инцидента
    # ------------------------------------------------------------------
    def test_s17_webhook_receives_open_and_close_notifications(self):
        receiver = sup.WebhookReceiver().start()
        self.addCleanup(receiver.stop)
        notifications = NotificationsConfig(
            webhook=WebhookConfig(
                enabled=True,
                url=f"http://127.0.0.1:{receiver.port}/hook",
                timeout_s=1.0,
                retries=1,
                backoff_s=0.0,
            )
        )
        h = self.harness(notifications=notifications)
        target = h.create_target(interval_s=0.3, timeout_s=0.5, failure_threshold=3)
        h.wait_for(
            lambda: h.service.get_status(target.id).state == "UP",
            5.0,
            "исходное состояние UP",
        )
        h.stand.set_mode({"mode": "error", "error_code": 503})
        h.wait_for(
            lambda: h.service.get_status(target.id).state == "DOWN",
            4.0,
            "инцидент должен открыться",
        )
        h.wait_for(
            lambda: len(receiver.snapshot()) >= 1,
            4.0,
            "webhook должен получить сообщение об открытии инцидента",
        )
        h.stand.set_mode({"mode": "normal"})
        h.wait_for(
            lambda: h.service.get_status(target.id).state == "UP",
            5.0,
            "цель должна восстановиться",
        )
        h.wait_for(
            lambda: len(receiver.snapshot()) >= 2,
            4.0,
            "webhook должен получить сообщение о закрытии инцидента",
        )
        time.sleep(0.4)
        events = receiver.snapshot()
        self.assertEqual(len(events), 2, "ровно одно сообщение на каждое событие")
        opened_event, closed_event = events
        self.assertEqual(opened_event.get("event"), "incident_opened")
        self.assertEqual(closed_event.get("event"), "incident_closed")
        for event in events:
            self.assertEqual(event["target"]["id"], target.id)
            self.assertEqual(event["target"]["name"], target.name)
            self.assertIn("incident", event)
            self.assertIn("timestamp", event)
        self.assertIsNone(opened_event["incident"]["closed_at"])
        self.assertIsNotNone(closed_event["incident"]["closed_at"])
        self.assertEqual(
            opened_event["incident"]["id"], closed_event["incident"]["id"]
        )
        self.assertEqual(opened_event["incident"]["reason_kind"], "http")
        self.assertEqual(opened_event["incident"]["reason_status"], "http_error")
        requests = receiver.requests
        self.assertEqual(len(requests), 2)
        for req in requests:
            self.assertEqual(req["path"], "/hook")
            self.assertEqual(req["content_type"], "application/json; charset=utf-8")
        db_events = h.query(
            "SELECT event_type FROM events WHERE event_type IN "
            "('incident_opened', 'incident_closed') ORDER BY id"
        )
        self.assertEqual(
            [row["event_type"] for row in db_events],
            ["incident_opened", "incident_closed"],
        )
        incident = h.service.list_incidents(target_id=target.id, status="all").items[0]
        self.assertEqual(incident.id, opened_event["incident"]["id"])
        self.assertIsNotNone(incident.closed_at)

    # ------------------------------------------------------------------
    # S-18 — наложение проверок одной цели: overlaps_total == 0
    # ------------------------------------------------------------------
    def test_s18_no_overlapping_runs_for_single_target(self):
        h = self.harness()
        target = h.create_target(
            interval_s=0.3,
            timeout_s=0.5,
            checks=("tcp", "http"),
            failure_threshold=3,
        )
        h.wait_for(
            lambda: int(
                h.scalar("SELECT COUNT(*) FROM runs WHERE target_id = ?", (target.id,)) or 0
            )
            >= 5,
            5.0,
            "за 1.5 с при интервале 0.3 с должно выполниться не менее 5 прогонов",
        )
        h.service.set_target_enabled(target.id, False)
        time.sleep(0.3)
        self.assertEqual(
            h.service.overlaps_total, 0,
            "счётчик наложений прогонов одной цели должен быть равен нулю",
        )
        runs = h.query(
            "SELECT success, duration_ms FROM runs WHERE target_id = ? ORDER BY id",
            (target.id,),
        )
        self.assertGreaterEqual(len(runs), 5)
        self.assertTrue(all(int(r["success"]) == 1 for r in runs))
        self.assertLess(
            max(float(r["duration_ms"]) for r in runs), 300.0,
            "быстрый прогон должен укладываться в интервал",
        )
        # После остановки сервиса снимок счётчика также нулевой.
        h.web.stop(timeout=3.0)
        h.web = None
        h.service.stop(timeout=3.0)
        self.assertEqual(h.service.overlaps_total, 0)

    # ------------------------------------------------------------------
    # S-19 — 50 целей одновременно: выполнено столько прогонов, сколько запланировано
    # ------------------------------------------------------------------
    def test_s19_fifty_targets_execute_all_planned_runs(self):
        clock = sup.RecordingClock()
        h = self.harness(auto_start=False, clock=clock)
        interval = 0.5
        window = 3.25  # слоты 0, 0.5, …, 3.0 → 7 прогонов на цель; следующий слот 3.5 вне окна
        planned_per_target = int(window // interval) + 1
        self.assertEqual(planned_per_target, 7)
        address = f"http://127.0.0.1:{h.stand.port}/health"
        for index in range(50):
            # DNS-проверка IP-литерала 127.0.0.1 из адреса локального стенда
            # выполняется без сетевого обмена и не зависит от длины очереди
            # стенда; проверяется расписание, параллельность и запись 50 целей.
            h.service.create_target(
                TargetInput(
                    name=f"Цель {index + 1:02d}",
                    address=address,
                    port=h.stand.port,
                    checks=("dns",),
                    interval_s=interval,
                    timeout_s=0.5,
                    failure_threshold=3,
                    recovery_threshold=2,
                    expected_substring=None,
                    enabled=True,
                )
            )
        self.assertEqual(len(h.service.list_targets()), 50)
        h.start()
        anchor = clock.first_monotonic
        if anchor is None:
            anchor = time.monotonic()
        stop_at = anchor + window
        remaining = stop_at - time.monotonic()
        if remaining > 0:
            time.sleep(remaining)
        h.web.stop(timeout=3.0)
        h.web = None
        h.service.stop(timeout=3.0)
        rows = h.query(
            "SELECT target_id, COUNT(*) AS cnt, SUM(success) AS successes "
            "FROM runs GROUP BY target_id ORDER BY target_id"
        )
        executed_total = sum(int(r["cnt"]) for r in rows)
        planned_total = 50 * planned_per_target
        per_target = {int(r["target_id"]): int(r["cnt"]) for r in rows}
        self.assertEqual(len(per_target), 50, "прогоны должны быть у всех 50 целей")
        self.assertEqual(
            executed_total,
            planned_total,
            f"выполнено {executed_total} прогонов вместо запланированных "
            f"{planned_total} (по целям: {sorted(per_target.values())})",
        )
        for tid, cnt in per_target.items():
            self.assertEqual(
                cnt, planned_per_target,
                f"цель {tid}: выполнено {cnt} прогонов вместо {planned_per_target}",
            )
        self.assertTrue(
            all(int(r["successes"]) == int(r["cnt"]) for r in rows),
            "все прогоны DNS-проверки IP-литерала должны быть успешными",
        )
        self.assertEqual(h.service.overlaps_total, 0)

    # ------------------------------------------------------------------
    # S-20 — остановка системы не позднее 5 с, порты освобождаются
    # ------------------------------------------------------------------
    def test_s20_stop_within_five_seconds_and_ports_released(self):
        h = self.harness()
        target = h.create_target(interval_s=0.3, timeout_s=0.5)
        h.wait_for(
            lambda: h.service.get_status(target.id).state == "UP",
            5.0,
            "цель должна выполнить прогон до остановки",
        )
        web_port = h.web.port
        target_port = h.stand.port
        control_port = h.stand.control_port
        # Остановка веб-сервера.
        t0 = time.monotonic()
        h.web.stop(timeout=5.0)
        web_stop_s = time.monotonic() - t0
        self.assertLessEqual(web_stop_s, 5.0)
        h.web = None
        sup.assert_port_free(self, web_port)
        # Остановка ядра.
        t1 = time.monotonic()
        h.service.stop(timeout=5.0, reason="signal")
        service_stop_s = time.monotonic() - t1
        self.assertLessEqual(service_stop_s, 5.0)
        self.assertFalse(h.service.running)
        interval = h.query(
            "SELECT started_at, ended_at, stop_reason FROM monitor_intervals "
            "ORDER BY id DESC LIMIT 1"
        )[0]
        self.assertIsNotNone(interval["ended_at"])
        self.assertEqual(interval["stop_reason"], "signal")
        self.assertEqual(h.scalar("PRAGMA integrity_check"), "ok")
        self.assertFalse(h.service.running)
        # Потоки ядра и веб-сервера должны завершиться.
        h.wait_for(
            lambda: not [
                t.name
                for t in threading.enumerate()
                if t.is_alive()
                and t.name in {
                    "monitor-scheduler",
                    "monitor-db-writer",
                    "monitor-notifier",
                    "monitor-maintenance",
                    "monitor-web",
                }
            ],
            2.0,
            "потоки сервиса и веб-сервера должны завершиться после stop()",
        )
        # Остановка демонстрационного стенда и освобождение его портов.
        t2 = time.monotonic()
        h.stand.stop()
        stand_stop_s = time.monotonic() - t2
        self.assertLessEqual(stand_stop_s, 5.0)
        sup.assert_port_free(self, target_port)
        sup.assert_port_free(self, control_port)


if __name__ == "__main__":
    unittest.main()
