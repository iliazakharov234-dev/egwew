# -*- coding: utf-8 -*-
"""Чистый конечный автомат состояний цели и инцидентов (FR-18—FR-21, FR-30).

Никакого ввода-вывода: только вычисление нового состояния по прогону.
"""
from __future__ import annotations

from dataclasses import dataclass

from .models import RunResult, Target, TargetState


@dataclass(frozen=True)
class TargetRuntime:
    """Сохраняемое состояние цели (строки target_state)."""

    state: TargetState = "UNKNOWN"
    consecutive_successes: int = 0
    consecutive_failures: int = 0
    open_incident_id: int | None = None


@dataclass(frozen=True)
class DetectionResult:
    """Результат применения прогона к состоянию цели."""

    state: TargetState
    consecutive_successes: int
    consecutive_failures: int
    open_incident_id: int | None
    incident_event: str | None  # "opened" | "closed" | None


def apply_run(state: TargetRuntime, run: RunResult, target: Target) -> DetectionResult:
    """Применяет исход прогона по таблице переходов раздела 3.1 architecture.md."""
    n = max(1, int(target.failure_threshold))
    m = max(1, int(target.recovery_threshold))
    current = state.state
    succ = int(state.consecutive_successes)
    fail = int(state.consecutive_failures)
    open_id = state.open_incident_id

    if run.success:
        fail = 0
        succ = succ + 1
        if current == "DOWN":
            if succ >= m:
                return DetectionResult(
                    state="UP",
                    consecutive_successes=succ,
                    consecutive_failures=0,
                    open_incident_id=None,
                    incident_event="closed",
                )
            return DetectionResult(
                state="DOWN",
                consecutive_successes=succ,
                consecutive_failures=0,
                open_incident_id=open_id,
                incident_event=None,
            )
        return DetectionResult(
            state="UP",
            consecutive_successes=succ,
            consecutive_failures=0,
            open_incident_id=open_id,
            incident_event=None,
        )

    # Неудачный прогон
    succ = 0
    fail = fail + 1
    if current == "DOWN":
        return DetectionResult(
            state="DOWN",
            consecutive_successes=0,
            consecutive_failures=fail,
            open_incident_id=open_id,
            incident_event=None,
        )
    if fail >= n:
        return DetectionResult(
            state="DOWN",
            consecutive_successes=0,
            consecutive_failures=fail,
            open_incident_id=open_id,
            incident_event="opened",
        )
    return DetectionResult(
        state="UP",
        consecutive_successes=0,
        consecutive_failures=fail,
        open_incident_id=open_id,
        incident_event=None,
    )
