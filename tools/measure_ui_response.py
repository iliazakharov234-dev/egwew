# -*- coding: utf-8 -*-
"""Измерение времени ответа API: история за сутки и график за 30 дней.

Запуск из корня проекта:
    python tools\\measure_ui_response.py
Результат: docs\\test_results\\measure_ui_response.json.
Только стандартная библиотека Python; временные файлы — в %TEMP%.
"""
from __future__ import annotations

import ctypes
import http.client
import json
import logging
import math
import os
import platform
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from monitor.config import configure_logging, default_config  # noqa: E402
from monitor.models import TargetInput, format_utc  # noqa: E402
from monitor.service import MonitorService  # noqa: E402
from monitor.web.server import WebServer  # noqa: E402

RESULT_NAME = "measure_ui_response"
DATA_DAYS = 30
INTERVAL_S = 30
REPEATS = 12
LIMIT_MS = 1000.0
PROBES_PER_RUN = 3
ADMIN_USERNAME = "measure_admin"
ADMIN_PASSWORD = "Measure-Ui-Pass-123"


def _physical_cores() -> int | None:
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        result = subprocess.run(
            [
                "powershell", "-NoProfile", "-Command",
                "(Get-CimInstance Win32_Processor | Select-Object -First 1).NumberOfCores",
            ],
            capture_output=True, text=True, timeout=10, creationflags=flags,
        )
        text = result.stdout.strip()
        return int(text) if text.isdigit() else None
    except Exception:
        return None


def _machine_info() -> dict[str, Any]:
    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    memory = MEMORYSTATUSEX()
    memory.dwLength = ctypes.sizeof(memory)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory))
    processor = platform.processor() or ""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
        ) as key:
            processor = str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
    except Exception:
        pass
    version = sys.getwindowsversion()
    return {
        "os": platform.platform(),
        "windows_version": f"{version.major}.{version.minor}.{version.build}",
        "processor": processor,
        "cpu_physical_cores": _physical_cores(),
        "cpu_logical_processors": os.cpu_count(),
        "memory_total_gb": round(memory.ullTotalPhys / (1024 ** 3), 2),
        "python_version": platform.python_version(),
    }


def _close_logs() -> None:
    root_logger = logging.getLogger()
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass


def _nearest_rank(values: list[float], p: float) -> float:
    data = sorted(float(v) for v in values)
    if not data:
        raise ValueError("empty values")
    rank = math.ceil(round(p * len(data), 9))
    rank = min(max(rank, 1), len(data))
    return float(data[rank - 1])


def _make_config(root: Path) -> Any:
    base = default_config()
    return replace(
        base,
        server=replace(base.server, bind_host="127.0.0.1", port=0),
        database=replace(
            base.database,
            path=str(root / "monitor.db"),
            maintenance_interval_s=36000.0,
            heartbeat_interval_s=5.0,
        ),
        monitoring=replace(
            base.monitoring,
            min_interval_s=0.05,
            default_interval_s=0.3,
            default_timeout_s=0.5,
            workers=10,
            scheduler_tick_s=0.02,
        ),
        logging=replace(
            base.logging,
            level="WARNING",
            file=str(root / "logs" / "monitor.log"),
            console=False,
        ),
    )


class _Resp:
    def __init__(self, status: int, headers: list[tuple[str, str]], body: bytes) -> None:
        self.status = status
        self.headers = headers
        self.body = body

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")

    def json(self) -> Any:
        return json.loads(self.text)

    def header(self, name: str, default: Any = None) -> Any:
        target = name.lower()
        for key, value in self.headers:
            if key.lower() == target:
                return value
        return default

    def cookies(self) -> dict[str, str]:
        result: dict[str, str] = {}
        for key, value in self.headers:
            if key.lower() == "set-cookie":
                first = value.split(";", 1)[0]
                if "=" in first:
                    ck, cv = first.split("=", 1)
                    result[ck.strip()] = cv.strip()
        return result


def _http(port: int, method: str, path: str, *, json_body: Any = None,
          headers: dict[str, str] | None = None,
          cookies: dict[str, str] | None = None,
          timeout: float = 10.0) -> _Resp:
    request_headers = dict(headers or {})
    body = None
    if json_body is not None:
        body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")
    if cookies:
        request_headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=request_headers)
        resp = conn.getresponse()
        data = resp.read()
        return _Resp(resp.status, resp.getheaders(), data)
    finally:
        conn.close()


