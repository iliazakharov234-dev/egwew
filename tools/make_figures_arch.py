# -*- coding: utf-8 -*-
"""Генерация проектных диаграмм (SVG) и их преобразование в PNG средствами Edge.

Монохромные (чёрно-бело-серые) схемы строго без скруглений: только
прямоугольники/квадраты, прямые и ломаные линии. Запуск из корня проекта:
    python tools\\make_figures_arch.py
    python tools\\make_figures_arch.py --no-png

SVG сохраняются в docs\\figures\\<имя>.svg, PNG — в docs\\figures\\<имя>.png
(1600x1000, белый фон). Для PNG используется Edge в безоконном режиме;
после рендера PNG приводится к строго серому режиму L средствами Pillow."""

from __future__ import annotations

import argparse
import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

W, H = 1600, 1000
FONT = "Segoe UI, Arial, sans-serif"
TEXT_SCALE = 1.08  # подписи и подписи-плашки чуть крупнее (читаемость при печати)
EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]

# Строго монохромная палитра: белый/светло-серые заливки, чёрные контуры.
# Все пары (fill, stroke) — только нейтральные серые оттенки, без цвета.
COL = {
    "blue": ("#f4f4f4", "#000000"),
    "green": ("#eaeaea", "#000000"),
    "orange": ("#f0f0f0", "#222222"),
    "red": ("#dedede", "#000000"),
    "purple": ("#e6e6e6", "#000000"),
    "gray": ("#f7f7f7", "#555555"),
    "teal": ("#e0e0e0", "#000000"),
    "white": ("#ffffff", "#808080"),
    "dark": ("#333333", "#333333"),
}

_HEX_RE = re.compile(r"#([0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b")


def _gray_hex(match: re.Match) -> str:
    """Любой цвет (на случай литерала) → нейтральный серый по min-каналу."""
    h = match.group(1)
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    v = min(r, g, b)
    return f"#{v:02x}{v:02x}{v:02x}"


def esc(s: str) -> str:
    return html.escape(str(s), quote=True)


def svg_open(title: str = "") -> list[str]:
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
        f'viewBox="0 0 {W} {H}" font-family="{FONT}">',
        "<defs>",
        '<marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" '
        'markerWidth="8" markerHeight="8" orient="auto-start-reverse">'
        '<path d="M 0 0 L 10 5 L 0 10 z" fill="#000000"/></marker>',
        '<marker id="arrowB" viewBox="0 0 10 10" refX="9" refY="5" '
        'markerWidth="8" markerHeight="8" orient="auto-start-reverse">'
        '<path d="M 0 0 L 10 5 L 0 10 z" fill="#1f1f1f"/></marker>',
        '<marker id="arrowR" viewBox="0 0 10 10" refX="9" refY="5" '
        'markerWidth="8" markerHeight="8" orient="auto-start-reverse">'
        '<path d="M 0 0 L 10 5 L 0 10 z" fill="#000000"/></marker>',
        '<marker id="arrowG" viewBox="0 0 10 10" refX="9" refY="5" '
        'markerWidth="8" markerHeight="8" orient="auto-start-reverse">'
        '<path d="M 0 0 L 10 5 L 0 10 z" fill="#2e2e2e"/></marker>',
        "</defs>",
        f'<rect x="0" y="0" width="{W}" height="{H}" fill="#ffffff"/>',
    ]
    if title:
        out.append(text(800, 46, title, 30, weight="bold", fill="#000000"))
    return out


def svg_close(out: list[str]) -> str:
    out.append("</svg>")
    svg = "\n".join(out)
    # Страховка: только нейтральные серые hex-цвета и только прямые углы.
    svg = _HEX_RE.sub(_gray_hex, svg)
    svg = re.sub(r'\b(rx|ry)="[1-9][0-9]*"', r'\1="0"', svg)
    if "<circle" in svg or "<ellipse" in svg:
        raise ValueError("в монохромной схеме остались круглые/эллиптические элементы")
    return svg


def text(x, y, s, size=20, anchor="middle", weight="normal", fill="#000000"):
    size = round(size * TEXT_SCALE, 1)
    return (
        f'<text x="{x}" y="{y}" font-size="{size}" text-anchor="{anchor}" '
        f'font-weight="{weight}" fill="{fill}">{esc(s)}</text>'
    )


def label_bg(x, y, s, size=15, anchor="middle", weight="normal", fill="#000000"):
    """Подпись на белой прямоугольной плашке (перекрывает линию под текстом)."""
    fs = size * TEXT_SCALE
    w = len(s) * fs * 0.60 + 10
    h = fs + 6
    if anchor == "middle":
        rx = x - w / 2
    elif anchor == "start":
        rx = x - 4
    else:
        rx = x - w + 4
    ry = y - fs
    out = [f'<rect x="{rx:.1f}" y="{ry:.1f}" width="{w:.1f}" height="{h:.1f}" '
           f'fill="#ffffff" stroke="none"/>']
    out.append(text(x, y, s, size, anchor, weight, fill))
    return "\n".join(out)


def multiline(x, y, lines, size=16, gap=None, anchor="middle", weight="normal", fill="#000000"):
    gap = gap or int(size * 1.3)
    out = []
    for i, line in enumerate(lines):
        out.append(text(x, y + i * gap, line, size, anchor, weight, fill))
    return "\n".join(out)


def rect(x, y, w, h, fill="#ffffff", stroke="#000000", rx=0, sw=2.4, dash=None):
    """Прямоугольник со строго прямыми углами (rx/ry не применяются)."""
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return (
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="{sw}" '
        f'stroke-linejoin="miter"{d}/>'
    )


def box(x, y, w, h, title, lines=(), color="blue", title_size=21, line_size=15,
        dashed=False, title_fill="#000000"):
    fill, stroke = COL[color]
    out = [rect(x, y, w, h, fill, stroke, rx=0, sw=2.6, dash="7 5" if dashed else None)]
    n = 1 + len(lines)
    gap1 = int(title_size * 1.25)
    gap2 = int(line_size * 1.28)
    total = gap1 + (len(lines)) * gap2
    cy = y + h / 2 - total / 2 + title_size * 0.85
    out.append(text(x + w / 2, cy, title, title_size, weight="bold", fill=title_fill))
    cy += (gap1 + gap2) / 2 + (title_size - line_size) * 0.3
    for i, line in enumerate(lines):
        out.append(text(x + w / 2, cy + i * gap2, line, line_size, fill="#000000"))
    return "\n".join(out)


def ellipse(cx, cy, rx, ry, lines, color="blue", size=17, title_size=None, stroke_width=2):
    """Узел-прямоугольник (без эллипсов и скруглений) с сохранённой сигнатурой."""
    fill, stroke = COL[color]
    out = [rect(cx - rx, cy - ry, 2 * rx, 2 * ry, fill, stroke, rx=0,
                sw=stroke_width + 0.4)]
    ts = title_size or size
    n = len(lines)
    lh = int(size * 1.25)
    start = cy - (n - 1) * lh / 2 + size * 0.35
    for i, line in enumerate(lines):
        out.append(text(cx, start + i * lh, line, ts if i == 0 else size,
                        weight="bold" if i == 0 else "normal", fill="#000000"))
    return "\n".join(out)


def actor(cx, cy, label, color="#000000", scale=1.0):
    # cy — верхняя точка головы; голова — квадрат, фигура ~150*scale высотой
    s = scale
    head_r = 18 * s
    out = [
        f'<rect x="{cx - head_r}" y="{cy}" width="{2 * head_r}" height="{2 * head_r}" '
        f'fill="#ffffff" stroke="{color}" stroke-width="3"/>',
        f'<line x1="{cx}" y1="{cy + 2 * head_r}" x2="{cx}" y2="{cy + 2 * head_r + 45 * s}" stroke="{color}" stroke-width="3"/>',
        f'<line x1="{cx - 34 * s}" y1="{cy + 2 * head_r + 18 * s}" x2="{cx + 34 * s}" y2="{cy + 2 * head_r + 18 * s}" stroke="{color}" stroke-width="3"/>',
        f'<line x1="{cx}" y1="{cy + 2 * head_r + 45 * s}" x2="{cx - 26 * s}" y2="{cy + 2 * head_r + 80 * s}" stroke="{color}" stroke-width="3"/>',
        f'<line x1="{cx}" y1="{cy + 2 * head_r + 45 * s}" x2="{cx + 26 * s}" y2="{cy + 2 * head_r + 80 * s}" stroke="{color}" stroke-width="3"/>',
        text(cx, cy + 2 * head_r + 80 * s + 26, label, 19, weight="bold"),
    ]
    return "\n".join(out)


def arrow(x1, y1, x2, y2, label=None, color="#000000", dashed=False, both=False,
          width=2.8, marker="arrow", label_dx=0, label_dy=-10, label_size=15):
    d = ' stroke-dasharray="7 5"' if dashed else ""
    start = ' marker-start="url(#arrow)"' if both else ""
    out = [
        f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" '
        f'stroke-width="{width}"{d} marker-end="url(#{marker})"{start}/>'
    ]
    if label:
        mx, my = (x1 + x2) / 2 + label_dx, (y1 + y2) / 2 + label_dy
        w = len(label) * label_size * 0.62 + 12
        out.append(f'<rect x="{mx - w / 2:.1f}" y="{my - label_size}" width="{w:.1f}" '
                   f'height="{label_size + 7}" fill="#ffffff" opacity="0.92"/>')
        out.append(text(mx, my - 3, label, label_size, fill="#000000"))
    return "\n".join(out)


