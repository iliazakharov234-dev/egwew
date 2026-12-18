# -*- coding: utf-8 -*-
"""Тесты проверок DNS, TCP, HTTP(S), ICMP и прогона цели."""
from __future__ import annotations

import os
import socket
import ssl
import time
import unittest
from pathlib import Path
from unittest import mock

from monitor import probes
from monitor.models import ProbeResult, ValidationError
from monitor.probes import run_run
from monitor.probes.dns import probe_dns
from monitor.probes.http import probe_http
from monitor.probes.icmp import _run_ping, parse_ping_output, probe_icmp
from monitor.probes.tcp import probe_tcp
from test_core_support import (
    ListeningTcpServer,
    LocalHttpServer,
    VirtualClock,
    free_port,
    make_probe,
    make_target,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class DnsProbeTests(unittest.TestCase):
    def test_ip_literal_v4_and_v6_success_without_socket(self) -> None:
        clock = VirtualClock()
        for address, expected in (("127.0.0.1", "127.0.0.1"), ("https://[::1]/x", "::1")):
            with self.subTest(address=address):
                target = make_target(address=address, port=80, timeout_s=1.0)
                with mock.patch("monitor.probes.dns.socket.getaddrinfo") as mocked:
                    result = probe_dns(target, clock)
                self.assertEqual(result.status, "success")
                self.assertEqual(result.meta["ip"], expected)
                self.assertEqual(result.meta["addresses"], [expected])
                self.assertIn(expected, result.details)
                mocked.assert_not_called()

    def test_dns_resolution_success_collects_addresses(self) -> None:
        clock = VirtualClock()
        target = make_target(address="example.test", port=80, timeout_s=1.0)
        infos = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 80)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.2", 80)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 80)),
        ]
        with mock.patch("monitor.probes.dns.socket.getaddrinfo", return_value=infos) as mocked:
            result = probe_dns(target, clock)
        self.assertEqual(result.status, "success")
        self.assertEqual(result.meta["ip"], "10.0.0.1")
        self.assertEqual(result.meta["addresses"], ["10.0.0.1", "10.0.0.2"])
        self.assertEqual(result.kind, "dns")
        self.assertIn("10.0.0.1", result.details)
        self.assertEqual(mocked.call_args.kwargs.get("type"), socket.SOCK_STREAM)

    def test_dns_gaierror_is_dns_error(self) -> None:
        clock = VirtualClock()
        target = make_target(address="missing.invalid", port=80, timeout_s=1.0)
        with mock.patch(
            "monitor.probes.dns.socket.getaddrinfo",
            side_effect=socket.gaierror("no such host"),
        ):
            result = probe_dns(target, clock)
        self.assertEqual(result.status, "dns_error")
        self.assertTrue(result.details)
        self.assertEqual(result.meta["ip"], None)
        self.assertEqual(result.meta["addresses"], [])

    def test_dns_timeout_returns_dns_error(self) -> None:
        clock = VirtualClock()
        target = make_target(address="slow.invalid", port=80, timeout_s=0.05)

        def slow(*args, **kwargs):
            time.sleep(0.25)
            return []

        with mock.patch("monitor.probes.dns.socket.getaddrinfo", side_effect=slow):
            t0 = time.monotonic()
            result = probe_dns(target, clock)
            elapsed = time.monotonic() - t0
        self.assertEqual(result.status, "dns_error")
        self.assertEqual(result.details, "DNS resolution timed out")
        self.assertLess(elapsed, 0.2)


