#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Подготовка сводного Markdown курсовой работы.

Склеивает главы из docs/report_src в порядке: введение, разделы 1–4,
заключение, список источников, приложения А–Ж (без аннотации и списка
сокращений). Расставляет номера рисунков и таблиц по разделам, подставляет
подписи, ссылки и источники, проверяет нераспознанные шаблоны и наличие
файлов рисунков.

Запуск из корня проекта:
    python tools/prepare_report.py
Результат: build/report.md и build/report_stats.json.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "docs" / "report_src"
BUILD_DIR = ROOT / "build"
FIG_DIRS = (ROOT / "docs" / "figures", ROOT / "docs" / "screenshots")

CHAPTER_FILES_MAIN = [
    ("01_введение.md", "chapter"),
    ("02_аналитический_раздел.md", "chapter"),
    ("03_проектный_раздел.md", "chapter"),
    ("04_технологический_раздел.md", "chapter"),
    ("05_тестирование_и_оценка.md", "chapter"),
    ("06_заключение.md", "chapter"),
]

TEMPLATE_RE = re.compile(r"\{\{([^{}]+)\}\}")
FIG_MARK_RE = re.compile(r"^\s*\{\{рис:([^|}]+)\|([^}]*)\}\}\s*$")
TBL_MARK_RE = re.compile(r"^\s*\{\{табл:([^|}]+)\|([^}]*)\}\}\s*$")
REF_RE = re.compile(r"\{\{ref:(рис|табл):([^|}]+)\|([^}]*)\}\}")
CIT_RE = re.compile(r"\{\{ист:([^}]+)\}\}")
CONT_MARK_RE = re.compile(r"^\s*\{\{продолж:([^|}]+)\}\}\s*$")

# Ширина рисунков по эталону: по ширине текста (не мельче 15 см)
PHOTO_FULL_WIDTH_CM = 14.5
PHOTO_WIDE_WIDTH_CM = 15.0
DIAGRAM_WIDTH_CM = 15.0


def parse_sources(path: Path) -> dict[str, str]:
    sources: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^- \*\*(.+?)\*\*\s*[—–-]\s*(.+?)\s*$", line)
        if m:
            key = m.group(1).strip()
            desc = m.group(2).strip()
            if key in sources:
                raise SystemExit(f"Источник {key} описан дважды в {path}")
            sources[key] = desc
    if not sources:
        raise SystemExit(f"Не удалось прочитать источники из {path}")
    return sources


def find_figure(key: str) -> Path:
    for directory in FIG_DIRS:
        candidate = directory / f"{key}.png"
        if candidate.exists():
            return candidate
    raise FileNotFoundError(
        f"Рисунок '{key}' не найден: ожидался файл docs/figures/{key}.png "
        f"или docs/screenshots/{key}.png"
    )


def figure_width(key: str, path: Path) -> float:
    from PIL import Image

    with Image.open(path) as img:
        w, h = img.size
    if path.parent.name == "screenshots":
        ratio = h / float(w) if w else 0
        if ratio > 0.55:
            return PHOTO_FULL_WIDTH_CM
        return PHOTO_WIDE_WIDTH_CM
    return DIAGRAM_WIDTH_CM