def path_arrow(points, label=None, color="#000000", dashed=False, width=2.8, marker="arrow",
               label_pos=None, label_size=15):
    d = ' stroke-dasharray="7 5"' if dashed else ""
    pts = " ".join(f"{x},{y}" for x, y in points)
    out = [f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="{width}"{d} '
           f'stroke-linejoin="miter" marker-end="url(#{marker})"/>']
    if label:
        if label_pos is None:
            mx = (points[0][0] + points[-1][0]) / 2
            my = (points[0][1] + points[-1][1]) / 2 - 8
        else:
            mx, my = label_pos
        w = len(label) * label_size * 0.62 + 12
        out.append(f'<rect x="{mx - w / 2:.1f}" y="{my - label_size}" width="{w:.1f}" '
                   f'height="{label_size + 7}" fill="#ffffff" opacity="0.92"/>')
        out.append(text(mx, my - 3, label, label_size, fill="#000000"))
    return "\n".join(out)


def note(x, y, w, h, lines, color="gray", size=15):
    fill, stroke = COL[color]
    out = [rect(x, y, w, h, fill, stroke, rx=0, sw=1.8, dash="5 4")]
    cy = y + 16
    for i, line in enumerate(lines):
        out.append(text(x + 14, cy + i * (size + 5), line, size, anchor="start", fill="#000000"))
    return "\n".join(out)


# ---------------------------------------------------------------------------
# 1. Компоненты
# ---------------------------------------------------------------------------
def fig_components() -> str:
    o = svg_open("Архитектура: слои и компоненты")
    # Внешние системы справа
    o.append(text(1400, 92, "Внешние системы", 19, weight="bold", fill="#475569"))
    o.append(box(1220, 110, 350, 86, "Проверяемые цели", ["DNS, ICMP, TCP, HTTP(S)"], "gray", line_size=14))
    o.append(box(1220, 215, 350, 80, "SMTP-сервер", ["письма об инцидентах"], "gray", line_size=14))
    o.append(box(1220, 310, 350, 80, "Webhook-приёмник", ["POST JSON об инцидентах"], "gray", line_size=14))
    o.append(box(1220, 405, 350, 120, "Демо-стенд", ["127.0.0.1:8081 — цель", "127.0.0.1:8082 — управление"], "gray", line_size=14))

    # Слой представления
    o.append(box(60, 80, 430, 100, "Командная строка", ["monitor\\__main__.py: init, admin,", "once, run, demo; автостоп"], "purple", line_size=14))
    o.append(box(520, 80, 660, 100, "Веб-часть — monitor\\web\\", ["server.py (ThreadingHTTPServer) · router.py · api.py", "pages.py · auth.py · static\\ (HTML/CSS/JS, SVG)"], "purple", line_size=14))

    # Фасад
    o.append(box(220, 240, 760, 96, "Фасад: MonitorService (monitor\\service.py)", ["start/stop · цели · состояния · история · доступность · график", "инциденты · пользователи · сессии · run_once · обслуживание"], "blue", line_size=15))
    o.append(box(1010, 240, 180, 96, "models.py", ["типы, ошибки,", "Clock; config.py"], "blue", title_size=17, line_size=13))

    # Ядро
    o.append(text(60, 388, "Ядро", 19, anchor="start", weight="bold", fill="#475569"))
    o.append(box(60, 405, 270, 120, "Scheduler", ["диспетчер, пул", "рабочих потоков,", "запрет наложений"], "green", title_size=19, line_size=14))
    o.append(box(350, 405, 260, 120, "Detector", ["конечный автомат", "состояний и", "инцидентов N/M"], "green", title_size=19, line_size=14))
    o.append(box(630, 405, 280, 120, "Aggregator", ["доступность, p95,", "часовые сводки,", "график, очистка"], "green", title_size=19, line_size=14))
    o.append(box(930, 405, 230, 120, "Notifier", ["очередь событий:", "журнал, webhook,", "SMTP (поток)"], "green", title_size=19, line_size=14))

    # Проверки
    o.append(text(1120, 574, "Слой проверок — monitor\\probes\\", 19, anchor="end", weight="bold", fill="#475569"))
    o.append(box(60, 590, 250, 90, "dns.py", ["разрешение имени"], "orange", title_size=19, line_size=14))
    o.append(box(330, 590, 250, 90, "icmp.py", ["эхо-запрос, потери"], "orange", title_size=19, line_size=14))
    o.append(box(600, 590, 250, 90, "tcp.py", ["соединение с портом"], "orange", title_size=19, line_size=14))
    o.append(box(870, 590, 250, 90, "http.py", ["код, время, контент, TLS"], "orange", title_size=19, line_size=14))

    # Хранилище
    o.append(text(60, 732, "Хранилище и журнал", 19, anchor="start", weight="bold", fill="#475569"))
    o.append(box(60, 750, 520, 150, "Storage — monitor\\storage.py", ["поток-писатель (очередь команд, транзакции)", "чтение отдельными соединениями (WAL)", "схема db_schema.sql · backup"], "teal", line_size=15))
    o.append(box(620, 750, 330, 150, "SQLite — data\\monitor.db", ["WAL: monitor.db, -wal, -shm", "targets, target_state, runs,", "probe_results, hourly_summaries,", "monitor_intervals, incidents,", "events, users, sessions"], "teal", title_size=18, line_size=13))
    o.append(box(990, 750, 220, 150, "Журнал", ["data\\logs\\", "monitor.log", "RotatingFileHandler", "UTF-8, 1 МБ × 5"], "teal", title_size=18, line_size=13))

    # Стрелки
    o.append(arrow(275, 180, 275, 238, "вызовы фасада", label_dy=-8))
    o.append(arrow(850, 180, 850, 238, "вызовы фасада", label_dy=-8))
    o.append(arrow(600, 336, 600, 402, "расписание / данные", label_dx=-120, label_dy=-8))
    o.append(arrow(180, 525, 160, 588, "прогон", color="#c77700", marker="arrow", label_dx=-62))
    o.append(arrow(455, 525, 455, 588, "прогон", color="#c77700", marker="arrow", label_dx=42))
    # Проверки → писатель (commit_run)
    o.append(path_arrow([(995, 682), (995, 724), (520, 724), (520, 750)], color="#1f7a7a", marker="arrow"))
    o.append(text(760, 716, "commit_run: RunResult → очередь писателя", 14, fill="#1f7a7a"))
    o.append(arrow(580, 825, 620, 825, "", color="#1f7a7a", marker="arrow"))
    # Notifier → журнал
    o.append(path_arrow([(1155, 500), (1192, 500), (1192, 825), (1210, 825)], color="#334155", marker="arrow"))
    o.append(text(1140, 700, "журнал", 13, anchor="end", fill="#334155"))
    # Notifier → SMTP и webhook (пунктир; проходят правее models.py)
    o.append(path_arrow([(1160, 430), (1202, 430), (1202, 255), (1218, 255)], color="#334155", marker="arrow", dashed=True))
    o.append(path_arrow([(1160, 470), (1202, 470), (1202, 350), (1218, 350)], color="#334155", marker="arrow", dashed=True))
    # Проверка http/tcp → демо-стенд
    o.append(path_arrow([(1120, 636), (1184, 636), (1184, 465), (1218, 465)], color="#334155", marker="arrow", dashed=True))
    o.append(text(1192, 570, "TCP/HTTP", 13, anchor="start", fill="#334155"))
    o.append(note(1220, 640, 350, 250, [
        "Потоки данных:",
        "1) Scheduler → пул → probes → RunResult",
        "2) RunResult → писатель → SQLite",
        "3) события инцидентов → Notifier",
        "4) Web/CLI → MonitorService → Storage",
        "5) обслуживание: сводки, очистка",
        "Внешние вызовы — только с таймаутом;",
        "веб и CLI не обращаются к БД напрямую.",
    ], "gray", 14))
    return svg_close(o)