class TcpProbeTests(unittest.TestCase):
    def test_tcp_success_against_local_listener(self) -> None:
        clock = VirtualClock()
        with ListeningTcpServer() as server:
            target = make_target(address="127.0.0.1", port=server.port, timeout_s=1.0)
            result = probe_tcp(target, clock)
        self.assertEqual(result.status, "success")
        self.assertEqual(result.kind, "tcp")
        self.assertIn(str(server.port), result.meta["peer"])
        self.assertGreaterEqual(result.response_time_ms, 0.0)
        self.assertTrue(result.details)

    def test_tcp_refused_on_closed_port(self) -> None:
        clock = VirtualClock()
        port = free_port()
        target = make_target(address="127.0.0.1", port=port, timeout_s=0.5)
        with mock.patch(
            "monitor.probes.tcp.socket.create_connection",
            side_effect=ConnectionRefusedError("refused"),
        ):
            result = probe_tcp(target, clock)
        self.assertEqual(result.status, "refused")
        self.assertTrue(result.details)

    def test_tcp_timeout_from_socket(self) -> None:
        clock = VirtualClock()
        target = make_target(address="127.0.0.1", port=80, timeout_s=0.5)
        with mock.patch(
            "monitor.probes.tcp.socket.create_connection",
            side_effect=socket.timeout("timed out"),
        ):
            result = probe_tcp(target, clock)
        self.assertEqual(result.status, "timeout")
        self.assertIn("timed out", result.details)

    def test_tcp_dns_error_and_other_error(self) -> None:
        clock = VirtualClock()
        target = make_target(address="missing.invalid", port=80)
        with mock.patch(
            "monitor.probes.tcp.socket.create_connection",
            side_effect=socket.gaierror("fail"),
        ):
            result = probe_tcp(target, clock)
        self.assertEqual(result.status, "dns_error")
        with mock.patch(
            "monitor.probes.tcp.socket.create_connection",
            side_effect=OSError("network down"),
        ):
            result2 = probe_tcp(target, clock)
        self.assertEqual(result2.status, "error")
        self.assertIn("network down", result2.details)

    def test_tcp_empty_host_is_error(self) -> None:
        clock = VirtualClock()
        target = make_target(address="http://", port=80)
        result = probe_tcp(target, clock)
        self.assertEqual(result.status, "error")


