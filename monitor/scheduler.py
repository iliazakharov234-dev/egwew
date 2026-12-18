# -*- coding: utf-8 -*-
"""Планировщик: диспетчер расписания и пул рабочих потоков (FR-15—FR-17)."""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from typing import Any, Callable

from .models import AppConfig, Clock, RunResult, SystemClock, Target, format_utc
from .storage import Storage

logger = logging.getLogger("monitor.scheduler")


class Scheduler:
    """Диспетчер расписания с пулом рабочих потоков.

    Хранит next_due в шкале clock.monotonic(), не допускает наложения прогонов
    одной цели и считает попытки запуска при in_flight в overlaps_total.
    """

    def __init__(
        self,
        config: AppConfig,
        storage: Storage,
        clock: Clock | None = None,
        *,
        notifier: Any = None,
        run_func: Callable[[Target, Clock], RunResult] | None = None,
    ) -> None:
        self.config = config
        self.storage = storage
        self.clock: Clock = clock or SystemClock()
        self.notifier = notifier
        self.run_func = run_func
        self._lock = threading.RLock()
        self._targets: dict[int, Target] = {}
        self._next_due: dict[int, float] = {}
        self._in_flight: set[int] = set()
        self._futures: set[Future] = set()
        self._overlaps_total = 0
        self._loaded = False
        self._executor: ThreadPoolExecutor | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state_lock = threading.Lock()
        self._started = False

    @property
    def overlaps_total(self) -> int:
        with self._lock:
            return int(self._overlaps_total)

    @property
    def in_flight(self) -> frozenset[int]:
        with self._lock:
            return frozenset(self._in_flight)

    # ------------------------------------------------------------------
    # Расписание
    # ------------------------------------------------------------------
    def refresh_targets(self) -> None:
        """Перечитывает цели из хранилища и обновляет расписание."""
        targets = self.storage.list_targets(include_disabled=True)
        now = self.clock.monotonic()
        with self._lock:
            new_map = {t.id: t for t in targets}
            enabled_ids = {t.id for t in targets if t.enabled}
            for tid in list(self._next_due.keys()):
                if tid not in enabled_ids:
                    del self._next_due[tid]
            for tid, target in new_map.items():
                if not target.enabled:
                    continue
                old_target = self._targets.get(tid)
                if old_target is None or not old_target.enabled:
                    # Новая или заново включённая цель — первый прогон сразу.
                    self._next_due[tid] = now
                elif target != old_target:
                    old_due = self._next_due.get(tid, now)
                    self._next_due[tid] = min(
                        old_due, now + max(0.0, float(target.interval_s))
                    )
                elif tid not in self._next_due:
                    self._next_due[tid] = now
            self._targets = new_map
            self._loaded = True

    def _ensure_loaded_locked(self) -> None:
        if not self._loaded:
            # refresh_targets берёт RLock повторно.
            self.refresh_targets()

    def tick(self) -> list[int]:
        """Один шаг расписания; возвращает id целей, поставленных в пул."""
        with self._lock:
            self._ensure_loaded_locked()
            now = self.clock.monotonic()
            launched: list[int] = []
            for tid in sorted(self._targets.keys()):
                target = self._targets[tid]
                if not target.enabled:
                    continue
                due = self._next_due.get(tid)
                if due is None:
                    self._next_due[tid] = now
                    due = now
                if due > now:
                    continue
                if tid in self._in_flight:
                    self._overlaps_total += 1
                    logger.warning(
                        "Target %s is still in flight; run skipped (overlaps=%d)",
                        tid,
                        self._overlaps_total,
                    )
                    continue
                self._in_flight.add(tid)
                self._next_due[tid] = due + max(0.0, float(target.interval_s))
                executor = self._ensure_executor_locked()
                future = executor.submit(self._execute_target, target)
                self._futures.add(future)
                future.add_done_callback(self._on_future_done)
                launched.append(tid)
            return launched

    def _ensure_executor_locked(self) -> ThreadPoolExecutor:
        if self._executor is None:
            self._executor = ThreadPoolExecutor(
                max_workers=max(1, int(self.config.monitoring.workers)),
                thread_name_prefix="monitor-worker",
            )
        return self._executor

    def _on_future_done(self, future: Future) -> None:
        with self._lock:
            self._futures.discard(future)

    def _execute_target(self, target: Target) -> None:
        try:
            if self.run_func is not None:
                run = self.run_func(target, self.clock)
            else:
                from . import probes

                run = probes.run_run(target, self.clock)
            if self._stop_event.is_set():
                logger.warning(
                    "Stop requested; result for target %s is not recorded", target.id
                )
                return
            self.storage.save_run(run, target, format_utc(self.clock.now()))
        except Exception as exc:
            logger.error(
                "Run for target %s failed: %s: %s",
                target.id,
                type(exc).__name__,
                exc,
            )
        finally:
            with self._lock:
                self._in_flight.discard(target.id)

    # ------------------------------------------------------------------
    # Фоновый поток диспетчера
    # ------------------------------------------------------------------
    def start(self) -> None:
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._started = True
            self._thread = threading.Thread(
                target=self._loop, name="monitor-scheduler", daemon=True
            )
            self._thread.start()

    def _loop(self) -> None:
        tick_s = max(0.01, float(self.config.monitoring.scheduler_tick_s))
        heartbeat_s = max(0.5, float(self.config.database.heartbeat_interval_s))
        next_heartbeat = time.monotonic()
        while not self._stop_event.is_set():
            try:
                self.tick()
            except Exception as exc:
                logger.error(
                    "Scheduler tick failed: %s: %s", type(exc).__name__, exc
                )
            now_real = time.monotonic()
            if now_real >= next_heartbeat:
                next_heartbeat = now_real + heartbeat_s
                try:
                    self.storage.heartbeat(format_utc(self.clock.now()))
                except Exception as exc:
                    logger.warning("Heartbeat update failed: %s", exc)
            self._stop_event.wait(tick_s)

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """Ожидает завершения всех запущенных задач (для тестов)."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            with self._lock:
                futures = list(self._futures)
                busy = bool(self._in_flight)
            if not futures and not busy:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            if futures:
                wait(futures, timeout=min(0.05, remaining))
            else:
                time.sleep(min(0.005, remaining))

    def stop(self, timeout: float = 5.0) -> None:
        """Останавливает диспетчер и дожидается задач не дольше timeout."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            remaining = max(0.0, deadline - time.monotonic())
            thread.join(remaining)
        with self._lock:
            futures = list(self._futures)
            executor = self._executor
        if futures:
            remaining = max(0.0, deadline - time.monotonic())
            wait(futures, timeout=remaining)
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)
        with self._lock:
            self._executor = None
            self._thread = None
        self._started = False