# ---------------------------------------------------------------------------
# 2. Развёртывание
# ---------------------------------------------------------------------------
def fig_deployment() -> str:
    o = svg_open("Архитектура: развёртывание")
    o.append(rect(40, 70, 1520, 880, "#fafafa", "#64748b", rx=18, sw=2.5, dash="10 6"))
    o.append(text(60, 104, "Компьютер пользователя · Windows 11 Pro (без прав администратора) · Python 3.13 (совместимо с 3.10+)",
                  19, anchor="start", weight="bold", fill="#334155"))

    # Браузер
    o.append(box(80, 140, 360, 140, "Браузер (Edge)", ["http://127.0.0.1:8080", "HTML, CSS, JS без сборки;", "графики — SVG"], "purple", line_size=15))

    # Процесс monitor
    o.append(rect(490, 130, 620, 480, "#eef4ff", "#3b6fb6", rx=16, sw=2.5))
    o.append(text(800, 162, "Процесс «python -m monitor run»", 20, weight="bold", fill="#1f3f73"))
    o.append(box(520, 185, 560, 110, "MonitorService (ядро)", ["диспетчер · пул рабочих потоков (10)", "поток-писатель БД · поток уведомлений"], "blue", title_size=19, line_size=14))
    o.append(box(520, 320, 250, 100, "WebServer", ["ThreadingHTTPServer", "127.0.0.1:8080"], "purple", title_size=19, line_size=14))
    o.append(box(795, 320, 285, 100, "REST API + страницы", ["cookie HttpOnly", "CSRF · роли · CSP"], "purple", title_size=19, line_size=14))
    o.append(arrow(520, 365, 490 + 30, 210, "", color="#3b6fb6", marker="arrowB", width=2))
    o.append(arrow(490 + 30, 300, 490 + 30, 362, "вызовы фасада", label_size=13, label_dx=70))
    o.append(box(520, 455, 560, 120, "Файлы данных (каталог data\\)",
                 ["SQLite WAL: data\\monitor.db, monitor.db-wal, monitor.db-shm",
                  "Журнал: data\\logs\\monitor.log (ротация 1 МБ × 5, UTF-8)",
                  "Схема: docs\\db_schema.sql; настройки: config\\config.json"], "teal", title_size=19, line_size=13))
    o.append(arrow(800, 555, 800, 620, "", color="#1f7a7a", marker="arrow"))

    # Демо-стенд
    o.append(rect(80, 620, 380, 270, "#fff7eb", "#c77700", rx=16, sw=2.5))
    o.append(text(270, 652, "Процесс «demo\\target_app.py»", 19, weight="bold", fill="#8a5200"))
    o.append(box(100, 672, 340, 90, "Целевой сервер", ["127.0.0.1:8081 — цель мониторинга", "режимы: normal/delay/error/down/alt."], "orange", title_size=18, line_size=13))
    o.append(box(100, 780, 340, 90, "Контрольный сервер", ["127.0.0.1:8082 — управление", "PUT /control/mode, POST /control/stop"], "orange", title_size=18, line_size=13))

    # Администратор CLI
    o.append(box(490, 650, 270, 120, "CLI (PowerShell)", ["python -m monitor init", "python -m monitor once", "python -m monitor demo"], "gray", title_size=18, line_size=14))
    o.append(arrow(640, 648, 640, 612, "stdin/stdout", label_dx=72))
    o.append(arrow(780, 690, 900, 690, "", dashed=True))
    o.append(box(900, 650, 200, 120, "Пользователь", ["запуск команд,", "ввод пароля", "getpass (без эха)"], "gray", title_size=18, line_size=14))

    # Внешние системы
    o.append(text(1190, 132, "Внешние системы", 19, weight="bold", fill="#475569"))
    o.append(box(1160, 160, 370, 100, "Проверяемые цели", ["DNS-серверы, ICMP-узлы,", "TCP-порты, HTTP(S)-серверы"], "gray", title_size=19, line_size=14))
    o.append(box(1160, 290, 370, 90, "SMTP-сервер", ["уведомления об инцидентах", "(если включён в настройках)"], "gray", title_size=19, line_size=14))
    o.append(box(1160, 410, 370, 90, "Webhook-приёмник", ["POST JSON, повтор до 3 раз", "(если включён в настройках)"], "gray", title_size=19, line_size=14))

    # Стрелки между узлами
    o.append(arrow(442, 210, 516, 210, "HTTP :8080", label_dy=-10, label_size=14))
    o.append(path_arrow([(1080, 240), (1120, 240), (1120, 200), (1160, 200)], marker="arrow"))
    o.append(path_arrow([(1110, 430), (1136, 430), (1136, 335), (1160, 335)], marker="arrow", dashed=True))
    o.append(path_arrow([(1110, 470), (1138, 470), (1138, 455), (1160, 455)], marker="arrow", dashed=True))
    # SQL: MonitorService → файлы данных (проходит между WebServer и REST API)
    o.append(arrow(786, 295, 786, 452, "SQL (параметры ?)", label_dx=90, label_dy=64, label_size=13))
    o.append(arrow(500, 710, 462, 710, "loopback", label_dx=-8, label_dy=-8, dashed=True, label_size=13))
    o.append(text(800, 930, "Все входящие соединения — только на 127.0.0.1 (порты задаются в config\\config.json); внешние запросы — только к целям, SMTP и webhook.",
                  16, fill="#475569"))
    return svg_close(o)


# ---------------------------------------------------------------------------
# 3. Варианты использования
# ---------------------------------------------------------------------------
def fig_use_cases() -> str:
    o = svg_open("Варианты использования: администратор и наблюдатель")
    o.append(rect(390, 80, 820, 830, "#f8f8f8", "#000000", rx=0, sw=2.6))
    o.append(text(800, 116, "Система мониторинга сетевой доступности", 21, weight="bold", fill="#000000"))

    def uc(cx, cy, title, sub="", color="blue"):
        lines = [title] + ([sub] if sub else [])
        return ellipse(cx, cy, 190, 44 if not sub else 48, lines, color, size=14, title_size=18)

    o.append(uc(800, 190, "Войти / выйти", "логин, пароль, сессия", "purple"))
    o.append(uc(800, 295, "Просмотреть сводку целей", "состояния, последняя проверка", "green"))
    o.append(uc(600, 410, "Просмотреть цель", "график 30 дней, доступность,", "green"))
    o.append(uc(990, 410, "Журнал инцидентов", "фильтры: цель, период, статус", "green"))
    o.append(uc(800, 540, "Экспортировать CSV", "история прогонов за период", "green"))
    o.append(uc(600, 675, "Управлять целями", "создать, изменить, удалить,", "orange"))
    o.append(uc(990, 675, "Управлять пользователями", "роли admin / viewer", "orange"))
    o.append(uc(800, 820, "Получать уведомления", "SMTP / webhook при инциденте", "teal"))

    # Акторы
    o.append(actor(170, 300, "Администратор"))
    o.append(actor(170, 610, "Наблюдатель (viewer)"))
    o.append(actor(1400, 720, "Получатель уведомлений"))

    # Связи администратора (сплошные) — к граням прямоугольных вариантов,
    # правые блоки обходятся по свободным полосам между рядами.
    o.append(arrow(245, 380, 610, 175, width=2.0, color="#000000", marker="arrow"))
    o.append(arrow(245, 380, 610, 275, width=2.0, color="#000000", marker="arrow"))
    o.append(arrow(245, 380, 410, 410, width=2.0, color="#000000", marker="arrow"))
    o.append(path_arrow([(245, 380), (390, 350), (860, 350), (860, 362)],
                        color="#000000", width=2.0, marker="arrow"))
    o.append(path_arrow([(245, 380), (380, 470), (380, 540), (610, 540)],
                        color="#000000", width=2.0, marker="arrow"))
    o.append(arrow(245, 380, 410, 675, width=2.0, color="#000000", marker="arrow"))
    o.append(path_arrow([(245, 380), (360, 608), (860, 608), (860, 627)],
                        color="#000000", width=2.0, marker="arrow"))
    # Связи наблюдателя (штриховые, только чтение и вход)
    o.append(path_arrow([(245, 690), (330, 690), (330, 190), (610, 190)],
                        color="#202020", dashed=True, width=2.0, marker="arrow"))
    o.append(path_arrow([(245, 690), (330, 690), (330, 295), (610, 295)],
                        color="#202020", dashed=True, width=2.0, marker="arrow"))
    o.append(arrow(245, 690, 410, 430, width=2.0, color="#202020", dashed=True, marker="arrow"))
    o.append(path_arrow([(245, 690), (370, 475), (860, 475), (860, 458)],
                        color="#202020", dashed=True, width=2.0, marker="arrow"))
    o.append(arrow(245, 690, 610, 530, width=2.0, color="#202020", dashed=True, marker="arrow"))
    o.append(arrow(990, 820, 1362, 794, "открытие/закрытие", width=2.2, color="#000000"))

    o.append(note(60, 920, 1480, 70, [
        "Администратор: все варианты, включая управление целями и пользователями.",
        "Наблюдатель: вход/выход, просмотр сводки, цели, инцидентов, экспорт CSV.",
    ], "gray", 15))
    o.append(note(1050, 120, 490, 110, [
        "Уведомления отправляются автоматически при открытии",
        "и закрытии инцидента; настройка SMTP и webhook —",
        "в config\\config.json (FR-45 – FR-48).",
        "Демо-стенд — внешняя цель, управляется отдельно.",
    ], "gray", 15))
    return svg_close(o)