def _generate_data(db_path: Path, target_id: int, end_dt: datetime) -> dict[str, Any]:
    start_dt = end_dt - timedelta(days=DATA_DAYS)
    total = int((end_dt - start_dt).total_seconds() // INTERVAL_S) + 1
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    try:
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("BEGIN")
        run_rows = []
        probe_rows = []
        base_ts = start_dt
        for index in range(total):
            run_id = index + 1
            started_at = format_utc(base_ts + timedelta(seconds=index * INTERVAL_S))
            duration_ms = round(14.0 + (index % 37) * 0.9, 3)
            run_rows.append((run_id, target_id, started_at, duration_ms, 1, "success", None, None))
            dns_ms = round(1.0 + (index % 11) * 0.15, 3)
            tcp_ms = round(0.7 + (index % 7) * 0.12, 3)
            http_ms = round(10.0 + (index % 41) * 0.8, 3)
            probe_rows.append(
                (
                    run_id, target_id, "dns", started_at, "success", dns_ms,
                    "Resolved example.local to 127.0.0.1",
                    '{"ip":"127.0.0.1","addresses":["127.0.0.1"]}',
                )
            )
            probe_rows.append(
                (
                    run_id, target_id, "tcp", started_at, "success", tcp_ms,
                    "TCP connection to 127.0.0.1:443 succeeded",
                    '{"peer":"127.0.0.1:443"}',
                )
            )
            probe_rows.append(
                (
                    run_id, target_id, "http", started_at, "success", http_ms,
                    "HTTP 200, content OK",
                    '{"http_status":200,"url":"https://example.local/health","content_ok":true,"tls_error":null}',
                )
            )
            if len(run_rows) >= 4000:
                conn.executemany(
                    "INSERT INTO runs (id, target_id, started_at, duration_ms, success, "
                    "status, failure_kind, failure_status) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    run_rows,
                )
                conn.executemany(
                    "INSERT INTO probe_results (run_id, target_id, kind, checked_at, status, "
                    "response_time_ms, details, meta_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    probe_rows,
                )
                run_rows.clear()
                probe_rows.clear()
        if run_rows:
            conn.executemany(
                "INSERT INTO runs (id, target_id, started_at, duration_ms, success, "
                "status, failure_kind, failure_status) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                run_rows,
            )
            conn.executemany(
                "INSERT INTO probe_results (run_id, target_id, kind, checked_at, status, "
                "response_time_ms, details, meta_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                probe_rows,
            )
        conn.commit()
        runs = int(conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0])
        probes = int(conn.execute("SELECT COUNT(*) FROM probe_results").fetchone()[0])
    finally:
        conn.close()
    return {
        "runs_inserted": total,
        "runs_in_db": runs,
        "probes_in_db": probes,
        "data_start_utc": format_utc(start_dt),
        "data_end_utc": format_utc(end_dt),
    }


