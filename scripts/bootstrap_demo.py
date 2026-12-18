#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Подготовка демонстрации и длительного измерения (этап 4).

Скрипт подготавливает базу данных и создаёт (или обновляет) цели для адресов
из docs/report_meta.json в режиме измерения. Учётные записи, вход и пароли
не используются: система локальная и однопользовательская.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from monitor.config import load_config  # noqa: E402
from monitor.models import (  # noqa: E402
    ConfigError,
    MonitorError,
    TargetInput,
    ValidationError,
)
from monitor.service import MonitorService  # noqa: E402


def _ensure_target(
    service: MonitorService, desired: TargetInput
) -> None:
    existing = None
    for target in service.list_targets(include_disabled=True):
        if target.name == desired.name:
            existing = target
            break
    if existing is None:
        target = service.create_target(desired)
        print(f"Создана цель «{desired.name}» (id={target.id}).")
        return
    service.update_target(existing.id, desired)
    print(f"Цель «{desired.name}» обновлена (id={existing.id}).")


def _external_desires(
    report_meta_path: Path, default_interval_s: float, min_interval_s: float
) -> list[TargetInput]:
    if not report_meta_path.exists():
        return []
    try:
        meta = json.loads(report_meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MonitorError(f"не удалось прочитать {report_meta_path}: {exc}") from exc
    raw_targets = meta.get("measurement_targets", [])
    if not isinstance(raw_targets, list):
        raise MonitorError("measurement_targets в report_meta.json должен быть списком")
    desires: list[TargetInput] = []
    used_names: set[str] = set()
    for index, item in enumerate(raw_targets, start=1):
        if isinstance(item, str):
            url = item.strip()
            checks: tuple[str, ...] = ("dns", "tcp", "http")
            interval = 30.0
            title = ""
        elif isinstance(item, dict):
            url = str(item.get("url") or item.get("address") or "").strip()
            raw_checks = item.get("checks") or ["dns", "tcp", "http"]
            checks = tuple(str(c) for c in raw_checks)
            interval = float(item.get("interval_s", 30.0))
            title = str(item.get("name") or "").strip()
        else:
            raise MonitorError(f"неверный элемент measurement_targets[{index - 1}]")
        if not url:
            raise MonitorError(f"пустой адрес в measurement_targets[{index - 1}]")
        if "://" not in url:
            url = "http://" + url
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        if scheme not in ("http", "https") or not parts.hostname:
            raise MonitorError(f"недопустимый адрес измерения: {url}")
        host = parts.hostname
        try:
            port = parts.port or (443 if scheme == "https" else 80)
        except ValueError as exc:
            raise MonitorError(f"недопустимый порт в адресе {url}: {exc}") from exc
        display_host = host[4:] if host.lower().startswith("www.") else host
        name = title or f"Интернет: {display_host}"
        base_name = name
        suffix = 2
        while name in used_names:
            name = f"{base_name} ({suffix})"
            suffix += 1
        used_names.add(name)
        if interval < min_interval_s:
            interval = min_interval_s
        # Требование правила 8 файла 01: внешние адреса — не чаще раза в 30 с.
        if interval < 30.0:
            interval = 30.0
        if interval > default_interval_s:
            interval = max(default_interval_s, 30.0)
        # Для внешних HTTPS-целей по умолчанию не используется ICMP:
        # многие узлы не отвечают на эхо-запросы, и это не означает отказ.
        desires.append(
            TargetInput(
                name=name,
                address=url,
                port=int(port),
                checks=checks,
                interval_s=float(interval),
                timeout_s=5.0,
                failure_threshold=3,
                recovery_threshold=2,
                expected_substring=None,
                forbidden_substring=None,
                enabled=True,
            )
        )
    return desires


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Подготовка демонстрации/измерения.")
    parser.add_argument(
        "--config",
        default=str(ROOT / "config" / "config.json"),
        help="путь к файлу настроек",
    )
    parser.add_argument(
        "--mode",
        choices=("demo", "measurement"),
        default="demo",
        help="demo — только подготовка базы; measurement — ещё и внешние цели",
    )
    parser.add_argument(
        "--report-meta",
        default=str(ROOT / "docs" / "report_meta.json"),
        help="путь к docs/report_meta.json",
    )
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    try:
        config = load_config(Path(args.config))
        service = MonitorService(config)
        if args.mode == "measurement":
            desires = _external_desires(
                Path(args.report_meta),
                float(config.monitoring.default_interval_s),
                float(config.monitoring.min_interval_s),
            )
            if not desires:
                print(
                    "Адреса в интернете не заданы — измеряется только "
                    "демонстрационный стенд."
                )
            for desired in desires:
                _ensure_target(service, desired)
        else:
            service.list_targets(include_disabled=True)
            print("База данных готова к работе.")
        return 0
    except ConfigError as exc:
        print(f"Ошибка конфигурации: {exc}", file=sys.stderr)
        return 2
    except (MonitorError, ValidationError, OSError) as exc:
        print(f"Ошибка подготовки: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
