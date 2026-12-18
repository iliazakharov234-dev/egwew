# -*- coding: utf-8 -*-
"""Измерение отклонения фактического запуска проверки от запланированного момента.

Запуск из корня проекта:
    python tools\\measure_jitter.py
Результат: docs\\test_results\\measure_jitter.json.
Только стандартная библиотека Python; временные файлы — в %TEMP%.
"""
from __future__ import annotations

import ctypes
import io
import json
import logging
import math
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
import monitor.probes as probes_module  # noqa: E402
from monitor.config import configure_logging, default_config  # noqa: E402
from monitor.models import SystemClock, TargetInput  # noqa: E402
from monitor.service import MonitorService  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")

RESULT_NAME = "measure_jitter"
INTERVAL_S = 1.0
RUNS_TO_MEASURE = 25
SCHEDULER_TICK_S = 0.1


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
            maintenance_interval_s=3600.0,
            heartbeat_interval_s=0.5,
        ),
        monitoring=replace(
            base.monitoring,
            min_interval_s=0.05,
            default_interval_s=INTERVAL_S,
            default_timeout_s=0.5,
            default_failure_threshold=3,
            default_recovery_threshold=2,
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


def _count_runs(cfg: Any) -> int:
    import sqlite3

    conn = sqlite3.connect(str(cfg.database.path), timeout=5.0)
    try:
        row = conn.execute("SELECT COUNT(*) FROM runs").fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


def main() -> int:
    actual_starts: list[float] = []
    run_results: list[Any] = []
    with tempfile.TemporaryDirectory(
        prefix="monitor_measure_jitter_", ignore_cleanup_errors=True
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
        original_run_run = probes_module.run_run

        def recording_run_run(target: Any, run_clock: Any) -> Any:
            actual_starts.append(time.monotonic())
            result = original_run_run(target, run_clock)
            run_results.append(result)
            return result

        try:
            service.create_target(
                TargetInput(
                    name="Цель измерения джиттера",
                    address=f"http://127.0.0.1:{stand.target_port}/health",
                    port=stand.target_port,
                    checks=("http",),
                    interval_s=INTERVAL_S,
                    timeout_s=0.5,
                    failure_threshold=3,
                    recovery_threshold=2,
                    expected_substring="OK",
                )
            )
            probes_module.run_run = recording_run_run
            service.start()
            anchor = clock.first_monotonic
            if anchor is None:
                raise RuntimeError("не удалось зафиксировать момент планирования")
            deadline = time.monotonic() + 40.0
            while len(actual_starts) < RUNS_TO_MEASURE and time.monotonic() < deadline:
                time.sleep(0.01)
            while _count_runs(cfg) < len(actual_starts) and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(0.2)
            service.stop(timeout=3.0)
            overlaps = service.overlaps_total
            total_runs_db = _count_runs(cfg)
        finally:
            probes_module.run_run = original_run_run
            try:
                service.stop(timeout=3.0)
            except Exception:
                pass
            try:
                stand.stop(timeout=2.0)
            except Exception:
                pass
            _close_logs()

    starts = actual_starts[:RUNS_TO_MEASURE]
    planned_offsets = [k * INTERVAL_S for k in range(len(starts))]
    actual_offsets = [start - anchor for start in starts]
    deviations_s = [actual_offsets[k] - planned_offsets[k] for k in range(len(starts))]
    deviations_ms = [round(d * 1000.0, 3) for d in deviations_s]
    actual_intervals = [
        round(starts[k] - starts[k - 1], 4) for k in range(1, len(starts))
    ]
    interval_errors_ms = [
        round((starts[k] - starts[k - 1] - INTERVAL_S) * 1000.0, 3)
        for k in range(1, len(starts))
    ]
    samples = []
    for index in range(len(starts)):
        samples.append(
            {
                "index": index,
                "planned_offset_s": round(planned_offsets[index], 4),
                "actual_offset_s": round(actual_offsets[index], 4),
                "deviation_ms": deviations_ms[index],
                "actual_interval_s": (
                    round(actual_intervals[index - 1], 4) if index > 0 else None
                ),
                "interval_error_ms": (
                    interval_errors_ms[index - 1] if index > 0 else None
                ),
            }
        )
    abs_dev = [abs(v) for v in deviations_ms]
    max_abs_dev = max(abs_dev) if abs_dev else 0.0
    completed = len(starts)
    planned = RUNS_TO_MEASURE
    missed = max(0, planned - completed)
    failed_runs = sum(1 for r in run_results[:completed] if not getattr(r, "success", False))
    criterion_ok = (
        completed == planned
        and missed == 0
        and max_abs_dev < INTERVAL_S * 1000.0
        and overlaps == 0
    )

    def stat_metric(name: str, value: float, requirement: str, threshold: str,
                    ok: bool, unit: str = "мс") -> dict[str, Any]:
        return {
            "name": name,
            "value": round(value, 3),
            "unit": unit,
            "requirement": requirement,
            "threshold": threshold,
            "status": "соответствует" if ok else "не соответствует",
        }

    metrics = {
        "deviation_min_ms": stat_metric(
            "Минимальное отклонение запуска от планового момента",
            min(deviations_ms) if deviations_ms else 0.0, "FR-15",
            f"|отклонение| < {INTERVAL_S * 1000:.0f} мс (интервал)", criterion_ok,
        ),
        "deviation_avg_ms": stat_metric(
            "Среднее отклонение запуска",
            statistics.fmean(deviations_ms) if deviations_ms else 0.0, "FR-15",
            f"|отклонение| < {INTERVAL_S * 1000:.0f} мс", criterion_ok,
        ),
        "deviation_max_ms": stat_metric(
            "Максимальное отклонение запуска",
            max(deviations_ms) if deviations_ms else 0.0, "FR-15",
            f"|отклонение| < {INTERVAL_S * 1000:.0f} мс", criterion_ok,
        ),
        "deviation_p95_abs_ms": stat_metric(
            "95-й перцентиль модуля отклонения запуска",
            _nearest_rank(abs_dev, 0.95) if abs_dev else 0.0, "FR-15",
            f"|отклонение| < {INTERVAL_S * 1000:.0f} мс", criterion_ok,
        ),
        "missed_runs": {
            "name": "Пропущенные прогоны за окно измерения",
            "value": missed,
            "unit": "прогон",
            "requirement": "FR-15",
            "threshold": "0",
            "status": "соответствует" if missed == 0 and completed == planned else "не соответствует",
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
        if all(m["status"] == "соответствует" for m in metrics.values())
        else "не соответствует"
    )
    payload = {
        "measurement": RESULT_NAME,
        "title": "Отклонение фактического момента запуска проверки от запланированного",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "machine": _machine_info(),
        "parameters": {
            "interval_s": INTERVAL_S,
            "runs_planned": planned,
            "runs_measured": completed,
            "runs_in_db": total_runs_db,
            "target_checks": ["http"],
            "target_timeout_s": 0.5,
            "scheduler_tick_s": SCHEDULER_TICK_S,
            "workers": 10,
            "database": "временный каталог %TEMP%/monitor_measure_jitter_*",
            "ports": "эпизодические (0): DemoStand",
            "measurement_definition": (
                "Момент планирования — первый вызов clock.monotonic() при refresh_targets "
                "в MonitorService.start(); фактический запуск — вход в probes.run_run "
                "(инструментированная обёртка в скрипте измерения, код системы не изменялся). "
                "Плановый момент k-го прогона = t0 + k × интервал; отклонение = факт − план."
            ),
            "note": (
                "Числовой порог отклонения в требованиях не задан; принят критерий: "
                "все 25 прогонов выполнены, наложений нет, |отклонение| меньше интервала. "
                "Квантование периода диспетчера равно scheduler_tick_s."
            ),
        },
        "raw": {
            "samples": samples,
            "deviation_ms": {
                "min": min(deviations_ms) if deviations_ms else None,
                "avg": round(statistics.fmean(deviations_ms), 3) if deviations_ms else None,
                "max": max(deviations_ms) if deviations_ms else None,
                "p95_abs": round(_nearest_rank(abs_dev, 0.95), 3) if abs_dev else None,
            },
            "actual_interval_s": {
                "min": min(actual_intervals) if actual_intervals else None,
                "avg": round(statistics.fmean(actual_intervals), 4) if actual_intervals else None,
                "max": max(actual_intervals) if actual_intervals else None,
            },
            "interval_error_ms": {
                "min": min(interval_errors_ms) if interval_errors_ms else None,
                "avg": round(statistics.fmean(interval_errors_ms), 3) if interval_errors_ms else None,
                "max": max(interval_errors_ms) if interval_errors_ms else None,
            },
            "failed_runs": failed_runs,
        },
        "metrics": metrics,
        "requirements": ["FR-15", "FR-16"],
        "status": overall,
    }
    result_dir = ROOT / "docs" / "test_results"
    result_dir.mkdir(parents=True, exist_ok=True)
    out_path = result_dir / f"{RESULT_NAME}.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print("Измерение отклонения запуска проверок от расписания (FR-15, FR-16):")
    print(f"  интервал {INTERVAL_S} с, прогонов {completed}/{planned}, наложений {overlaps}")
    print(
        f"  отклонение, мс: мин {min(deviations_ms):.1f}, "
        f"среднее {statistics.fmean(deviations_ms):.1f}, макс {max(deviations_ms):.1f}, "
        f"p95(|d|) {_nearest_rank(abs_dev, 0.95):.1f}"
    )
    print(
        f"  фактический интервал, с: мин {min(actual_intervals):.3f}, "
        f"среднее {statistics.fmean(actual_intervals):.3f}, макс {max(actual_intervals):.3f}"
    )
    print(f"  статус: {overall}")
    print(f"  результат сохранён: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
