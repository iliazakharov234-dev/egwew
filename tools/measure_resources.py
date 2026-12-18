# -*- coding: utf-8 -*-
"""Измерение памяти и загрузки процессора системой при 5 целях и интервале 30 с.

Система запускается отдельным процессом CLI (`python -m monitor run --config ...`),
конфигурация и база — во временном каталоге %TEMP%.
Запуск из корня проекта:
    python tools\\measure_resources.py
Результат: docs\\test_results\\measure_resources.json.
"""
from __future__ import annotations

import ctypes
import http.client
import io
import json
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
from monitor.config import config_to_dict, default_config  # noqa: E402
from monitor.models import TargetInput  # noqa: E402
from monitor.service import MonitorService  # noqa: E402

RESULT_NAME = "measure_resources"
TARGETS = 5
INTERVAL_S = 30.0
TIMEOUT_S = 5.0
DURATION_S = 75.0
SAMPLE_INTERVAL_S = 1.0
MEMORY_LIMIT_MB = 150.0
CPU_LIMIT_PCT = 5.0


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


def _free_port() -> int:
    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_ulong), ("dwHighDateTime", ctypes.c_ulong)]


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


class _ProcessSampler:
    """Чтение памяти и CPU процесса через Win32 API (стандартная библиотека)."""

    def __init__(self, pid: int) -> None:
        self.kernel32 = ctypes.windll.kernel32
        self.psapi = ctypes.windll.psapi
        self.kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        self.kernel32.OpenProcess.restype = ctypes.c_void_p
        self.kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        self.kernel32.CloseHandle.restype = ctypes.c_int
        self.kernel32.GetProcessTimes.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
        ]
        self.kernel32.GetProcessTimes.restype = ctypes.c_int
        self.psapi.GetProcessMemoryInfo.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong
        ]
        self.psapi.GetProcessMemoryInfo.restype = ctypes.c_int
        # PROCESS_QUERY_INFORMATION (0x0400) | PROCESS_VM_READ (0x0010)
        self.handle = self.kernel32.OpenProcess(0x0410, False, int(pid))
        if not self.handle:
            raise OSError("OpenProcess failed")

    def close(self) -> None:
        if getattr(self, "handle", None):
            self.kernel32.CloseHandle(self.handle)
            self.handle = None

    def memory(self) -> dict[str, float]:
        counters = _PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)
        ok = self.psapi.GetProcessMemoryInfo(
            self.handle, ctypes.byref(counters), counters.cb
        )
        if not ok:
            raise OSError("GetProcessMemoryInfo failed")
        mb = 1024.0 * 1024.0
        return {
            "working_set_mb": counters.WorkingSetSize / mb,
            "peak_working_set_mb": counters.PeakWorkingSetSize / mb,
            "private_mb": counters.PagefileUsage / mb,
        }

    def cpu_total_s(self) -> float:
        creation = _FILETIME()
        exit_time = _FILETIME()
        kernel = _FILETIME()
        user = _FILETIME()
        ok = self.kernel32.GetProcessTimes(
            self.handle,
            ctypes.byref(creation),
            ctypes.byref(exit_time),
            ctypes.byref(kernel),
            ctypes.byref(user),
        )
        if not ok:
            raise OSError("GetProcessTimes failed")
        k = (int(kernel.dwHighDateTime) << 32) | int(kernel.dwLowDateTime)
        u = (int(user.dwHighDateTime) << 32) | int(user.dwLowDateTime)
        return (k + u) * 1e-7