# ---------------------------------------------------------------------------
# 4. Последовательность выполнения проверки
# ---------------------------------------------------------------------------
def fig_probe_sequence() -> str:
    o = svg_open("Последовательность: выполнение проверки цели")
    parts = [
        ("Диспетчер\nmonitor-scheduler", 150),
        ("Рабочий поток\nmonitor-worker-N", 430),
        ("Проверки\nprobes/*", 740),
        ("Detector\n(чистая функция)", 1020),
        ("Писатель БД\nmonitor-db-writer", 1270),
        ("Notifier\nmonitor-notifier", 1500),
    ]
    # шапки
    for name, x in parts:
        lines = name.split("\n")
        o.append(rect(x - 105, 80, 210, 70, "#f0f0f0" if x not in (740, 1500) else "#e0e0e0", "#000000", rx=0, sw=2.4))
        o.append(multiline(x, 108, lines, 15, 19, weight="bold"))
        o.append(f'<line x1="{x}" y1="152" x2="{x}" y2="940" stroke="#808080" stroke-width="1.8" stroke-dasharray="6 5"/>')
    # сообщения (y по порядку)
    msgs = [
        (150, 430, 190, "1: tick() → цель due (next_due <= now)"),
        (430, 150, 222, "2: проверка in_flight; submit(run_target)"),
        (430, 740, 268, "3: probe DNS (таймаут) → ProbeResult"),
        (430, 740, 310, "4: probe ICMP → TCP → HTTP (по порядку)"),
        (740, 430, 354, "5: все включённые проверки, RunResult"),
        (430, 1020, 398, "6: commit_run: RunResult"),
        (1020, 1270, 442, "7: BEGIN IMMEDIATE; INSERT runs, probe_results"),
        (1020, 1270, 512, "8: apply_run(state, run, target) → переход"),
        (1020, 1270, 556, "9: UPDATE target_state; OPEN/CLOSE incident; INSERT events"),
        (1020, 1270, 600, "10: COMMIT (атомарно); run_id, incident_event"),
        (1270, 1500, 662, "11: notify(incident_opened/closed) после COMMIT"),
        (1500, 335, 720, "12: webhook POST (повтор ≤ 3) / SMTP / журнал"),
        (1270, 430, 790, "13: future завершена → RunResult"),
        (430, 150, 838, "14: вызов завершён; in_flight снят; next_due += interval"),
        (150, 430, 886, "15: результаты → HTTP API / веб-страницы (чтение WAL)"),
    ]
    for x1, x2, y, label in msgs:
        if not label:
            continue
        if x1 == 1500 and x2 == 335:
            # внешняя система справа
            o.append(rect(1420, 692, 130, 56, "#f0f0f0", "#000000", rx=0, sw=2.2))
            o.append(multiline(1485, 714, ["SMTP / webhook", "приёмник"], 12, 15))
            o.append(arrow(x1, y, 1432, y, "", marker="arrow"))
            o.append(label_bg(1150, y + 5, label, 14, anchor="middle"))
            continue
        marker = "arrow" if x2 > x1 else "arrow"
        col = "#000000" if x2 > x1 else "#303030"
        if x2 == x1:
            # самовызов (Detector)
            o.append(path_arrow([(x1, y), (x1 + 70, y), (x1 + 70, y + 35), (x1, y + 35)], color="#000000"))
            continue
        o.append(arrow(x1, y, x2, y, "", color=col, marker=marker, width=2.6))
        if abs(x2 - x1) > 200:
            o.append(label_bg((x1 + x2) / 2, y - 8, label, 14, anchor="middle"))
        else:
            o.append(label_bg(max(x1, x2) + 10, y - 8, label, 14, anchor="start"))
    for name, x in parts:
        o.append(f'<line x1="{x}" y1="940" x2="{x}" y2="940" stroke="none"/>')
    o.append(note(60, 944, 1480, 40, ["Отказ проверки не прерывает прогон: выполняются все включённые виды; прогон успешен только при успехе всех (FR-14)."], "gray", 14))
    return svg_close(o)


# ---------------------------------------------------------------------------
# 5. Автомат состояний цели
# ---------------------------------------------------------------------------
def fig_target_states() -> str:
    o = svg_open("Автомат состояний цели (UNKNOWN / UP / DOWN) и пороги N и M")
    # Начальный квадрат → UNKNOWN (прямоугольник)
    o.append(f'<rect x="90" y="316" width="28" height="28" fill="#000000"/>')
    o.append(arrow(118, 330, 220, 330, "", width=2.8))
    o.append(label_bg(155, 314, "создание цели", 13))
    o.append(ellipse(360, 330, 140, 60, ["UNKNOWN", "прогонов ещё нет"], "gray", size=15, title_size=24))
    o.append(ellipse(820, 200, 160, 72, ["UP", "доступна,", "открытого инцидента нет"], "green", size=15, title_size=24))
    o.append(ellipse(820, 610, 160, 76, ["DOWN", "открыт инцидент", "недоступности"], "red", size=15, title_size=24))

    # UNKNOWN -> UP: от верхней грани вверх и вправо к левой грани UP
    o.append(path_arrow([(400, 270), (400, 232), (660, 232)], color="#000000", marker="arrow", width=2.8))
    o.append(label_bg(545, 222, "успех / неудача < N", 14))
    # UNKNOWN -> DOWN: от правой грани к левой грани DOWN
    o.append(path_arrow([(500, 362), (660, 572)], label="N неудач подряд",
                        color="#1f1f1f", marker="arrow", width=2.8, label_pos=(568, 448)))
    # UP -> DOWN (по вертикали)
    o.append(arrow(800, 272, 800, 534, "", color="#000000", marker="arrow", width=2.8))
    o.append(label_bg(818, 384, "N неудач подряд", 16, anchor="start", weight="bold"))
    o.append(text(818, 408, "открыть инцидент,", 13, anchor="start", fill="#404040"))
    o.append(text(818, 430, "incident_opened", 13, anchor="start", fill="#404040"))
    # DOWN -> UP (по вертикали)
    o.append(arrow(740, 534, 740, 272, "", color="#303030", marker="arrow", width=2.8))
    o.append(label_bg(722, 384, "M успехов подряд", 16, anchor="end", weight="bold"))
    o.append(text(722, 408, "закрыть инцидент,", 13, anchor="end", fill="#404040"))
    o.append(text(722, 430, "incident_closed", 13, anchor="end", fill="#404040"))
    # UP self-loop (успех / неудача < N)
    o.append(path_arrow([(980, 168), (1050, 168), (1050, 224), (982, 224)],
                        color="#000000", marker="arrow", width=2.6))
    o.append(text(1066, 176, "успех: succ+1, fail=0", 14, anchor="start"))
    o.append(text(1066, 198, "неудача < N: fail+1, succ=0", 14, anchor="start"))
    # DOWN self-loop (неудача)
    o.append(path_arrow([(980, 590), (1050, 590), (1050, 646), (982, 646)],
                        color="#1f1f1f", marker="arrow", width=2.6))
    o.append(text(1066, 598, "неудача: инцидент не дублируется", 14, anchor="start"))
    o.append(text(1066, 620, "fail+1, succ=0", 14, anchor="start"))
    # DOWN self-loop (успех < M)
    o.append(path_arrow([(980, 668), (1120, 668), (1120, 730), (820, 730), (820, 688)],
                        color="#303030", marker="arrow", width=2.6))
    o.append(label_bg(1120, 756, "успех < M: остаётся DOWN, succ+1, fail=0", 14))

    # Пояснения
    o.append(text(320, 786, "Счётчики", 18, weight="bold", anchor="start"))
    o.append(multiline(320, 816, [
        "• смена исхода сбрасывает противоположный счётчик (FR-20);",
        "• N = failure_threshold (по умолчанию 3), M = recovery_threshold (2);",
        "• счётчики и состояние хранятся в БД и сохраняются при перезапуске;",
        "• открытый инцидент при остановке монитора не закрывается;",
        "• не более одного открытого инцидента на цель (ux_incidents_one_open).",
    ], 14, 26, anchor="start"))
    return svg_close(o)


