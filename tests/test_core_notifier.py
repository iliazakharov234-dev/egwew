# -*- coding: utf-8 -*-
"""Тесты уведомлений: полезная нагрузка, журнал, webhook, SMTP, очередь."""
from __future__ import annotations

import json
import smtplib
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from monitor.config import default_config
from monitor.models import SmtpConfig, WebhookConfig
from monitor.notifier import (
    JournalChannel,
    Notifier,
    SmtpChannel,
    WebhookChannel,
    build_event_payload,
)
from test_core_support import make_config, make_target


class LocalWebhookServer:
    def __init__(self, statuses: list[int] | None = None) -> None:
        self.statuses = list(statuses or [200])
        self.requests: list[dict] = []
        self._lock = threading.Lock()
        server_owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                with server_owner._lock:
                    server_owner.requests.append(
                        {
                            "body": body,
                            "content_type": self.headers.get("Content-Type"),
                            "path": self.path,
                        }
                    )
                    idx = len(server_owner.requests) - 1
                    status = (
                        server_owner.statuses[idx]
                        if idx < len(server_owner.statuses)
                        else server_owner.statuses[-1]
                    )
                reply = b"{}"
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            def log_message(self, format: str, *args) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = int(self.server.server_address[1])
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/hook"

    def __enter__(self) -> "LocalWebhookServer":
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=1.0)


def _payload() -> dict:
    target = make_target(1, name="Demo", address="http://127.0.0.1:8081/health", port=8081)
    return build_event_payload(
        "incident_opened",
        "2026-12-17T10:15:00Z",
        target,
        {
            "id": 4,
            "opened_at": "2026-12-17T10:15:00Z",
            "closed_at": None,
            "reason_kind": "http",
            "reason_status": "http_error",
            "reason_details": "HTTP 503",
            "duration_s": None,
        },
    )