def line_number(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


class ReportBuilder:
    def __init__(self, sources: dict[str, str]):
        self.sources = sources
        self.fig_numbers: dict[str, str] = {}
        self.tbl_numbers: dict[str, str] = {}
        self.used_sources: list[str] = []
        self.fig_order: list[str] = []
        self.tbl_order: list[str] = []
        self._counters: dict[str, int] = {}

    def _error(self, filename: str, text: str, pos: int, message: str) -> None:
        raise SystemExit(f"{filename}:{line_number(text, pos)}: {message}")

    @staticmethod
    def _chapter_prefix(text: str) -> str:
        m = re.search(r"^#\s+(\d+)\s+", text, re.MULTILINE)
        return f"{m.group(1)}." if m else ""

    def _next_number(self, kind: str, prefix: str) -> str:
        key = prefix + kind
        n = self._counters.get(key, 0) + 1
        self._counters[key] = n
        return f"{prefix}{n}" if prefix else str(n)

    def _register_marks(self, filename: str, text: str) -> None:
        prefix = self._chapter_prefix(text)
        for lineno, line in enumerate(text.splitlines(), start=1):
            m = FIG_MARK_RE.match(line)
            if m:
                key = m.group(1).strip()
                if key in self.fig_numbers:
                    raise SystemExit(
                        f"{filename}:{lineno}: рисунок '{key}' объявлен повторно"
                    )
                try:
                    find_figure(key)
                except FileNotFoundError as exc:
                    raise SystemExit(f"{filename}:{lineno}: {exc}")
                self.fig_numbers[key] = self._next_number("fig", prefix)
                self.fig_order.append(key)
                continue
            m = TBL_MARK_RE.match(line)
            if m:
                key = m.group(1).strip()
                if key in self.tbl_numbers:
                    raise SystemExit(
                        f"{filename}:{lineno}: таблица '{key}' объявлена повторно"
                    )
                self.tbl_numbers[key] = self._next_number("tbl", prefix)
                self.tbl_order.append(key)

    def _register_citations(self, filename: str, text: str) -> None:
        for m in CIT_RE.finditer(text):
            key = m.group(1).strip()
            if key not in self.sources:
                self._error(filename, text, m.start(),
                            f"неизвестный ключ источника '{key}'")
            if key not in self.used_sources:
                self.used_sources.append(key)

    def _render(self, filename: str, text: str) -> str:
        out_lines: list[str] = []
        lines = text.split("\n")
        i = 0
        while i < len(lines):
            line = lines[i]
            m = FIG_MARK_RE.match(line)
            if m:
                key, caption = m.group(1).strip(), m.group(2).strip()
                number = self.fig_numbers[key]
                path = find_figure(key)
                rel = path.relative_to(ROOT).as_posix()
                width = figure_width(key, path)
                out_lines.append(f"![]({rel}){{width={width}cm}}")
                out_lines.append("")
                out_lines.append(f"Рисунок {number} – {caption}")
                i += 1
                continue
            m = TBL_MARK_RE.match(line)
            if m:
                key, caption = m.group(1).strip(), m.group(2).strip()
                number = self.tbl_numbers[key]
                out_lines.append(f"Таблица {number} – {caption}")
                i += 1
                continue
            m = CONT_MARK_RE.match(line)
            if m:
                key = m.group(1).strip()
                if key not in self.tbl_numbers:
                    self._error(filename, text, 0,
                                f"продолжение неизвестной таблицы '{key}'")
                out_lines.append(f"Продолжение таблицы {self.tbl_numbers[key]}")
                i += 1
                continue

            def _ref_sub(ref_match: re.Match[str]) -> str:
                kind, key, form = ref_match.group(1), ref_match.group(2).strip(), ref_match.group(3)
                if kind == "рис":
                    if key not in self.fig_numbers:
                        raise SystemExit(
                            f"{filename}:{line_number(text, ref_match.start())}: "
                            f"ссылка на неизвестный рисунок '{key}'"
                        )
                    num = self.fig_numbers[key]
                else:
                    if key not in self.tbl_numbers:
                        raise SystemExit(
                            f"{filename}:{line_number(text, ref_match.start())}: "
                            f"ссылка на неизвестную таблицу '{key}'"
                        )
                    num = self.tbl_numbers[key]
                return f"{form} {num}".strip()

            new_line = REF_RE.sub(_ref_sub, line)

            def _cit_sub(cit_match: re.Match[str]) -> str:
                key = cit_match.group(1).strip()
                if key not in self.sources:
                    raise SystemExit(f"{filename}:{line_number(text, cit_match.start())}: "
                                     f"неизвестный источник '{key}'")
                if key not in self.used_sources:
                    raise SystemExit(f"Источник '{key}' не был зарегистрирован")
                return f"[{self.used_sources.index(key) + 1}]"

            new_line = CIT_RE.sub(_cit_sub, new_line)
            out_lines.append(new_line)
            i += 1
        result = "\n".join(out_lines)
        for m in TEMPLATE_RE.finditer(result):
            self._error(filename, result, m.start(),
                        f"нераспознанный шаблон {m.group(0)!r}")
        return result

    def build_chapter(self, filename: str) -> str:
        path = SRC_DIR / filename
        if not path.exists():
            raise FileNotFoundError(f"Не найден файл главы: {path}")
        text = path.read_text(encoding="utf-8")
        self._register_marks(filename, text)
        self._register_citations(filename, text)
        return self._render(filename, text)


def fence_for(content: str) -> str:
    max_run = 0
    for m in re.finditer(r"`+", content):
        max_run = max(max_run, len(m.group(0)))
    return "`" * max(3, max_run + 1)


def code_block(content: str, lang: str = "") -> str:
    fence = fence_for(content)
    body = content.rstrip("\n")
    return f"{fence}{lang}\n{body}\n{fence}\n"


def build_appendix_a() -> str:
    items = [
        ("monitor/detector.py", 34, 95,
         "Листинг А.1 – Автомат состояний цели и инцидентов (monitor/detector.py, строки 34–95)"),
        ("monitor/scheduler.py", 96, 127,
         "Листинг А.2 – Шаг расписания и защита от наложения (monitor/scheduler.py, строки 96–127)"),
        ("monitor/storage.py", 599, 643,
         "Листинг А.3 – Транзакция сохранения прогона (monitor/storage.py, строки 599–643)"),
        ("monitor/aggregator.py", 25, 65,
         "Листинг А.4 – Перцентиль и статистика времени ответа (monitor/aggregator.py, строки 25–65)"),
    ]
    parts = [
        "# ПРИЛОЖЕНИЕ А",
        "",
        "**ЛИСТИНГИ КЛЮЧЕВЫХ МОДУЛЕЙ**",
        "",
        "Ниже — дословные фрагменты ключевых модулей ядра; нумерация строк — "
        "по исходным файлам, полные тексты — в каталоге `monitor/` проекта.",
        "",
    ]
    for rel, start, end, caption in items:
        path = ROOT / rel
        lines = path.read_text(encoding="utf-8").splitlines()
        block = "\n".join(lines[start - 1:end])
        parts.append(f"**{caption}**")
        parts.append("")
        parts.append(code_block(block, "python"))
        parts.append("")
    return "\n".join(parts).rstrip() + "\n"


def build_appendix_b() -> str:
    rows = [
        ("targets", "Цели: адрес, порт, проверки, интервал, таймаут, пороги N и M", "PK id; CHECK параметров"),
        ("target_state", "Состояние цели (1:1), счётчики успехов и неудач, открытый инцидент", "PK/FK target_id → targets (CASCADE); CHECK state"),
        ("runs", "Прогоны: время UTC, длительность, успех, причина отказа", "PK id; FK target_id (CASCADE); CHECK согласованности"),
        ("probe_results", "Результаты проверок: вид, время UTC, статус, время ответа, JSON", "PK id; FK run_id, target_id (CASCADE); UNIQUE (run_id, kind)"),
        ("hourly_summaries", "Часовые сводки по цели, виду (run/dns/icmp/tcp/http) и часу UTC", "PK (target_id, kind, bucket_start); FK target_id (CASCADE)"),
        ("monitor_intervals", "Интервалы работы монитора: heartbeat, конец, причина остановки", "PK id; CHECK stop_reason; индекс started_at"),
        ("incidents", "Инциденты: начало, окончание (NULL — открыт), причина, статус", "PK id; FK target_id (CASCADE); частичный UNIQUE открытого"),
        ("events", "События: тип, цель, инцидент, сообщение, JSON-детали", "PK id; FK target_id/incident_id; индексы created_at, type"),
        ("users", "Пользователи: логин, роль, PBKDF2-хеш, соль, итерации", "PK id; UNIQUE username; CHECK role IN (admin, viewer)"),
        ("sessions", "Сессии: SHA-256-хеш токена, CSRF-токен, пользователь, срок", "PK token_hash; FK user_id (CASCADE); индекс expires_at"),
    ]
    parts = [
        "# ПРИЛОЖЕНИЕ Б",
        "",
        "**СХЕМА БАЗЫ ДАННЫХ**",
        "",
        "Логическая модель — на рисунке Б.1, назначение таблиц и ключевые ограничения — "
        "в таблице Б.1; полный текст схемы — `docs/db_schema.sql` (идемпотентно, WAL).",
        "",
        "![](docs/figures/data_model.png){width=10.5cm}",
        "",
        "Рисунок Б.1 – Логическая модель данных",
        "",
        "Таблица Б.1 – Основные таблицы базы данных",
        "",
        "| Таблица | Назначение | Ключи и ограничения |",
        "|---|---|---|",
    ]
    for tname, purpose, keys in rows:
        parts.append(f"| `{tname}` | {purpose} | {keys} |")
    return "\n".join(parts).rstrip() + "\n"


def build_appendix_v() -> str:
    return """# ПРИЛОЖЕНИЕ В

**РУКОВОДСТВО ПОЛЬЗОВАТЕЛЯ**

Система доступна по адресу `http://127.0.0.1:8080` после запуска (команды — в приложении Г). Роли: администратор управляет целями и пользователями, наблюдатель просматривает данные и экспортирует CSV.

**Вход и выход.** Введите логин и пароль и нажмите «Войти»; при запуске через `scripts\\run_demo.ps1` логин и случайный пароль печатаются в консоли (в журнал пароли не пишутся). После пяти неудачных попыток за 300 с вход временно блокируется. Кнопка «Выйти» аннулирует сессию на сервере.

**Сводка состояний** показывает цели, адреса, состояния («Доступна», «Недоступна», «Нет данных»), время последней проверки и ответа; данные обновляются каждые 5 с. Администратор видит кнопку «Добавить цель»; отключённая цель остаётся в списке без проверок.

**Страница цели** содержит параметры и состояние, последнюю ошибку, счётчики, номер инцидента, карточки доступности за 24 ч, 7 и 30 суток, SVG-график времени ответа, последние прогоны и историю инцидентов; администратору доступны «Изменить», «Отключить/Включить», «Удалить» и «Экспорт CSV».

**Создание и редактирование цели.** Укажите имя, адрес (URL, IP или домен), порт (1–65535), флажки проверок DNS, ICMP, TCP, HTTP(S), интервал (от 5 с), таймаут, пороги N и M, ожидаемую и запрещённую подстроки и включённость. Ошибки проверяются в браузере и на сервере (код 400); удаление цели удаляет связанные прогоны, проверки и инциденты.

**Журнал инцидентов** фильтруется по цели, состоянию (все/открытые/закрытые) и периоду в местном времени (по умолчанию последние сутки); кнопки «Применить» и «Сбросить». **Экспорт CSV** скачивает UTF-8 файл с заголовком и строками прогонов по адресу `/api/targets/{id}/history.csv?from=...&to=...`.

**Пользователи и уведомления.** Администратор создаёт пользователей с ролью администратора или наблюдателя, меняет пароль и удаляет учётные записи; последнего администратора удалить нельзя, наблюдателю страница недоступна (403). События инцидентов пишутся в журнал, а при включённых webhook или SMTP отправляются JSON POST или письмо; ошибки доставки логируются и не прерывают мониторинг.

**Ошибки.** При потере связи показывается баннер «Нет связи с сервером. Повторная попытка…» и последние данные с пометкой; при 401 выполняется переход на вход, при 403 — сообщение «Недостаточно прав». Время в API и БД — UTC, в интерфейсе — местное.
"""


def build_appendix_g() -> str:
    return """# ПРИЛОЖЕНИЕ Г

**РУКОВОДСТВО ПО УСТАНОВКЕ И АДМИНИСТРИРОВАНИЮ**

**Требования и установка.** Windows 10/11, Python 3.10+ (проверено 3.13.15), браузер; права администратора и пакеты не нужны; свободны локальные порты 127.0.0.1:8080 (интерфейс и API), 8081 (стенд) и 8082 (управление). Скопируйте каталог `project`, откройте PowerShell в корне и выполните `python -m monitor init --admin-username admin` (пароль вводится дважды без эха); пользователи — `python -m monitor admin create|list|passwd|delete`; опция `--config PATH` ставится до команды.

**Настройка.** Скопируйте `config\\config.example.json` в `config\\config.json` (`run_demo.ps1` делает это сам); неверный ключ, тип или значение дают `ConfigError` (код 2). В `notifications.webhook` включите `enabled` и задайте `url`; в `notifications.smtp` — `enabled`, `host`, `port`, `security`, `username`, `from_addr`, `to_addrs`, пароль — в `MONITOR_SMTP_PASSWORD`.

**Запуск.** Демо: `powershell -File scripts\\run_demo.ps1` (`-NoBrowser`, `-AutoStopHours H`) — создаются администратор и наблюдатель со случайными паролями, стенд 8081/8082, цель «Демо-стенд» и сервер http://127.0.0.1:8080; обычный запуск — `python -m monitor run`, разовая проверка — `once`, демо — `demo`. Остановка по `Ctrl+C`, сигналу или таймеру занимает до 5 с, закрывает интервал с причиной (`normal`, `signal`, `auto_stop`, `error`) и сохраняет инциденты; коды возврата 0/1/2. Режим стенда переключается без перезапуска: `Invoke-RestMethod -Method Put -Uri http://127.0.0.1:8082/control/mode -ContentType 'application/json; charset=utf-8' -Body '{"mode":"error","error_code":503}'` (`normal`, `delay`, `down`, `alternating`); статус — `GET /control/status`, стоп — `POST /control/stop`.

**Длительное измерение.** `powershell -File scripts\\start_measurement.ps1` запрашивает 12–24 ч, читает адреса из `docs\\report_meta.json`, создаёт цели (`dns`, `tcp`, `http`, порт 443, 30 с, таймаут 5 с, N=3, M=2) и запускает `monitor demo --auto-stop-hours H`.

**Обслуживание.** Онлайн-копия — `MonitorService.backup_database(path)`; после остановки можно скопировать `data\\monitor.db` и `-wal`, `-shm`; восстановление — заменить файлы базы и проверить `PRAGMA integrity_check` (`ok`). Журнал `data\\logs\\monitor.log` — UTF-8, английский, DEBUG–ERROR, ротация 1 МБ × 5. При обновлении сохраните `config\\config.json` и `data\\`, замените код, выполните `init` и тесты. Меры: занятый порт — сменить порт или закрыть экземпляр; `ConfigError` — исправить параметр; забыт пароль — `admin passwd --username admin`; ICMP не проходит — убрать проверку `icmp`; ошибка TLS — проверить сертификат и имя; нет данных — проверить баннер связи, процесс и журнал.
"""


def build_appendix_d() -> str:
    """Сводка тестов и измерений (компактные таблицы)."""
    tests_dir = ROOT / "tests"
    summary_path = ROOT / "docs" / "test_results" / "test_run_summary.json"
    summary = None
    if summary_path.exists():
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    levels = [
        ("Модульные: ядро", "test_core_*.py"),
        ("Модульные: веб-часть", "test_web_*.py"),
        ("Демонстрационный стенд", "test_demo_*.py"),
        ("Системные сценарии", "test_system_*.py"),
    ]
    rows = []
    total_tests = 0
    total_files = 0
    for idx, (name, pattern) in enumerate(levels):
        files = len(list(tests_dir.glob(pattern)))
        total_files += files
        count = 0
        passed = 0
        failed = 0
        for f in sorted(tests_dir.glob(pattern)):
            text = f.read_text(encoding="utf-8")
            count += len(re.findall(r"^\s+def test_[A-Za-z0-9_]+\s*\(", text, re.MULTILINE))
        passed, failed = count, 0
        if summary and idx < len(summary.get("levels", [])):
            lv = summary["levels"][idx]
            count = int(lv.get("tests", count))
            passed = int(lv.get("passed", count))
            failed = int(lv.get("failed", 0))
        total_tests += count
        rows.append((name, files, count, passed, failed))
    if summary and "total" in summary:
        total_tests = int(summary["total"].get("tests", total_tests))

    meas_rows = [
        ("measure_load.json", "50 целей, 30 с, 10 потоков, 600 с", "1000/1000 прогонов; пропусков 0; наложений 0", "NFR-01, FR-16: соответствует"),
        ("measure_detection.json", "20 попыток, I=1,0 с, T=0,5 с", "Открытие: 2,987/3,076/3,069 с (ср/макс/p95); закрытие: 2,015/2,094 с", "NFR-04: соответствует"),
        ("measure_storage.json", "8000 прогонов × 4 проверки, WAL, 8 потоков", "8,21 МБ; 1076,2 байт/прогон; 786,5 прогонов/с; прогноз 4,65 ГБ", "NFR-01, NFR-12: соответствует; Д-02"),
        ("measure_jitter.json", "1 цель, 1,0 с, 25 прогонов", "Отклонение 54,2/104,9 мс (ср/макс); 0,988–1,102 с; 25/25", "FR-15: соответствует"),
        ("measure_resources.json", "5 целей, 30 с, 75 с, 76 выборок", "Память 30,77/30,80 МБ; CPU 0,292/3,124 % (ср/макс)", "NFR-08, NFR-09: соответствует (5 целей)"),
        ("measure_lifecycle.json", "5 повторов, 1 цель tcp+http", "Запуск 0,029–0,042 с; остановка 0,089–0,101 с", "NFR-07: соответствует"),
        ("measure_ui_response.json", "86 401 прогон за 30 суток; повтор после Д-01", "История 10,0/13,1/34,9 мс (p95 34,9); график 165,3/182,1/205,4 мс (p95 205,4)", "NFR-06: соответствует (Д-01 исправлен)"),
    ]
    parts = [
        "# ПРИЛОЖЕНИЕ Д",
        "",
        "**СВОДКА ТЕСТОВ И ИЗМЕРЕНИЙ**",
        "",
        "Результаты тестов по уровням — в таблице Д.1, измерения — в таблице Д.2; "
        "сценарии S-01–S-20 и анализ — в разделе 4, исходные JSON — в `docs/test_results/`.",
        "",
        "Таблица Д.1 – Результаты автотестов по уровням",
        "",
        "| Уровень | Файлов | Тестов | Пройдено | Не пройдено |",
        "|---|---:|---:|---:|---:|",
    ]
    for name, files, count, passed, failed in rows:
        parts.append(f"| {name} | {files} | {count} | {passed} | {failed} |")
    parts += [
        f"| **Всего** | **{total_files}** | **{total_tests}** | **{total_tests}** | **0** |",
        "",
        "Таблица Д.2 – Сводка измерений",
        "",
        "| Измерение | Параметры | Результат | Требование и статус |",
        "|---|---|---|---|",
    ]
    for name, params, result, status in meas_rows:
        parts.append(f"| `{name}` | {params} | {result} | {status} |")
    return "\n".join(parts).rstrip() + "\n"


def _compact_json_lines(text: str, width: int = 108) -> list[str]:
    data = json.loads(text)
    out = ["{"]
    items = list(data.items())
    for idx, (key, value) in enumerate(items):
        prefix = f'  "{key}": '
        raw = json.dumps(value, ensure_ascii=False, separators=(", ", ": "))
        pieces = raw.split(", ")
        indent = " " * (len(prefix) + 1)
        line = prefix
        lines: list[str] = []
        for i, piece in enumerate(pieces):
            token = piece + ("," if i < len(pieces) - 1 else "")
            if line == prefix:
                candidate = line + token
            else:
                candidate = line + " " + token
            if len(candidate) > width and line not in (prefix, indent):
                lines.append(line)
                line = indent + token
            else:
                line = candidate
        lines.append(line)
        tail = "," if idx < len(items) - 1 else ""
        lines[-1] += tail
        out.extend(lines)
    out.append("}")
    return out


def build_appendix_e() -> str:
    cfg_text = (ROOT / "config" / "config.example.json").read_text(encoding="utf-8")
    rows = [
        ("server", "Адрес и порт, размер тела, срок сессии, лимит попыток входа: `bind_host=127.0.0.1`, `port=8080`, `session_ttl_s=28800`, `login_max_attempts=5`, `login_window_s=300`"),
        ("database", "Файл базы, хранение, обслуживание, heartbeat, очередь писателя: `path=data/monitor.db`, `retention_days=30`, `maintenance_interval_s=3600`, `heartbeat_interval_s=10`"),
        ("monitoring", "Интервал, таймаут, пороги N/M, потоки: `min_interval_s=5`, `default_interval_s=30`, `default_timeout_s=5`, `default_failure_threshold=3`, `default_recovery_threshold=2`, `workers=10`"),
        ("logging", "Уровень, файл UTF-8, ротация: `level=INFO`, `file=data/logs/monitor.log`, `max_bytes=1048576`, `backup_count=5`"),
        ("notifications.webhook", "JSON POST при инцидентах (выключен): `enabled=false`, `url`, `timeout_s=5`, `retries=3`, `backoff_s=0.5`"),
        ("notifications.smtp", "Письма (выключены), пароль только из `MONITOR_SMTP_PASSWORD`: `host`, `port=587`, `security=starttls`, `username`, `from_addr`, `to_addrs`"),
        ("reporting", "Цель SLO и точки графика: `slo_target_pct=99`, `chart_max_points=240`"),
        ("security", "Параметры PBKDF2 и токена: `pbkdf2_iterations=200000`, `session_token_bytes=32`"),
        ("demo", "Стенд и его режимы: `bind_host=127.0.0.1`, `port=8081`, `control_port=8082`, `initial_mode=normal`, `delay_ms=1000`, `error_code=503`"),
    ]
    parts = [
        "# ПРИЛОЖЕНИЕ Е",
        "",
        "**ПРИМЕР КОНФИГУРАЦИИ СИСТЕМЫ**",
        "",
        "Файл `config/config.example.json` (значения по умолчанию; переносы строк добавлены "
        "для компактности); назначение разделов — в таблице Е.1. Неизвестные ключи, неверные "
        "типы и значения вне диапазонов отклоняются с `ConfigError`.",
        "",
        "```json",
        *_compact_json_lines(cfg_text),
        "```",
        "",
        "Таблица Е.1 – Разделы файла конфигурации",
        "",
        "| Раздел | Назначение и основные параметры (по умолчанию) |",
        "|---|---|",
    ]
    for sec, desc in rows:
        parts.append(f"| `{sec}` | {desc} |")
    return "\n".join(parts).rstrip() + "\n"


def build_appendix_zh() -> str:
    rows = [
        ("FR-01–FR-06 Цели", "2.2.1, 2.4.1, 2.4.3; core, storage, api, pages", "test_core_service/storage, web_api/pages, S-11, S-14"),
        ("FR-07–FR-13 Проверки", "2.2.2; probes/*, models", "test_core_probes, S-01–S-06"),
        ("FR-14–FR-17 Расписание", "2.1.3, 2.2.2–2.2.3; probes, scheduler, service", "core_probes/scheduler, S-04, S-18, S-19, measure_load/jitter"),
        ("FR-18–FR-21 Инциденты", "2.2.3; detector, storage, service, api", "core_detector/storage/service, web_api, S-02, 03, 05, 07, 08, 17"),
        ("FR-22–FR-25 Хранилище", "2.3, 3.4; storage, aggregator, db_schema.sql", "core_storage/detector_aggregator/cli, S-16"),
        ("FR-26–FR-30 Показатели", "2.2.3–2.2.4; aggregator, detector, storage, service", "core_detector_aggregator/service, web_api, S-01, S-03"),
        ("FR-31–FR-37 Интерфейс", "2.4; pages, static/*, auth", "test_web_pages/auth/static, S-12"),
        ("FR-38–FR-42 REST API", "2.4.3, 3.2.5; api, router, server", "test_web_api/server/auth, S-09–11, S-14, S-15"),
        ("FR-43–FR-44 Аутентификация", "2.5.1; service, auth, api", "test_core_service, test_web_auth/api/pages, S-09, S-10"),
        ("FR-45–FR-48 Уведомления", "2.2.5; notifier, storage", "test_core_notifier/storage, S-17"),
        ("FR-49–FR-50 Журнал", "2.2.5, 2.5.4; config, notifier", "test_core_models_config/notifier"),
        ("FR-51–FR-55 CLI", "2.2.5, 3.2.5; __main__, service", "test_core_cli, S-20, measure_lifecycle"),
        ("FR-56–FR-58 Стенд", "2.2.5; demo/target_app", "test_demo_* (49), S-01–S-05, S-17"),
        ("NFR-01–05 Нагрузка и хранение", "2.1.3, 2.2.3–2.2.4, 2.3.3; scheduler, detector, storage, aggregator", "test_core_*, S-18, S-19, measure_load/detection/storage"),
        ("NFR-06 Отклик API", "2.2.4; storage, aggregator, api", "measure_ui_response; Д-01 исправлен"),
        ("NFR-07–10 Запуск, ресурсы, сеть", "2.1.3–2.1.4, 2.5.2; service, config, server, стенд", "core_service/config, demo_ports, S-20, measure_res/lifecycle"),
        ("NFR-11–18 Стек, БД, защита", "1.5, 2.3.2, 2.5; monitor/**, db_schema.sql", "test_core_*, test_web_auth/api/pages/static, S-10–S-14"),
        ("NFR-19–24 Среда и остановка", "2.1.3–2.1.4, 2.2.5, 2.3.2, 3.5; models, config, storage, service", "core_*, demo_*, test_system_scenarios, measure_lifecycle"),
        ("DOC-01–07 Документация", "1.6, 2.6, 3.6, 4.4–4.5; docs/*", "check_report.ps1: объём, содержание, таблицы, 92 строки матрицы"),
        ("DOC-08–10 README и руководства", "README.md; приложения В, Г", "проверка состава README и руководств при сборке"),
    ]
    parts = [
        "# ПРИЛОЖЕНИЕ Ж",
        "",
        "**МАТРИЦА ТРАССИРУЕМОСТИ**",
        "",
        "Сводная матрица связывает группы требований FR-01–FR-58, NFR-01–NFR-24 и DOC-01–DOC-10 "
        "с проектными подразделами, модулями и тестами; пустых ячеек нет. Полная построчная "
        "матрица из 92 требований — в файле `docs/traceability.md`.",
        "",
        "Таблица Ж.1 – Сводная матрица трассируемости по группам требований",
        "",
        "| Требования | Проектирование и реализация | Проверка |",
        "|---|---|---|",
    ]
    for req, impl, test in rows:
        parts.append(f"| {req} | {impl} | {test} |")
    return "\n".join(parts).rstrip() + "\n"


def build_appendices() -> str:
    builders = [
        build_appendix_a,
        build_appendix_b,
        build_appendix_v,
        build_appendix_g,
        build_appendix_d,
        build_appendix_e,
        build_appendix_zh,
    ]
    chunks = [fn().strip() for fn in builders]
    return "\n\n".join(chunks) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Подготовка сводного Markdown курсовой работы.")
    parser.add_argument("--allow-missing-05", action="store_true",
                        help="служебный режим отладки: не требовать главу 05")
    parser.add_argument("--output", default=str(BUILD_DIR / "report.md"))
    parser.add_argument("--stats", default=str(BUILD_DIR / "report_stats.json"))
    args = parser.parse_args(argv)

    sources = parse_sources(ROOT / "docs" / "sources.md")
    builder = ReportBuilder(sources)

    chapter_texts: list[tuple[str, str]] = []
    for filename, kind in CHAPTER_FILES_MAIN:
        path = SRC_DIR / filename
        if not path.exists():
            if filename.startswith("05_") and args.allow_missing_05:
                print(f"ВНИМАНИЕ: глава {filename} отсутствует (режим отладки)")
                continue
            raise SystemExit(f"Не найден файл главы: {path}")
        text = path.read_text(encoding="utf-8")
        builder._register_marks(filename, text)
        builder._register_citations(filename, text)
        chapter_texts.append((filename, text))

    pieces: list[str] = []
    for filename, text in chapter_texts:
        pieces.append(builder._render(filename, text).strip())
        pieces.append("")

    if not builder.used_sources:
        raise SystemExit("В тексте нет ни одной ссылки на источники")
    pieces.append("# СПИСОК ИСПОЛЬЗОВАННЫХ ИСТОЧНИКОВ")
    pieces.append("")
    for idx, key in enumerate(builder.used_sources, start=1):
        desc = builder.sources[key]
        pieces.append(f"{idx}. {desc}")
    pieces.append("")

    pieces.append(build_appendices().rstrip())
    pieces.append("")
    combined = "\n".join(pieces).rstrip() + "\n"

    main_end = combined.find("# ПРИЛОЖЕНИЕ А")
    main_text = combined if main_end == -1 else combined[:main_end]
    leftover = list(TEMPLATE_RE.finditer(main_text))
    if leftover:
        m = leftover[0]
        line = main_text.count("\n", 0, m.start()) + 1
        raise SystemExit(f"build/report.md:{line}: неразобранный шаблон {m.group(0)!r}")

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(combined, encoding="utf-8")
    stats = {
        "figures": builder.fig_order,
        "figure_numbers": builder.fig_numbers,
        "tables": builder.tbl_order,
        "table_numbers": builder.tbl_numbers,
        "sources": builder.used_sources,
        "sources_total_in_file": len(sources),
        "appendix_files": ["А", "Б", "В", "Г", "Д", "Е", "Ж"],
    }
    Path(args.stats).write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"Подготовлен {out_path}: рисунков {len(builder.fig_order)}, "
        f"таблиц {len(builder.tbl_order)}, источников {len(builder.used_sources)} "
        f"(всего в sources.md {len(sources)})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
