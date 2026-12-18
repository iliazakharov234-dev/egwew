# -*- coding: utf-8 -*-
"""Измерение скорости записи результатов и размера базы SQLite.

Запуск из корня проекта:
    python tools\\measure_storage.py
Результат: docs\\test_results\\measure_storage.json.
Только стандартная библиотека Python; временные файлы — в %TEMP%.
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import platform
import random
import sqlite3
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from monitor.config import configure_logging, default_config  # noqa: E402
from monitor.models import (  # noqa: E402
    ProbeResult,
    RunResult,
    TargetInput,
    format_utc,
)
from monitor.service import MonitorService  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")

RESULT_NAME = "measure_storage"
SYNTHETIC_RUNS = 8000
PRODUCER_THREADS = 8
PROBES_PER_RUN = 4
DAYS = 30
TARGETS = 50
INTERVAL_S = 30
ARCH_ESTIMATE_GB = 3.3
ARCH_RANGE_GB = (2.5, 4.0)
SEED = 20261218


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
            busy_timeout_ms=5000,
            writer_queue_size=5000,
        ),
        monitoring=replace(
            base.monitoring,
            min_interval_s=0.05,
            default_interval_s=30.0,
            default_timeout_s=5.0,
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


def _synthetic_run(target_id: int, index: int, total: int, base_dt: datetime,
                   rng: random.Random) -> RunResult:
    offset_s = int(index * (DAYS * 86400) / total)
    run_dt = base_dt + timedelta(seconds=offset_s)
    started_at = format_utc(run_dt)
    checked_at = started_at
    duration_ms = round(rng.uniform(12.0, 65.0), 2)
    dns_ms = round(rng.uniform(0.8, 6.0), 3)
    icmp_ms = round(rng.uniform(1.0, 12.0), 3)
    tcp_ms = round(rng.uniform(0.6, 4.0), 3)
    http_ms = round(rng.uniform(9.0, 55.0), 3)
    probes = (
        ProbeResult(
            target_id=target_id,
            kind="dns",
            checked_at=checked_at,
            status="success",
            response_time_ms=dns_ms,
            details="Resolved example.local to 127.0.0.1",
            meta={"ip": "127.0.0.1", "addresses": ["127.0.0.1"]},
        ),
        ProbeResult(
            target_id=target_id,
            kind="icmp",
            checked_at=checked_at,
            status="success",
            response_time_ms=icmp_ms,
            details="ICMP echo reply received (1 of 1), loss 0.0%",
            meta={"sent": 1, "received": 1, "packet_loss_pct": 0.0},
        ),
        ProbeResult(
            target_id=target_id,
            kind="tcp",
            checked_at=checked_at,
            status="success",
            response_time_ms=tcp_ms,
            details="TCP connection to 127.0.0.1:443 succeeded",
            meta={"peer": "127.0.0.1:443"},
        ),
        ProbeResult(
            target_id=target_id,
            kind="http",
            checked_at=checked_at,
            status="success",
            response_time_ms=http_ms,
            details="HTTP 200, content OK",
            meta={
                "http_status": 200,
                "url": "https://example.local/health",
                "content_ok": True,
                "tls_error": None,
            },
        ),
    )
    return RunResult(
        run_id=0,
        target_id=target_id,
        started_at=started_at,
        duration_ms=duration_ms,
        success=True,
        results=probes,
        failure_kind=None,
        failure_status=None,
        incident_event=None,
    )


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def main() -> int:
    rng = random.Random(SEED)
    with tempfile.TemporaryDirectory(
        prefix="monitor_measure_storage_", ignore_cleanup_errors=True
    ) as tmp:
        root = Path(tmp)
        cfg = _make_config(root)
        configure_logging(cfg)
        db_path = Path(cfg.database.path)
        service = MonitorService(cfg)
        try:
            target = service.create_target(
                TargetInput(
                    name="Цель измерения хранилища",
                    address="https://example.local/health",
                    port=443,
                    checks=("dns", "icmp", "tcp", "http"),
                    interval_s=30.0,
                    timeout_s=5.0,
                    failure_threshold=3,
                    recovery_threshold=2,
                    expected_substring="OK",
                    enabled=False,
                )
            )
            service.start()
            time.sleep(0.1)
            schema_size = _file_size(db_path)
            now_dt = datetime.now(timezone.utc).replace(microsecond=0)
            base_dt = now_dt - timedelta(days=DAYS) + timedelta(minutes=1)
            runs = [
                _synthetic_run(target.id, index, SYNTHETIC_RUNS, base_dt, rng)
                for index in range(SYNTHETIC_RUNS)
            ]
            now_iso = format_utc(now_dt)
            started = time.perf_counter()
            with ThreadPoolExecutor(
                max_workers=PRODUCER_THREADS, thread_name_prefix="storage-producer"
            ) as pool:
                futures = [
                    pool.submit(service.storage.save_run, run, target, now_iso)
                    for run in runs
                ]
                saved_ids = [future.result() for future in futures]
                saved_count = sum(1 for r in saved_ids if int(r.run_id) > 0)
            elapsed_s = time.perf_counter() - started
            db_size_before_close = _file_size(db_path)
            wal_size_before_close = _file_size(Path(str(db_path) + "-wal"))
            shm_size_before_close = _file_size(Path(str(db_path) + "-shm"))
        finally:
            try:
                service.stop(timeout=5.0)
            except Exception:
                pass

        # Контрольная точка WAL и итоговый размер основного файла БД.
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
            page_count = int(conn.execute("PRAGMA page_count").fetchone()[0])
            integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
            journal_mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0])
            runs_in_db = int(conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0])
            probes_in_db = int(conn.execute("SELECT COUNT(*) FROM probe_results").fetchone()[0])
        finally:
            conn.close()
        db_size_final = _file_size(db_path)
        wal_size_final = _file_size(Path(str(db_path) + "-wal"))
        _close_logs()

    rows_written = saved_count * (1 + PROBES_PER_RUN)
    runs_per_s = saved_count / elapsed_s if elapsed_s > 0 else 0.0
    rows_per_s = rows_written / elapsed_s if elapsed_s > 0 else 0.0
    bytes_per_run = db_size_final / saved_count if saved_count else 0.0
    bytes_per_row = db_size_final / rows_written if rows_written else 0.0

    runs_per_day_per_target = int(86400 / INTERVAL_S)  # 2880
    runs_total_30d = TARGETS * DAYS * runs_per_day_per_target
    probes_total_30d = runs_total_30d * PROBES_PER_RUN
    raw_rows_total_30d = runs_total_30d + probes_total_30d
    projected_bytes = db_size_final * (runs_total_30d / saved_count) if saved_count else 0.0
    projected_gb = projected_bytes / 1_000_000_000.0
    projected_gib = projected_bytes / (1024 ** 3)
    size_in_range = ARCH_RANGE_GB[0] <= projected_gb <= ARCH_RANGE_GB[1]
    required_runs_per_s = TARGETS / INTERVAL_S  # 1.667
    required_rows_per_s = required_runs_per_s * (1 + PROBES_PER_RUN)
    speed_ok = runs_per_s >= required_runs_per_s and rows_per_s >= required_rows_per_s
    data_ok = integrity == "ok" and saved_count == SYNTHETIC_RUNS and runs_in_db == saved_count
    runs_per_s_ok = runs_per_s >= required_runs_per_s

    metrics = {
        "write_speed_runs_per_s": {
            "name": "Скорость записи прогонов",
            "value": round(runs_per_s, 2),
            "unit": "прогонов/с",
            "requirement": "NFR-01",
            "threshold": f">= {required_runs_per_s:.3f} прогона/с (50 целей с интервалом 30 с)",
            "status": "соответствует" if runs_per_s_ok else "не соответствует",
        },
        "write_speed_rows_per_s": {
            "name": "Скорость записи строк (прогоны + результаты проверок)",
            "value": round(rows_per_s, 2),
            "unit": "строк/с",
            "requirement": "NFR-01",
            "threshold": f">= {required_rows_per_s:.3f} строк/с (темп 50 целей × 30 с, 4 проверки)",
            "status": "соответствует" if speed_ok else "не соответствует",
        },
        "projected_30d_size_gb": {
            "name": "Оценка объёма сырых данных за 30 суток для 50 целей (по измеренному размеру)",
            "value": round(projected_gb, 2),
            "unit": "ГБ (10^9 байт)",
            "requirement": "NFR-05",
            "threshold": (
                f"{ARCH_RANGE_GB[0]}–{ARCH_RANGE_GB[1]} ГБ "
                f"(оценка подраздела 2.3: ~{ARCH_ESTIMATE_GB} ГБ)"
            ),
            "status": "соответствует" if size_in_range else "не соответствует",
        },
        "integrity": {
            "name": "Целостность и полнота записанных данных",
            "value": integrity,
            "unit": "PRAGMA integrity_check",
            "requirement": "NFR-12",
            "threshold": "ok; записано строк = ожидаемому числу",
            "status": "соответствует" if data_ok else "не соответствует",
        },
    }
    overall = (
        "соответствует"
        if all(m["status"] == "соответствует" for m in metrics.values())
        else "не соответствует"
    )
    payload = {
        "measurement": RESULT_NAME,
        "title": "Скорость записи результатов и размер базы данных SQLite",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "machine": _machine_info(),
        "parameters": {
            "synthetic_runs": SYNTHETIC_RUNS,
            "probes_per_run": PROBES_PER_RUN,
            "producer_threads": PRODUCER_THREADS,
            "random_seed": SEED,
            "measurement": "фактическая запись синтетических прогонов реальным Storage/потоком-писателем SQLite WAL",
            "data_model": "1 строка runs + 4 строки probe_results (dns, icmp, tcp, http) на прогон",
            "database": "временный каталог %TEMP%/monitor_measure_storage_*",
            "projection_preconditions": {
                "targets": TARGETS,
                "days": DAYS,
                "interval_s": INTERVAL_S,
                "runs_per_day_per_target": runs_per_day_per_target,
                "probes_per_run": PROBES_PER_RUN,
                "runs_total_30d": runs_total_30d,
                "probe_rows_total_30d": probes_total_30d,
                "raw_rows_total_30d": raw_rows_total_30d,
                "note": (
                    "Пересчёт линейный по измеренному размеру файла БД на один прогон "
                    "с четырьмя проверками; накладные расходы на часовые сводки "
                    "(оценка ~15 МБ за 30 суток) не включены."
                ),
            },
            "comparison_source": "docs/architecture.md, подраздел 2.3 записки: ~3,3 ГБ (диапазон 2,5–4 ГБ)",
        },
        "raw": {
            "elapsed_s": round(elapsed_s, 4),
            "saved_runs": saved_count,
            "runs_in_db": runs_in_db,
            "probes_in_db": probes_in_db,
            "rows_written": rows_written,
            "runs_per_s": round(runs_per_s, 2),
            "rows_per_s": round(rows_per_s, 2),
            "avg_write_ms_per_run": round(elapsed_s * 1000.0 / saved_count, 4) if saved_count else None,
            "schema_size_bytes": schema_size,
            "db_size_before_close_bytes": db_size_before_close,
            "wal_size_before_close_bytes": wal_size_before_close,
            "shm_size_before_close_bytes": shm_size_before_close,
            "db_size_final_bytes": db_size_final,
            "wal_size_final_bytes": wal_size_final,
            "db_size_final_mb": round(db_size_final / (1024 ** 2), 3),
            "bytes_per_run": round(bytes_per_run, 2),
            "bytes_per_row": round(bytes_per_row, 2),
            "page_size": page_size,
            "page_count": page_count,
            "journal_mode": journal_mode,
            "integrity_check": integrity,
            "projected_bytes_30d": int(projected_bytes),
            "projected_gib_30d": round(projected_gib, 2),
            "arch_estimate_gb": ARCH_ESTIMATE_GB,
            "arch_range_gb": list(ARCH_RANGE_GB),
            "required_runs_per_s": round(required_runs_per_s, 3),
            "required_rows_per_s": round(required_rows_per_s, 3),
        },
        "metrics": metrics,
        "requirements": ["NFR-01", "NFR-05", "NFR-12"],
        "status": overall,
    }
    result_dir = ROOT / "docs" / "test_results"
    result_dir.mkdir(parents=True, exist_ok=True)
    out_path = result_dir / f"{RESULT_NAME}.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print("Измерение хранилища SQLite (NFR-01, NFR-05, NFR-12):")
    print(
        f"  записано {saved_count} прогонов и {probes_in_db} проверок "
        f"за {elapsed_s:.2f} с: {runs_per_s:.1f} прогонов/с, {rows_per_s:.1f} строк/с"
    )
    print(
        f"  размер БД {db_size_final / (1024 ** 2):.2f} МБ "
        f"({bytes_per_run:.1f} байт/прогон с 4 проверками); "
        f"прогноз 30 суток x 50 целей = {projected_gb:.2f} ГБ "
        f"(оценка 2.3: ~{ARCH_ESTIMATE_GB} ГБ, диапазон 2.5-4 ГБ)"
    )
    print(f"  статус: {overall}")
    print(f"  результат сохранён: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
