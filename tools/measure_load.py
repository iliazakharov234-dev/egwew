# -*- coding: utf-8 -*-
"""Нагрузочное измерение: 50 целей с интервалом 30 с в течение 10 минут (NFR-01).

Запуск из корня проекта:
    python tools\\measure_load.py
Результат: docs\\test_results\\measure_load.json.
Только стандартная библиотека Python; временные файлы — в %TEMP%.
Длительность измерения — около 10 минут (600 с), запускать один раз.
"""
from __future__ import annotations

import ctypes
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

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from demo import target_app  # noqa: E402
from monitor.config import configure_logging, default_config  # noqa: E402
from monitor.models import SystemClock, TargetInput  # noqa: E402
from monitor.service import MonitorService  # noqa: E402

RESULT_NAME = "measure_load"
TARGETS = 50
INTERVAL_S = 30.0
TIMEOUT_S = 5.0
FAILURE_N = 3
RECOVERY_M = 2
WORKERS = 10
SCHEDULER_TICK_S = 0.1
WINDOW_PLANNED_S = 600.0
# Остановка за 1 с до 600 с исключает неоднозначность 21-го слота (t = 600 с):
# в окне [0, 599) выполняются слоты 0, 30, …, 570 с — ровно 20 прогонов на цель.
MEASURE_WINDOW_S = 599.0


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


def _nearest_rank(values: list[float], p: float) -> float | None:
    data = sorted(float(v) for v in values)
    if not data:
        return None
    rank = math.ceil(round(p * len(data), 9))
    rank = min(max(rank, 1), len(data))
    return float(data[rank - 1])


class _FirstMonotonicClock(SystemClock):
    def __init__(self) -> None:
        self.first_monotonic: float | None = None

    def monotonic(self) -> float:
        value = time.monotonic()
        if self.first_monotonic is None:
            self.first_monotonic = value
        return value


def _make_config(root: Path) -> Any:
    base = default_config()
    return replace(
        base,
        server=replace(base.server, bind_host="127.0.0.1", port=0),
        database=replace(
            base.database,
            path=str(root / "monitor.db"),
            retention_days=30,
            maintenance_interval_s=3600.0,
            heartbeat_interval_s=10.0,
            writer_queue_size=1000,
            busy_timeout_ms=5000,
        ),
        monitoring=replace(
            base.monitoring,
            min_interval_s=5.0,
            default_interval_s=INTERVAL_S,
            default_timeout_s=TIMEOUT_S,
            default_failure_threshold=FAILURE_N,
            default_recovery_threshold=RECOVERY_M,
            workers=WORKERS,
            scheduler_tick_s=SCHEDULER_TICK_S,
        ),
        logging=replace(
            base.logging,
            level="INFO",
            file=str(root / "logs" / "monitor.log"),
            console=False,
        ),
    )


