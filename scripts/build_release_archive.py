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

RELEASE_README = """# Система мониторинга сетевой доступности веб-приложения

Релизный архив версии 1.0.0. Учебный проект: система по расписанию проверяет
сетевую доступность веб-приложений (DNS, ICMP, TCP, HTTP(S)), сохраняет
результаты в SQLite, открывает и закрывает инциденты по порогам N и M,
рассчитывает доступность и статистику времени ответа, показывает данные в
локальном веб-интерфейсе и предоставляет REST API. В комплект входит
демонстрационный стенд с управляемыми режимами работы.

В архиве есть **готовый исполняемый файл `Monitor.exe`**: для запуска системы
**Python не нужен** — интерпретатор Python и стандартная библиотека уже
встроены в exe. Ничего устанавливать и скачивать из Интернета не требуется.
Все сервисы слушают только `127.0.0.1`.

## 1. Состав архива

```
availability-monitor-1.0.0/
├── Monitor.exe                  готовый исполняемый файл (Windows, без Python)
├── run_demo.cmd                 запуск Monitor.exe quickstart двойным кликом
├── README.md                    этот файл
├── VERSION                      версия архива (1.0.0)
├── RELEASE_MANIFEST.txt         список файлов, размеры и SHA-256
├── monitor/                     исходники пакета монитора: ядро, проверки, веб-сервер, static/
├── demo/target_app.py           исходник демонстрационного стенда
├── scripts/
│   ├── run_demo.ps1             быстрый запуск демонстрации (версия для Python)
│   ├── bootstrap_demo.py        создание учётных записей и целей (для Python)
│   └── start_measurement.ps1    длительное измерение 12–24 ч (для Python)
├── config/config.example.json   пример настроек (config.json создаётся при запуске)
├── docs/db_schema.sql           схема базы данных (встроена в exe)
└── tests/                       автотесты (unittest) и fixtures/ (для проверки с Python)
```

Исходники и тесты лежат в архиве для проверки и сопровождения при наличии
Python; для обычной работы достаточно одного `Monitor.exe`. В архиве нет
базы данных, журналов, сохранённых паролей, файлов отчёта и снимков экрана:
всё рабочее создаётся при первом запуске рядом с exe.

## 2. Быстрый запуск на другом ПК (Python не нужен)

Требования: Windows 10/11 (64-бит), современный браузер, свободные локальные
порты `127.0.0.1`: 8080 (интерфейс и API), 8081 (демо-стенд), 8082
(управление стендом). Права администратора и доступ в Интернет не нужны.

1. Распакуйте архив в **любую папку с правами на запись**, например на
   Рабочий стол или в Документы. Не запускайте из `Program Files`,
   `C:\\Windows` или с компакт-диска: рядом с `Monitor.exe` создаются
   `config\\config.json`, `data\\monitor.db` и `data\\logs\\monitor.log`.
2. Запустите `Monitor.exe` **двойным кликом** (без аргументов он сам запускает
   режим `quickstart`). Также можно запустить `run_demo.cmd` двойным кликом
   или в PowerShell из папки архива:

   ```powershell
   .\\Monitor.exe
   # или с параметрами:
   .\\Monitor.exe quickstart --no-browser
   .\\run_demo.cmd --auto-stop-hours 0.05 --no-browser
   ```

3. Файл не подписан сертификатом, поэтому Windows SmartScreen может показать
   синее окно «Windows защитила ваш компьютер». Нажмите **«Подробнее» →
   «Выполнить в любом случае»**. Антивирус при первом запуске может проверить
   файл: exe упакован PyInstaller (onefile) и при старте распаковывает себя во
   временную папку `%TEMP%\\_MEI...` (это нормально, занимает 1–2 секунды).
4. Откроется окно консоли. В нём появятся строки с логинами и **новыми
   случайными паролями** (по 12 символов, генерируются заново при каждом
   запуске):

   ```
   LOGIN_ADMIN=admin
   PASSWORD_ADMIN=<12 случайных символов>
   LOGIN_VIEWER=viewer
   PASSWORD_VIEWER=<12 случайных символов>
   ```

   Пароли показываются только в консоли и не записываются в журнал или базу
   данных в открытом виде. **Не закрывайте окно консоли**, пока работает
   система: в нём отображаются пароли и журнал, а закрытие окна или `Ctrl+C`
   останавливают монитор, веб-сервер и демо-стенд.

5. После готовности веб-сервера автоматически откроется браузер по умолчанию
   с адресом `http://127.0.0.1:8080` (открывается после того, как страница
   входа `/login` начинает отвечать). Если браузер не открылся, скопируйте
   адрес `http://127.0.0.1:8080` из консоли в браузер вручную.
6. Войдите логином `admin` и паролем из строки `PASSWORD_ADMIN` (наблюдатель —
   `viewer` / `PASSWORD_VIEWER`, ему доступны только просмотр и отчёты).
   После входа откроется сводка `/summary` с целью «Демо-стенд».

`Monitor.exe` без аргументов, `Monitor.exe quickstart` и `run_demo.cmd`
делают одно и то же:

1. Создают `config\\config.json` из встроенного `config.example.json`, если
   файла настроек ещё нет.
2. Создают или сбрасывают демо-пользователей `admin` (роль `admin`) и
   `viewer` (роль `viewer`) со случайными паролями и печатают их в консоль.
3. Поднимают демо-стенд на `127.0.0.1:8081` и `127.0.0.1:8082`, при
   отсутствии создают цель «Демо-стенд» (`http://127.0.0.1:8081/health`,
   проверки `tcp` и `http`, интервал 10 с, таймаут 5 с, N = 3, M = 2).
4. Запускают монитор и веб-интерфейс на `http://127.0.0.1:8080` и открывают
   браузер (если не указан `--no-browser`).

Рабочий каталог `Monitor.exe` — всегда папка, где лежит сам exe, независимо
от того, откуда его запустили (из проводника, `cmd`, PowerShell или ярлыка).

### 2.1. Параметры `quickstart` и служебные команды

```powershell
.\\Monitor.exe quickstart --no-browser          # не открывать браузер
.\\Monitor.exe quickstart --auto-stop-hours 0.05  # автоостановка через 0,05 ч (3 мин)
.\\Monitor.exe --config C:\\path\\to\\config.json quickstart --no-browser
.\\Monitor.exe --help
.\\Monitor.exe quickstart --help
.\\Monitor.exe --version                        # monitor 1.0.0
```

- `--auto-stop-hours HOURS` — автоматически остановить всё через указанное
  положительное число часов (можно дробное; удобно для короткой проверки).
- `--no-browser` — не открывать браузер автоматически.
- Глобальный `--config PATH` указывается **до** имени подкоманды; если путь
  относительный, он считается от папки с `Monitor.exe`.
- При запуске `run_demo.cmd` аргументы передаются в `quickstart`, например:
  `run_demo.cmd --auto-stop-hours 0.05 --no-browser`.

Для опытных пользователей в exe доступны и остальные команды CLI:
`init`, `admin create/passwd/list/delete`, `once`, `run`, `demo` (справка —
`Monitor.exe <команда> --help`). Они работают так же, как `python -m monitor`,
но запускаются без Python.

Интерфейс: `/summary` — сводка состояний целей; `/targets` и
`/targets/<id>` — список целей и страница цели (доступность за 24 ч, 7 и
30 суток, SVG-график времени ответа, последние прогоны, история инцидентов);
`/incidents` — журнал инцидентов с фильтрами; `/users` — управление
пользователями (только администратор).

## 3. Проверка отказа демо-стенда и восстановления

При запущенной демонстрации откройте **второе** окно PowerShell и переведите
стенд в режим ошибки HTTP 503:

```powershell
Invoke-RestMethod -Method Put -Uri http://127.0.0.1:8082/control/mode `
  -ContentType 'application/json; charset=utf-8' `
  -Body '{"mode":"error","error_code":503}'
```

Вернуть нормальный режим (HTTP 200, содержимое `OK`):

```powershell
Invoke-RestMethod -Method Put -Uri http://127.0.0.1:8082/control/mode `
  -ContentType 'application/json; charset=utf-8' `
  -Body '{"mode":"normal"}'
```

Статус стенда: `Invoke-RestMethod -Uri http://127.0.0.1:8082/control/status`.

Инцидент открывается после N = 3 неудачных прогонов подряд — для демо-стенда
с интервалом 10 с обычно примерно через 20–35 с после переключения (верхняя
оценка N × интервал + таймаут = 35 с). Цель переходит в состояние
«Недоступна», инцидент появляется в `/incidents` и на странице цели. После
возврата `normal` инцидент закрывается после M = 2 успешных прогонов подряд
(обычно 10–20 с), цель снова «Доступна».

## 4. Остановка

- `Ctrl+C` в окне консоли `Monitor.exe` (или закрытие окна консоли) —
  монитор, веб-сервер и демо-стенд завершаются штатно за несколько секунд;
  после остановки сайт `http://127.0.0.1:8080` недоступен, порты 8080–8082
  освобождаются, «осиротевших» процессов не остаётся.
- При запуске с `--auto-stop-hours H` остановка происходит автоматически
  через H часов.
- Если окно консоли было закрыто аварийно, проверьте диспетчер задач: при
  необходимости завершите оставшийся процесс `Monitor.exe`.

## 5. Где хранятся данные и как сбросить состояние

Рядом с `Monitor.exe` создаются:

- `config\\config.json` — настройки (при первом запуске копия встроенного
  `config\\config.example.json`);
- `data\\monitor.db` — база данных SQLite (режим WAL);
- `data\\logs\\monitor.log` — журнал (файлы ротации `monitor.log.1` и т. д.).

Чтобы сбросить состояние, остановите систему (`Ctrl+C`), удалите папку
`data\\` и файл `config\\config.json`. При следующем запуске они будут созданы
заново, а демонстрационные пароли сгенерированы новые. Если `Monitor.exe`
запущен, файлы могут быть заняты — сначала остановите его.

## 6. Настройка и порты

Файл `config\\config.json` — JSON в кодировке UTF-8. Основные параметры:

| Параметр | По умолчанию | Назначение |
|---|---|---|
| `server.port` | `8080` | порт веб-интерфейса и API (`127.0.0.1`) |
| `demo.port` | `8081` | порт демонстрационного стенда (`127.0.0.1`) |
| `demo.control_port` | `8082` | порт управления стендом (`127.0.0.1`) |
| `database.path` | `data/monitor.db` | файл базы данных SQLite |
| `logging.file` | `data/logs/monitor.log` | файл журнала |

Если порт 8080, 8081 или 8082 занят другим процессом, остановите систему,
измените соответствующий параметр (`server.port`, `demo.port`,
`demo.control_port`) в `config\\config.json` и запустите снова. Относительные
пути в конфигурации считаются от папки с `Monitor.exe`. Адреса `bind_host`
по умолчанию равны `127.0.0.1`; менять их на внешние не рекомендуется.

## 7. Проверка исходников и тестов (необязательно, нужен Python 3.10+)

Для запуска `Monitor.exe` Python не нужен. Исходники и тесты включены в архив
для проверки при наличии Python 3.10 или новее (проверено на 3.13.15);
сторонние библиотеки не требуются. Из корня распакованной папки:

```powershell
python -X utf8 -m unittest discover -s tests
```

Ожидаемый результат: **286 тестов, OK** (около 1–2 минут). Тесты полностью
офлайн, создают временные базы данных и слушают свободные локальные порты на
`127.0.0.1`, рабочие файлы `data\\` и `config\\config.json` не затрагивают.
Без Python тесты не запускаются, но `Monitor.exe` полностью самодостаточен.

Длительное измерение (12–24 ч) относится к опциональной Python-версии:
`powershell -ExecutionPolicy Bypass -File scripts\\start_measurement.ps1`.
В архив намеренно не включён `docs\\report_meta.json`, поэтому без него
проверяется только демо-стенд. Для `Monitor.exe` длительное измерение не
требуется.

## 8. Безопасность

- Все сервисы слушают только loopback-адрес `127.0.0.1`; не выставляйте их в
  локальную сеть и Интернет и не меняйте `bind_host` без необходимости.
- Пароли демонстрационных пользователей случайны, показываются только в
  консоли и не записываются в журнал или настройки в открытом виде.
- В архиве нет сохранённых паролей, баз данных и журналов предыдущих запусков.

## 9. Ограничения

- `Monitor.exe` рассчитан только на Windows 10/11 (64-бит); на Linux/macOS
  он не запускается. Исходники при наличии Python теоретически кроссплатформенны,
  но проверялись только в Windows.
- Исполняемый файл не подписан: возможны предупреждение SmartScreen («Подробнее →
  Выполнить в любом случае») и проверка антивирусом при первом запуске.
- Нужна папка с правами на запись рядом с exe: в `Program Files` и других
  защищённых каталогах `config\\config.json`, `data\\monitor.db` и журнал не
  создадутся. Распакуйте архив на Рабочий стол или в Документы.
- Консольное окно обязательно: в нём печатаются пароли и работают монитор,
  веб-сервер и демо-стенд; закрытие консоли останавливает систему.
- Демонстрационные пароли видны в консоли запуска — не используйте этот режим
  как постоянный сервис с реальными пользователями.
- При первом старте onefile-сборка распаковывается во временную папку
  `%TEMP%`; антивирус/EDR с жёсткими правилами может замедлить или заблокировать
  запуск — добавьте файл в исключения, если он был проверен.
- Python 3.10+ нужен только для автотестов исходников и сценариев длительного
  измерения из папки `scripts\\`; для запуска и работы `Monitor.exe` он не нужен.
- Внешние адреса для длительного измерения в архив не включены; без
  `docs\\report_meta.json` измеряется только демо-стенд.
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
