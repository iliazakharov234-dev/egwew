#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Сборка полного архива проекта «Мониторинг доступности» (весь проект).

Запуск из корня проекта или из любого каталога:
    python scripts/build_full_project_archive.py

Архив создаётся в dist/ под именем
«Мониторинг_доступности_1.0.0_полный_проект.zip»; рядом пишется
контрольная сумма «.zip.sha256». Внутри — один верхний каталог
«Мониторинг_доступности_1.0.0/» со всем проектом (код, тесты, инструменты,
сценарии, конфигурация-пример, README, документация и итоговые файлы
курсовой работы и презентации, Monitor.exe и прежний рантайм-архив в dist).

Не включаются: .git, build, data (корневые рабочие данные), config/config.json,
dist/config, dist/data, __pycache__, .pytest_cache, *.pyc, *.pyo, временные
файлы-блокировки Office (~$*) и сам собираемый архив с его .sha256.
Сборка детерминирована: фиксированные даты записей ZIP и сортировка путей.
"""
from __future__ import annotations

import hashlib
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
VERSION = "1.0.0"
TOP_NAME = f"Мониторинг_доступности_{VERSION}"
ARCHIVE_NAME = f"{TOP_NAME}_полный_проект.zip"
ARCHIVE_PATH = DIST / ARCHIVE_NAME
SHA_PATH = DIST / (ARCHIVE_NAME + ".sha256")
ZIP_DATE_TIME = (2026, 12, 18, 0, 0, 0)

EXCLUDED_TOP = {".git", "build", "data"}
EXCLUDED_DIR_NAMES = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo"}
EXCLUDED_REL_PREFIXES = {("dist", "config"), ("dist", "data")}
EXCLUDED_REL_FILES = {("config", "config.json")}


def _is_excluded(rel: Path) -> bool:
    parts = rel.parts
    if not parts:
        return True
    if parts[0] in EXCLUDED_TOP:
        return True
    if any(part in EXCLUDED_DIR_NAMES for part in parts):
        return True
    if any(part.startswith("~$") for part in parts):
        return True
    if rel.as_posix() in {"/".join(x) for x in EXCLUDED_REL_FILES}:
        return True
    for length in (2, 3):
        if len(parts) >= length and tuple(parts[:length]) in EXCLUDED_REL_PREFIXES:
            return True
    if parts[0] == "dist" and parts[-1] in {ARCHIVE_NAME, ARCHIVE_NAME + ".sha256"}:
        return True
    if rel.suffix.lower() in EXCLUDED_SUFFIXES:
        return True
    return False


def _collect_files() -> list[tuple[Path, Path]]:
    files: list[tuple[Path, Path]] = []
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT)
        if _is_excluded(rel):
            continue
        files.append((rel, path))
    files.sort(key=lambda item: item[0].as_posix())
    return files


def _zip_info(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=ZIP_DATE_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o100644 << 16
    return info


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    if not ROOT.is_dir():
        print("Не найден каталог проекта", file=sys.stderr)
        return 1
    DIST.mkdir(parents=True, exist_ok=True)
    files = _collect_files()
    if not files:
        print("Нет файлов для архивации", file=sys.stderr)
        return 1

    manifest_lines = [
        "ПОЛНЫЙ АРХИВ ПРОЕКТА «МОНИТОРИНГ ДОСТУПНОСТИ»",
        f"Версия: {VERSION}",
        f"Верхний каталог: {TOP_NAME}/",
        "Дата сборки: 2026-12-18 (фиксированная метка ZIP)",
        f"Файлов (без манифеста): {len(files)}",
        "",
        "Исключено: .git, build, data (корневые), config/config.json,",
        "dist/config, dist/data, __pycache__, .pytest_cache, *.pyc, *.pyo,",
        "файлы-блокировки Office (~$*), собираемый архив и его .sha256.",
        "",
        "SHA-256 (64 hex)                                         Размер  Путь",
    ]
    for rel, path in files:
        manifest_lines.append(
            f"{_sha256_file(path)}  {path.stat().st_size:>12}  {rel.as_posix()}"
        )
    manifest = "\n".join(manifest_lines) + "\n"

    tmp_path = ARCHIVE_PATH.with_name(ARCHIVE_PATH.name + ".tmp")
    with zipfile.ZipFile(
        tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
    ) as zf:
        for rel, path in files:
            zf.writestr(_zip_info(f"{TOP_NAME}/{rel.as_posix()}"), path.read_bytes())
        zf.writestr(
            _zip_info(f"{TOP_NAME}/FULL_ARCHIVE_MANIFEST.txt"),
            manifest.encode("utf-8"),
        )

    test_error = None
    with zipfile.ZipFile(tmp_path, "r") as zf:
        test_error = zf.testzip()
        names = zf.namelist()
        count = len(names)
    if test_error is not None:
        tmp_path.unlink(missing_ok=True)
        print("Ошибка проверки архива:", test_error, file=sys.stderr)
        return 1
    tmp_path.replace(ARCHIVE_PATH)

    digest = _sha256_file(ARCHIVE_PATH)
    SHA_PATH.write_text(f"{digest}  {ARCHIVE_NAME}\n", encoding="utf-8")

    print("Полный архив проекта создан:")
    print(" ", ARCHIVE_PATH)
    print(f"  размер: {ARCHIVE_PATH.stat().st_size} байт")
    print(f"  файлов в ZIP (с манифестом): {count}")
    print(f"  SHA-256: {digest}")
    print("  sha256-файл:", SHA_PATH)
    print(f"  верхний каталог в архиве: {TOP_NAME}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
