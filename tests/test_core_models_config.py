# -*- coding: utf-8 -*-
"""Тесты моделей, времени, исключений, настроек и журналирования."""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from monitor.config import (
    config_to_dict,
    configure_logging,
    default_config,
    load_config,
    validate_config,
)
from monitor.models import (
    AppConfig,
    AuthenticationError,
    ConfigError,
    ConflictError,
    MonitorError,
    NotFoundError,
    SystemClock,
    TargetInput,
    ValidationError,
    format_utc,
    parse_utc,
)
from test_core_support import close_logging_handlers

PROJECT_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_PATH = PROJECT_ROOT / "config" / "config.example.json"


class ModelsTests(unittest.TestCase):
    def test_format_utc_converts_timezone_and_truncates_seconds(self) -> None:
        dt = datetime(2026, 12, 17, 12, 0, 0, 500000, tzinfo=timezone.utc)
        self.assertEqual(format_utc(dt), "2026-12-17T12:00:00Z")
        from datetime import timedelta

        msk = timezone(timedelta(hours=3))
        local = datetime(2026, 12, 17, 13, 15, 30, tzinfo=msk)
        self.assertEqual(format_utc(local), "2026-12-17T10:15:30Z")
        naive = datetime(2026, 1, 2, 3, 4, 5)
        self.assertEqual(format_utc(naive), "2026-01-02T03:04:05Z")

    def test_parse_utc_strict(self) -> None:
        parsed = parse_utc("2026-12-17T10:15:30Z")
        self.assertEqual(parsed.tzinfo, timezone.utc)
        self.assertEqual(parsed.hour, 10)
        for bad in (
            "2026-12-17T10:15:30",
            "2026-12-17 10:15:30Z",
            "2026-12-17T10:15:30.123Z",
            "2026-13-17T10:15:30Z",
            "not-a-date",
            "",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError) as ctx:
                    parse_utc(bad, field="from")
                self.assertEqual(ctx.exception.field, "from")

    def test_system_clock_is_aware_utc_and_monotonic(self) -> None:
        clock = SystemClock()
        now = clock.now()
        self.assertEqual(now.tzinfo, timezone.utc)
        self.assertGreaterEqual(clock.monotonic(), 0.0)
        self.assertLessEqual(clock.monotonic(), clock.monotonic() + 0.01)

    def test_exception_hierarchy_and_fields(self) -> None:
        self.assertTrue(issubclass(ConfigError, MonitorError))
        self.assertTrue(issubclass(ValidationError, MonitorError))
        self.assertTrue(issubclass(NotFoundError, MonitorError))
        self.assertTrue(issubclass(AuthenticationError, MonitorError))
        self.assertTrue(issubclass(ConflictError, MonitorError))
        cfg = ConfigError("server.port", "значение должно быть в диапазоне 1..65535")
        self.assertEqual(cfg.parameter, "server.port")
        self.assertIn("server.port", str(cfg))
        err = NotFoundError("target", 7)
        self.assertEqual(err.resource, "target")
        self.assertEqual(err.id, 7)
        self.assertIn("7", str(err))
        auth = AuthenticationError()
        self.assertEqual(str(auth), "Неверный логин или пароль")
        conflict = ConflictError("занято")
        self.assertEqual(conflict.reason, "занято")
        val = ValidationError("Плохое поле", field="name")
        self.assertEqual(val.field, "name")
        self.assertIn("Плохое поле", str(val))

    def test_target_input_defaults(self) -> None:
        inp = TargetInput(name="T", address="127.0.0.1")
        self.assertEqual(inp.port, 80)
        self.assertEqual(inp.checks, ("http",))
        self.assertEqual(inp.interval_s, 30.0)
        self.assertEqual(inp.timeout_s, 5.0)
        self.assertEqual(inp.failure_threshold, 3)
        self.assertEqual(inp.recovery_threshold, 2)
        self.assertIsNone(inp.expected_substring)
        self.assertIsNone(inp.forbidden_substring)
        self.assertTrue(inp.enabled)
        with self.assertRaises(Exception):
            inp.port = 81  # type: ignore[misc]