def main() -> int:
    started_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with tempfile.TemporaryDirectory(
        prefix="monitor_measure_load_", ignore_cleanup_errors=True
    ) as tmp:
        root = Path(tmp)
        cfg = _make_config(root)
        configure_logging(cfg)
        stand = target_app.DemoStand(
            host="127.0.0.1", port=0, control_port=0, log_stream=io.StringIO()
        )
        stand.start()
        clock = _FirstMonotonicClock()
        service = MonitorService(cfg, clock=clock)
        stop_elapsed_s = 0.0
        try:
            address = f"http://127.0.0.1:{stand.target_port}/health"
            for index in range(TARGETS):
                service.create_target(
                    TargetInput(
                        name=f"Цель нагрузки {index + 1:02d}",
                        address=address,
                        port=stand.target_port,
                        checks=("tcp", "http"),
                        interval_s=INTERVAL_S,
                        timeout_s=TIMEOUT_S,
                        failure_threshold=FAILURE_N,
                        recovery_threshold=RECOVERY_M,
                        expected_substring="OK",
                        enabled=True,
                    )
                )
            targets_configured = len(service.list_targets())
            service.start()
            anchor = clock.first_monotonic
            if anchor is None:
                anchor = time.monotonic()
            # Периодический краткий вывод в консоль, чтобы было видно ход измерения.
            next_report = 60.0
            while True:
                elapsed = time.monotonic() - anchor
                remaining = MEASURE_WINDOW_S - elapsed
                if remaining <= 0:
                    break
                if elapsed >= next_report:
                    print(
                        f"  ... прошло {elapsed:.0f} с из {WINDOW_PLANNED_S:.0f} с",
                        flush=True,
                    )
                    next_report += 60.0
                time.sleep(min(1.0, remaining))
            stop_begin = time.monotonic()
            service.stop(timeout=5.0, reason="normal")
            stop_elapsed_s = time.monotonic() - stop_begin
            actual_window_s = stop_begin - anchor
            overlaps = service.overlaps_total
            db_path = Path(cfg.database.path)
            conn = sqlite3.connect(str(db_path), timeout=5.0)
            conn.row_factory = sqlite3.Row
            try:
                total_row = conn.execute(
                    "SELECT COUNT(*) AS cnt, SUM(success) AS succ, "
                    "MIN(duration_ms) AS dmin, AVG(duration_ms) AS davg, "
                    "MAX(duration_ms) AS dmax FROM runs"
                ).fetchone()
                executed = int(total_row["cnt"] or 0)
                successes = int(total_row["succ"] or 0)
                durations = [
                    float(r[0])
                    for r in conn.execute("SELECT duration_ms FROM runs ORDER BY id").fetchall()
                ]
                per_target_rows = conn.execute(
                    "SELECT t.id AS id, t.name AS name, COUNT(r.id) AS runs, "
                    "COALESCE(SUM(r.success), 0) AS successes "
                    "FROM targets t LEFT JOIN runs r ON r.target_id = t.id "
                    "GROUP BY t.id ORDER BY t.id"
                ).fetchall()
                per_target = [
                    {
                        "target_id": int(r["id"]),
                        "name": r["name"],
                        "runs": int(r["runs"]),
                        "successes": int(r["successes"]),
                    }
                    for r in per_target_rows
                ]
                failure_rows = conn.execute(
                    "SELECT failure_kind, failure_status, COUNT(*) AS c FROM runs "
                    "WHERE success = 0 GROUP BY failure_kind, failure_status"
                ).fetchall()
                failures_breakdown = [
                    {
                        "failure_kind": r["failure_kind"],
                        "failure_status": r["failure_status"],
                        "count": int(r["c"]),
                    }
                    for r in failure_rows
                ]
                probe_total = int(
                    conn.execute("SELECT COUNT(*) FROM probe_results").fetchone()[0]
                )
                integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
                db_size = db_path.stat().st_size
            finally:
                conn.close()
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

    finished_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    planned_per_target = int(MEASURE_WINDOW_S // INTERVAL_S) + 1  # слоты 0..570 → 20
    planned_total = TARGETS * planned_per_target
    missed = max(0, planned_total - executed)
    target_counts = [p["runs"] for p in per_target]
    all_targets_successes = all(p["successes"] == p["runs"] for p in per_target)
    no_missed_ok = (
        targets_configured == TARGETS
        and executed == planned_total
        and missed == 0
        and all(count == planned_per_target for count in target_counts)
        and overlaps == 0
    )
    successes_ok = executed > 0 and successes == executed and all_targets_successes

    metrics = {
        "targets_tracked": {
            "name": "Число одновременно отслеживаемых целей",
            "value": targets_configured,
            "unit": "цель",
            "requirement": "NFR-01",
            "threshold": f">= {TARGETS}",
            "status": "соответствует" if targets_configured == TARGETS else "не соответствует",
        },
        "planned_runs": {
            "name": "Запланировано прогонов за окно (50 целей × 20 слотов)",
            "value": planned_total,
            "unit": "прогон",
            "requirement": "NFR-01",
            "threshold": f"{planned_total}",
            "status": "соответствует" if planned_total == TARGETS * planned_per_target else "не соответствует",
        },
        "completed_runs": {
            "name": "Выполнено прогонов (записано в БД)",
            "value": executed,
            "unit": "прогон",
            "requirement": "NFR-01",
            "threshold": f"= {planned_total} (без пропусков)",
            "status": "соответствует" if executed == planned_total else "не соответствует",
        },
        "missed_runs": {
            "name": "Пропущено прогонов",
            "value": missed,
            "unit": "прогон",
            "requirement": "NFR-01",
            "threshold": "0",
            "status": "соответствует" if missed == 0 else "не соответствует",
        },
        "successful_runs": {
            "name": "Успешных прогонов к исправному локальному стенду",
            "value": successes,
            "unit": "прогон",
            "requirement": "NFR-01",
            "threshold": f"= {executed} (все выполненные прогоны успешны)",
            "status": "соответствует" if successes_ok else "не соответствует",
        },
        "overlaps": {
            "name": "Наложения прогонов одной цели",
            "value": int(overlaps),
            "unit": "шт.",
            "requirement": "FR-16",
            "threshold": "0",
            "status": "соответствует" if overlaps == 0 else "не соответствует",
        },
    }
    overall = (
        "соответствует"
        if no_missed_ok
        and successes_ok
        and targets_configured == TARGETS
        and overlaps == 0
        else "не соответствует"
    )
    payload = {
        "measurement": RESULT_NAME,
        "title": "Нагрузка: 50 целей с интервалом 30 с в течение 10 минут",
        "timestamp_utc": finished_utc,
        "machine": _machine_info(),
        "parameters": {
            "targets": TARGETS,
            "interval_s": INTERVAL_S,
            "timeout_s": TIMEOUT_S,
            "failure_threshold_n": FAILURE_N,
            "recovery_threshold_m": RECOVERY_M,
            "workers": WORKERS,
            "scheduler_tick_s": SCHEDULER_TICK_S,
            "window_planned_s": WINDOW_PLANNED_S,
            "window_actual_s": round(actual_window_s, 3),
            "planned_per_target": planned_per_target,
            "planned_total": planned_total,
            "measurement_started_utc": started_utc,
            "measurement_finished_utc": finished_utc,
            "service_stop_s": round(stop_elapsed_s, 3),
            "target_checks": ["tcp", "http"],
            "expected_substring": "OK",
            "targets_address": "один локальный DemoStand (127.0.0.1, эфемерный порт), 50 целей на /health",
            "database": "временный каталог %TEMP%/monitor_measure_load_*",
            "note": (
                "Окно 600 с; фактическая остановка выполнена за 1 с до 600 с "
                "(на 599 с), чтобы 21-й слот (t = 600 с) не попал в окно неоднозначно. "
                "В окне [0, 599) плановые моменты 0, 30, …, 570 с дают 20 прогонов на цель."
            ),
            "measurement_definition": (
                "Плановые моменты: t0 + 30k, где t0 — первый вызов clock.monotonic() "
                "при планировании в MonitorService.start(); выполненные прогоны — строки runs "
                "в БД после остановки сервиса."
            ),
        },
        "raw": {
            "planned_total": planned_total,
            "executed_total": executed,
            "missed_total": missed,
            "successful_total": successes,
            "failed_total": executed - successes,
            "planned_per_target": planned_per_target,
            "per_target_min": min(target_counts) if target_counts else 0,
            "per_target_max": max(target_counts) if target_counts else 0,
            "per_target_avg": round(statistics.fmean(target_counts), 3) if target_counts else 0.0,
            "per_target": per_target,
            "failures_breakdown": failures_breakdown,
            "overlaps_total": int(overlaps),
            "probe_results_total": probe_total,
            "duration_ms": {
                "min": round(min(durations), 3) if durations else None,
                "avg": round(statistics.fmean(durations), 3) if durations else None,
                "max": round(max(durations), 3) if durations else None,
                "p95": round(_nearest_rank(durations, 0.95), 3) if durations else None,
            },
            "db_size_mb": round(db_size / (1024 ** 2), 3),
            "integrity_check": integrity,
            "service_stop_s": round(stop_elapsed_s, 3),
        },
        "metrics": metrics,
        "requirements": ["NFR-01", "FR-16"],
        "status": overall,
    }
    result_dir = ROOT / "docs" / "test_results"
    result_dir.mkdir(parents=True, exist_ok=True)
    out_path = result_dir / f"{RESULT_NAME}.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print("Нагрузочное измерение 50 целей с интервалом 30 с (NFR-01):")
    print(
        f"  окно {actual_window_s:.1f} с; запланировано {planned_total}, "
        f"выполнено {executed}, пропущено {missed}, успешных {successes}"
    )
    print(
        f"  прогонов на цель: мин {payload['raw']['per_target_min']}, "
        f"среднее {payload['raw']['per_target_avg']}, макс {payload['raw']['per_target_max']}; "
        f"наложений {overlaps}"
    )
    if failures_breakdown:
        print(f"  неуспешные прогоны: {failures_breakdown}")
    print(f"  статус: {overall}")
    print(f"  результат сохранён: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