def main() -> int:
    with tempfile.TemporaryDirectory(
        prefix="monitor_measure_ui_", ignore_cleanup_errors=True
    ) as tmp:
        root = Path(tmp)
        cfg = _make_config(root)
        configure_logging(cfg)
        service = MonitorService(cfg)
        web: WebServer | None = None
        try:
            target = service.create_target(
                TargetInput(
                    name="Цель измерения отклика API",
                    address="https://example.local/health",
                    port=443,
                    checks=("dns", "tcp", "http"),
                    interval_s=30.0,
                    timeout_s=5.0,
                    failure_threshold=3,
                    recovery_threshold=2,
                    expected_substring="OK",
                    enabled=False,
                )
            )
            service.create_user(ADMIN_USERNAME, ADMIN_PASSWORD, "admin")
            end_dt = datetime.now(timezone.utc).replace(microsecond=0)
            data_info = _generate_data(Path(cfg.database.path), target.id, end_dt)
            db_size = Path(cfg.database.path).stat().st_size
            web = WebServer(service, cfg, host="127.0.0.1", port=0)
            web.start()
            port = int(web.port)

            # Вход администратора по HTTP с CSRF.
            csrf_resp = _http(port, "GET", "/api/auth/csrf")
            assert csrf_resp.status == 200, csrf_resp.text
            pre_token = csrf_resp.json()["csrf_token"]
            pre_cookie = csrf_resp.cookies().get("monitor_csrf", pre_token)
            login_resp = _http(
                port,
                "POST",
                "/api/auth/login",
                json_body={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
                headers={"X-CSRF-Token": pre_token},
                cookies={"monitor_csrf": pre_cookie},
            )
            assert login_resp.status == 200, login_resp.text
            session_cookie = login_resp.cookies()["monitor_session"]
            csrf_token = login_resp.json()["csrf_token"]
            cookies = {"monitor_session": session_cookie, "monitor_csrf": csrf_token}

            to_iso = format_utc(end_dt)
            from_24h_iso = format_utc(end_dt - timedelta(hours=24))
            from_30d_iso = format_utc(end_dt - timedelta(days=30))
            history_path = (
                f"/api/targets/{target.id}/history?from={from_24h_iso}&to={to_iso}"
                "&limit=100&offset=0"
            )
            chart_path = (
                f"/api/targets/{target.id}/chart?from={from_30d_iso}&to={to_iso}"
            )

            # Контрольные числа из БД для проверки корректности ответов.
            conn = sqlite3.connect(str(cfg.database.path), timeout=5.0)
            try:
                expected_history_total = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM runs WHERE target_id = ? AND started_at >= ? AND started_at <= ?",
                        (target.id, from_24h_iso, to_iso),
                    ).fetchone()[0]
                )
                expected_chart_total = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM runs WHERE target_id = ? AND started_at >= ? AND started_at <= ?",
                        (target.id, from_30d_iso, to_iso),
                    ).fetchone()[0]
                )
            finally:
                conn.close()

            def timed_get(path: str) -> tuple[float, _Resp]:
                began = time.perf_counter()
                resp = _http(port, "GET", path, cookies=cookies, timeout=10.0)
                elapsed_ms = (time.perf_counter() - began) * 1000.0
                return elapsed_ms, resp

            # Прогрев и проверка корректности ответов (в статистику не входит).
            warm_history_ms, history_resp = timed_get(history_path)
            history_json = history_resp.json()
            history_ok = (
                history_resp.status == 200
                and isinstance(history_json.get("items"), list)
                and len(history_json["items"]) == 100
                and int(history_json.get("total", -1)) == expected_history_total
            )
            warm_chart_ms, chart_resp = timed_get(chart_path)
            chart_json = chart_resp.json()
            chart_points = chart_json.get("points", [])
            chart_sum = sum(int(p.get("total_runs", 0)) for p in chart_points)
            chart_ok = (
                chart_resp.status == 200
                and isinstance(chart_points, list)
                and len(chart_points) > 0
                and chart_sum == expected_chart_total
            )

            history_samples: list[dict[str, Any]] = []
            for index in range(1, REPEATS + 1):
                elapsed_ms, resp = timed_get(history_path)
                ok = resp.status == 200 and resp.json().get("total") == expected_history_total
                history_samples.append(
                    {
                        "repeat": index,
                        "elapsed_ms": round(elapsed_ms, 3),
                        "status_http": resp.status,
                        "ok": bool(ok),
                        "response_bytes": len(resp.body),
                    }
                )
            chart_samples: list[dict[str, Any]] = []
            for index in range(1, REPEATS + 1):
                elapsed_ms, resp = timed_get(chart_path)
                ok = resp.status == 200 and isinstance(resp.json().get("points"), list)
                chart_samples.append(
                    {
                        "repeat": index,
                        "elapsed_ms": round(elapsed_ms, 3),
                        "status_http": resp.status,
                        "ok": bool(ok),
                        "response_bytes": len(resp.body),
                    }
                )
            web.stop(timeout=3.0)
            web = None
        finally:
            if web is not None:
                try:
                    web.stop(timeout=3.0)
                except Exception:
                    pass
            try:
                service.stop(timeout=3.0)
            except Exception:
                pass
            _close_logs()

    history_values = [s["elapsed_ms"] for s in history_samples]
    chart_values = [s["elapsed_ms"] for s in chart_samples]
    checks_ok = bool(history_ok and chart_ok) and all(
        s["ok"] for s in history_samples + chart_samples
    )
    history_max = max(history_values)
    chart_max = max(chart_values)
    history_ok_limit = checks_ok and history_max <= LIMIT_MS
    chart_ok_limit = checks_ok and chart_max <= LIMIT_MS

    def metric(values: list[float], name: str, ok: bool) -> dict[str, Any]:
        return {
            "name": name,
            "value": round(max(values), 3),
            "unit": "мс",
            "min": round(min(values), 3),
            "avg": round(statistics.fmean(values), 3),
            "max": round(max(values), 3),
            "p95": round(_nearest_rank(values, 0.95), 3),
            "requirement": "NFR-06",
            "threshold": f"<= {LIMIT_MS:.0f} мс",
            "status": "соответствует" if ok else "не соответствует",
        }

    metrics = {
        "history_24h_ms": metric(
            history_values, "История прогонов за сутки (limit=100, offset=0)", history_ok_limit
        ),
        "chart_30d_ms": metric(
            chart_values, "Данные графика времени ответа за 30 суток (240 точек)", chart_ok_limit
        ),
    }
    overall = (
        "соответствует"
        if all(m["status"] == "соответствует" for m in metrics.values())
        else "не соответствует"
    )
    payload = {
        "measurement": RESULT_NAME,
        "title": "Время ответа API: история за сутки и график за 30 дней",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "machine": _machine_info(),
        "parameters": {
            "repeats": REPEATS,
            "limit_ms": LIMIT_MS,
            "data_days": DATA_DAYS,
            "interval_s": INTERVAL_S,
            "probes_per_run": PROBES_PER_RUN,
            "generated_data": data_info,
            "db_size_mb": round(db_size / (1024 ** 2), 2),
            "from_24h": from_24h_iso,
            "from_30d": from_30d_iso,
            "to": to_iso,
            "history_endpoint": history_path,
            "chart_endpoint": chart_path,
            "expected_history_total": expected_history_total,
            "expected_chart_total": expected_chart_total,
            "history_payload_ok": bool(history_ok),
            "chart_payload_ok": bool(chart_ok),
            "auth": "HTTP GET с cookie сессии администратора (вход POST /api/auth/login с CSRF)",
            "database": "временный каталог %TEMP%/monitor_measure_ui_* (данные подготовлены прямым INSERT)",
            "ports": "эфемерный (0): WebServer",
            "measurement_definition": (
                "time.perf_counter вокруг полного HTTP-запроса и чтения тела ответа; "
                "первый запрос каждого эндпоинта — прогрев и в статистику не входит"
            ),
            "warmup_ms": {
                "history_24h": round(warm_history_ms, 3),
                "chart_30d": round(warm_chart_ms, 3),
            },
        },
        "raw": {
            "history_samples": history_samples,
            "chart_samples": chart_samples,
            "history_response_bytes": history_samples[0]["response_bytes"] if history_samples else None,
            "chart_response_bytes": chart_samples[0]["response_bytes"] if chart_samples else None,
            "chart_points_count": len(chart_points),
            "chart_bucket_s": chart_json.get("bucket_s"),
            "chart_sum_total_runs": chart_sum,
        },
        "metrics": metrics,
        "requirements": ["NFR-06"],
        "status": overall,
    }
    result_dir = ROOT / "docs" / "test_results"
    result_dir.mkdir(parents=True, exist_ok=True)
    out_path = result_dir / f"{RESULT_NAME}.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print("Измерение отклика API (NFR-06):")
    print(
        f"  история за сутки: мин {min(history_values):.1f} мс, "
        f"среднее {statistics.fmean(history_values):.1f} мс, "
        f"p95 {_nearest_rank(history_values, 0.95):.1f} мс, макс {history_max:.1f} мс"
    )
    print(
        f"  график за 30 дней: мин {min(chart_values):.1f} мс, "
        f"среднее {statistics.fmean(chart_values):.1f} мс, "
        f"p95 {_nearest_rank(chart_values, 0.95):.1f} мс, макс {chart_max:.1f} мс"
    )
    print(f"  статус: {overall} (порог {LIMIT_MS:.0f} мс)")
    print(f"  результат сохранён: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