class HttpProbeTests(unittest.TestCase):
    def test_http_success_basic(self) -> None:
        clock = VirtualClock()
        with LocalHttpServer(status=200, body="Hello OK") as server:
            target = make_target(
                address="127.0.0.1", port=server.port, timeout_s=1.0, checks=("http",)
            )
            result = probe_http(target, clock)
        self.assertEqual(result.status, "success")
        self.assertEqual(result.meta["http_status"], 200)
        self.assertIsNone(result.meta["content_ok"])
        self.assertEqual(result.meta["url"], f"http://127.0.0.1:{server.port}/")
        self.assertIsNone(result.meta["tls_error"])
        self.assertGreaterEqual(result.response_time_ms, 0.0)

    def test_http_expected_and_forbidden_substrings(self) -> None:
        clock = VirtualClock()
        with LocalHttpServer(status=200, body="health: OK") as server:
            ok_target = make_target(
                address=f"http://127.0.0.1/health?check=1",
                port=server.port,
                timeout_s=1.0,
                expected_substring="OK",
                forbidden_substring="ERROR",
            )
            result = probe_http(ok_target, clock)
            self.assertEqual(result.status, "success")
            self.assertTrue(result.meta["content_ok"])
            self.assertEqual(
                result.meta["url"],
                f"http://127.0.0.1:{server.port}/health?check=1",
            )
            missing = make_target(
                address="127.0.0.1",
                port=server.port,
                timeout_s=1.0,
                expected_substring="MISSING",
            )
            result_missing = probe_http(missing, clock)
            self.assertEqual(result_missing.status, "content_mismatch")
            self.assertFalse(result_missing.meta["content_ok"])
            forbidden = make_target(
                address="127.0.0.1",
                port=server.port,
                timeout_s=1.0,
                forbidden_substring="OK",
            )
            result_forbidden = probe_http(forbidden, clock)
            self.assertEqual(result_forbidden.status, "content_mismatch")
            self.assertFalse(result_forbidden.meta["content_ok"])

    def test_http_error_statuses(self) -> None:
        clock = VirtualClock()
        for status in (404, 503):
            with self.subTest(status=status):
                with LocalHttpServer(status=status, body="bad") as server:
                    target = make_target(
                        address="127.0.0.1", port=server.port, timeout_s=1.0
                    )
                    result = probe_http(target, clock)
                self.assertEqual(result.status, "http_error")
                self.assertEqual(result.meta["http_status"], status)

    def test_http_redirect_is_not_followed(self) -> None:
        clock = VirtualClock()
        with LocalHttpServer(
            status=302, body="moved", location="http://127.0.0.1:1/elsewhere"
        ) as server:
            target = make_target(address="127.0.0.1", port=server.port, timeout_s=1.0)
            result = probe_http(target, clock)
        self.assertEqual(result.status, "success")
        self.assertEqual(result.meta["http_status"], 302)

    def test_http_decodes_charset_from_content_type(self) -> None:
        clock = VirtualClock()
        text = "Привет"
        with LocalHttpServer(
            status=200,
            body=text.encode("cp1251"),
            content_type="text/plain; charset=windows-1251",
        ) as server:
            target = make_target(
                address="127.0.0.1",
                port=server.port,
                timeout_s=1.0,
                expected_substring=text,
            )
            result = probe_http(target, clock)
        self.assertEqual(result.status, "success")
        self.assertTrue(result.meta["content_ok"])

    def test_http_body_read_is_limited_to_65536_bytes(self) -> None:
        clock = VirtualClock()
        with LocalHttpServer(status=200, body=b"A" * 70000 + b"MARK") as server:
            target = make_target(
                address="127.0.0.1",
                port=server.port,
                timeout_s=1.0,
                expected_substring="MARK",
            )
            result = probe_http(target, clock)
        self.assertEqual(result.status, "content_mismatch")

    def test_http_timeout(self) -> None:
        clock = VirtualClock()
        with LocalHttpServer(status=200, body="slow", delay=0.3) as server:
            target = make_target(
                address="127.0.0.1", port=server.port, timeout_s=0.05
            )
            result = probe_http(target, clock)
        self.assertEqual(result.status, "timeout")
        self.assertIn("timed out", result.details)

    def test_http_refused(self) -> None:
        clock = VirtualClock()
        port = free_port()
        target = make_target(address="127.0.0.1", port=port, timeout_s=0.5)

        class RefusingConnection:
            def __init__(self, *args, **kwargs):
                pass

            def request(self, *args, **kwargs):
                raise ConnectionRefusedError("refused")

            def close(self):
                pass

        with mock.patch(
            "monitor.probes.http.http.client.HTTPConnection", RefusingConnection
        ):
            result = probe_http(target, clock)
        self.assertEqual(result.status, "refused")

    def test_http_tls_certificate_error(self) -> None:
        clock = VirtualClock()
        target = make_target(
            address="https://127.0.0.1/health", port=443, timeout_s=0.2
        )

        class FailingHttps:
            def __init__(self, *args, **kwargs):
                raise ssl.SSLCertVerificationError("certificate has expired")

        with mock.patch("monitor.probes.http.http.client.HTTPSConnection", FailingHttps):
            result = probe_http(target, clock)
        self.assertEqual(result.status, "error")
        self.assertIn("certificate", result.meta["tls_error"])
        self.assertIn("TLS", result.details)

    def test_http_dns_error(self) -> None:
        clock = VirtualClock()
        target = make_target(address="missing.invalid", port=80, timeout_s=0.5)
        with mock.patch(
            "monitor.probes.http.http.client.HTTPConnection",
            side_effect=socket.gaierror("no host"),
        ):
            result = probe_http(target, clock)
        self.assertEqual(result.status, "dns_error")