def _db_query(db_path: Path, sql: str, params: tuple[Any, ...] = ()) -> list[Any]:
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def main() -> int:
    with tempfile.TemporaryDirectory(
        prefix="monitor_measure_resources_", ignore_cleanup_errors=True
    ) as tmp:
        root = Path(tmp)
        base = default_config()
        cfg = replace(
            base,
            server=replace(base.server, bind_host="127.0.0.1", port=_free_port()),
            database=replace(base.database, path=str(root / "monitor.db")),
            logging=replace(
                base.logging,
                level="INFO",
                file=str(root / "logs" / "monitor.log"),
                console=False,
            ),
        )
        config_path = root / "config.json"
        config_path.write_text(
            json.dumps(config_to_dict(cfg), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        stand = target_app.DemoStand(
            host="127.0.0.1", port=0, control_port=0, log_stream=io.StringIO()
        )
        stand.start()
        service_init = MonitorService(cfg)
        try:
            for index in range(TARGETS):
                service_init.create_target(
                    TargetInput(
                        name=f"Цель ресурсов {index + 1:02d}",
                        address=f"http://127.0.0.1:{stand.target_port}/health",
                        port=stand.target_port,
                        checks=("tcp", "http"),
                        interval_s=INTERVAL_S,
                        timeout_s=TIMEOUT_S,
                        failure_threshold=3,
                        recovery_threshold=2,
                        expected_substring="OK",
                    )
                )
            service_init.stop(timeout=3.0)
        except Exception:
            try:
                stand.stop(timeout=2.0)
            except Exception:
                pass
            raise

        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "monitor",
                "--config",
                str(config_path),
                "run",
                "--auto-stop-hours",
                f"{(DURATION_S + 10.0) / 3600.0:.8f}",
            ],
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=flags,
        )
        sampler: _ProcessSampler | None = None
        samples: list[dict[str, Any]] = []
        try:
            # Ожидание готовности веб-интерфейса (не дольше 15 с).
            ready_deadline = time.monotonic() + 15.0
            ready = False
            while time.monotonic() < ready_deadline:
                if proc.poll() is not None:
                    raise RuntimeError(
                        f"процесс системы завершился при запуске с кодом {proc.returncode}"
                    )
                try:
                    conn = http.client.HTTPConnection(
                        "127.0.0.1", cfg.server.port, timeout=0.5
                    )
                    conn.request("GET", "/login")
                    resp = conn.getresponse()
                    resp.read(1024)
                    conn.close()
                    if resp.status == 200:
                        ready = True
                        break
                except Exception:
                    pass
                time.sleep(0.05)
            if not ready:
                raise RuntimeError("веб-сервер системы не ответил за 15 с")

            sampler = _ProcessSampler(proc.pid)
            window_start_wall = time.monotonic()
            window_start_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            prev_wall = window_start_wall
            start_cpu = sampler.cpu_total_s()
            prev_cpu = start_cpu
            while True:
                now = time.monotonic()
                elapsed = now - window_start_wall
                memory = sampler.memory()
                cpu = sampler.cpu_total_s()
                window_cpu_pct = (
                    100.0 * (cpu - prev_cpu) / (now - prev_wall)
                    if now > prev_wall
                    else 0.0
                )
                samples.append(
                    {
                        "t_s": round(elapsed, 3),
                        "working_set_mb": round(memory["working_set_mb"], 3),
                        "private_mb": round(memory["private_mb"], 3),
                        "cpu_total_s": round(cpu, 5),
                        "cpu_pct_window": round(window_cpu_pct, 3),
                    }
                )
                prev_wall = now
                prev_cpu = cpu
                if elapsed >= DURATION_S:
                    break
                sleep_for = DURATION_S - elapsed
                if sleep_for > SAMPLE_INTERVAL_S:
                    sleep_for = SAMPLE_INTERVAL_S
                time.sleep(max(0.0, min(SAMPLE_INTERVAL_S, sleep_for)))
            end_wall = time.monotonic()
            end_cpu = sampler.cpu_total_s()
            window_s = end_wall - window_start_wall
            total_cpu_s = end_cpu - start_cpu
            final_memory = sampler.memory()
            window_end_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            # Дождаться штатной автоматической остановки процесса.
            try:
                stdout, stderr = proc.communicate(timeout=15.0)
                exit_code = proc.returncode
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    stdout, stderr = proc.communicate(timeout=5.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    stdout, stderr = proc.communicate(timeout=3.0)
                exit_code = proc.returncode
            runs_rows = _db_query(
                Path(cfg.database.path),
                "SELECT COUNT(*), SUM(success) FROM runs",
            )
            total_runs = int(runs_rows[0][0] or 0)
            successful_runs = int(runs_rows[0][1] or 0)
            errors = [
                row[0]
                for row in _db_query(
                    Path(cfg.database.path),
                    "SELECT status FROM probe_results WHERE status != 'success' LIMIT 5",
                )
            ]
            integrity = _db_query(Path(cfg.database.path), "PRAGMA integrity_check")[0][0]
        finally:
            if sampler is not None:
                sampler.close()
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=5.0)
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=3.0)
                    except Exception:
                        pass
            try:
                stand.stop(timeout=2.0)
            except Exception:
                pass

    working_values = [s["working_set_mb"] for s in samples]
    private_values = [s["private_mb"] for s in samples]
    max_working = max(working_values)
    avg_working = statistics.fmean(working_values)
    max_private = max(private_values)
    peak_working = final_memory["peak_working_set_mb"]
    cpu_avg_pct = 100.0 * total_cpu_s / window_s if window_s > 0 else 0.0
    window_pcts = [s["cpu_pct_window"] for s in samples[1:]]
    memory_ok = max_working <= MEMORY_LIMIT_MB
    cpu_ok = cpu_avg_pct <= CPU_LIMIT_PCT

    metrics = {
        "memory_max_mb": {
            "name": "Максимальный рабочий набор процесса (Working Set) за окно измерения",
            "value": round(max_working, 2),
            "unit": "МБ",
            "avg_mb": round(avg_working, 2),
            "peak_working_set_mb": round(peak_working, 2),
            "private_max_mb": round(max_private, 2),
            "requirement": "NFR-08",
            "threshold": f"<= {MEMORY_LIMIT_MB:.0f} МБ",
            "status": "соответствует" if memory_ok else "не соответствует",
        },
        "cpu_avg_pct_one_core": {
            "name": "Средняя загрузка одного ядра процессора процессом системы",
            "value": round(cpu_avg_pct, 3),
            "unit": "% одного ядра",
            "max_1s_window_pct": round(max(window_pcts), 3) if window_pcts else None,
            "requirement": "NFR-09",
            "threshold": f"<= {CPU_LIMIT_PCT:.1f} % одного ядра",
            "status": "соответствует" if cpu_ok else "не соответствует",
        },
    }
    overall = (
        "соответствует"
        if all(m["status"] == "соответствует" for m in metrics.values())
        else "не соответствует"
    )
    payload = {
        "measurement": RESULT_NAME,
        "title": "Потребление памяти и загрузка процессора при 5 целях с интервалом 30 с",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "machine": _machine_info(),
        "parameters": {
            "targets": TARGETS,
            "interval_s": INTERVAL_S,
            "timeout_s": TIMEOUT_S,
            "duration_s": DURATION_S,
            "sample_interval_s": SAMPLE_INTERVAL_S,
            "samples_count": len(samples),
            "memory_limit_mb": MEMORY_LIMIT_MB,
            "cpu_limit_pct_one_core": CPU_LIMIT_PCT,
            "process": "отдельный процесс python -m monitor run (MonitorService + WebServer)",
            "target_checks": ["tcp", "http"],
            "expected_runs_note": (
                "При интервале 30 с за 75 с выполняются 2–3 волны прогонов на цель "
                "(первая — сразу при старте, далее через 30 и 60 с); это достаточно "
                "для оценки памяти и средней загрузки CPU."
            ),
            "measurement_definition": (
                "Память — WorkingSetSize/PagefileUsage процесса через GetProcessMemoryInfo; "
                "CPU — разность GetProcessTimes (user+kernel) за окно / длительность окна × 100 % "
                "одного ядра. Окно начинается после готовности веб-сервера (GET /login → 200)."
            ),
            "database": "временный каталог %TEMP%/monitor_measure_resources_*",
            "ports": "эфемерный свободный порт веб-сервера; DemoStand на портах 0",
            "window_start_utc": window_start_utc,
            "window_end_utc": window_end_utc,
            "child_exit_code": exit_code,
        },
        "raw": {
            "samples": samples,
            "window_s": round(window_s, 3),
            "total_cpu_s": round(total_cpu_s, 4),
            "cpu_avg_pct_one_core": round(cpu_avg_pct, 4),
            "max_1s_window_pct": round(max(window_pcts), 3) if window_pcts else None,
            "memory_max_mb": round(max_working, 3),
            "memory_avg_mb": round(avg_working, 3),
            "memory_private_max_mb": round(max_private, 3),
            "peak_working_set_mb": round(peak_working, 3),
            "runs_total": total_runs,
            "successful_runs": successful_runs,
            "non_success_probe_statuses": errors,
            "integrity_check": integrity,
            "child_stderr_tail": (
                (stderr or b"").decode("utf-8", "replace")[-500:] if not isinstance(stderr, str) else stderr[-500:]
            ),
        },
        "metrics": metrics,
        "requirements": ["NFR-08", "NFR-09"],
        "status": overall,
        "limitations": [
            "Память измерена при 5 целях согласно таблице раздела 6 ТЗ; требование NFR-08 "
            "сформулировано для 50 целей, поэтому результат для 50 целей отдельно не измерялся.",
        ],
    }
    result_dir = ROOT / "docs" / "test_results"
    result_dir.mkdir(parents=True, exist_ok=True)
    out_path = result_dir / f"{RESULT_NAME}.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print("Измерение ресурсов при 5 целях и интервале 30 с (NFR-08, NFR-09):")
    print(
        f"  память: среднее {avg_working:.1f} МБ, макс {max_working:.1f} МБ, "
        f"пик {peak_working:.1f} МБ (порог <= {MEMORY_LIMIT_MB:.0f} МБ)"
    )
    print(
        f"  процессор: среднее {cpu_avg_pct:.2f} % одного ядра, "
        f"макс за 1 с {max(window_pcts) if window_pcts else 0:.2f} % "
        f"(порог <= {CPU_LIMIT_PCT:.1f} %)"
    )
    print(
        f"  окно {window_s:.1f} с, прогонов в БД {total_runs} "
        f"(успешных {successful_runs}), статус: {overall}"
    )
    print(f"  результат сохранён: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
