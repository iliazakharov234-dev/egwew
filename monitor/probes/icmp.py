# -*- coding: utf-8 -*-
"""ICMP-проверка цели (FR-08): IcmpSendEcho через ctypes или запасной ping.exe."""
from __future__ import annotations

import ipaddress
import logging
import locale
import math
import os
import re
import socket
import struct
import subprocess
import time
from dataclasses import dataclass
from typing import Any

from ..models import Clock, ProbeResult, Target, format_utc
from ._common import CallTimeout, call_with_timeout, elapsed_ms, target_host

logger = logging.getLogger(__name__)

_TIME_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:ms|мс)", re.IGNORECASE)
_SENT_RE = re.compile(r"(?:Sent|отправлено)\s*=\s*(\d+)", re.IGNORECASE)
_RECEIVED_RE = re.compile(r"(?:Received|получено)\s*=\s*(\d+)", re.IGNORECASE)


@dataclass(frozen=True)
class PingParseResult:
    """Результат разбора вывода утилиты ping."""

    success: bool
    response_time_ms: float | None
    sent: int
    received: int
    packet_loss_pct: float


def parse_ping_output(stdout: str) -> PingParseResult:
    """Разбирает вывод ping.exe независимо от языка.

    Признак настоящего ответа — строка с TTL= (без учёта регистра).
    Время берётся как число перед единицей ms/мс в такой строке.
    """
    text = stdout if isinstance(stdout, str) else str(stdout or "")
    ttl_lines: list[str] = []
    page_received = 0
    for line in text.splitlines():
        if "ttl=" in line.lower():
            ttl_lines.append(line)
            page_received += 1

    success = bool(ttl_lines)
    response_time_ms: float | None = None
    if ttl_lines:
        match = _TIME_RE.search(ttl_lines[0])
        if match:
            raw = match.group(1).replace(",", ".")
            try:
                response_time_ms = float(raw)
            except ValueError:
                response_time_ms = None
        if response_time_ms is None:
            response_time_ms = 0.0

    sent_match = _SENT_RE.search(text)
    received_match = _RECEIVED_RE.search(text)
    if sent_match and received_match:
        sent = int(sent_match.group(1))
        received = int(received_match.group(1))
    else:
        sent = max(1, page_received) if page_received else 1
        received = page_received
    if sent < 0:
        sent = 0
    if received > sent and sent > 0:
        received = sent
    if sent == 0:
        packet_loss = 100.0 if received == 0 else 0.0
    else:
        packet_loss = round((sent - received) * 100.0 / sent, 2)

    return PingParseResult(
        success=success,
        response_time_ms=response_time_ms,
        sent=sent,
        received=received,
        packet_loss_pct=packet_loss,
    )


def _decode_console(data: Any) -> str:
    """Декодирует вывод консольной утилиты в кодировке консоли/OEM с заменой ошибок."""
    if isinstance(data, str):
        return data
    if not data:
        return ""
    if isinstance(data, (bytes, bytearray)):
        raw = bytes(data)
    else:
        return str(data)
    encodings: list[str] = []
    if os.name == "nt":
        encodings.extend(["oem", "cp866"])
    try:
        preferred = locale.getpreferredencoding(False)
        if preferred:
            encodings.append(preferred)
    except Exception:
        pass
    encodings.append("utf-8")
    for encoding in encodings:
        try:
            return raw.decode(encoding, errors="replace")
        except LookupError:
            continue
    return raw.decode("utf-8", errors="replace")


def _run_ping(host: str, timeout_s: float, timeout_ms: int) -> tuple[int, str]:
    """Запускает системную утилиту ping и возвращает (код возврата, stdout)."""
    if os.name == "nt":
        args = ["ping", "-n", "1", "-w", str(int(timeout_ms)), host]
    else:
        wait_s = max(1, int(math.ceil(timeout_s)))
        args = ["ping", "-c", "1", "-W", str(wait_s), host]
    completed = subprocess.run(
        args,
        capture_output=True,
        timeout=max(1.0, float(timeout_s) + 1.0),
        check=False,
    )
    stdout = _decode_console(completed.stdout)
    return int(completed.returncode), stdout