class IcmpTests(unittest.TestCase):
    def test_parse_english_saved_sample(self) -> None:
        text = (FIXTURES / "ping_en_127_0_0_1.txt").read_text(encoding="utf-8")
        parsed = parse_ping_output(text)
        self.assertTrue(parsed.success)
        self.assertEqual(parsed.sent, 2)
        self.assertEqual(parsed.received, 2)
        self.assertEqual(parsed.packet_loss_pct, 0.0)
        self.assertEqual(parsed.response_time_ms, 1.0)

    def test_parse_russian_saved_sample_from_machine(self) -> None:
        text = (FIXTURES / "ping_ru_127_0_0_1.txt").read_text(encoding="utf-8")
        parsed = parse_ping_output(text)
        self.assertTrue(parsed.success)
        self.assertEqual(parsed.sent, 2)
        self.assertEqual(parsed.received, 2)
        self.assertEqual(parsed.packet_loss_pct, 0.0)
        self.assertEqual(parsed.response_time_ms, 1.0)

    def test_parse_partial_loss_sample(self) -> None:
        text = (FIXTURES / "ping_ru_partial_loss.txt").read_text(encoding="utf-8")
        parsed = parse_ping_output(text)
        self.assertTrue(parsed.success)
        self.assertEqual(parsed.sent, 4)
        self.assertEqual(parsed.received, 2)
        self.assertEqual(parsed.packet_loss_pct, 50.0)
        self.assertEqual(parsed.response_time_ms, 15.0)

    def test_parse_unreachable_without_ttl_is_not_success(self) -> None:
        en = (FIXTURES / "ping_en_unreachable.txt").read_text(encoding="utf-8")
        parsed = parse_ping_output(en)
        self.assertFalse(parsed.success)
        self.assertEqual(parsed.sent, 1)
        self.assertEqual(parsed.received, 0)
        self.assertEqual(parsed.packet_loss_pct, 100.0)
        self.assertIsNone(parsed.response_time_ms)
        ru = (
            "Обмен пакетами с 192.0.2.1 по с 32 байтами данных:\r\n"
            "Заданный узел недоступен.\r\n"
            "Статистика Ping для 192.0.2.1:\r\n"
            "    Пакетов: отправлено = 1, получено = 0, потеряно = 1\r\n"
        )
        parsed_ru = parse_ping_output(ru)
        self.assertFalse(parsed_ru.success)
        self.assertEqual(parsed_ru.packet_loss_pct, 100.0)

    def test_parse_ttl_is_case_insensitive_and_decimal_comma(self) -> None:
        text = "Reply from 127.0.0.1: bytes=32 time=1,5ms ttl=64"
        parsed = parse_ping_output(text)
        self.assertTrue(parsed.success)
        self.assertEqual(parsed.response_time_ms, 1.5)
        self.assertEqual(parsed.sent, 1)
        self.assertEqual(parsed.received, 1)

    def test_probe_icmp_native_success_and_timeout(self) -> None:
        clock = VirtualClock()
        target = make_target(address="127.0.0.1", timeout_s=1.0)
        with mock.patch(
            "monitor.probes.icmp._windows_icmp_echo",
            return_value=("success", 2.5),
        ) as native:
            result = probe_icmp(target, clock)
        self.assertEqual(result.status, "success")
        self.assertEqual(result.response_time_ms, 2.5)
        self.assertEqual(result.meta, {"sent": 1, "received": 1, "packet_loss_pct": 0.0})
        native.assert_called_once()
        with mock.patch(
            "monitor.probes.icmp._windows_icmp_echo",
            return_value=("timeout", None),
        ):
            timeout_result = probe_icmp(target, clock)
        self.assertEqual(timeout_result.status, "timeout")
        self.assertEqual(timeout_result.meta["packet_loss_pct"], 100.0)

    def test_probe_icmp_fallback_uses_ping_stdout(self) -> None:
        clock = VirtualClock()
        target = make_target(address="127.0.0.1", timeout_s=1.0)
        sample = (FIXTURES / "ping_en_127_0_0_1.txt").read_text(encoding="utf-8")
        with mock.patch(
            "monitor.probes.icmp._windows_icmp_echo", side_effect=OSError("no dll")
        ), mock.patch(
            "monitor.probes.icmp._run_ping", return_value=(0, sample)
        ) as run_ping:
            result = probe_icmp(target, clock)
        self.assertEqual(result.status, "success")
        self.assertEqual(result.response_time_ms, 1.0)
        self.assertEqual(result.meta["sent"], 1)
        self.assertEqual(result.meta["received"], 1)
        run_ping.assert_called_once()

    def test_probe_icmp_returncode_not_sole_success_criterion(self) -> None:
        clock = VirtualClock()
        target = make_target(address="127.0.0.1", timeout_s=1.0)
        sample = (FIXTURES / "ping_en_127_0_0_1.txt").read_text(encoding="utf-8")
        unreachable = (FIXTURES / "ping_en_unreachable.txt").read_text(encoding="utf-8")
        with mock.patch(
            "monitor.probes.icmp._windows_icmp_echo", side_effect=OSError("no")
        ), mock.patch("monitor.probes.icmp._run_ping", return_value=(1, sample)):
            ok = probe_icmp(target, clock)
        self.assertEqual(ok.status, "success")
        with mock.patch(
            "monitor.probes.icmp._windows_icmp_echo", side_effect=OSError("no")
        ), mock.patch("monitor.probes.icmp._run_ping", return_value=(0, unreachable)):
            bad = probe_icmp(target, clock)
        self.assertEqual(bad.status, "timeout")
        self.assertEqual(bad.meta["packet_loss_pct"], 100.0)

    def test_probe_icmp_ping_launch_failure_is_error(self) -> None:
        clock = VirtualClock()
        target = make_target(address="127.0.0.1", timeout_s=1.0)
        with mock.patch(
            "monitor.probes.icmp._windows_icmp_echo", side_effect=OSError("no")
        ), mock.patch(
            "monitor.probes.icmp._run_ping", side_effect=OSError("ping missing")
        ):
            result = probe_icmp(target, clock)
        self.assertEqual(result.status, "error")
        self.assertIn("ping failed", result.details)

    @unittest.skipUnless(os.name == "nt", "Windows ping.exe check")
    def test_run_ping_on_loopback_records_return_code_zero(self) -> None:
        # Наблюдение на машине: ping -n 1 -w 1000 127.0.0.1 -> код возврата 0.
        code, stdout = _run_ping("127.0.0.1", 1.0, 1000)
        self.assertEqual(code, 0)
        parsed = parse_ping_output(stdout)
        self.assertTrue(parsed.success)
        self.assertEqual(parsed.received, 1)