class NotifierTests(unittest.TestCase):
    def test_build_event_payload_and_duration(self) -> None:
        payload = _payload()
        self.assertEqual(payload["event"], "incident_opened")
        self.assertEqual(payload["timestamp"], "2026-12-17T10:15:00Z")
        self.assertEqual(payload["target"], {
            "id": 1, "name": "Demo", "address": "http://127.0.0.1:8081/health", "port": 8081
        })
        self.assertEqual(payload["incident"]["id"], 4)
        self.assertEqual(payload["incident"]["reason_kind"], "http")
        self.assertIsNone(payload["incident"]["duration_s"])
        closed = build_event_payload(
            "incident_closed",
            "2026-12-17T10:20:00Z",
            {"id": 1, "name": "Demo", "address": "127.0.0.1", "port": 80},
            {
                "id": 4,
                "opened_at": "2026-12-17T10:15:00Z",
                "closed_at": "2026-12-17T10:20:00Z",
                "reason_kind": "http",
                "reason_status": "http_error",
                "reason_details": "x",
            },
        )
        self.assertEqual(closed["incident"]["duration_s"], 300.0)

    def test_journal_channel_levels_and_english_messages(self) -> None:
        channel = JournalChannel()
        with self.assertLogs("monitor.notifier", level="INFO") as captured:
            self.assertTrue(channel.send(_payload()))
            closed = _payload()
            closed["event"] = "incident_closed"
            self.assertTrue(channel.send(closed))
        joined = "\n".join(captured.output)
        self.assertIn("WARNING:monitor.notifier:Incident opened for target \"Demo\"", joined)
        self.assertIn("INFO:monitor.notifier:Incident closed for target \"Demo\"", joined)

    def test_webhook_success_posts_json_with_headers(self) -> None:
        with LocalWebhookServer([200]) as server:
            channel = WebhookChannel(
                WebhookConfig(enabled=True, url=server.url, timeout_s=2.0, retries=3, backoff_s=0.0)
            )
            self.assertTrue(channel.send(_payload()))
            self.assertEqual(len(server.requests), 1)
            request = server.requests[0]
        self.assertEqual(request["path"], "/hook")
        self.assertIn("application/json", request["content_type"])
        self.assertIn("charset=utf-8", request["content_type"].lower())
        body = json.loads(request["body"].decode("utf-8"))
        self.assertEqual(body["event"], "incident_opened")
        self.assertEqual(body["target"]["name"], "Demo")

    def test_webhook_retries_with_exponential_backoff(self) -> None:
        delays: list[float] = []
        with LocalWebhookServer([500, 503, 200]) as server:
            channel = WebhookChannel(
                WebhookConfig(
                    enabled=True,
                    url=server.url,
                    timeout_s=2.0,
                    retries=3,
                    backoff_s=0.25,
                ),
                sleep=delays.append,
            )
            self.assertTrue(channel.send(_payload()))
            self.assertEqual(len(server.requests), 3)
        self.assertEqual(delays, [0.25, 0.5])

    def test_webhook_failure_logs_error_without_raising(self) -> None:
        with LocalWebhookServer([500]) as server:
            channel = WebhookChannel(
                WebhookConfig(
                    enabled=True, url=server.url, timeout_s=2.0, retries=2, backoff_s=0.0
                )
            )
            with self.assertLogs("monitor.notifier", level="ERROR") as captured:
                self.assertFalse(channel.send(_payload()))
            self.assertEqual(len(server.requests), 2)
        joined = "\n".join(captured.output)
        self.assertIn("Webhook delivery failed", joined)
        self.assertIn("incident_opened", joined)

    def test_smtp_channel_starttls_login_and_subject(self) -> None:
        cfg = SmtpConfig(
            enabled=True,
            host="127.0.0.1",
            port=2525,
            security="starttls",
            username="sender",
            password="env-secret",
            from_addr="from@example.com",
            to_addrs=("to@example.com",),
            timeout_s=3.0,
        )
        server = mock.Mock()
        with mock.patch("monitor.notifier.smtplib.SMTP", return_value=server) as smtp_cls:
            self.assertTrue(SmtpChannel(cfg).send(_payload()))
        smtp_cls.assert_called_once_with("127.0.0.1", 2525, timeout=3.0)
        self.assertTrue(server.starttls.called)
        server.login.assert_called_once_with("sender", "env-secret")
        server.send_message.assert_called_once()
        server.quit.assert_called_once()
        message = server.send_message.call_args[0][0]
        self.assertEqual(message["Subject"], "[Monitor] Incident opened: Demo")
        self.assertEqual(message["From"], "from@example.com")
        self.assertEqual(message["To"], "to@example.com")
        body = message.get_content()
        self.assertIn("incident_opened", body)
        self.assertIn("Demo", body)

    def test_smtp_ssl_and_none_security(self) -> None:
        base = dict(
            enabled=True, host="127.0.0.1", port=465, username="",
            from_addr="f@example.com", to_addrs=("t@example.com",), timeout_s=4.0,
        )
        ssl_server = mock.Mock()
        with mock.patch(
            "monitor.notifier.smtplib.SMTP_SSL", return_value=ssl_server
        ) as ssl_cls:
            cfg = SmtpConfig(security="ssl", **base)
            self.assertTrue(SmtpChannel(cfg).send(_payload()))
        ssl_cls.assert_called_once()
        self.assertIn("context", ssl_cls.call_args.kwargs)
        plain_server = mock.Mock()
        with mock.patch(
            "monitor.notifier.smtplib.SMTP", return_value=plain_server
        ) as plain_cls:
            cfg2 = SmtpConfig(security="none", **base)
            self.assertTrue(SmtpChannel(cfg2).send(_payload()))
        plain_cls.assert_called_once_with("127.0.0.1", 465, timeout=4.0)
        self.assertFalse(plain_server.starttls.called)
        self.assertFalse(plain_server.login.called)

    def test_smtp_failure_logs_without_password(self) -> None:
        cfg = SmtpConfig(
            enabled=True,
            host="127.0.0.1",
            port=2525,
            security="none",
            username="user",
            password="super-secret-password",
            from_addr="f@example.com",
            to_addrs=("t@example.com",),
            timeout_s=1.0,
        )
        server = mock.Mock()
        server.login.side_effect = smtplib.SMTPAuthenticationError(
            535, b"auth failed super-secret-password"
        )
        with mock.patch("monitor.notifier.smtplib.SMTP", return_value=server):
            with self.assertLogs("monitor.notifier", level="ERROR") as captured:
                self.assertFalse(SmtpChannel(cfg).send(_payload()))
        joined = "\n".join(captured.output)
        self.assertIn("SMTP delivery failed", joined)
        self.assertIn("incident_opened", joined)
        self.assertNotIn("super-secret-password", joined)
        self.assertIn("***", joined)

    def test_notifier_delivers_to_all_channels_in_thread(self) -> None:
        received: list[dict] = []
        received_event = threading.Event()

        class FakeChannel:
            name = "fake"

            def send(self, payload):
                received.append(dict(payload))
                received_event.set()
                return True

        notifier = Notifier(default_config(), channels=[JournalChannel(), FakeChannel()])
        notifier.start()
        self.assertTrue(notifier.running)
        self.assertTrue(notifier.notify(_payload()))
        self.assertTrue(received_event.wait(1.0))
        notifier.stop(timeout=1.0)
        self.assertFalse(notifier.running)
        self.assertEqual(received[0]["event"], "incident_opened")

    def test_notifier_stop_timeout_warns_and_abandons(self) -> None:
        started = threading.Event()
        release = threading.Event()

        class SlowChannel:
            name = "slow"

            def send(self, payload):
                started.set()
                release.wait(timeout=2.0)
                return True

        notifier = Notifier(default_config(), channels=[SlowChannel()])
        notifier.start()
        notifier.notify(_payload())
        self.assertTrue(started.wait(1.0))
        with self.assertLogs("monitor.notifier", level="WARNING") as captured:
            t0 = time.monotonic()
            notifier.stop(timeout=0.1)
            elapsed = time.monotonic() - t0
        release.set()
        self.assertLess(elapsed, 0.6)
        self.assertTrue(any("dropped" in line or "timed out" in line for line in captured.output))


if __name__ == "__main__":
    unittest.main()