# ---------------------------------------------------------------------------
# 6. Блок-схема алгоритма инцидентов
# ---------------------------------------------------------------------------
def fig_incident_algorithm() -> str:
    o = svg_open("Алгоритм обработки прогона: открытие и закрытие инцидента")

    def diamond(cx, cy, w, h, lines, color="blue"):
        fill, stroke = COL[color]
        pts = f"{cx},{cy - h / 2} {cx + w / 2},{cy} {cx},{cy + h / 2} {cx - w / 2},{cy}"
        out = [f'<polygon points="{pts}" fill="{fill}" stroke="{stroke}" stroke-width="2.2"/>']
        n = len(lines)
        start = cy - (n - 1) * 10 + 5
        for i, line in enumerate(lines):
            out.append(text(cx, start + i * 20, line, 15, weight="bold" if i == 0 else "normal"))
        return "\n".join(out)

    # Верхняя часть
    o.append(box(520, 70, 560, 54, "Начало: прогон цели завершён (RunResult)", [], "gray", title_size=17))
    o.append(arrow(800, 124, 800, 152))
    o.append(box(520, 152, 560, 54, "В транзакции сохранить runs и probe_results", [], "teal", title_size=17))
    o.append(arrow(800, 206, 800, 234))
    o.append(diamond(800, 290, 340, 108, ["Исход прогона", "success = true?"], "blue"))
    o.append(label_bg(990, 298, "да (успех)", 16, anchor="start", weight="bold"))
    o.append(label_bg(610, 298, "нет (неудача)", 16, anchor="end", weight="bold"))

    # ---- Левая ветка: неудача ----
    o.append(path_arrow([(630, 290), (280, 290), (280, 368)], color="#1f1f1f", marker="arrow", width=2.6))
    o.append(box(70, 370, 420, 54, "fail += 1; succ = 0", [], "red", title_size=17))
    o.append(arrow(280, 424, 280, 448, color="#1f1f1f", marker="arrow", width=2.6))
    o.append(diamond(280, 500, 400, 100, ["Открытый инцидент", "уже есть?"], "red"))
    # да -> остаётся DOWN
    o.append(path_arrow([(280, 550), (280, 610)], color="#1f1f1f", marker="arrow", width=2.6))
    o.append(label_bg(294, 588, "да", 16, anchor="start", weight="bold"))
    o.append(box(70, 610, 420, 68, "Остаётся DOWN; новый инцидент", ["не открывается, fail продолжает расти"], "red", title_size=16, line_size=13))
    # нет -> fail >= N?
    o.append(path_arrow([(480, 500), (534, 500)], color="#1f1f1f", marker="arrow", width=2.6))
    o.append(label_bg(508, 486, "нет", 14))
    o.append(diamond(650, 500, 232, 100, ["fail >= N?"], "orange"))
    # нет -> UP
    o.append(path_arrow([(650, 450), (650, 428)], color="#000000", marker="arrow", width=2.6))
    o.append(label_bg(664, 444, "нет", 14, anchor="start"))
    o.append(box(500, 360, 320, 68, "Остаётся UP / UNKNOWN", ["state = UP; инцидент не открыт"], "gray", title_size=16, line_size=13))
    # да -> открыть инцидент
    o.append(path_arrow([(650, 550), (650, 610)], color="#1f1f1f", marker="arrow", width=2.6))
    o.append(label_bg(664, 588, "да", 16, anchor="start", weight="bold"))
    o.append(box(500, 610, 400, 110, "Открыть инцидент", [
        "state = DOWN; opened_at = run.started_at",
        "причина: failure_kind, failure_status, details",
        "events: incident_opened (ровно один раз)",
    ], "red", title_size=17, line_size=13))

    # ---- Правая ветка: успех ----
    o.append(path_arrow([(970, 290), (1200, 290), (1200, 368)], color="#000000", marker="arrow", width=2.6))
    o.append(box(990, 370, 420, 54, "succ += 1; fail = 0", [], "green", title_size=17))
    o.append(arrow(1200, 424, 1200, 448, color="#000000", marker="arrow", width=2.6))
    o.append(diamond(1200, 500, 360, 100, ["Открытый инцидент", "есть?"], "green"))
    # нет -> UP (идёт правее блока «Остаётся DOWN»)
    o.append(path_arrow([(1220, 548), (1220, 700)], color="#000000", marker="arrow", width=2.6))
    o.append(label_bg(1228, 688, "нет", 14, anchor="start"))
    o.append(box(1070, 700, 320, 68, "state = UP (инцидента нет)", ["succ сохраняется"], "green", title_size=16, line_size=13))
    # да -> succ >= M?
    o.append(path_arrow([(1380, 500), (1450, 500), (1450, 588)], color="#000000", marker="arrow", width=2.6))
    o.append(label_bg(1400, 486, "да", 15, anchor="start", weight="bold"))
    o.append(diamond(1450, 640, 180, 104, ["succ >= M?"], "green"))
    # нет -> остаётся DOWN
    o.append(path_arrow([(1360, 640), (1160, 640)], color="#000000", marker="arrow", width=2.6))
    o.append(label_bg(1260, 628, "нет", 14))
    o.append(box(900, 608, 260, 64, "Остаётся DOWN (< M)", ["succ растёт, инцидент открыт"], "gray", title_size=15, line_size=12))
    # да -> закрыть инцидент (строго вниз, не пересекая блок «state = UP»)
    o.append(path_arrow([(1450, 692), (1450, 800)], color="#000000", marker="arrow", width=2.6))
    o.append(label_bg(1462, 722, "да", 15, anchor="start", weight="bold"))
    o.append(box(1060, 800, 500, 100, "Закрыть инцидент", [
        "state = UP; closed_at = run.started_at",
        "open_incident_id = NULL (ux_incidents_one_open)",
        "events: incident_closed (ровно один раз)",
    ], "green", title_size=17, line_size=13))

    o.append(text(800, 934, "После COMMIT события incident_opened / incident_closed ставятся в очередь Notifier (журнал, webhook, SMTP).",
                  15, fill="#475569"))
    o.append(text(800, 960, "Событие пишется в той же транзакции, что и изменение инцидента (FR-45); ошибка уведомления не влияет на расписание (FR-48).",
                  14, fill="#6b7280"))
    o.append(text(800, 984, "Открытие: opened_at и причина — из N-го неудачного прогона; закрытие: closed_at — из M-го успешного; открытый инцидент не дублируется.",
                  14, fill="#6b7280"))
    return svg_close(o)


# ---------------------------------------------------------------------------
# 7. Схема данных (ER)
# ---------------------------------------------------------------------------
def fig_data_model() -> str:
    o = svg_open("Логическая модель данных (SQLite, WAL)")

    def table(x, y, w, title, fields, color="blue", h=None):
        fill, stroke = COL[color]
        row_h = 21
        hh = h or (34 + len(fields) * row_h + 10)
        out = [rect(x, y, w, hh, fill, stroke, rx=10, sw=2)]
        out.append(f'<rect x="{x}" y="{y}" width="{w}" height="32" rx="10" fill="{stroke}"/>')
        out.append(f'<rect x="{x}" y="{y + 20}" width="{w}" height="12" fill="{stroke}"/>')
        out.append(text(x + w / 2, y + 22, title, 16, weight="bold", fill="#ffffff"))
        for i, f in enumerate(fields):
            out.append(text(x + 10, y + 34 + 15 + i * row_h, f, 13, anchor="start", fill="#1f2937"))
        return "\n".join(out)

    o.append(table(60, 80, 330, "targets", [
        "PK id INTEGER", "name, address, port", "checks_json / checks TEXT(JSON)",
        "interval_s, timeout_s", "failure_threshold N, recovery_threshold M",
        "expected_substring, forbidden_substring", "enabled, created_at, updated_at",
    ], "blue"))
    o.append(table(60, 340, 330, "target_state", [
        "PK/FK target_id → targets.id", "state UNKNOWN|UP|DOWN",
        "consecutive_successes, consecutive_failures", "FK open_incident_id → incidents.id",
        "last_run_at, last_run_success", "last_response_ms, last_failure_*", "updated_at",
    ], "blue"))
    o.append(table(440, 80, 380, "runs", [
        "PK id INTEGER", "FK target_id → targets.id",
        "started_at TEXT (UTC ISO 8601)", "duration_ms REAL",
        "success INTEGER 0|1, status success|failed", "failure_kind, failure_status",
        "индекс (target_id, started_at, id)",
    ], "green"))
    o.append(table(440, 330, 380, "probe_results", [
        "PK id INTEGER", "FK run_id → runs.id, FK target_id → targets.id",
        "kind dns|icmp|tcp|http", "checked_at, status (7 значений)",
        "response_time_ms REAL, details TEXT", "meta_json TEXT (JSON)",
        "UNIQUE(run_id, kind)",
    ], "green"))
    o.append(table(440, 590, 380, "hourly_summaries", [
        "PK (target_id, kind, bucket_start)", "kind run|dns|icmp|tcp|http",
        "bucket_start (начало часа UTC)", "total_count, failure_count",
        "rtt_min_ms, rtt_avg_ms, rtt_max_ms, rtt_p95_ms", "хранятся без ограничения срока",
        "строятся Aggregator до очистки сырых данных",
    ], "teal"))

    o.append(table(870, 80, 330, "incidents", [
        "PK id INTEGER", "FK target_id → targets.id",
        "opened_at, closed_at (NULL — открыт)", "reason_kind, reason_status",
        "reason_details", "CHECK closed_at >= opened_at",
        "UNIQUE(target_id) WHERE closed_at IS NULL",
    ], "red"))
    o.append(table(870, 340, 330, "events", [
        "PK id INTEGER", "created_at, event_type",
        "FK target_id, incident_id, user_id", "message, details_json",
        "incident_opened / incident_closed —", "ровно один раз на инцидент",
        "индексы по типу, времени, цели",
    ], "orange"))
    o.append(table(870, 590, 330, "monitor_intervals", [
        "PK id INTEGER", "started_at, heartbeat_at",
        "ended_at (NULL — работает сейчас)", "stop_reason normal|signal|",
        "auto_stop|error (NULL при сбое)",
        "индекс (started_at, ended_at)",
        "покрытие монитора → no_data_intervals",
    ], "orange"))
    o.append(table(1240, 80, 310, "users", [
        "PK id INTEGER", "username UNIQUE COLLATE NOCASE",
        "role admin|viewer", "password_hash (hex, 64)",
        "password_salt (hex, >= 32)", "pbkdf2_iterations >= 200000",
        "created_at, updated_at",
    ], "purple"))
    o.append(table(1240, 340, 310, "sessions", [
        "PK token_hash (SHA-256 hex)", "FK user_id → users.id",
        "csrf_token (64 hex)", "created_at, last_seen_at",
        "expires_at", "индексы user_id, expires_at",
        "",
    ], "purple"))
    o.append(note(1240, 590, 310, 245, [
        "Связи (ON DELETE):",
        "targets 1—1 target_state (CASCADE)",
        "targets 1—N runs (CASCADE)",
        "runs 1—N probe_results (CASCADE)",
        "targets 1—N incidents (CASCADE)",
        "incidents 1—N events (SET NULL)",
        "targets 1—N hourly_summaries (CASCADE)",
        "users 1—N sessions (CASCADE)",
        "events: target_id/user_id (SET NULL)",
        "Удаление цели убирает её данные",
        "(FR-06); сводки — по (target_id, kind, час).",
    ], "gray", 14))

    # Связи-линии
    o.append(path_arrow([(390, 160), (440, 160)], color="#334155", width=2))
    o.append(text(415, 150, "1:N", 12))
    o.append(path_arrow([(390, 380), (440, 400)], color="#334155", width=2))
    o.append(text(415, 375, "1:N", 12))
    o.append(path_arrow([(630, 290), (630, 330)], color="#334155", width=2))
    o.append(text(660, 315, "1:N", 12))
    o.append(path_arrow([(630, 520), (630, 590)], color="#6b7280", width=2, dashed=True))
    o.append(text(665, 565, "сводки (связь логическая)", 12))
    o.append(path_arrow([(390, 430), (410, 430), (410, 620), (440, 620)], color="#334155", width=2))
    o.append(path_arrow([(820, 160), (870, 160)], color="#334155", width=2))
    o.append(text(845, 150, "1:N", 12))
    o.append(path_arrow([(225, 290), (225, 310), (225, 340)], color="#334155", width=2))
    o.append(path_arrow([(1035, 290), (1035, 340)], color="#334155", width=2))
    o.append(text(1065, 320, "1:N", 12))
    o.append(path_arrow([(1035, 520), (1035, 590)], color="#334155", width=2))
    o.append(path_arrow([(1395, 290), (1395, 340)], color="#334155", width=2))
    o.append(text(1425, 320, "1:N", 12))
    o.append(text(800, 965, "Все моменты времени — TEXT UTC ISO 8601 (YYYY-MM-DDTHH:MM:SSZ); физическая схема — docs\\db_schema.sql; PRAGMA foreign_keys=ON на каждом соединении.",
                  15, fill="#475569"))
    return svg_close(o)


