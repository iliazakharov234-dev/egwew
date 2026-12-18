#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Сборка самодостаточного релизного ZIP-архива системы мониторинга.

Запуск из корня проекта:
    python scripts\\build_release_archive.py

Результат:
    dist\\availability-monitor-1.0.0.zip
    dist\\availability-monitor-1.0.0.zip.sha256

Архив содержит готовый исполняемый файл Monitor.exe, run_demo.cmd, исходники,
скрипты запуска, пример настроек, схему БД, тесты и собственный README. Данные
предыдущих запусков, config\\config.json, кэш Python и прочие артефакты в архив
не попадают. Сборщик использует только стандартную библиотеку Python и не
оставляет временных файлов в проекте. Перед сборкой архива нужен собранный
dist\\Monitor.exe (python scripts\\build_exe.py).
"""
from __future__ import annotations

import hashlib
import os
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

VERSION = "1.0.0"
TOP_DIR = f"availability-monitor-{VERSION}"
ARCHIVE_NAME = f"{TOP_DIR}.zip"
ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = ROOT / "dist"

# Фиксированная дата записей zip (2026-12-18 00:00:00) — сборка воспроизводима.
ZIP_DATE_TIME = (2026, 12, 18, 0, 0, 0)

# Файлы, которые копируются в архив (пути относительно корня проекта).
EXPLICIT_FILES = (
    "demo/target_app.py",
    "scripts/run_demo.ps1",
    "scripts/start_measurement.ps1",
    "scripts/bootstrap_demo.py",
    "config/config.example.json",
    "docs/db_schema.sql",
)

# Готовый exe кладётся в корень архива (не dist/Monitor.exe).
MONITOR_EXE_NAME = "Monitor.exe"
# Пакетный файл запуска quickstart двойным кликом (ASCII, CRLF).
RUN_DEMO_CMD = (
    "@echo off\r\n"
    "chcp 65001 >nul\r\n"
    '"%~dp0Monitor.exe" quickstart %*\r\n'
    "exit /b %ERRORLEVEL%\r\n"
)

FORBIDDEN_SEGMENTS = {
    "__pycache__",
    ".git",
    ".pytest_cache",
    "data",
    "dist",
    "tools",
    "screenshots",
    "report_src",
    "test_results",
    "figures",
    "logs",
}
FORBIDDEN_SUFFIXES = {
    ".pyc",
    ".pyo",
    ".db",
    ".db-wal",
    ".db-shm",
    ".log",
    ".docx",
    ".pdf",
    ".png",
    ".svg",
}
FORBIDDEN_PATHS = {
    "config/config.json",
    "docs/report_meta.json",
}

RELEASE_README = r"""
# Система мониторинга сетевой доступности веб-приложения

Версия 1.0.0. Сборка для Windows x64; запуск на другом компьютере не
требует установленного Python и дополнительных библиотек.

## Состав архива

- `Monitor.exe` — единый исполняемый файл системы (ядро, веб-сервер, демо-стенд,
  встроенная схема БД и пример настроек внутри).
- `run_demo.cmd` — запуск демонстрации двойным щелчком.
- `README.md`, `VERSION`, `RELEASE_MANIFEST.txt` — эта инструкция, версия и
  перечень файлов с контрольными суммами.
- `monitor/` — исходный код ядра, проверок, хранения, REST API и веб-части.
- `demo/target_app.py` — учебный демо-стенд с режимами normal, delay, error,
  down, alternating.
- `scripts/run_demo.ps1`, `scripts/bootstrap_demo.py`,
  `scripts/start_measurement.ps1` — запуск демонстрации и длительного
  измерения без Python (для PowerShell-варианта нужен установленный Python
  или используйте `Monitor.exe`).
- `config/config.example.json` — пример настроек.
- `docs/db_schema.sql` — схема базы данных SQLite.
- `tests/` — автотесты (нужен Python 3.10+).

## Требования

- Windows 10/11 x64, свободные локальные порты 8080, 8081, 8082 (по умолчанию;
  меняются в `config\config.json`) и права записи в папку программы.