class ConfigTests(unittest.TestCase):
    def test_default_config_matches_example_json(self) -> None:
        raw = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
        self.assertEqual(config_to_dict(default_config()), raw)

    def test_load_example_config(self) -> None:
        cfg = load_config(EXAMPLE_PATH)
        self.assertEqual(cfg.server.port, 8080)
        self.assertEqual(cfg.database.path, "data/monitor.db")
        self.assertEqual(cfg.monitoring.workers, 10)
        self.assertEqual(cfg.demo.port, 8081)
        self.assertEqual(cfg.demo.control_port, 8082)

    def test_partial_config_merges_defaults(self) -> None:
        cfg = validate_config({"server": {"port": 9000}, "monitoring": {"workers": 4}})
        self.assertEqual(cfg.server.port, 9000)
        self.assertEqual(cfg.server.bind_host, "127.0.0.1")
        self.assertEqual(cfg.monitoring.workers, 4)
        self.assertEqual(cfg.monitoring.min_interval_s, 5.0)
        self.assertEqual(cfg.demo.port, 8081)

    def test_load_missing_file_and_bad_json(self) -> None:
        with self.assertRaises(ConfigError) as ctx:
            load_config("no_such_config_file.json")
        self.assertEqual(ctx.exception.parameter, "config")
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text("{not json", encoding="utf-8")
            with self.assertRaises(ConfigError) as ctx2:
                load_config(bad)
            self.assertEqual(ctx2.exception.parameter, "config")

    def test_invalid_server_port_message(self) -> None:
        with self.assertRaises(ConfigError) as ctx:
            validate_config({"server": {"port": 70000}})
        self.assertEqual(ctx.exception.parameter, "server.port")
        self.assertIn("server.port: значение должно быть в диапазоне 1..65535", str(ctx.exception))

    def test_invalid_min_interval_message(self) -> None:
        with self.assertRaises(ConfigError) as ctx:
            validate_config({"monitoring": {"min_interval_s": 0}})
        self.assertEqual(ctx.exception.parameter, "monitoring.min_interval_s")
        self.assertIn("0.05..300", str(ctx.exception))

    def test_invalid_logging_level_message(self) -> None:
        with self.assertRaises(ConfigError) as ctx:
            validate_config({"logging": {"level": "TRACE"}})
        self.assertEqual(ctx.exception.parameter, "logging.level")
        self.assertIn("DEBUG, INFO, WARNING, ERROR", str(ctx.exception))

    def test_unknown_parameters_rejected(self) -> None:
        with self.assertRaises(ConfigError) as ctx:
            validate_config({"server": {"host": "127.0.0.1"}})
        self.assertEqual(ctx.exception.parameter, "server.host")
        self.assertIn("неизвестный параметр", str(ctx.exception))
        with self.assertRaises(ConfigError) as ctx2:
            validate_config({"bogus": {}})
        self.assertEqual(ctx2.exception.parameter, "bogus")

    def test_bool_is_not_integer(self) -> None:
        with self.assertRaises(ConfigError) as ctx:
            validate_config({"server": {"port": True}})
        self.assertEqual(ctx.exception.parameter, "server.port")
        with self.assertRaises(ConfigError) as ctx2:
            validate_config({"server": {"max_body_bytes": False}})
        self.assertEqual(ctx2.exception.parameter, "server.max_body_bytes")

    def test_webhook_validation(self) -> None:
        with self.assertRaises(ConfigError) as ctx:
            validate_config({"notifications": {"webhook": {"enabled": True, "url": ""}}})
        self.assertEqual(ctx.exception.parameter, "notifications.webhook.url")
        self.assertIn("обязательный параметр", str(ctx.exception))
        with self.assertRaises(ConfigError) as ctx2:
            validate_config(
                {"notifications": {"webhook": {"enabled": True, "url": "ftp://x/y"}}}
            )
        self.assertEqual(ctx2.exception.parameter, "notifications.webhook.url")
        cfg = validate_config(
            {"notifications": {"webhook": {"enabled": True, "url": "http://127.0.0.1:9/hook"}}}
        )
        self.assertTrue(cfg.notifications.webhook.enabled)

    def test_smtp_password_from_environment_only(self) -> None:
        raw = {
            "notifications": {
                "smtp": {
                    "enabled": True,
                    "host": "127.0.0.1",
                    "port": 2525,
                    "security": "none",
                    "username": "sender",
                    "from_addr": "a@example.com",
                    "to_addrs": ["b@example.com"],
                }
            }
        }
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MONITOR_SMTP_PASSWORD", None)
            with self.assertRaises(ConfigError) as ctx:
                validate_config(raw)
            self.assertEqual(ctx.exception.parameter, "notifications.smtp.password")
            os.environ["MONITOR_SMTP_PASSWORD"] = "sup3r-secret"
            cfg = validate_config(raw)
            self.assertEqual(cfg.notifications.smtp.password, "sup3r-secret")
            dumped = config_to_dict(cfg)
            self.assertNotIn("password", json.dumps(dumped))
            self.assertNotIn("sup3r-secret", repr(cfg))

    def test_demo_ports_must_differ(self) -> None:
        with self.assertRaises(ConfigError) as ctx:
            validate_config({"demo": {"port": 8081, "control_port": 8081}})
        self.assertEqual(ctx.exception.parameter, "demo.control_port")

    def test_invalid_smtp_security_and_to_addrs(self) -> None:
        with self.assertRaises(ConfigError) as ctx:
            validate_config({"notifications": {"smtp": {"security": "tls"}}})
        self.assertEqual(ctx.exception.parameter, "notifications.smtp.security")
        with self.assertRaises(ConfigError) as ctx2:
            validate_config({"notifications": {"smtp": {"to_addrs": "a@b.com"}}})
        self.assertEqual(ctx2.exception.parameter, "notifications.smtp.to_addrs")

    def test_configure_logging_writes_utc_utf8_rotating_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = validate_config(
                {
                    "logging": {
                        "file": str(Path(tmp) / "sub" / "monitor.log"),
                        "level": "DEBUG",
                        "max_bytes": 2048,
                        "backup_count": 2,
                        "console": False,
                    }
                }
            )
            try:
                configure_logging(cfg)
                log = logging.getLogger("test.core")
                log.info("hello \u0442\u0435\u0441\u0442")
                for handler in logging.getLogger().handlers:
                    handler.flush()
                log_file = Path(cfg.logging.file)
                self.assertTrue(log_file.exists())
                text = log_file.read_text(encoding="utf-8")
                self.assertIn("INFO test.core hello", text)
                root = logging.getLogger()
                self.assertEqual(root.level, logging.DEBUG)
                handlers = [h for h in root.handlers]
                self.assertEqual(len(handlers), 1)
                self.assertIsInstance(handlers[0], logging.handlers.RotatingFileHandler)
            finally:
                close_logging_handlers()


if __name__ == "__main__":
    unittest.main()