# ---------------------------------------------------------------------------
# Оболочка экрана браузера
# ---------------------------------------------------------------------------
def browser_frame(title: str, subtitle: str = "") -> list[str]:
    o = [
        rect(40, 60, 1520, 900, "#ffffff", "#000000", rx=0, sw=2.2),
        rect(40, 60, 1520, 46, "#e6e6e6", "#000000", rx=0, sw=2.2),
        rect(40, 90, 1520, 16, "#e6e6e6", "#e6e6e6", rx=0, sw=0),
        '<rect x="64" y="74" width="14" height="14" fill="#c8c8c8"/>'
        '<rect x="90" y="74" width="14" height="14" fill="#8c8c8c"/>'
        '<rect x="116" y="74" width="14" height="14" fill="#404040"/>',
        rect(160, 69, 700, 28, "#ffffff", "#000000", rx=0, sw=1.2),
        text(176, 89, "http://127.0.0.1:8080" + subtitle, 15, anchor="start", fill="#000000"),
    ]
    return o


def app_header(active: str, role: str = "admin") -> list[str]:
    o = [
        rect(40, 106, 1520, 58, "#000000", "#000000", rx=0, sw=0),
        text(70, 142, "Мониторинг доступности", 21, anchor="start", weight="bold", fill="#ffffff"),
    ]
    items = [("Сводка", "/summary"), ("Инциденты", "/incidents"), ("Пользователи", "/users")]
    x = 405
    for name, _ in items:
        if name == "Пользователи" and role != "admin":
            continue
        if name == active:
            o.append(rect(x - 14, 118, len(name) * 13 + 28, 34, "#484848", "#ffffff", rx=0, sw=1.2))
        o.append(text(x, 142, name, 17, anchor="start", fill="#ffffff", weight="bold" if name == active else "normal"))
        x += len(name) * 13 + 50
    o.append(text(1450, 142, "admin" if role == "admin" else "viewer", 16, anchor="end", fill="#e6e6e6"))
    o.append(rect(1466, 120, 70, 30, "#ffffff", "#000000", rx=0, sw=1))
    o.append(text(1501, 141, "Выйти", 14, fill="#000000"))
    return o


# ---------------------------------------------------------------------------
# 8. Экран входа
# ---------------------------------------------------------------------------
def fig_screen_login() -> str:
    o = svg_open("Эскиз экрана: вход в систему")
    o += browser_frame("", "/login")
    o.append(rect(40, 106, 1520, 854, "#f1f5f9", "#f1f5f9", rx=0, sw=0))
    o.append(rect(540, 200, 520, 520, "#ffffff", "#cbd5e1", rx=16, sw=2))
    o.append(text(800, 262, "Вход в систему мониторинга", 26, weight="bold"))
    o.append(text(800, 296, "Система мониторинга сетевой доступности", 16, fill="#64748b"))
    o.append(text(590, 356, "Логин", 16, anchor="start", weight="bold"))
    o.append(rect(590, 370, 420, 48, "#ffffff", "#94a3b8", rx=8))
    o.append(text(606, 401, "admin", 17, anchor="start", fill="#1f2937"))
    o.append(text(590, 458, "Пароль", 16, anchor="start", weight="bold"))
    o.append(rect(590, 472, 420, 48, "#ffffff", "#94a3b8", rx=8))
    o.append(text(606, 503, "••••••••••", 17, anchor="start", fill="#1f2937"))
    o.append(rect(590, 550, 420, 48, "#1f3f73", "#1f3f73", rx=8))
    o.append(text(800, 581, "Войти", 18, weight="bold", fill="#ffffff"))
    o.append(rect(590, 626, 420, 54, "#fdecea", "#c0392b", rx=8, sw=1.5))
    o.append(text(604, 648, "Ошибка (пример): Неверный логин или пароль", 14, anchor="start", fill="#c0392b"))
    o.append(text(604, 668, "или: Слишком много попыток входа. Повторите позже.", 14, anchor="start", fill="#c0392b"))
    o.append(note(80, 760, 1440, 110, [
        "Правила экрана: пароль вводится в поле типа password и не показывается; при отправке GET /login выдаётся пре-аутентификационный CSRF-токен (meta + cookie monitor_csrf);",
        "POST /api/auth/login уходит с заголовком X-CSRF-Token; при успехе устанавливаются cookie monitor_session (HttpOnly; SameSite=Strict) и monitor_csrf, выполняется переход на /summary;",
        "сообщение об ошибке одинаково для несуществующего логина и неверного пароля; после server.login_max_attempts неудач — ответ 429 с Retry-After и текст «Слишком много попыток входа».",
    ], "gray", 14))
    return svg_close(o)


# ---------------------------------------------------------------------------
# 9. Экран сводки
# ---------------------------------------------------------------------------
def fig_screen_summary() -> str:
    o = svg_open("Эскиз экрана: сводка состояний всех целей")
    o += browser_frame("", "/summary")
    o += app_header("Сводка", "admin")
    o.append(rect(40, 164, 1520, 796, "#f8fafc", "#f8fafc", rx=0, sw=0))
    o.append(text(80, 214, "Сводка состояний", 26, anchor="start", weight="bold"))
    o.append(rect(1360, 184, 160, 40, "#1f3f73", "#1f3f73", rx=8))
    o.append(text(1440, 210, "+ Добавить цель", 15, weight="bold", fill="#ffffff"))
    # таблица
    o.append(rect(80, 250, 1440, 56, "#e2e8f0", "#cbd5e1", rx=8, sw=1))
    cols = [(100, "Цель"), (360, "Адрес"), (720, "Состояние"), (870, "Последняя проверка"), (1070, "Ответ, мс"), (1220, "Инцидент / действия")]
    for x, name in cols:
        o.append(text(x, 284, name, 16, anchor="start", weight="bold", fill="#334155"))
    rows = [
        ("Демо-стенд", "http://127.0.0.1:8081/health", "Доступна", "17.12.2026 13:15:30", "12,4", "— / Изменить · Отключить · CSV", "green"),
        ("Корпоративный сайт", "https://example.org", "Недоступна", "17.12.2026 13:15:10", "5 000,0", "№ 4, 13:02 / Изменить · Включить", "red"),
        ("Резервный портал", "http://10.0.0.15:8080", "Нет данных", "—", "—", "— / Изменить · Отключить", "gray"),
        ("Тестовый API", "http://127.0.0.1:8090/api", "Отключена", "16.12.2026 18:40:00", "8,1", "— / Изменить · Включить", "orange"),
    ]
    y = 306
    for name, addr, state, last, rtt, act, color in rows:
        o.append(rect(80, y, 1440, 82, "#ffffff", "#e2e8f0", rx=8, sw=1))
        o.append(text(100, y + 36, name, 17, anchor="start", weight="bold"))
        o.append(text(100, y + 60, "цель #%d" % (rows.index((name, addr, state, last, rtt, act, color)) + 1), 13, anchor="start", fill="#64748b"))
        o.append(text(360, y + 46, addr, 15, anchor="start", fill="#334155"))
        fill, stroke = COL[color]
        o.append(rect(720, y + 24, 125, 34, fill, stroke, rx=17, sw=1.5))
        o.append(text(782, y + 46, state, 15, weight="bold", fill=stroke))
        o.append(text(870, y + 46, last, 15, anchor="start", fill="#334155"))
        o.append(text(1070, y + 46, rtt, 15, anchor="start", fill="#1f1f1f"))
        o.append(text(1220, y + 46, act, 13, anchor="start", fill="#1f1f1f"))
        y += 92
    o.append(note(80, 710, 1440, 220, [
        "Состояния экрана:",
        "• загрузка — скелет таблицы / индикатор «Загрузка…»; • нет данных — строка «Нет данных» (цель UNKNOWN, прогонов ещё не было);",
        "• пустой список — «Цели ещё не добавлены. Нажмите „Добавить цель“» (для наблюдателя без кнопки); • ошибка — баннер с текстом ошибки API;",
        "• нет связи с сервером — баннер «Нет связи с сервером. Повторная попытка…», последние данные остаются с пометкой; опрос каждые 5 с (пауза при скрытой вкладке);",
        "• недостаточно прав — для наблюдателя кнопки добавления/изменения скрыты; прямой переход к формам даёт страницу 403 «Недостаточно прав».",
        "Время показано в местном часовом поясе браузера; данные загружаются из GET /api/targets (include_disabled=true).",
    ], "gray", 14))
    return svg_close(o)


