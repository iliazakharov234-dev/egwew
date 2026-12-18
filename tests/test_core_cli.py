# -*- coding: utf-8 -*-
"""Тесты командной строки python -m monitor (без реального веб-сервера)."""
from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from monitor.__main__ import main
from monitor.config import config_to_dict, default_config
from monitor.models import TargetInput
from monitor.service import MonitorService
from test_core_support import (
    open_db,
    close_logging_handlers,
    free_port,
    make_config,
    make_probe,
    make_run,
)


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.cfg = make_config(self._tmp.name)
        self.cfg_path = self.tmp_path / "config.json"
        self.cfg_path.write_text(
            json.dumps(config_to_dict(self.cfg), ensure_ascii=False), encoding="utf-8"
        )

    def tearDown(self) -> None:
        close_logging_handlers()
        try:
            self._tmp.cleanup()
        except PermissionError:
            pass

    def _run(self, argv: list[str]) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_version_and_help(self) -> None:
        code, out, err = self._run(["--version"])
        self.assertEqual(code, 0)
        self.assertIn("monitor", out)
        code2, out2, err2 = self._run(["--help"])
        self.assertEqual(code2, 0)
        for word in ("once", "run", "demo", "quickstart"):
            self.assertIn(word, out2)
        self.assertNotIn("init", out2)
        self.assertNotIn("admin", out2)

    def test_missing_command_and_bad_config_exit_2(self) -> None:
        code, out, err = self._run([])
        self.assertEqual(code, 2)
        code2, out2, err2 = self._run(
            ["--config", str(self.tmp_path / "missing.json"), "once"]
        )
        self.assertEqual(code2, 2)
        self.assertIn("Ошибка конфигурации", err2)
        bad = self.tmp_path / "bad.json"
        bad.write_text('{"server": {"port": 70000}}', encoding="utf-8")
        code3, out3, err3 = self._run(["--config", str(bad), "once"])
        self.assertEqual(code3, 2)
        self.assertIn("server.port", err3)

    def test_once_command_prints_table_and_saves_run(self) -> None:
        cfg = self.cfg
        service = MonitorService(cfg)
        service.create_target(
            TargetInput(
                name="Closed port",
                address="127.0.0.1",
                port=free_port(),
                checks=("tcp",),
                interval_s=30.0,
                timeout_s=0.2,
                failure_threshold=3,
                recovery_threshold=2,
            )
        )
        from monitor.models import format_utc

        def fake_run(target, clock):
            return make_run(
                target_id=target.id,
                success=False,
                started_at=format_utc(clock.now()),
                duration_ms=3.0,
                results=(
                    make_probe(
                        target.id,
                        "tcp",
                        "refused",
                        format_utc(clock.now()),
                        3.0,
                        "refused",
                    ),
                ),
                failure_kind="tcp",
                failure_status="refused",
            )

        with mock.patch("monitor.probes.run_run", side_effect=fake_run):
            code, out, err = self._run(["--config", str(self.cfg_path), "once"])
        self.assertEqual(code, 0, err)
        self.assertIn("Closed port", out)
        self.assertIn("неудача", out)
        self.assertIn("tcp:refused", out)
        self.assertIn("Всего: 1", out)
        self.assertIn("успешных: 0", out)
        self.assertIn("неуспешных: 1", out)
        page = service.get_history(
            1, "2000-01-01T00:00:00Z", "2099-01-01T00:00:00Z"
        )
        self.assertEqual(page.total, 1)

    def test_once_unknown_target_returns_1(self) -> None:
        config_path = self.cfg_path
        code, out, err = self._run(
            ["--config", str(config_path), "once", "--target-id", "999"]
        )
        self.assertEqual(code, 1)
        self.assertIn("не найден", err)

    def test_run_invalid_auto_stop_hours_returns_2(self) -> None:
        for value in ("0", "-1", "nan"):
            with self.subTest(value=value):
                code, out, err = self._run(
                    ["--config", str(self.cfg_path), "run", "--auto-stop-hours", value]
                )
                self.assertEqual(code, 2)
                self.assertIn("--auto-stop-hours", err)

    def test_run_with_fake_web_server_auto_stop(self) -> None:
        created: list[object] = []

        class FakeWebServer:
            def __init__(self, service, config):
                self.service = service
                self.config = config
                self.host = config.server.bind_host
                self.port = config.server.port
                self.base_url = f"http://{self.host}:{self.port}"
                self.started = False
                self.stopped = False
                created.append(self)

            def start(self):
                self.started = True

            def stop(self, timeout=5.0):
                self.stopped = True

        web_pkg = types.ModuleType("monitor.web")
        server_mod = types.ModuleType("monitor.web.server")
        server_mod.WebServer = FakeWebServer  # type: ignore[attr-defined]
        web_pkg.server = server_mod  # type: ignore[attr-defined]
        with mock.patch.dict(
            sys.modules,
            {"monitor.web": web_pkg, "monitor.web.server": server_mod},
        ):
            code, out, err = self._run(
                ["--config", str(self.cfg_path), "run", "--auto-stop-hours", "0.0001"]
            )
        self.assertEqual(code, 0, err)
        self.assertIn("http://127.0.0.1:8080", out)
        self.assertEqual(len(created), 1)
        fake = created[0]
        self.assertTrue(fake.started)  # type: ignore[attr-defined]
        self.assertTrue(fake.stopped)  # type: ignore[attr-defined]
        with open_db(self.cfg.database.path) as conn:
            row = conn.execute(
                "SELECT ended_at, stop_reason FROM monitor_intervals ORDER BY id DESC LIMIT 1"
            ).fetchone()
        self.assertIsNotNone(row[0])
        self.assertEqual(row[1], "auto_stop")

    def test_removed_init_and_admin_commands_exit_2(self) -> None:
        for argv in (
            ["--config", str(self.cfg_path), "init"],
            ["--config", str(self.cfg_path), "admin", "list"],
        ):
            with self.subTest(argv=argv):
                code, out, err = self._run(argv)
                self.assertEqual(code, 2)
                self.assertTrue(err)

    def _run_demo_with_fake_stand(self, command: str, extra: list[str] | None = None):
        created = []

        class FakeWebServer:
            def __init__(self, service, config):
                self.service = service
                self.config = config
                self.host = config.server.bind_host
                self.port = config.server.port
                self.base_url = f"http://{self.host}:{self.port}"
                self.started = False
                self.stopped = False
                created.append(self)

            def start(self):
                self.started = True

            def stop(self, timeout=5.0):
                self.stopped = True

        class FakeProc:
            pid = 999999

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

            def terminate(self):
                pass

            def kill(self):
                pass

        def fake_web(config, service):
            return FakeWebServer(service, config)

        argv = [
            "--config",
            str(self.cfg_path),
            command,
            "--auto-stop-hours",
            "0.00002",
        ] + list(extra or [])
        with mock.patch(
            "monitor.__main__.subprocess.Popen", return_value=FakeProc()
        ), mock.patch(
            "monitor.__main__._wait_demo_ready", return_value=True
        ), mock.patch(
            "monitor.__main__._load_web_server", side_effect=fake_web
        ), mock.patch(
            "monitor.__main__._open_browser_when_ready"
        ) as browser_mock:
            code, out, err = self._run(argv)
        return code, out, err, created, browser_mock

    def test_demo_runs_on_empty_db_without_users(self) -> None:
        code, out, err, created, browser_mock = self._run_demo_with_fake_stand("demo")
        self.assertEqual(code, 0, err)
        self.assertIn("http://127.0.0.1:8080", out)
        self.assertNotIn("LOGIN_", out)
        self.assertNotIn("PASSWORD_", out)
        for word in ("логин", "пароль", "учётн", "пользовател"):
            self.assertNotIn(word, out.lower())
        self.assertEqual(len(created), 1)
        self.assertTrue(created[0].started)
        self.assertTrue(created[0].stopped)
        browser_mock.assert_not_called()
        with open_db(self.cfg.database.path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], 0)
            names = [row[0] for row in conn.execute("SELECT name FROM targets")]
            self.assertIn("Демо-стенд", names)

    def test_quickstart_no_browser_runs_without_users(self) -> None:
        code, out, err, created, browser_mock = self._run_demo_with_fake_stand(
            "quickstart", ["--no-browser"]
        )
        self.assertEqual(code, 0, err)
        self.assertIn("http://127.0.0.1:8080", out)
        self.assertNotIn("LOGIN_", out)
        self.assertNotIn("PASSWORD_", out)
        self.assertEqual(len(created), 1)
        browser_mock.assert_not_called()
        with open_db(self.cfg.database.path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0], 0)
            names = [row[0] for row in conn.execute("SELECT name FROM targets")]
            self.assertIn("Демо-стенд", names)


if __name__ == "__main__":
    unittest.main()