- Python, Word, браузерные расширения и доступ в Интернет для работы системы
  не требуются; для встроенного браузера достаточно установленного браузера
  по умолчанию.
- Все сервисы слушают только `127.0.0.1` (этот компьютер). Логин, пароль,
  учётные записи и роли не нужны: веб-интерфейс открывается сразу.

## Быстрый запуск

1. Распакуйте архив в папку с правами записи (например, `C:\work\monitoring`).
2. Запустите `run_demo.cmd` двойным щелчком (или `Monitor.exe`; при запуске без
   аргументов он выполняет ту же команду `quickstart`). При предупреждении
   SmartScreen выберите «Подробнее» → «Выполнить в любом случае» (файл без
   цифровой подписи).
3. `quickstart` создаст рядом с `Monitor.exe` файл `config\config.json` из
   встроенного примера (если его нет), поднимет демо-стенд на
   `127.0.0.1:8081` и порт управления `127.0.0.1:8082`, создаст цель
   «Демо-стенд» (если её ещё нет), запустит монитор, веб-сервер на
   `http://127.0.0.1:8080` и откроет браузер. Браузер откроет страницу
   `/summary` сразу, без страницы входа.
4. Если браузер не открылся автоматически, перейдите по адресу
   `http://127.0.0.1:8080` вручную.
5. Окно консоли оставьте открытым: в нём печатаются служебные сообщения.
   Остановка — `Ctrl+C` в консоли или закрытие окна консоли (система штатно
   остановит монитор, веб-сервер и демо-стенд).

Порт веб-сервера по умолчанию — `8080`, демо-стенда — `8081`, управления
стендом — `8082`. Если порт занят, измените значения в `config\config.json`
(параметры `server.port`, `demo.port`, `demo.control_port`) и запустите снова.

## Что видно в интерфейсе

- `/summary` — сводка целей: имя, адрес, состояние (Доступна / Недоступна /
  Неизвестно), время последней проверки и отклик в миллисекундах; кнопка
  «Добавить цель» доступна сразу.
- `/targets/new` — форма создания цели; `/targets/<id>` — карточка цели с
  доступностью за 24 часа, 7 и 30 суток, графиком времени ответа, последними
  прогонами и историей инцидентов; `/targets/<id>/edit` — редактирование.
- `/incidents` — журнал инцидентов с фильтрами и длительностью.
- Страниц входа и управления пользователями нет; все действия доступны без
  регистрации и входа.

## Проверка отказа и восстановления

Демо-стенд имеет локальный API управления. Включить ошибку HTTP 503 (режим
`error`) в PowerShell:

```
Invoke-RestMethod -Method Put -Uri http://127.0.0.1:8082/control/mode -ContentType 'application/json; charset=utf-8' -Body '{"mode":"error","error_code":503}'
```

Неуспешные прогоны цели «Демо-стенд» идут каждые 10 с (таймаут 5 с); после
трёх неудач подряд (N=3) открывается инцидент и цель становится
«Недоступна» — обычно через 20–35 с после переключения. Вернуть норму:

```
Invoke-RestMethod -Method Put -Uri http://127.0.0.1:8082/control/mode -ContentType 'application/json; charset=utf-8' -Body '{"mode":"normal"}'
```

После двух успешных прогонов подряд (M=2) инцидент закрывается — обычно через
10–20 с. Другие режимы стенда (`delay`, `down`, `alternating`) описаны в
`docs/contracts/demo_api.md` полного проекта; для `down` порт 8081 закрывается,
и проверка получает отказ соединения.

## Остановка и завершение

- `Ctrl+C` в окне консоли — штатная остановка не более 5 с; после неё
  `http://127.0.0.1:8080` недоступен.
- Для автоматической остановки: `Monitor.exe quickstart --auto-stop-hours 0.1`
  (часы — дробное положительное число) или `--no-browser`, чтобы не открывать
  браузер.
- После остановки процессов `Monitor.exe`, демо-стенда и прослушивания портов
  8080–8082 не остаётся.