def _windows_icmp_echo(host: str, timeout_ms: int) -> tuple[str, float | None]:
    """Один эхо-запрос через IcmpSendEcho (Windows, без прав администратора).

    Возвращает ("success", rtt_ms) или ("timeout", None). При недоступности
    библиотеки/вызова поднимает OSError — тогда используется запасной ping.exe.
    """
    if os.name != "nt":
        raise OSError("IcmpSendEcho is only available on Windows")

    import ctypes
    from ctypes import wintypes

    # Разрешаем только IPv4 для IcmpSendEcho; IPv6 обслуживает запасной ping.
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None
    if ip_obj is not None:
        if ip_obj.version != 4:
            raise OSError("IcmpSendEcho supports IPv4 only")
        ip_text = str(ip_obj)
    else:
        try:
            infos = call_with_timeout(
                lambda: socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM),
                max(0.05, timeout_ms / 1000.0),
            )
        except CallTimeout as exc:
            raise OSError("host resolution timed out") from exc
        except OSError as exc:
            raise OSError(f"host resolution failed: {exc}") from exc
        ip_text = ""
        if infos:
            try:
                ip_text = str(infos[0][4][0])
            except (IndexError, TypeError):
                ip_text = ""
        if not ip_text:
            raise OSError("host resolution returned no IPv4 address")

    class IP_OPTION_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("Ttl", ctypes.c_ubyte),
            ("Tos", ctypes.c_ubyte),
            ("Flags", ctypes.c_ubyte),
            ("OptionsSize", ctypes.c_ubyte),
            ("OptionsData", ctypes.c_void_p),
        ]

    class ICMP_ECHO_REPLY(ctypes.Structure):
        _fields_ = [
            ("Address", wintypes.ULONG),
            ("Status", wintypes.ULONG),
            ("RoundTripTime", wintypes.ULONG),
            ("DataSize", wintypes.USHORT),
            ("Reserved", wintypes.USHORT),
            ("Data", ctypes.c_void_p),
            ("Options", IP_OPTION_INFORMATION),
        ]

    iphlpapi = ctypes.WinDLL("iphlpapi.dll", use_last_error=True)
    icmp_create_file = iphlpapi.IcmpCreateFile
    icmp_create_file.argtypes = []
    icmp_create_file.restype = wintypes.HANDLE
    icmp_send_echo = iphlpapi.IcmpSendEcho
    icmp_send_echo.argtypes = [
        wintypes.HANDLE,
        wintypes.ULONG,
        ctypes.c_void_p,
        wintypes.WORD,
        ctypes.POINTER(IP_OPTION_INFORMATION),
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    icmp_send_echo.restype = wintypes.DWORD
    icmp_close_handle = iphlpapi.IcmpCloseHandle
    icmp_close_handle.argtypes = [wintypes.HANDLE]
    icmp_close_handle.restype = wintypes.BOOL

    handle = icmp_create_file()
    if not handle:
        raise OSError("IcmpCreateFile failed")
    try:
        payload = b"monitor"
        request_buffer = ctypes.create_string_buffer(payload, len(payload))
        reply_size = ctypes.sizeof(ICMP_ECHO_REPLY) + len(payload) + 8
        reply_buffer = ctypes.create_string_buffer(reply_size)
        ip_value = struct.unpack("<I", socket.inet_aton(ip_text))[0]
        timeout_ms = max(1, int(timeout_ms))
        count = icmp_send_echo(
            handle,
            ip_value,
            ctypes.cast(request_buffer, ctypes.c_void_p),
            len(payload),
            None,
            ctypes.cast(reply_buffer, ctypes.c_void_p),
            reply_size,
            timeout_ms,
        )
        if count == 0:
            last_error = ctypes.get_last_error()
            # 11010 = IP_REQ_TIMED_OUT, 11001 = IP_DEST_HOST_UNREACHABLE и др.
            if last_error in (11010, 11001, 11002, 11003, 11004, 11005, 11013):
                return "timeout", None
            raise OSError(f"IcmpSendEcho failed with error {last_error}")
        reply = ctypes.cast(reply_buffer, ctypes.POINTER(ICMP_ECHO_REPLY)).contents
        if int(reply.Status) == 0:
            return "success", float(reply.RoundTripTime)
        return "timeout", None
    finally:
        try:
            icmp_close_handle(handle)
        except Exception:
            pass


def probe_icmp(target: Target, clock: Clock) -> ProbeResult:
    """Один эхо-запрос: основной путь IcmpSendEcho, запасной — ping.exe."""
    t0 = clock.monotonic()
    host = target_host(target)
    timeout_s = target.timeout_s
    timeout_ms = max(1, int(round(timeout_s * 1000.0)))
    base_meta: dict[str, Any] = {"sent": 1, "received": 0, "packet_loss_pct": 100.0}

    if not host:
        return ProbeResult(
            target_id=target.id,
            kind="icmp",
            checked_at=format_utc(clock.now()),
            status="error",
            response_time_ms=elapsed_ms(clock, t0),
            details="Empty host for ICMP check",
            meta=base_meta,
        )

    try:
        outcome, rtt_ms = _windows_icmp_echo(host, timeout_ms)
        if outcome == "success":
            return ProbeResult(
                target_id=target.id,
                kind="icmp",
                checked_at=format_utc(clock.now()),
                status="success",
                response_time_ms=max(0.0, float(rtt_ms or 0.0)),
                details=f"ICMP reply from {host}",
                meta={"sent": 1, "received": 1, "packet_loss_pct": 0.0},
            )
        return ProbeResult(
            target_id=target.id,
            kind="icmp",
            checked_at=format_utc(clock.now()),
            status="timeout",
            response_time_ms=elapsed_ms(clock, t0),
            details=f"ICMP echo timeout for {host}",
            meta=base_meta,
        )
    except OSError as exc:
        logger.debug("Native ICMP unavailable for %s (%s); falling back to ping", host, exc)

    try:
        _returncode, stdout = _run_ping(host, timeout_s, timeout_ms)
        parsed = parse_ping_output(stdout)
    except (OSError, subprocess.SubprocessError) as exc:
        return ProbeResult(
            target_id=target.id,
            kind="icmp",
            checked_at=format_utc(clock.now()),
            status="error",
            response_time_ms=elapsed_ms(clock, t0),
            details=f"ping failed: {type(exc).__name__}: {exc}",
            meta=base_meta,
        )

    if parsed.success:
        return ProbeResult(
            target_id=target.id,
            kind="icmp",
            checked_at=format_utc(clock.now()),
            status="success",
            response_time_ms=max(0.0, float(parsed.response_time_ms or 0.0)),
            details=f"ICMP reply from {host}",
            meta={"sent": 1, "received": 1, "packet_loss_pct": 0.0},
        )
    return ProbeResult(
        target_id=target.id,
        kind="icmp",
        checked_at=format_utc(clock.now()),
        status="timeout",
        response_time_ms=elapsed_ms(clock, t0),
        details=f"ICMP echo timeout for {host}",
        meta=base_meta,
    )
