# -*- coding: utf-8 -*-
"""Измерение времени обнаружения отказа и восстановления (20 попыток).

Запуск из корня проекта:
    python tools\\measure_detection.py
Результат: docs\\test_results\\measure_detection.json.
Только стандартная библиотека Python; временные файлы — в %TEMP%.
"""
from __future__ import annotations

import ctypes
import http.client
import io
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
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from demo import target_app  # noqa: E402
from monitor.config import configure_logging, default_config  # noqa: E402
from monitor.models import TargetInput, format_utc, parse_utc  # noqa: E402
from monitor.service import MonitorService  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")

RESULT_NAME = "measure_detection"
ATTEMPTS = 20
INTERVAL_S = 1.0
TIMEOUT_S = 0.5
N_THRESHOLD = 3
M_THRESHOLD = 2
SCHEDULER_TICK_S = 0.1
BOUND_S = N_THRESHOLD * INTERVAL_S + TIMEOUT_S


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
            maintenance_interval_s=3600.0,
            heartbeat_interval_s=0.5,
        ),
        monitoring=replace(
            base.monitoring,
            min_interval_s=0.05,
            default_interval_s=INTERVAL_S,
            default_timeout_s=TIMEOUT_S,
            default_failure_threshold=N_THRESHOLD,
            default_recovery_threshold=M_THRESHOLD,
            workers=10,
            scheduler_tick_s=SCHEDULER_TICK_S,
        ),
        logging=replace(
            base.logging,
            level="INFO",
            file=str(root / "logs" / "monitor.log"),
            console=False,
        ),
    )