# ---------------------------------------------------------------------------
# 10. Экран цели
# ---------------------------------------------------------------------------
def fig_screen_target() -> str:
    o = svg_open("Эскиз экрана: страница цели с графиком и показателями")
    o += browser_frame("", "/targets/1")
    o += app_header("Сводка", "admin")
    o.append(rect(40, 164, 1520, 796, "#f8fafc", "#f8fafc", rx=0, sw=0))
    o.append(text(80, 212, "Демо-стенд", 26, anchor="start", weight="bold"))
    o.append(rect(260, 190, 115, 28, "#e6f4ea", "#2e7d4f", rx=14, sw=1.5))
    o.append(text(317, 209, "Доступна", 14, weight="bold", fill="#2e7d4f"))
    o.append(text(80, 240, "http://127.0.0.1:8081/health · порт 8081 · проверки: TCP, HTTP · интервал 10 с · таймаут 5 с · N=3, M=2", 14, anchor="start", fill="#475569"))
    # кнопки действий
    for i, label_text in enumerate(["Изменить", "Отключить", "Удалить", "Экспорт CSV"]):
        x = 1095 + [0, 115, 230, 345][i]
        w = [105, 105, 105, 120][i]
        o.append(rect(x, 190, w, 34, "#ffffff", "#000000", rx=0, sw=1.8))
        o.append(text(x + w / 2, 212, label_text, 13, fill="#000000"))
    # карточки доступности
    cards = [("24 часа", "98,75 %", "S=237 / T=240 · норма 99 % — ниже", "red"),
             ("7 суток", "99,12 %", "S=1665 / T=1680 · норма 99 %", "green"),
             ("30 суток", "99,40 %", "S=7157 / T=7200 · норма 99 %", "green"),
             ("Время ответа", "p95 = 65,2 мс", "min 8,1 · avg 23,4 · max 210,0 · n = 270", "blue")]
    for i, (title, big, sub, color) in enumerate(cards):
        x = 80 + i * 365
        fill, stroke = COL[color]
        o.append(rect(x, 264, 345, 104, "#ffffff", "#cbd5e1", rx=12, sw=1.5))
        o.append(rect(x, 264, 8, 104, stroke, stroke, rx=4, sw=0))
        o.append(text(x + 24, 294, title, 15, anchor="start", fill="#64748b"))
        o.append(text(x + 24, 330, big, 26, anchor="start", weight="bold", fill=stroke))
        o.append(text(x + 24, 354, sub, 12, anchor="start", fill="#475569"))
    # график
    o.append(rect(80, 392, 940, 350, "#ffffff", "#cbd5e1", rx=12, sw=1.5))
    o.append(text(104, 424, "Время ответа за 30 суток, мс (GET /api/targets/1/chart)", 17, anchor="start", weight="bold"))
    gx, gy, gw, gh = 130, 450, 850, 255
    for i in range(5):
        yy = gy + i * gh / 4
        o.append(f'<line x1="{gx}" y1="{yy}" x2="{gx + gw}" y2="{yy}" stroke="#e2e8f0" stroke-width="1"/>')
        o.append(text(gx - 10, yy + 5, str(220 - i * 55), 12, anchor="end", fill="#64748b"))
    pts = [(gx, gy + 200), (gx + 70, gy + 170), (gx + 140, gy + 185), (gx + 210, gy + 120), (gx + 280, gy + 140),
           (gx + 350, gy + 90), (gx + 420, gy + 130), (gx + 490, gy + 100), (gx + 560, gy + 160), (gx + 630, gy + 110),
           (gx + 700, gy + 70), (gx + 770, gy + 95), (gx + 840, gy + 60)]
    o.append(f'<polyline points="{" ".join(f"{x},{y}" for x, y in pts)}" fill="none" stroke="#3b6fb6" stroke-width="3"/>')
    o.append(f'<polyline points="{" ".join(f"{x},{y - 22}" for x, y in pts)}" fill="none" stroke="#c77700" stroke-width="2" stroke-dasharray="6 4"/>')
    o.append(text(gx, gy + gh + 26, "17.11", 12, fill="#64748b"))
    o.append(text(gx + gw / 2, gy + gh + 26, "01.12", 12, fill="#64748b"))
    o.append(text(gx + gw, gy + gh + 26, "17.12", 12, fill="#64748b"))
    o.append(text(700, 424, "— avg_ms   - - p95_ms", 14, anchor="start", fill="#475569"))
    o.append(note(104, 700, 890, 32, ["Нет данных: если в корзине нет успешных прогонов — точка не рисуется, показывается подпись «Нет данных»."], "gray", 12))
    # инциденты
    o.append(rect(1060, 392, 460, 356, "#ffffff", "#000000", rx=0, sw=1.8))
    o.append(text(1084, 424, "История инцидентов", 17, anchor="start", weight="bold"))
    incs = [("№ 4", "17.12 13:02 — 13:05", "3 мин 10 с · http: http_error", "закрыт"),
            ("№ 3", "16.12 22:00 — 22:30", "30 мин 0 с · icmp: timeout", "закрыт"),
            ("№ 2", "15.12 09:14 — 09:16", "2 мин 4 с · tcp: refused", "закрыт")]
    yy = 448
    for num, period, reason, status in incs:
        o.append(rect(1080, yy, 420, 76, "#f8f8f8", "#000000", rx=0, sw=1.2))
        o.append(text(1096, yy + 26, num + " · " + period, 14, anchor="start", weight="bold"))
        o.append(text(1096, yy + 48, reason, 13, anchor="start", fill="#333333"))
        o.append(text(1096, yy + 66, "состояние: " + status, 12, anchor="start", fill="#555555"))
        yy += 86
    o.append(text(1084, 720, "Ещё: последние прогоны (GET /api/targets/1/history, limit=100)", 11.5, anchor="start", fill="#444444"))
    o.append(text(1084, 738, "и ссылка «Скачать CSV» → GET /api/targets/1/history.csv.", 11.5, anchor="start", fill="#444444"))
    o.append(note(80, 770, 1440, 160, [
        "Данные экрана: GET /api/targets/1 (состояние), /availability (три периода: from = to − 24 ч / 7 сут / 30 сут), /chart (from = to − 30 сут, points = 240), /incidents?target_id=1, /history.",
        "Обновление без перезагрузки каждые 5 с (пауза при скрытой вкладке); при 401 — переход на /login; при 404 (цель удалена) — страница «Цель не найдена».",
        "Состояния: загрузка (скелет графика и карточек), нет данных (UNKNOWN и availability_pct=null → «Нет данных» вместо процентов), пустой список инцидентов («Инцидентов не было»),",
        "ошибка API (текст под заголовком), нет связи с сервером (баннер «Нет связи с сервером. Повторная попытка…»). Наблюдателю кнопки «Изменить/Отключить/Удалить» не показываются; «Экспорт CSV» доступен.",
    ], "gray", 13))
    return svg_close(o)


# ---------------------------------------------------------------------------
# 11. Форма цели
# ---------------------------------------------------------------------------
def fig_screen_target_form() -> str:
    o = svg_open("Эскиз экрана: форма создания и редактирования цели")
    o += browser_frame("", "/targets/1/edit")
    o += app_header("Сводка", "admin")
    o.append(rect(40, 164, 1520, 796, "#f8fafc", "#f8fafc", rx=0, sw=0))
    o.append(text(80, 214, "Редактирование цели № 1", 26, anchor="start", weight="bold"))
    o.append(rect(80, 240, 900, 680, "#ffffff", "#cbd5e1", rx=14, sw=1.5))

    def field(x, y, w, label, value, error=None):
        out = [text(x, y, label, 15, anchor="start", weight="bold")]
        out.append(rect(x, y + 10, w, 42, "#ffffff", "#c0392b" if error else "#94a3b8", rx=8, sw=2 if error else 1.5))
        out.append(text(x + 12, y + 37, value, 15, anchor="start", fill="#1f2937"))
        if error:
            out.append(text(x, y + 68, error, 13, anchor="start", fill="#c0392b"))
        return "\n".join(out)

    o.append(field(110, 286, 400, "Имя цели *", "Демо-стенд"))
    o.append(field(550, 286, 400, "Порт *", "8081", "Порт должен быть целым числом 1–65535" if False else None))
    o.append(field(110, 372, 840, "Адрес (хост, IP или URL) *", "http://127.0.0.1:8081/health"))
    # виды проверок
    o.append(text(110, 468, "Виды проверок *", 15, anchor="start", weight="bold"))
    checks = [("DNS", False), ("ICMP", False), ("TCP", True), ("HTTP(S)", True)]
    x = 110
    for name, on in checks:
        o.append(rect(x, 480, 22, 22, "#1f3f73" if on else "#ffffff", "#1f3f73", rx=4, sw=1.5))
        if on:
            o.append(text(x + 11, 497, "✓", 16, fill="#ffffff"))
        o.append(text(x + 30, 497, name, 15, anchor="start"))
        x += 125
    o.append(field(110, 546, 200, "Интервал, с *", "3", "Поле interval_s: интервал должен быть не меньше 5 с"))
    o.append(field(350, 546, 200, "Таймаут, с *", "5"))
    o.append(field(590, 546, 170, "Порог N *", "3"))
    o.append(field(800, 546, 150, "Порог M *", "2"))
    o.append(field(110, 656, 400, "Ожидаемая подстрока", "OK"))
    o.append(field(550, 656, 400, "Запрещённая подстрока", ""))
    o.append(text(110, 752, "Включена", 15, anchor="start", weight="bold"))
    o.append(rect(210, 735, 46, 24, "#000000", "#000000", rx=0, sw=0))
    o.append('<rect x="237" y="738" width="18" height="18" fill="#ffffff"/>')
    o.append(rect(110, 804, 160, 44, "#1f3f73", "#1f3f73", rx=8))
    o.append(text(190, 832, "Сохранить", 16, weight="bold", fill="#ffffff"))
    o.append(rect(286, 804, 120, 44, "#ffffff", "#94a3b8", rx=8, sw=1.5))
    o.append(text(346, 832, "Отмена", 16))
    o.append(note(1020, 240, 500, 680, [
        "Правила формы (FR-04, FR-34):",
        "• поля: имя (1–100), адрес (хост/IP/URL http/https без логина),",
        "  порт 1–65535, непустой набор видов проверок, интервал ≥ 5 с,",
        "  таймаут > 0, N и M ≥ 1;",
        "• проверка в браузере (HTML required, type=number, min/max)",
        "  до отправки;",
        "• серверная проверка обязательна: ошибка 400 приходит в формате",
        "  {error: {code, message, field}} и выводится рядом с полем;",
        "• ошибки для полей: name, address, port, checks, interval_s,",
        "  timeout_s, failure_threshold, recovery_threshold,",
        "  expected_substring, forbidden_substring;",
        "• после успешного POST /api/targets или PUT /api/targets/{id} —",
        "  переход на /targets/{id}; при 403 (наблюдатель) — страница",
        "  «Недостаточно прав»;",
        "• форма отправляется JavaScript-ом (fetch, JSON, заголовок",
        "  X-CSRF-Token);",
        "• при недоступности сервера — сообщение об ошибке и данные",
        "  полей не теряются;",
        "• для новой цели поля предзаполняются значениями",
        "  monitoring.default_*: интервал 30 с, таймаут 5 с, N=3, M=2,",
        "  checks=[http], порт 80.",
    ], "gray", 13.5))
    return svg_close(o)