class RunRunTests(unittest.TestCase):
    def test_run_run_canonical_order_and_no_short_circuit(self) -> None:
        clock = VirtualClock()
        target = make_target(checks=("http", "tcp", "dns"))
        calls: list[str] = []

        def make_probe_func(kind: str, status: str):
            def fn(t, c):
                calls.append(kind)
                return make_probe(t.id, kind, status, checked_at=c.iso())

            return fn

        fake_probes = {
            "dns": make_probe_func("dns", "dns_error"),
            "icmp": make_probe_func("icmp", "timeout"),
            "tcp": make_probe_func("tcp", "refused"),
            "http": make_probe_func("http", "success"),
        }
        with mock.patch.dict(probes.PROBES, fake_probes):
            run = run_run(target, clock)
        self.assertEqual(calls, ["dns", "tcp", "http"])
        self.assertEqual([r.kind for r in run.results], ["dns", "tcp", "http"])
        self.assertFalse(run.success)
        self.assertEqual(run.run_id, 0)
        self.assertEqual(run.failure_kind, "dns")
        self.assertEqual(run.failure_status, "dns_error")
        self.assertEqual(run.started_at, "2026-12-17T10:00:00Z")

    def test_run_run_success_uses_virtual_duration(self) -> None:
        clock = VirtualClock()

        def fake_http(target, clock_obj):
            clock_obj.advance(0.5)
            return make_probe(target.id, "http", "success", checked_at=clock_obj.iso())

        with mock.patch.dict(probes.PROBES, {"http": fake_http}):
            run = run_run(make_target(checks=("http",)), clock)
        self.assertTrue(run.success)
        self.assertEqual(run.duration_ms, 500.0)
        self.assertIsNone(run.failure_kind)
        self.assertIsNone(run.failure_status)
        self.assertIsNone(run.incident_event)
        self.assertEqual(run.results[0].checked_at, "2026-12-17T10:00:00Z")

    def test_run_run_crashed_probe_becomes_error_result(self) -> None:
        clock = VirtualClock()

        def crashing(target, clock_obj):
            raise RuntimeError("boom")

        with mock.patch.dict(
            probes.PROBES,
            {
                "dns": crashing,
                "tcp": lambda t, c: make_probe(t.id, "tcp", "refused", checked_at=c.iso()),
            },
        ):
            run = run_run(make_target(checks=("tcp", "dns")), clock)
        self.assertFalse(run.success)
        self.assertEqual([r.kind for r in run.results], ["dns", "tcp"])
        crashed = run.results[0]
        self.assertEqual(crashed.status, "error")
        self.assertIn("probe crashed: RuntimeError: boom", crashed.details)
        self.assertEqual(run.failure_kind, "dns")
        self.assertEqual(run.failure_status, "error")


if __name__ == "__main__":
    unittest.main()