def _incident_row(db_path: str, incident_id: int | None = None) -> dict[str, Any] | None:
    conn = sqlite3.connect(db_path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        if incident_id is None:
            row = conn.execute(
                "SELECT id, opened_at, closed_at, reason_kind, reason_status "
                "FROM incidents ORDER BY id DESC LIMIT 1"
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT id, opened_at, closed_at, reason_kind, reason_status "
                "FROM incidents WHERE id = ?",
                (int(incident_id),),
            ).fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


def _stand_ctl(stand: Any, method: str, path: str, payload: Any = None,
               timeout: float = 2.0) -> tuple[int, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", stand.control_port, timeout=timeout)
    try:
        body = None
        headers: dict[str, str] = {}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            parsed = raw.decode("utf-8", "replace")
        return resp.status, parsed
    finally:
        conn.close()


def _wait_state(service: MonitorService, target_id: int, desired: str,
                timeout_s: float) -> tuple[bool, float]:
    began = time.monotonic()
    deadline = began + timeout_s
    while time.monotonic() < deadline:
        try:
            if service.get_status(target_id).state == desired:
                return True, time.monotonic() - began
        except Exception:
            pass
        time.sleep(0.008)
    return False, time.monotonic() - began


def main() -> int:
    attempts_data: list[dict[str, Any]] = []
    interrupted_error = ""
    with tempfile.TemporaryDirectory(
        prefix="monitor_measure_detection_", ignore_cleanup_errors=True
    ) as tmp:
        root = Path(tmp)
        cfg = _make_config(root)
        configure_logging(cfg)
        stand = target_app.DemoStand(
            host="127.0.0.1", port=0, control_port=0, log_stream=io.StringIO()
        )
        stand.start()
        service = MonitorService(cfg)
        try:
            target = service.create_target(
                TargetInput(
                    name="Цель измерения обнаружения",
                    address=f"http://127.0.0.1:{stand.target_port}/health",
                    port=stand.target_port,
                    checks=("http",),
                    interval_s=INTERVAL_S,
                    timeout_s=TIMEOUT_S,
                    failure_threshold=N_THRESHOLD,
                    recovery_threshold=M_THRESHOLD,
                    expected_substring="OK",
                )
            )
            service.start()
            ok_up, _ = _wait_state(service, target.id, "UP", 8.0)
            if not ok_up:
                raise RuntimeError("цель не перешла в UP до начала измерений")
            db_path = str(cfg.database.path)
            for attempt in range(1, ATTEMPTS + 1):
                # --- отказ: перевод стенда в error 503 ---
                switch_error_dt = format_utc(datetime.now(timezone.utc))
                switch_error_mono = time.monotonic()
                code, _ = _stand_ctl(
                    stand, "PUT", "/control/mode", {"mode": "error", "error_code": 503}
                )
                if code != 200:
                    raise RuntimeError(f"стенд не переключился в error: {code}")
                opened = False
                deadline = time.monotonic() + 7.0
                open_status = None
                while time.monotonic() < deadline:
                    open_status = service.get_status(target.id)
                    if open_status.state == "DOWN" and open_status.open_incident_id:
                        opened = True
                        break
                    time.sleep(0.008)
                observed_open_mono = time.monotonic()
                open_latency = observed_open_mono - switch_error_mono
                if not opened or open_status is None:
                    attempts_data.append(
                        {
                            "attempt": attempt,
                            "error": "инцидент не открылся за 7 с",
                            "switch_error_utc": switch_error_dt,
                            "open_latency_s": round(open_latency, 4),
                        }
                    )
                    interrupted_error = f"попытка {attempt}: инцидент не открылся"
                    break
                incident_id = int(open_status.open_incident_id)
                open_row = _incident_row(db_path, incident_id)
                # --- восстановление: перевод стенда в normal ---
                switch_normal_dt = format_utc(datetime.now(timezone.utc))
                switch_normal_mono = time.monotonic()
                code, _ = _stand_ctl(stand, "PUT", "/control/mode", {"mode": "normal"})
                if code != 200:
                    raise RuntimeError(f"стенд не переключился в normal: {code}")
                closed = False
                deadline = time.monotonic() + 7.0
                close_status = None
                while time.monotonic() < deadline:
                    close_status = service.get_status(target.id)
                    row = _incident_row(db_path, incident_id)
                    if (
                        close_status.state == "UP"
                        and row is not None
                        and row["closed_at"] is not None
                    ):
                        closed = True
                        break
                    time.sleep(0.008)
                observed_close_mono = time.monotonic()
                close_latency = observed_close_mono - switch_normal_mono
                if not closed or close_status is None:
                    attempts_data.append(
                        {
                            "attempt": attempt,
                            "error": "инцидент не закрылся за 7 с",
                            "switch_normal_utc": switch_normal_dt,
                            "close_latency_s": round(close_latency, 4),
                        }
                    )
                    interrupted_error = f"попытка {attempt}: инцидент не закрылся"
                    break
                closed_row = _incident_row(db_path, incident_id)
                assert open_row is not None and closed_row is not None
                db_open_latency = (
                    parse_utc(str(open_row["opened_at"])) - parse_utc(switch_error_dt)
                ).total_seconds()
                db_close_latency = (
                    parse_utc(str(closed_row["closed_at"])) - parse_utc(switch_normal_dt)
                ).total_seconds()
                attempts_data.append(
                    {
                        "attempt": attempt,
                        "incident_id": incident_id,
                        "switch_error_utc": switch_error_dt,
                        "opened_at": open_row["opened_at"],
                        "open_latency_s": round(open_latency, 4),
                        "db_open_latency_s": round(db_open_latency, 3),
                        "reason_kind": open_row["reason_kind"],
                        "reason_status": open_row["reason_status"],
                        "switch_normal_utc": switch_normal_dt,
                        "closed_at": closed_row["closed_at"],
                        "close_latency_s": round(close_latency, 4),
                        "db_close_latency_s": round(db_close_latency, 3),
                        "db_incident_duration_s": round(
                            (
                                parse_utc(str(closed_row["closed_at"]))
                                - parse_utc(str(open_row["opened_at"]))
                            ).total_seconds(),
                            3,
                        ),
                    }
                )
            overlaps = service.overlaps_total
            service.stop(timeout=3.0)
        finally:
            try:
                service.stop(timeout=3.0)
            except Exception:
                pass
            try:
                stand.stop(timeout=2.0)
            except Exception:
                pass
            _close_logs()

    open_values = [float(a["open_latency_s"]) for a in attempts_data if "open_latency_s" in a]
    close_values = [float(a["close_latency_s"]) for a in attempts_data if "close_latency_s" in a]
    db_open_values = [float(a["db_open_latency_s"]) for a in attempts_data if "db_open_latency_s" in a]
    db_close_values = [float(a["db_close_latency_s"]) for a in attempts_data if "db_close_latency_s" in a]
    reasons_ok = all(
        a.get("reason_kind") == "http" and a.get("reason_status") == "http_error"
        for a in attempts_data
        if "incident_id" in a
    )
    completed_attempts = sum(1 for a in attempts_data if "close_latency_s" in a)
    max_open = max(open_values) if open_values else float("inf")
    max_close = max(close_values) if close_values else float("inf")
    open_ok = completed_attempts == ATTEMPTS and max_open < BOUND_S and reasons_ok and not interrupted_error
    close_ok = completed_attempts == ATTEMPTS and max_close < BOUND_S and not interrupted_error

    def latency_metric(values: list[float], requirement: str, title: str, ok: bool) -> dict[str, Any]:
        ordered = sorted(values)
        return {
            "name": title,
            "value": round(max(ordered), 4) if ordered else None,
            "unit": "с",
            "min": round(ordered[0], 4) if ordered else None,
            "avg": round(statistics.fmean(ordered), 4) if ordered else None,
            "max": round(ordered[-1], 4) if ordered else None,
            "p95": round(_nearest_rank(ordered, 0.95), 4) if ordered else None,
            "requirement": requirement,
            "threshold": f"< {BOUND_S:.3f} с (N×I+T = {N_THRESHOLD}×{INTERVAL_S}+{TIMEOUT_S})",
            "status": "соответствует" if ok else "не соответствует",
        }

    metrics = {
        "open_latency_s": latency_metric(
            open_values, "NFR-04",
            "Время от перевода стенда в error 503 до открытия инцидента", open_ok,
        ),
        "close_latency_s": latency_metric(
            close_values, "NFR-04",
            "Время от возврата стенда в normal до закрытия инцидента", close_ok,
        ),
        "open_latency_db_s": latency_metric(
            db_open_values, "NFR-04",
            "Оценка по меткам БД incidents.opened_at (дискретность 1 с)", open_ok,
        ),
        "close_latency_db_s": latency_metric(
            db_close_values, "NFR-04",
            "Оценка по меткам БД incidents.closed_at (дискретность 1 с)", close_ok,
        ),
        "completed_attempts": {
            "name": "Число завершённых попыток (открытие + закрытие)",
            "value": completed_attempts,
            "unit": "попытка",
            "requirement": "NFR-04",
            "threshold": str(ATTEMPTS),
            "status": "соответствует" if completed_attempts == ATTEMPTS else "не соответствует",
        },
    }
    overall = (
        "соответствует"
        if all(m["status"] == "соответствует" for m in metrics.values())
        else "не соответствует"
    )
    payload = {
        "measurement": RESULT_NAME,
        "title": "Время обнаружения отказа и восстановления цели (20 попыток)",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "machine": _machine_info(),
        "parameters": {
            "attempts": ATTEMPTS,
            "interval_s": INTERVAL_S,
            "timeout_s": TIMEOUT_S,
            "failure_threshold_n": N_THRESHOLD,
            "recovery_threshold_m": M_THRESHOLD,
            "scheduler_tick_s": SCHEDULER_TICK_S,
            "bound_s": BOUND_S,
            "bound_formula": "N × интервал + таймаут",
            "target_checks": ["http"],
            "database": "временный каталог %TEMP%/monitor_measure_detection_*",
            "ports": "эфемерные (0): DemoStand",
            "timestamp_resolution_s": 1,
            "measurement_definition": (
                "Основное время измерено монотонными часами: от возврата PUT /control/mode "
                "(error 503 / normal) до наблюдения состояния DOWN с открытым инцидентом "
                "или UP с closed_at (опрос состояния каждые ~8 мс). Дополнительно сохранены "
                "метки incidents.opened_at и incidents.closed_at из БД (точность 1 с, "
                "усечение до секунды); разница с меткой момента переключения даёт оценку "
                "db_*_latency_s с дискретностью ±1 с. Оба значения приведены в raw.attempts."
            ),
        },
        "raw": {
            "attempts": attempts_data,
            "error": interrupted_error or None,
            "reasons_ok": reasons_ok,
            "overlaps": overlaps,
        },
        "metrics": metrics,
        "requirements": ["NFR-04", "FR-18", "FR-19"],
        "status": overall,
    }
    result_dir = ROOT / "docs" / "test_results"
    result_dir.mkdir(parents=True, exist_ok=True)
    out_path = result_dir / f"{RESULT_NAME}.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print("Измерение времени обнаружения отказа и восстановления (NFR-04):")
    if open_values:
        print(
            f"  открытие инцидента, с: мин {min(open_values):.3f}, "
            f"среднее {statistics.fmean(open_values):.3f}, макс {max_open:.3f} "
            f"(порог < {BOUND_S:.3f})"
        )
    if close_values:
        print(
            f"  закрытие инцидента, с: мин {min(close_values):.3f}, "
            f"среднее {statistics.fmean(close_values):.3f}, макс {max_close:.3f} "
            f"(порог < {BOUND_S:.3f})"
        )
    print(f"  завершено попыток: {completed_attempts}/{ATTEMPTS}; статус: {overall}")
    if interrupted_error:
        print(f"  прервано: {interrupted_error}")
    print(f"  результат сохранён: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
