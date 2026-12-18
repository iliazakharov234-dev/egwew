# -*- coding: utf-8 -*-
"""Измерение времени запуска системы до первой проверки и времени остановки.

Запуск из корня проекта:
    python tools\\measure_lifecycle.py
Результат: docs\\test_results\\measure_lifecycle.json.
Только стандартная библиотека Python; временные файлы — в %TEMP%.
"""
from __future__ import annotations

import ctypes
import io
import json
import logging
import os
import platform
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
from monitor.models import TargetInput  # noqa: E402
from monitor.service import MonitorService  # noqa: E402
from monitor.web.server import WebServer  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")

RESULT_NAME = "measure_lifecycle"
REPEATS = 5
LIMIT_S = 5.0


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
    physical = _physical_cores()
    return {
        "os": platform.platform(),
        "windows_version": f"{version.major}.{version.minor}.{version.build}",
        "processor": processor,
        "cpu_physical_cores": physical,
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
            default_interval_s=0.3,
            default_timeout_s=0.5,
            default_failure_threshold=3,
            default_recovery_threshold=2,
            workers=10,
            scheduler_tick_s=0.02,
        ),
        logging=replace(
            base.logging,
            level="INFO",
            file=str(root / "logs" / "monitor.log"),
            console=False,
        ),
    )


def _wait_condition(predicate, timeout: float, interval: float = 0.005) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if predicate():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


def main() -> int:
    samples: list[dict[str, Any]] = []
    for attempt in range(1, REPEATS + 1):
        with tempfile.TemporaryDirectory(
            prefix="monitor_measure_lifecycle_", ignore_cleanup_errors=True
        ) as tmp:
            root = Path(tmp)
            cfg = _make_config(root)
            configure_logging(cfg)
            stand = target_app.DemoStand(
                host="127.0.0.1", port=0, control_port=0, log_stream=io.StringIO()
            )
            stand.start()
            service = MonitorService(cfg)
            web: WebServer | None = None
            try:
                service.create_target(
                    TargetInput(
                        name="Цель жизненного цикла",
                        address=f"http://127.0.0.1:{stand.target_port}/health",
                        port=stand.target_port,
                        checks=("tcp", "http"),
                        interval_s=30.0,
                        timeout_s=5.0,
                        failure_threshold=3,
                        recovery_threshold=2,
                        expected_substring="OK",
                    )
                )
                start_begin = time.monotonic()
                service.start()
                web = WebServer(service, cfg, host="127.0.0.1", port=0)
                web.start()
                first_run_done = _wait_condition(
                    lambda: int(
                        _count_runs(cfg) >= 1
                    ),
                    10.0,
                )
                first_check_s = time.monotonic() - start_begin
                if not first_run_done:
                    raise RuntimeError("первый прогон не записан за 10 с")
                stop_begin = time.monotonic()
                service.stop(timeout=5.0, reason="normal")
                service_stop_s = time.monotonic() - stop_begin
                web_stop_begin = time.monotonic()
                web.stop(timeout=5.0)
                web_stop_s = time.monotonic() - web_stop_begin
                web = None
                stop_total_s = service_stop_s + web_stop_s
                samples.append(
                    {
                        "attempt": attempt,
                        "start_to_first_check_s": round(first_check_s, 4),
                        "service_stop_s": round(service_stop_s, 4),
                        "web_stop_s": round(web_stop_s, 4),
                        "stop_total_s": round(stop_total_s, 4),
                        "stop_limit_ok": first_check_s <= LIMIT_S
                        and service_stop_s <= LIMIT_S
                        and stop_total_s <= LIMIT_S,
                    }
                )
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
                try:
                    stand.stop(timeout=2.0)
                except Exception:
                    pass
                _close_logs()

    first_values = [s["start_to_first_check_s"] for s in samples]
    stop_values = [s["stop_total_s"] for s in samples]
    service_stop_values = [s["service_stop_s"] for s in samples]
    web_stop_values = [s["web_stop_s"] for s in samples]
    max_first = max(first_values)
    max_stop = max(stop_values)

    def metric(value: float, limit: float, requirement: str, name: str) -> dict[str, Any]:
        return {
            "name": name,
            "value": round(value, 4),
            "unit": "с",
            "requirement": requirement,
            "threshold": f"<= {limit} с",
            "status": "соответствует" if value <= limit else "не соответствует",
        }

    metrics = {
        "start_to_first_check_max_s": metric(
            max_first, LIMIT_S, "NFR-07", "Максимальное время от запуска до первой проверки"
        ),
        "stop_total_max_s": metric(
            max_stop, LIMIT_S, "NFR-07", "Максимальное суммарное время остановки (сервис + веб)"
        ),
        "service_stop_max_s": metric(
            max(service_stop_values), LIMIT_S, "NFR-07",
            "Максимальное время остановки MonitorService",
        ),
        "web_stop_max_s": metric(
            max(web_stop_values), LIMIT_S, "NFR-07",
            "Максимальное время остановки WebServer",
        ),
    }
    overall = (
        "соответствует"
        if all(m["status"] == "соответствует" for m in metrics.values())
        else "не соответствует"
    )
    payload = {
        "measurement": RESULT_NAME,
        "title": "Время запуска до первой проверки и время остановки системы",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "machine": _machine_info(),
        "parameters": {
            "repeats": REPEATS,
            "limit_s": LIMIT_S,
            "target_checks": ["tcp", "http"],
            "target_interval_s": 30.0,
            "target_timeout_s": 5.0,
            "min_interval_s": 0.05,
            "database": "временный каталог %TEMP%/monitor_measure_lifecycle_*",
            "ports": "эпизодические (0): WebServer и DemoStand",
            "measurement_definition": (
                "От начала service.start()+WebServer.start() до появления первой строки runs; "
                "остановка — последовательный вызов service.stop(timeout=5) и web.stop(timeout=5)"
            ),
        },
        "raw": {
            "samples": samples,
            "start_to_first_check_s": {
                "min": min(first_values),
                "avg": round(statistics.fmean(first_values), 4),
                "max": max_first,
            },
            "stop_total_s": {
                "min": min(stop_values),
                "avg": round(statistics.fmean(stop_values), 4),
                "max": max_stop,
            },
        },
        "metrics": metrics,
        "requirements": ["NFR-07"],
        "status": overall,
    }
    result_dir = ROOT / "docs" / "test_results"
    result_dir.mkdir(parents=True, exist_ok=True)
    out_path = result_dir / f"{RESULT_NAME}.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print("Измерение жизненного цикла системы (NFR-07):")
    print(
        f"  запуск до первой проверки: мин {min(first_values):.3f} с, "
        f"среднее {statistics.fmean(first_values):.3f} с, макс {max_first:.3f} с "
        f"(порог {LIMIT_S:.0f} с)"
    )
    print(
        f"  остановка (сервис+веб): мин {min(stop_values):.3f} с, "
        f"среднее {statistics.fmean(stop_values):.3f} с, макс {max_stop:.3f} с "
        f"(порог {LIMIT_S:.0f} с)"
    )
    print(f"  статус: {overall}")
    print(f"  результат сохранён: {out_path}")
    return 0


def _count_runs(cfg: Any) -> int:
    import sqlite3

    conn = sqlite3.connect(str(cfg.database.path), timeout=5.0)
    try:
        row = conn.execute("SELECT COUNT(*) FROM runs").fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