# ---------------------------------------------------------------------------
# 12. Журнал инцидентов
# ---------------------------------------------------------------------------
def fig_screen_incidents() -> str:
    o = svg_open("Эскиз экрана: журнал инцидентов с фильтрами")
    o += browser_frame("", "/incidents")
    o += app_header("Инциденты", "viewer")
    o.append(rect(40, 164, 1520, 796, "#f8fafc", "#f8fafc", rx=0, sw=0))
    o.append(text(80, 214, "Журнал инцидентов", 26, anchor="start", weight="bold"))
    # фильтры
    o.append(rect(80, 240, 1440, 96, "#ffffff", "#cbd5e1", rx=12, sw=1.5))
    labels = [("Цель", "Все цели"), ("Состояние", "Все"), ("С (местное)", "17.12.2026 00:00"), ("По (местное)", "17.12.2026 23:59")]
    x = 104
    for title, val in labels:
        o.append(text(x, 268, title, 13, anchor="start", fill="#64748b"))
        o.append(rect(x, 278, 270, 40, "#ffffff", "#94a3b8", rx=8, sw=1.5))
        o.append(text(x + 12, 304, val, 15, anchor="start"))
        x += 300
    o.append(rect(1316, 278, 180, 40, "#1f3f73", "#1f3f73", rx=8))
    o.append(text(1406, 304, "Применить", 15, weight="bold", fill="#ffffff"))
    # таблица
    o.append(rect(80, 360, 1440, 52, "#e2e8f0", "#cbd5e1", rx=8, sw=1))
    heads = [(100, "№"), (170, "Цель"), (420, "Начало"), (640, "Окончание"), (860, "Длительность"), (1040, "Причина"), (1340, "Состояние")]
    for x, h in heads:
        o.append(text(x, 392, h, 15, anchor="start", weight="bold", fill="#334155"))
    rows = [
        ("4", "Демо-стенд", "17.12.2026 13:02:10", "17.12.2026 13:05:20", "3 мин 10 с", "http: http_error", "Закрыт", "green"),
        ("3", "Резервный портал", "17.12.2026 12:40:00", "—", "—", "tcp: refused", "Открыт", "red"),
        ("2", "Корпоративный сайт", "16.12.2026 22:00:00", "16.12.2026 22:30:00", "30 мин 0 с", "icmp: timeout", "Закрыт", "green"),
        ("1", "Корпоративный сайт", "15.12.2026 09:14:00", "15.12.2026 09:16:04", "2 мин 4 с", "dns: dns_error", "Закрыт", "green"),
    ]
    y = 420
    for num, target, start, end, dur, reason, state, color in rows:
        o.append(rect(80, y, 1440, 68, "#ffffff", "#e2e8f0", rx=8, sw=1))
        o.append(text(100, y + 40, num, 15, anchor="start", weight="bold"))
        o.append(text(170, y + 40, target, 15, anchor="start"))
        o.append(text(420, y + 40, start, 14, anchor="start"))
        o.append(text(640, y + 40, end, 14, anchor="start"))
        o.append(text(860, y + 40, dur, 14, anchor="start"))
        o.append(text(1040, y + 40, reason, 14, anchor="start"))
        fill, stroke = COL[color]
        o.append(rect(1340, y + 16, 100, 34, fill, stroke, rx=17, sw=1.5))
        o.append(text(1390, y + 38, state, 14, weight="bold", fill=stroke))
        y += 76
    o.append(note(80, 730, 1440, 200, [
        "Данные: GET /api/incidents?target_id=&status=all|open|closed&from=&to=&limit=&offset= (пагинация: «Назад» / «Вперёд», total).",
        "Фильтр периода передаётся в API в UTC (местное время полей «С»/«По» переводится скриптом в UTC ISO 8601); длительность duration_s показывается только для закрытых инцидентов.",
        "Состояния: загрузка — «Загрузка…»; пустой список — «Инцидентов за выбранный период не найдено»; ошибка фильтра (from > to) — сообщение рядом с полем;",
        "ошибка API — баннер с текстом; нет связи с сервером — баннер «Нет связи с сервером. Повторная попытка…» и автообновление каждые 5 с;",
        "наблюдатель видит страницу только для чтения (кнопок изменения нет); сортировка — от новых к старым (opened_at DESC).",
    ], "gray", 14))
    return svg_close(o)


FIGURES = [
    ("arch_components", fig_components),
    ("deployment", fig_deployment),
    ("use_cases", fig_use_cases),
    ("probe_sequence", fig_probe_sequence),
    ("target_states", fig_target_states),
    ("incident_algorithm", fig_incident_algorithm),
    ("data_model", fig_data_model),
    ("screen_login", fig_screen_login),
    ("screen_summary", fig_screen_summary),
    ("screen_target", fig_screen_target),
    ("screen_target_form", fig_screen_target_form),
    ("screen_incidents", fig_screen_incidents),
]


def find_edge() -> str | None:
    for cand in EDGE_CANDIDATES:
        if os.path.exists(cand):
            return cand
    return shutil.which("msedge")


def grayscale_png(png_path: Path) -> None:
    """После рендера Edge перевести PNG в строго серый режим L (R=G=B).

    Браузерный рендер может добавлять субпиксельные цветные каймы к тексту;
    тональная конверсия в L их убирает и сохраняет читаемость.
    """
    from PIL import Image

    im = Image.open(png_path)
    if im.mode in ("RGBA", "LA", "P"):
        rgba = im.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        im = Image.alpha_composite(bg, rgba)
    im = im.convert("L")
    im.save(png_path, format="PNG", optimize=True)


def render_png(edge: str, svg_path: Path, png_path: Path, timeout_s: int = 90) -> tuple[bool, str]:
    uri = svg_path.resolve().as_uri()
    profile = Path(tempfile.mkdtemp(prefix="edge_shot_"))
    try:
        cmd = [
            edge,
            "--headless",
            "--disable-gpu",
            "--hide-scrollbars",
            "--force-device-scale-factor=1",
            f"--user-data-dir={profile}",
            f"--screenshot={png_path.resolve()}",
            f"--window-size={W},{H}",
            uri,
        ]
        res = subprocess.run(cmd, capture_output=True, timeout=timeout_s)
        ok = png_path.exists() and png_path.stat().st_size > 1000
        if ok:
            grayscale_png(png_path)
        tail = (res.stderr or b"")[-300:].decode("utf-8", errors="replace").strip()
        return ok, tail
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"
    finally:
        shutil.rmtree(profile, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Сборка проектных диаграмм (SVG → PNG)")
    parser.add_argument("--no-png", action="store_true", help="только SVG, без вызова Edge")
    parser.add_argument("--out-dir", default=None, help="каталог для рисунков (по умолчанию docs/figures)")
    args = parser.parse_args()

    root = Path(__file__).resolve().parent.parent
    out_dir = Path(args.out_dir) if args.out_dir else root / "docs" / "figures"
    out_dir.mkdir(parents=True, exist_ok=True)

    svg_files = []
    for name, func in FIGURES:
        svg_path = out_dir / f"{name}.svg"
        svg_path.write_text(func(), encoding="utf-8", newline="\n")
        svg_files.append((name, svg_path))
        print(f"SVG  {svg_path}")

    if args.no_png:
        return 0
    edge = find_edge()
    if not edge:
        print("Edge не найден — PNG не созданы, SVG сохранены.", file=sys.stderr)
        return 2
    failed = 0
    for name, svg_path in svg_files:
        png_path = out_dir / f"{name}.png"
        ok, info = render_png(edge, svg_path, png_path)
        if ok:
            print(f"PNG  {png_path} ({png_path.stat().st_size} байт)")
        else:
            failed += 1
            print(f"FAIL {png_path}: {info}", file=sys.stderr)
    go = (out_dir / "arch_components.png")
    if go.exists():
        with open(go, "rb") as fh:
            data = fh.read(24)
        if len(data) == 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
            width = int.from_bytes(data[16:20], "big")
            height = int.from_bytes(data[20:24], "big")
            print(f"PNG-заголовок arch_components.png: {width}x{height}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