## Данные, сброс и настройки

- `config\config.json` — создаётся из примера при первом запуске; остальные
  параметры (интервалы, таймауты, пороги N/M, порты, журнал, уведомления)
  описаны в `docs/config.md` полного проекта.
- `data\monitor.db` — база SQLite (цели, прогоны, проверки, инциденты,
  часовые сводки); `data\logs\monitor.log` — журнал (ротация 1 МБ × 5).
- Полный сброс состояния: остановите систему (`Ctrl+C`), удалите папку `data\`
  и при желании `config\config.json` — при следующем запуске они создадутся
  заново. Не удаляйте эти файлы при запущенном `Monitor.exe`.
- Учётных записей, паролей и cookie система не хранит и не запрашивает.

## Команды Monitor.exe

`Monitor.exe --help` и `Monitor.exe --version`; `quickstart` (по умолчанию без
аргументов), `run`, `demo`, `once`; у `quickstart`/`run`/`demo` есть параметр
`--auto-stop-hours`, у `quickstart` также `--no-browser`. Команды входа и
управления пользователями отсутствуют. При наличии Python 3.10+ те же команды
доступны как `python -m monitor ...` из корня полного проекта; для `run_demo.cmd`
и `Monitor.exe` Python не нужен.

## Автотесты (при наличии Python 3.10+)

Из корня проекта: `python -m unittest discover -s tests` — 263 автотеста,
ожидается `OK` (около 70–80 с, офлайн). Тесты создают временные базы и
используют свободные loopback-порты, рабочие данные `data\` не изменяются.

## Безопасность и ограничения

- Серверы слушают только `127.0.0.1`; не открывайте доступ к портам из сети.
- Вход не требуется; это однопользовательская локальная система для одного
  компьютера, без ролей, разграничения прав и защиты от других локальных
  пользователей компьютера. Не используйте её как публичный сервис.
- `Monitor.exe` не подписан (возможен SmartScreen), рассчитан на Windows x64;
  onefile-сборка распаковывается во временную папку `%TEMP%`, поэтому требуется
  право записи в каталог программы и во временную папку.
- Встроенный HTTP-сервер и SQLite WAL рассчитаны на локальную нагрузку
  (проверено: 50 целей с интервалом 30 с без пропусков; объём сырых данных за
  30 суток для 50 целей — около 4,65 ГБ); нет кластеризации, SNMP-агентов и
  внешних СУБД.
- Демо-стенд — учебный: режимы отказа переключаются локальным API управления,
  реальные сайты для длительного измерения задаются отдельно.
"""


class ArchiveError(Exception):
    """Понятная ошибка сборки релизного архива."""


@dataclass(frozen=True)
class SourceFile:
    """Файл, включаемый в архив."""

    rel_path: str
    data: bytes

    @property
    def arcname(self) -> str:
        return f"{TOP_DIR}/{self.rel_path}"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _to_rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _is_forbidden(rel_path: str) -> bool:
    parts = rel_path.split("/")
    if any(part in FORBIDDEN_SEGMENTS for part in parts):
        return True
    if rel_path in FORBIDDEN_PATHS:
        return True
    if rel_path.lower().endswith(tuple(FORBIDDEN_SUFFIXES)):
        return True
    if rel_path.endswith((".pyc", ".pyo")):
        return True
    return False


def _collect_sources() -> list[SourceFile]:
    """Собирает список файлов архива и проверяет его до упаковки."""
    if not (ROOT / "monitor").is_dir():
        raise ArchiveError(
            f"не найдена папка monitor в корне проекта: {ROOT}"
        )

    paths: list[Path] = []

    monitor_dir = ROOT / "monitor"
    for path in sorted(monitor_dir.rglob("*.py")):
        if path.is_file() and "__pycache__" not in path.parts:
            paths.append(path)
    static_dir = monitor_dir / "web" / "static"
    if not static_dir.is_dir():
        raise ArchiveError("не найдена папка monitor/web/static")
    for path in sorted(static_dir.rglob("*")):
        if path.is_file():
            paths.append(path)

    for rel in EXPLICIT_FILES:
        path = ROOT / rel
        if not path.is_file():
            raise ArchiveError(f"не найден обязательный файл: {rel}")
        paths.append(path)

    tests_dir = ROOT / "tests"
    if not tests_dir.is_dir():
        raise ArchiveError("не найдена папка tests")
    for path in sorted(tests_dir.glob("*.py")):
        if path.is_file():
            paths.append(path)
    fixtures_dir = tests_dir / "fixtures"
    if fixtures_dir.is_dir():
        for path in sorted(fixtures_dir.rglob("*")):
            if path.is_file():
                paths.append(path)

    # Проверка полноты набора тестов и fixtures.
    test_names = {p.name for p in tests_dir.glob("test_*.py")}
    if not test_names:
        raise ArchiveError("в папке tests не найдено тестовых файлов test_*.py")
    if "fakes.py" not in {p.name for p in tests_dir.glob("*.py")}:
        raise ArchiveError("в папке tests не найден fakes.py")
    if not (fixtures_dir / "ping_en_127_0_0_1.txt").is_file():
        raise ArchiveError("в папке tests/fixtures не хватает файлов-примеров")

    sources: list[SourceFile] = []
    seen: set[str] = set()
    for path in paths:
        rel = _to_rel(path)
        if rel in seen:
            continue
        if _is_forbidden(rel):
            raise ArchiveError(f"запрещённый файл в списке упаковки: {rel}")
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise ArchiveError(f"не удалось прочитать {rel}: {exc}") from exc
        sources.append(SourceFile(rel, data))
        seen.add(rel)

    exe_path = DIST_DIR / MONITOR_EXE_NAME
    if not exe_path.is_file():
        raise ArchiveError(
            "не найден dist/Monitor.exe — сначала выполните python scripts\\build_exe.py"
        )
    try:
        exe_data = exe_path.read_bytes()
    except OSError as exc:
        raise ArchiveError(f"не удалось прочитать dist/Monitor.exe: {exc}") from exc
    if len(exe_data) < 1024 * 1024:
        raise ArchiveError("dist/Monitor.exe подозрительно мал — пересоберите его")
    for special in (
        SourceFile(MONITOR_EXE_NAME, exe_data),
        SourceFile("run_demo.cmd", RUN_DEMO_CMD.encode("ascii")),
    ):
        if _is_forbidden(special.rel_path):
            raise ArchiveError(
                f"запрещённое имя в списке упаковки: {special.rel_path}"
            )
        if special.rel_path in seen:
            raise ArchiveError(f"дублирующийся файл: {special.rel_path}")
        sources.append(special)
        seen.add(special.rel_path)

    if (
        "D:\\У" in RELEASE_README
        or "D:/У" in RELEASE_README
        or "УЧёба" in RELEASE_README
    ):
        raise ArchiveError("README релиза содержит абсолютный путь исходного ПК")

    sources.append(
        SourceFile("README.md", RELEASE_README.encode("utf-8"))
    )
    sources.append(SourceFile("VERSION", (VERSION + "\n").encode("utf-8")))
    sources.sort(key=lambda item: item.rel_path)

    # Расширенная проверка итогового списка путей.
    for item in sources:
        if _is_forbidden(item.rel_path):
            raise ArchiveError(
                f"запрещённый файл в итоговом списке: {item.rel_path}"
            )
    return sources


def _build_manifest(sources: Iterable[SourceFile]) -> bytes:
    items = sorted(sources, key=lambda item: item.rel_path)
    total = sum(len(item.data) for item in items)
    lines = [
        f"Availability Monitor {VERSION} — release manifest",
        f"Files (without this manifest): {len(items)}",
        f"Total bytes (without this manifest): {total}",
        "Format: size_bytes  sha256  path",
        "",
    ]
    for item in items:
        lines.append(
            f"{len(item.data):>9}  {_sha256_bytes(item.data)}  {item.rel_path}"
        )
    lines.append("")
    return "\n".join(lines).encode("utf-8")


def _write_zip(
    zip_path: Path, entries: list[tuple[str, bytes]]
) -> None:
    tmp_path = zip_path.with_name(zip_path.name + ".tmp")
    try:
        with zipfile.ZipFile(
            tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
        ) as archive:
            for arcname, data in entries:
                info = zipfile.ZipInfo(arcname, date_time=ZIP_DATE_TIME)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                archive.writestr(info, data)
        with zipfile.ZipFile(tmp_path, "r") as archive:
            bad = archive.testzip()
            if bad is not None:
                raise ArchiveError(f"повреждённая запись в архиве: {bad}")
            for name in archive.namelist():
                if not name.startswith(TOP_DIR + "/"):
                    raise ArchiveError(
                        f"запись вне верхней папки {TOP_DIR}/: {name}"
                    )
                rel = name[len(TOP_DIR) + 1 :]
                if _is_forbidden(rel) or rel.endswith("/"):
                    raise ArchiveError(f"запрещённая запись в архиве: {name}")
            names = set(archive.namelist())
            for required in (
                f"{TOP_DIR}/{MONITOR_EXE_NAME}",
                f"{TOP_DIR}/run_demo.cmd",
                f"{TOP_DIR}/README.md",
                f"{TOP_DIR}/RELEASE_MANIFEST.txt",
            ):
                if required not in names:
                    raise ArchiveError(
                        f"в архиве нет обязательного файла: {required}"
                    )
        os.replace(tmp_path, zip_path)
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def build() -> tuple[Path, Path, int, str, int]:
    """Собирает архив и файл контрольной суммы.

    Возвращает (zip_path, sha_path, zip_size, sha256, file_count).
    """
    sources = _collect_sources()
    manifest = _build_manifest(sources)
    entries: list[tuple[str, bytes]] = [
        (item.arcname, item.data) for item in sources
    ]
    entries.append((f"{TOP_DIR}/RELEASE_MANIFEST.txt", manifest))
    entries.sort(key=lambda pair: pair[0])

    if _is_forbidden("RELEASE_MANIFEST.txt"):
        raise ArchiveError("манифест попал в запрещённые имена")

    DIST_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = DIST_DIR / ARCHIVE_NAME
    sha_path = DIST_DIR / (ARCHIVE_NAME + ".sha256")

    _write_zip(zip_path, entries)

    zip_bytes = zip_path.read_bytes()
    digest = _sha256_bytes(zip_bytes)
    sha_line = f"{digest}  {ARCHIVE_NAME}\n"
    sha_tmp = sha_path.with_name(sha_path.name + ".tmp")
    try:
        sha_tmp.write_bytes(sha_line.encode("utf-8"))
        os.replace(sha_tmp, sha_path)
    except Exception:
        try:
            sha_tmp.unlink()
        except OSError:
            pass
        raise

    return zip_path, sha_path, len(zip_bytes), digest, len(entries)


def main() -> int:
    try:
        zip_path, sha_path, size, digest, count = build()
    except ArchiveError as exc:
        print(f"Ошибка сборки архива: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Ошибка ввода-вывода при сборке архива: {exc}", file=sys.stderr)
        return 1
    except zipfile.BadZipFile as exc:
        print(f"Ошибка ZIP-архива: {exc}", file=sys.stderr)
        return 1

    try:
        rel_zip = zip_path.relative_to(ROOT).as_posix()
        rel_sha = sha_path.relative_to(ROOT).as_posix()
    except ValueError:
        rel_zip = str(zip_path)
        rel_sha = str(sha_path)

    print("Релизный архив собран.")
    print(f"  Архив:       {rel_zip}")
    print(f"  Записей ZIP: {count} (файлов: {count - 1} + манифест)")
    print(f"  Размер:      {size} байт ({size / 1024:.1f} КБ)")
    print(f"  SHA-256:     {digest}")
    print(f"  Контрольная сумма: {rel_sha}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
