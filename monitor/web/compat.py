# -*- coding: utf-8 -*-
"""Совместимость веб-части с типами и исключениями ядра.

Веб-часть использует типы из monitor.models. Если модуль ядра ещё не создан
(параллельная разработка) или временно не импортируется, применяется
минимальный совместимый набор с теми же именами и полями.
"""
from __future__ import annotations

from dataclasses import dataclass

try:  # основной путь: типы ядра
    from monitor.models import TargetInput  # type: ignore[attr-defined]

    MODELS_AVAILABLE = True
except Exception:  # запасной путь для изолированных тестов веб-части
    MODELS_AVAILABLE = False

    @dataclass(frozen=True)
    class TargetInput:  # type: ignore[no-redef]
        """Совместимая копия monitor.models.TargetInput."""

        name: str
        address: str
        port: int = 80
        checks: tuple[str, ...] = ("http",)
        interval_s: float = 30.0
        timeout_s: float = 5.0
        failure_threshold: int = 3
        recovery_threshold: int = 2
        expected_substring: str | None = None
        forbidden_substring: str | None = None
        enabled: bool = True


_ERROR_NAMES = frozenset(
    {"MonitorError", "ValidationError", "NotFoundError", "AuthenticationError", "ConflictError"}
)


def service_error_kind(exc: BaseException) -> str | None:
    """Возвращает имя класса исключения ядра по MRO или None.

    Проверка по имени класса позволяет одинаково обрабатывать исключения
    monitor.models и совместимого подменного сервиса из tests/fakes.py.
    """
    for cls in type(exc).__mro__:
        name = cls.__name__
        if name in _ERROR_NAMES:
            return name
    return None
