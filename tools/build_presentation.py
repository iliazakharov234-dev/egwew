#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Сборка монохромной презентации к защите курсовой работы.

Скрипт читает реальные файлы проекта (docs/report_meta.json, docs/test_results/*.json,
docs/screenshots/*.png), сам рисует чёрно-белые схемы и графики (matplotlib, Agg)
и сохраняет docs/Презентация_защита.pptx (16:9, 16 слайдов).

Запуск из корня проекта:
    python tools\\build_presentation.py

Стиль: белый фон, чёрный текст и обводки, только нейтральные оттенки
серого (#F2F2F2, #D9D9D9, #808080); все рисунки, скриншоты и слайды —
строго монохромные (R=G=B), все блоки, рамки и плашки — прямоугольные
без скруглений (прямые углы 90°).
"""
from __future__ import annotations

import io
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyArrowPatch, Polygon, Rectangle  # noqa: E402
from PIL import Image  # noqa: E402
from lxml import etree  # noqa: E402
from pptx import Presentation  # noqa: E402
from pptx.dml.color import RGBColor  # noqa: E402
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE  # noqa: E402
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN  # noqa: E402
from pptx.oxml.ns import qn  # noqa: E402
from pptx.util import Inches, Pt  # noqa: E402

# --------------------------------------------------------------------------
# Пути и константы
# --------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
SHOTS = DOCS / "screenshots"
TR = DOCS / "test_results"
OUT_PPTX = DOCS / "Презентация_защита.pptx"

META = json.loads((DOCS / "report_meta.json").read_text(encoding="utf-8"))
TEST_SUMMARY = json.loads((TR / "test_run_summary.json").read_text(encoding="utf-8"))
MEAS_DET = json.loads((TR / "measure_detection.json").read_text(encoding="utf-8"))
MEAS_LOAD = json.loads((TR / "measure_load.json").read_text(encoding="utf-8"))
MEAS_JITTER = json.loads((TR / "measure_jitter.json").read_text(encoding="utf-8"))
MEAS_RES = json.loads((TR / "measure_resources.json").read_text(encoding="utf-8"))
MEAS_STORAGE = json.loads((TR / "measure_storage.json").read_text(encoding="utf-8"))
MEAS_LIFE = json.loads((TR / "measure_lifecycle.json").read_text(encoding="utf-8"))
MEAS_UI = json.loads((TR / "measure_ui_response.json").read_text(encoding="utf-8"))
LONG = json.loads((TR / "long_measurement_summary.json").read_text(encoding="utf-8"))

SW, SH = 13.333, 7.5
ML, MR = 0.55, 0.55
CW = SW - ML - MR  # 12.233
TOTAL_SLIDES = 16

# Строго чёрно-белая палитра (серый — только нейтральный)
BLACK = RGBColor(0x00, 0x00, 0x00)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
GRAY_FILL = RGBColor(0xF2, 0xF2, 0xF2)
GRAY_DARK = RGBColor(0x33, 0x33, 0x33)
GRAY_LINE = RGBColor(0x80, 0x80, 0x80)
GRAY_LIGHT = RGBColor(0xBF, 0xBF, 0xBF)

FONT = "Calibri"

# --------------------------------------------------------------------------
# Matplotlib: общий монохромный стиль
# --------------------------------------------------------------------------
plt.rcParams.update(
    {
        "font.family": FONT,
        "font.size": 16,
        "text.color": "black",
        "axes.edgecolor": "black",
        "axes.labelcolor": "black",
        "axes.facecolor": "white",
        "figure.facecolor": "white",
        "savefig.facecolor": "white",
        "xtick.color": "black",
        "ytick.color": "black",
        "axes.linewidth": 2.0,
        "hatch.color": "black",
        "hatch.linewidth": 1.3,
        "legend.frameon": False,
        "legend.fancybox": False,
        "lines.solid_capstyle": "butt",
        "lines.dash_capstyle": "butt",
        "lines.solid_joinstyle": "miter",
        "lines.dash_joinstyle": "miter",
    }
)


def fig_to_png(fig) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=200, facecolor="white")
    plt.close(fig)
    return buf.getvalue()


def canvas(w: float, h: float):
    """Холст в дюймах: 1 единица координат = 1 дюйм на слайде."""
    fig = plt.figure(figsize=(w, h), dpi=200)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, w)
    ax.set_ylim(0, h)
    ax.set_aspect("equal")
    ax.axis("off")
    return fig, ax


def dbox(ax, x, y, w, h, title=None, sub=None, *, fill="white", lw=2.2,
         ls="-", radius=0.0, title_size=17.5, sub_size=15.5, hatch=None,
         title_dy=0.13, sub_dy=-0.15, zorder=2):
    """Прямоугольный блок со строго прямыми углами (radius не применяется)."""
    patch = Rectangle(
        (x, y), w, h,
        linewidth=lw, edgecolor="black", facecolor=fill,
        linestyle=ls, hatch=hatch, joinstyle="miter", zorder=zorder,
    )
    ax.add_patch(patch)
    cx, cy = x + w / 2, y + h / 2
    if title and sub:
        ax.text(cx, cy + title_dy, title, ha="center", va="center",
                fontsize=title_size, fontweight="bold", zorder=4)
        ax.text(cx, cy + sub_dy, sub, ha="center", va="center",
                fontsize=sub_size, zorder=4)
    elif title:
        ax.text(cx, cy, title, ha="center", va="center",
                fontsize=title_size, fontweight="bold", zorder=4)


def darrow(ax, x1, y1, x2, y2, *, lw=2.4, ls="-", ms=22):
    arr = FancyArrowPatch(
        (x1, y1), (x2, y2), arrowstyle="-|>", mutation_scale=ms,
        linewidth=lw, color="black", linestyle=ls,
        shrinkA=0, shrinkB=0, zorder=3,
    )
    ax.add_patch(arr)


def dline(ax, x1, y1, x2, y2, *, lw=2.4, ls="-"):
    ax.plot([x1, x2], [y1, y2], color="black", lw=lw, ls=ls,
            solid_capstyle="butt", zorder=1)


# --------------------------------------------------------------------------
# Генерируемые монохромные инфографики
# --------------------------------------------------------------------------
def make_arch_figure() -> bytes:
    """Слоистая архитектура: крупные блоки, толстые стрелки, ч/б.
    Рисунок занимает всю ширину слайда, подписи 16–20 pt."""
    W, H = 12.23, 5.05
    fig, ax = canvas(W, H)

    # Верхний ряд: точки входа и внешние системы
    dbox(ax, 0.08, 4.42, 2.42, 0.58, "CLI", "init · run · demo", title_size=19, sub_size=16)
    dbox(ax, 2.68, 4.42, 4.42, 0.58, "Веб-интерфейс и REST API",
         "20 методов · HTML/CSS/JS + SVG", title_size=19, sub_size=16)
    dbox(ax, 7.32, 4.42, 4.83, 0.58, "Внешние системы",
         "цели · SMTP · webhook · демо-стенд :8081/:8082",
         title_size=18, sub_size=16, ls=(0, (4, 2)), radius=0.05)

    # Стрелки к фасаду
    darrow(ax, 1.29, 4.42, 2.05, 4.04)
    darrow(ax, 4.89, 4.42, 4.89, 4.04)
    ax.text(5.06, 4.23, "вызовы фасада", fontsize=16, ha="left", va="center")

    # Фасад
    dbox(ax, 1.10, 3.42, 7.20, 0.62, "MonitorService — фасад",
         "единая точка входа для CLI, веб-части и тестов",
         title_size=20, sub_size=16.5, fill="#F2F2F2", lw=2.8, title_dy=0.14, sub_dy=-0.16)

    # Шина к ядру
    xs = [0.08, 3.0575, 6.035, 9.0125]
    bw = 2.8975
    centers = [x + bw / 2 for x in xs]
    dline(ax, 4.70, 3.42, 4.70, 3.14)
    dline(ax, centers[0], 3.14, centers[-1], 3.14)
    for c in centers:
        darrow(ax, c, 3.14, c, 2.92, lw=2.3, ms=21)

    # Ядро
    core = [
        ("Scheduler", "расписание, 10 потоков"),
        ("Detector", "пороги N / M, состояния"),
        ("Aggregator", "A, p95, часовые сводки"),
        ("Notifier", "журнал, webhook, SMTP"),
    ]
    for x, (t, s) in zip(xs, core):
        dbox(ax, x, 2.18, bw, 0.74, t, s, title_size=19, sub_size=16)

    # Проверки
    probes = [
        ("DNS", "имя хоста → IP-адрес"),
        ("ICMP", "эхо-запрос, потери"),
        ("TCP", "соединение с портом"),
        ("HTTP(S)", "GET, код, подстрока, TLS"),
    ]
    for x, (t, s) in zip(xs, probes):
        dbox(ax, x, 1.14, bw, 0.74, t, s, title_size=19, sub_size=16)
    darrow(ax, centers[0], 2.18, centers[0], 1.88)
    ax.text(centers[0] + 0.14, 2.03, "прогон", fontsize=16, ha="left", va="center")

    # Хранилище
    dbox(ax, 0.08, 0.16, 5.92, 0.74, "Storage — один писатель",
         "очередь команд · транзакции · резервная копия",
         title_size=19, sub_size=16)
    dbox(ax, 6.50, 0.16, 5.65, 0.74, "SQLite WAL: 10 таблиц, 13 индексов",
         "чтение отдельными соединениями · журнал monitor.log",
         title_size=19, sub_size=16)
    darrow(ax, 6.00, 0.53, 6.50, 0.53)
    darrow(ax, centers[1], 1.14, centers[1], 0.90)
    ax.text(centers[1] + 0.16, 1.02, "commit_run → очередь писателя", fontsize=16,
            ha="left", va="center")

    return fig_to_png(fig)


def make_states_figure() -> bytes:
    """Автомат состояний цели: UNKNOWN / UP / DOWN, пороги N и M."""
    W, H = 6.13, 4.55
    fig, ax = canvas(W, H)

    def state(cx, cy, w, h, title, sub, fill="white", lw=2.4):
        box = Rectangle((cx - w / 2, cy - h / 2), w, h, linewidth=lw,
                        edgecolor="black", facecolor=fill, joinstyle="miter",
                        zorder=2)
        ax.add_patch(box)
        ax.text(cx, cy + 0.12, title, ha="center", va="center",
                fontsize=19, fontweight="bold", zorder=4)
        ax.text(cx, cy - 0.16, sub, ha="center", va="center",
                fontsize=15.5, zorder=4)

    state(1.20, 2.62, 2.10, 0.88, "UNKNOWN", "нет данных")
    state(4.10, 3.68, 2.30, 0.92, "UP", "доступна")
    state(4.10, 1.36, 2.30, 0.92, "DOWN", "инцидент открыт", fill="#E6E6E6", lw=2.8)

    # UNKNOWN -> UP (от верхнего правого угла к левой грани UP)
    darrow(ax, 2.20, 3.02, 2.95, 3.32, lw=2.4)
    ax.text(2.60, 3.48, "успех", fontsize=16, ha="center", va="center")
    # UNKNOWN -> DOWN (от нижней грани к левой грани DOWN)
    darrow(ax, 2.10, 2.18, 2.95, 1.52, lw=2.4)
    ax.text(1.42, 1.96, "N неудач", fontsize=16, ha="left", va="center")
    # UP -> DOWN
    darrow(ax, 3.82, 3.22, 3.82, 1.82, lw=2.4)
    ax.text(3.68, 2.52, "N неудач\nподряд", fontsize=16, ha="right", va="center",
            linespacing=1.0)
    # DOWN -> UP
    darrow(ax, 4.38, 1.82, 4.38, 3.22, lw=2.4)
    ax.text(4.54, 2.52, "M успехов\nподряд", fontsize=16, ha="left", va="center",
            linespacing=1.0)

    ax.text(W / 2, 0.52, "N = 3 отказа подряд → DOWN · M = 2 успеха подряд → UP",
            ha="center", va="center", fontsize=16, fontweight="bold")
    ax.text(W / 2, 0.20, "Смена исхода сбрасывает счётчик · счётчики хранятся в БД",
            ha="center", va="center", fontsize=15.5)
    return fig_to_png(fig)


def make_incident_figure() -> bytes:
    """Обработка прогона: открытие и закрытие инцидента."""
    W, H = 8.45, 4.95
    fig, ax = canvas(W, H)

    # Верхний блок
    dbox(ax, 2.63, 4.28, 3.20, 0.54, None, fill="#F2F2F2", lw=2.5)
    ax.text(W / 2, 4.55, "Прогон завершён: success?", ha="center", va="center",
            fontsize=18, fontweight="bold", zorder=5)

    # Стрелки от верхнего блока
    darrow(ax, 3.30, 4.28, 2.20, 3.82, lw=2.4)
    darrow(ax, 5.16, 4.28, 6.25, 3.82, lw=2.4)
    ax.text(2.32, 4.17, "нет", fontsize=16, ha="right", va="center")
    ax.text(6.10, 4.17, "да", fontsize=16, ha="left", va="center")

    # Верхние блоки ветвей
    dbox(ax, 0.10, 3.22, 3.96, 0.60, None, fill="white", lw=2.2)
    ax.text(2.08, 3.52, "Неудача: fail += 1, succ = 0", ha="center", va="center",
            fontsize=17, fontweight="bold", zorder=5)
    dbox(ax, 4.42, 3.22, 3.94, 0.60, None, fill="white", lw=2.2)
    ax.text(6.39, 3.52, "Успех: succ += 1, fail = 0", ha="center", va="center",
            fontsize=17, fontweight="bold", zorder=5)

    # Ромбы
    def diamond(cx, cy, hw, hh, text, size=17.5):
        pts = [(cx - hw, cy), (cx, cy + hh), (cx + hw, cy), (cx, cy - hh)]
        ax.add_patch(Polygon(pts, closed=True, facecolor="#F2F2F2",
                             edgecolor="black", linewidth=2.4, zorder=2))
        ax.text(cx, cy, text, ha="center", va="center",
                fontsize=size, fontweight="bold", zorder=5)

    diamond(2.08, 2.32, 1.66, 0.50, "fail ≥ N (3)?", 18)
    diamond(6.39, 2.32, 1.95, 0.50, "открыт и succ ≥ M (2)?", 16.5)
    darrow(ax, 2.08, 3.22, 2.08, 2.82)
    darrow(ax, 6.39, 3.22, 6.39, 2.82)

    # Нижние блоки
    dbox(ax, 0.06, 0.78, 1.68, 0.82, "Инцидент", "не открывается",
         title_size=16.5, sub_size=15.5, title_dy=0.15, sub_dy=-0.16)
    dbox(ax, 1.82, 0.78, 2.50, 0.82, "Открыть инцидент", "DOWN · incident_opened",
         title_size=17, sub_size=14.5, title_dy=0.15, sub_dy=-0.17, fill="#E6E6E6", lw=2.5)
    dbox(ax, 4.40, 0.78, 1.84, 0.82, "Без изменений", "DOWN, если открыт",
         title_size=16.5, sub_size=14.5, title_dy=0.15, sub_dy=-0.16)
    dbox(ax, 6.32, 0.78, 2.08, 0.82, "Закрыть инцидент", "UP · incident_closed",
         title_size=16.5, sub_size=14.5, title_dy=0.15, sub_dy=-0.17, fill="#E6E6E6", lw=2.5)

    # Стрелки и подписи «да / нет»
    darrow(ax, 1.04, 2.12, 0.94, 1.60, lw=2.2, ms=20)
    ax.text(0.40, 1.84, "нет", fontsize=16, ha="left", va="center")
    darrow(ax, 2.98, 2.09, 3.22, 1.60, lw=2.2, ms=20)
    ax.text(3.26, 1.84, "да", fontsize=16, ha="left", va="center")
    darrow(ax, 5.30, 2.09, 5.22, 1.60, lw=2.2, ms=20)
    ax.text(4.60, 1.84, "нет", fontsize=16, ha="left", va="center")
    darrow(ax, 7.44, 2.09, 7.50, 1.60, lw=2.2, ms=20)
    ax.text(7.56, 1.84, "да", fontsize=16, ha="left", va="center")

    # Нижние примечания
    ax.text(W / 2, 0.42, "События incident_opened / incident_closed пишутся в БД в одной транзакции",
            ha="center", va="center", fontsize=15.5)
    ax.text(W / 2, 0.13, "Уведомления: webhook, SMTP (повторы) · инцидент сохраняется при остановке",
            ha="center", va="center", fontsize=15)
    return fig_to_png(fig)


def make_data_figure() -> bytes:
    """Модель хранения: поток данных и группы из 10 таблиц."""
    W, H = 6.20, 4.60
    fig, ax = canvas(W, H)

    dbox(ax, 0.06, 3.98, 6.08, 0.54, None, fill="#F2F2F2", lw=2.5)
    ax.text(W / 2, 4.25, "SQLite WAL · 10 таблиц · 13 индексов", ha="center",
            va="center", fontsize=19, fontweight="bold", zorder=5)

    dbox(ax, 0.06, 2.82, 2.62, 0.84, "runs + probe_results", "сырые данные · 30 суток",
         title_size=16.5, sub_size=15.5, title_dy=0.15, sub_dy=-0.17)
    dbox(ax, 3.52, 2.82, 2.62, 0.84, "hourly_summaries", "хранятся постоянно",
         title_size=16.5, sub_size=15.5, title_dy=0.15, sub_dy=-0.17)
    darrow(ax, 2.68, 3.16, 3.52, 3.16, lw=2.4, ms=20)
    ax.text(3.10, 3.36, "сводки", fontsize=15, ha="center", va="bottom")

    groups = [
        (0.06, 1.48, "Цели", "targets · target_state", "настройки и состояние"),
        (3.22, 1.48, "Инциденты", "incidents · events", "причины и события"),
        (0.06, 0.10, "Монитор", "monitor_intervals", "простои → «нет данных»"),
        (3.22, 0.10, "Доступ", "users · sessions", "роли, PBKDF2, сессии"),
    ]
    for x, y, title, names, sub in groups:
        dbox(ax, x, y, 2.92, 1.10, None, fill="white", lw=2.2)
        cx = x + 1.46
        cy = y + 0.55
        ax.text(cx, cy + 0.32, title, ha="center", va="center",
                fontsize=18, fontweight="bold", zorder=5)
        ax.text(cx, cy + 0.02, names, ha="center", va="center",
                fontsize=16, fontweight="bold", zorder=5)
        ax.text(cx, cy - 0.29, sub, ha="center", va="center",
                fontsize=15, zorder=5)
    return fig_to_png(fig)


def make_tests_chart() -> bytes:
    """Горизонтальные столбцы: 286 тестов по уровням (ч/б, штриховка)."""
    fig = plt.figure(figsize=(6.60, 3.45), dpi=200)
    ax = fig.add_axes([0.215, 0.17, 0.745, 0.73])
    labels = ["Ядро", "Веб-часть", "Демо-стенд", "Системные"]
    values = [133, 84, 49, 20]
    hatches = ["///", "...", "xx", ""]
    fills = ["white", "white", "#D9D9D9", "white"]
    y = [3, 2, 1, 0]
    bars = ax.barh(y, values, height=0.58, color=fills, edgecolor="black",
                   linewidth=2.2, hatch=hatches, zorder=3)
    for yy, v in zip(y, values):
        ax.text(v + 3.5, yy, f"{v} из {v}", va="center", ha="left",
                fontsize=16, fontweight="bold")
    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=16.5, fontweight="bold")
    ax.set_xlim(0, 178)
    ax.set_xticks([0, 40, 80, 120, 160])
    ax.tick_params(axis="x", labelsize=14.5)
    ax.set_xlabel("Число тестов", fontsize=15.5)
    ax.set_title("Тесты по уровням: 286 из 286", fontsize=18.5, fontweight="bold", pad=10)
    ax.grid(axis="x", color="#BFBFBF", linewidth=1.0, linestyle="--", zorder=0)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    return fig_to_png(fig)


def make_detection_chart() -> bytes:
    """Время открытия и закрытия инцидента: 20 попыток, порог 3,5 с."""
    attempts = MEAS_DET["raw"]["attempts"]
    xs = [a["attempt"] for a in attempts]
    opens = [a["open_latency_s"] for a in attempts]
    closes = [a["close_latency_s"] for a in attempts]

    fig = plt.figure(figsize=(6.30, 3.65), dpi=200)
    ax = fig.add_axes([0.145, 0.16, 0.82, 0.73])
    ax.axhline(3.5, color="black", linewidth=2.0, linestyle=":", zorder=1)
    ax.plot(xs, opens, color="black", linewidth=2.4, marker="s", markersize=6.5,
            markerfacecolor="black", markeredgecolor="black",
            label="Открытие (после 503)", zorder=3)
    ax.plot(xs, closes, color="black", linewidth=2.4, linestyle="--", marker="s",
            markersize=6.5, markerfacecolor="white", markeredgecolor="black",
            markeredgewidth=1.8, label="Закрытие (после normal)", zorder=3)
    ax.text(20.2, 3.56, "порог 3,5 с", ha="right", va="bottom",
            fontsize=15, fontweight="bold")
    ax.set_ylim(0, 4.35)
    ax.set_yticks([0, 1, 2, 3, 4])
    ax.tick_params(axis="y", labelsize=14.5)
    ax.set_xticks([1, 5, 10, 15, 20])
    ax.tick_params(axis="x", labelsize=14.5)
    ax.set_xlim(0, 21)
    ax.set_xlabel("Номер попытки", fontsize=15.5)
    ax.set_ylabel("Время, с", fontsize=15.5)
    ax.grid(axis="y", color="#BFBFBF", linewidth=0.9, linestyle="--", zorder=0)
    ax.set_axisbelow(True)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, 1.0), ncol=2,
              fontsize=13.5, handlelength=2.2, columnspacing=1.2)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    return fig_to_png(fig)


def make_long_chart() -> bytes:
    """Длительное измерение: доступность по целям и p95 времени ответа."""
    targets = LONG["targets"]
    names = ["ya.ru", "habr.com", "rbc.ru", "Демо-стенд"]
    avail = [t["availability_pct"] for t in targets]
    p95 = [t["response_ms_success_runs"]["p95_ms"] for t in targets]

    fig = plt.figure(figsize=(5.70, 3.90), dpi=200)

    # Верхняя панель: доступность
    ax1 = fig.add_axes([0.125, 0.60, 0.835, 0.32])
    x = [0, 1, 2, 3]
    ax1.bar(x, avail, width=0.56, color=["white", "white", "white", "#D9D9D9"],
            edgecolor="black", linewidth=2.0, hatch=["", "///", "...", ""], zorder=3)
    for xi, v in zip(x, avail):
        ax1.text(xi, v + 0.13, f"{v:.2f} %".replace(".", ","), ha="center",
                 va="bottom", fontsize=15.5, fontweight="bold")
    ax1.set_ylim(98.4, 100.55)
    ax1.set_yticks([98.5, 99.0, 99.5, 100.0])
    ax1.tick_params(axis="y", labelsize=13.5)
    ax1.set_xticks(x)
    ax1.set_xticklabels(names, fontsize=14.5, fontweight="bold")
    ax1.set_title("Доступность по целям, %", fontsize=17, fontweight="bold", pad=8)
    ax1.grid(axis="y", color="#BFBFBF", linewidth=0.8, linestyle="--", zorder=0)
    ax1.set_axisbelow(True)
    for side in ("top", "right"):
        ax1.spines[side].set_visible(False)

    # Нижняя панель: p95
    ax2 = fig.add_axes([0.215, 0.115, 0.745, 0.31])
    y = [3, 2, 1, 0]
    ax2.barh(y, p95, height=0.56, color=["white", "white", "white", "#D9D9D9"],
             edgecolor="black", linewidth=2.0, hatch=["", "///", "...", ""], zorder=3)
    for yi, v in zip(y, p95):
        ax2.text(v + 10, yi, f"{v:.2f}".replace(".", ","), va="center", ha="left",
                 fontsize=15.5, fontweight="bold")
    ax2.set_yticks(y)
    ax2.set_yticklabels(names, fontsize=14.5, fontweight="bold")
    ax2.set_xlim(0, 790)
    ax2.set_xticks([0, 200, 400, 600])
    ax2.tick_params(axis="x", labelsize=13.5)
    ax2.set_title("p95 времени ответа, мс", fontsize=17, fontweight="bold", pad=8)
    ax2.grid(axis="x", color="#BFBFBF", linewidth=0.8, linestyle="--", zorder=0)
    ax2.set_axisbelow(True)
    for side in ("top", "right"):
        ax2.spines[side].set_visible(False)
    return fig_to_png(fig)


# --------------------------------------------------------------------------
# python-pptx: помощники оформления
# --------------------------------------------------------------------------
def set_run(run, text, size, bold=False, color=BLACK, italic=False):
    run.text = text
    f = run.font
    f.name = FONT
    f.size = Pt(size)
    f.bold = bold
    f.italic = italic
    f.color.rgb = color


def add_textbox(slide, x, y, w, h, anchor=MSO_ANCHOR.TOP):
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = anchor
    return tb, tf


def add_bullet_char(p, char="•", indent=0.30):
    pPr = p._p.get_or_add_pPr()
    pPr.set("marL", str(int(Inches(indent))))
    pPr.set("indent", str(-int(Inches(indent))))
    buFont = etree.SubElement(pPr, qn("a:buFont"))
    buFont.set("typeface", "Arial")
    buChar = etree.SubElement(pPr, qn("a:buChar"))
    buChar.set("char", char)


def add_text(slide, x, y, w, h, text, *, size=20, bold=False, color=BLACK,
             align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP, line_spacing=1.0,
             space_after=0, italic=False):
    _, tf = add_textbox(slide, x, y, w, h, anchor)
    lines = text.split("\n")
    for i, line in enumerate(lines):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = align
        p.line_spacing = line_spacing
        p.space_after = Pt(space_after)
        r = p.add_run()
        set_run(r, line, size, bold, color, italic)
    return tf


def add_rich(slide, x, y, w, h, paras, *, anchor=MSO_ANCHOR.TOP):
    """paras: список словарей {runs:[(text, {size,bold,color})], align,
    line_spacing, space_after, space_before, bullet(bool), indent}."""
    _, tf = add_textbox(slide, x, y, w, h, anchor)
    for i, spec in enumerate(paras):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = spec.get("align", PP_ALIGN.LEFT)
        p.line_spacing = spec.get("line_spacing", 1.0)
        p.space_after = Pt(spec.get("space_after", 0))
        p.space_before = Pt(spec.get("space_before", 0))
        if spec.get("bullet"):
            add_bullet_char(p, spec.get("bullet_char", "•"), spec.get("indent", 0.30))
        for text, st in spec["runs"]:
            r = p.add_run()
            set_run(r, text, st.get("size", 20), st.get("bold", False),
                    st.get("color", BLACK), st.get("italic", False))
    return tf


def add_bullets(slide, x, y, w, h, items, *, size=20, gap=8, line_spacing=1.0,
                bold_prefix=False, color=BLACK):
    """items: строки или (жирный_префикс, остальной_текст)."""
    paras = []
    for it in items:
        if isinstance(it, tuple):
            runs = [(it[0], {"size": size, "bold": True, "color": color}),
                    (it[1], {"size": size, "bold": False, "color": color})]
        else:
            runs = [(it, {"size": size, "bold": bold_prefix, "color": color})]
        paras.append({"runs": runs, "bullet": True, "space_after": gap,
                      "line_spacing": line_spacing})
    return add_rich(slide, x, y, w, h, paras)


def add_box(slide, x, y, w, h, *, fill=WHITE, line=BLACK, lw=1.75, radius=None):
    """Прямоугольная плашка со строго прямыми углами (radius не применяется)."""
    shp = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE,
                                 Inches(x), Inches(y), Inches(w), Inches(h))
    if fill is None:
        shp.fill.background()
    else:
        shp.fill.solid()
        shp.fill.fore_color.rgb = fill
    if line is None:
        shp.line.fill.background()
    else:
        shp.line.color.rgb = line
        shp.line.width = Pt(lw)
    shp.shadow.inherit = False
    return shp


def add_hline(slide, x1, y1, x2, y2, *, lw=1.5, color=BLACK):
    c = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT,
                                   Inches(x1), Inches(y1), Inches(x2), Inches(y2))
    c.line.color.rgb = color
    c.line.width = Pt(lw)
    return c


def header(slide, section: str, title: str):
    add_text(slide, ML, 0.30, CW, 0.28, section, size=15, bold=True, color=BLACK)
    add_text(slide, ML, 0.57, CW, 0.68, title, size=32, bold=True, color=BLACK,
             line_spacing=0.95)
    add_hline(slide, ML, 1.33, SW - MR, 1.33, lw=2.5, color=BLACK)


def footer(slide, page: int):
    add_hline(slide, ML, 7.07, SW - MR, 7.07, lw=0.75, color=GRAY_LINE)
    add_text(slide, ML, 7.12, 9.5, 0.26,
             "Система мониторинга сетевой доступности веб-приложения · Курсовая работа",
             size=12, color=GRAY_DARK)
    add_text(slide, SW - MR - 1.8, 7.12, 1.8, 0.26, f"{page} / {TOTAL_SLIDES}",
             size=12, bold=True, color=BLACK, align=PP_ALIGN.RIGHT)


def new_slide(prs):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    bg = slide.background.fill
    bg.solid()
    bg.fore_color.rgb = WHITE
    return slide


def add_notes(slide, text: str):
    slide.notes_slide.notes_text_frame.text = text


def add_picture_bytes(slide, png: bytes, x, y, w, h, *, frame=True, frame_lw=1.25):
    pic = slide.shapes.add_picture(io.BytesIO(png), Inches(x), Inches(y),
                                   Inches(w), Inches(h))
    if frame:
        pic.line.color.rgb = BLACK
        pic.line.width = Pt(frame_lw)
    return pic


def add_generated_figure(slide, png: bytes, x, y, w, h, *, frame_lw=1.1):
    return add_picture_bytes(slide, png, x, y, w, h, frame=True, frame_lw=frame_lw)


def load_cropped(path: Path, crop=None):
    im = Image.open(path)
    if crop:
        im = im.crop(crop)
    if im.mode in ("RGBA", "LA", "P") or "transparency" in im.info:
        rgba = im.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        im = Image.alpha_composite(bg, rgba)
    # строго серый скриншот (L): R=G=B для каждого пикселя
    im = im.convert("L")
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue(), im.size


def add_shot_fit(slide, path: Path, crop, bx, by, bw, bh, *, align="center"):
    """Вставка подлинного скриншота с обрезкой белых полей в памяти,
    с сохранением пропорций и тонкой чёрной рамкой."""
    png, (iw, ih) = load_cropped(path, crop)
    scale = min(bw / iw, bh / ih)
    w, h = iw * scale, ih * scale
    x = bx + (bw - w) / 2.0
    y = by + (bh - h) / 2.0
    add_picture_bytes(slide, png, x, y, w, h, frame=True, frame_lw=1.25)
    return x, y, w, h


def _ln_element(tag: str, width_pt: float, color: str = "000000"):
    ln = etree.Element(qn(tag))
    ln.set("w", str(int(width_pt * 12700)))
    ln.set("cap", "flat")
    ln.set("cmpd", "sng")
    ln.set("algn", "ctr")
    sf = etree.SubElement(ln, qn("a:solidFill"))
    c = etree.SubElement(sf, qn("a:srgbClr"))
    c.set("val", color)
    pd = etree.SubElement(ln, qn("a:prstDash"))
    pd.set("val", "solid")
    return ln


def set_cell_border(cell, width_pt=1.25, color="000000"):
    tcPr = cell._tc.get_or_add_tcPr()
    tags = ("a:lnL", "a:lnR", "a:lnT", "a:lnB")
    for tag in tags:
        for el in tcPr.findall(qn(tag)):
            tcPr.remove(el)
    for idx, tag in enumerate(tags):
        tcPr.insert(idx, _ln_element(tag, width_pt, color))


def add_table(slide, x, y, col_widths, rows, row_heights, *, body_size=16,
              header_size=16, header=True, first_col_bold=False,
              col_aligns=None, header_aligns=None, line_pt=1.25,
              header_fill=BLACK, header_color=WHITE):
    nrows, ncols = len(rows), len(rows[0])
    total_w = sum(col_widths)
    total_h = sum(row_heights)
    gf = slide.shapes.add_table(nrows, ncols, Inches(x), Inches(y),
                                Inches(total_w), Inches(total_h))
    table = gf.table
    table.first_row = False
    table.horz_banding = False
    table.vert_banding = False
    table.last_row = False
    table.first_col = False
    table.last_col = False
    for i, cw in enumerate(col_widths):
        table.columns[i].width = Inches(cw)
    for j, rh in enumerate(row_heights):
        table.rows[j].height = Inches(rh)
    is_head = [header and j == 0 for j in range(nrows)]
    for ri, row in enumerate(rows):
        for ci, val in enumerate(row):
            cell = table.cell(ri, ci)
            cell.margin_left = Inches(0.07)
            cell.margin_right = Inches(0.05)
            cell.margin_top = Inches(0.025)
            cell.margin_bottom = Inches(0.025)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.fill.solid()
            if is_head[ri]:
                cell.fill.fore_color.rgb = header_fill
            else:
                body_idx = ri - (1 if header else 0)
                cell.fill.fore_color.rgb = WHITE if body_idx % 2 == 0 else GRAY_FILL
            set_cell_border(cell, line_pt, "000000")
            tf = cell.text_frame
            tf.word_wrap = True
            p = tf.paragraphs[0]
            if is_head[ri]:
                al = (header_aligns or col_aligns or [PP_ALIGN.LEFT] * ncols)[ci]
            else:
                al = (col_aligns or [PP_ALIGN.LEFT] * ncols)[ci]
            p.alignment = al
            p.line_spacing = 0.95
            r = p.add_run()
            set_run(r, str(val),
                    header_size if is_head[ri] else body_size,
                    bold=is_head[ri] or (first_col_bold and ci == 0),
                    color=header_color if is_head[ri] else BLACK)
    return gf


# --------------------------------------------------------------------------
# Текст заметок докладчика (без слова «пароль»)
# --------------------------------------------------------------------------
NOTES = [
    # 1
    "Уважаемые члены комиссии! Тема курсовой работы — «Разработка системы мониторинга сетевой доступности веб-приложения». Выполнил студент группы БПА23-01 Захаров И.В., руководитель — Ярум А.И. Работа посвящена созданию лёгкого локального инструмента, который сам проверяет доступность веб-приложений по расписанию и показывает измеримую картину.",
    # 2
    "Веб-приложения стали основным каналом взаимодействия с пользователями, поэтому простой даже в несколько минут заметен. Доступность 99,9 % допускает не более 43 минут 12 секунд простоя за 30 суток, а 99,99 % — не более 4 минут 19,2 секунды. Ручные проверки нерегулярны и не оставляют истории, а готовые платформы вроде Zabbix, Prometheus, Nagios, Uptime Kuma или UptimeRobot требуют инфраструктуры либо передают данные в облако. Отсюда потребность в локальном инструменте с проверками DNS, ICMP, TCP и HTTP(S), порогами, историей, веб-интерфейсом, API и ролями.",
    # 3
    "Цель работы — разработать компактную локальную систему мониторинга сетевой доступности веб-приложения: проверки по расписанию, история, инциденты, показатели и уведомления. Объект исследования — процесс мониторинга доступности веб-приложений, предмет — методы сетевых проверок и расчёта показателей. Для достижения цели последовательно решены пять задач: анализ предметной области и аналогов, проектирование, реализация на стандартной библиотеке Python, тестирование с измерениями и оценка соответствия требованиям.",
    # 4
    "Требования сведены в реестр из 92 позиций: 58 функциональных, 24 нефункциональных и 10 требований к документации; в матрице трассируемости нет пустых ячеек. Ключевые ограничения: не менее 50 целей с интервалом 30 секунд, интервал от 5 секунд, таймаут 5 секунд, обнаружение отказа быстрее N умножить на интервал плюс таймаут, память не более 150 МБ и загрузка не более 5 % ядра. Стек выбран под эти ограничения: Python 3.10+ только со стандартной библиотекой, SQLite в режиме WAL, http.server, unittest и упаковка PyInstaller в единый Monitor.exe.",
    # 5
    "Архитектура слоистая, с фасадом MonitorService: он является единственной точкой входа для командной строки, веб-части и тестов. Планировщик Scheduler ведёт расписание и пул из десяти рабочих потоков, Detector реализует автомат состояний и пороги N и M, Aggregator считает доступность, p95 и часовые сводки, Notifier отвечает за журнал, webhook и SMTP. Проверки DNS, ICMP, TCP и HTTP(S) идут по порядку; результаты через очередь попадают к единственному писателю Storage, который сохраняет их в SQLite WAL. Веб-часть и командная строка не обращаются к базе напрямую, а демо-стенд работает на локальных портах 8081 и 8082.",
    # 6
    "Прогон выполняет включённые проверки от нижнего уровня к верхнему: DNS разрешает имя, ICMP проверяет достижимость узла, TCP — приём соединений портом, HTTP(S) — код ответа, содержимое и TLS. Прогон успешен только тогда, когда успешны все проверки; причина отказа определяется по первой неуспешной. Состояние цели описывается автоматом из трёх состояний: UNKNOWN, UP и DOWN. Переход в DOWN и открытие инцидента происходят после N = 3 неудач подряд, возврат в UP и закрытие — после M = 2 успехов подряд; смена исхода сбрасывает противоположный счётчик, а счётчики хранятся в базе.",
    # 7
    "Пороги N и M — главный механизм защиты от ложных срабатываний: одиночный таймаут или краткий сбой не открывает инцидент. При N = 3 отказом подряд открывается ровно один инцидент, цель переходит в DOWN, а в базу в той же транзакции пишется событие incident_opened. После M = 2 успехов подряд инцидент закрывается, цель возвращается в UP и фиксируется событие incident_closed. Notifier отправляет уведомления через webhook и SMTP с повторами; ошибка доставки не влияет на расписание, а при остановке монитора открытый инцидент сохраняется.",
    # 8
    "Данные хранятся в одном файле SQLite в режиме WAL: 10 таблиц и 13 индексов, запись ведёт один поток-писатель, чтение идёт отдельными соединениями. Сырые прогоны и результаты проверок хранятся 30 суток, а часовые сводки — постоянно и строятся до очистки. Доступность считается как A = S / T, умноженное на 100 %, где S — успешные прогоны, T — выполненные; p95 — методом ближайшего ранга. По фактическому измерению один прогон с четырьмя проверками занимает около 1076 байт, поэтому прогноз на 50 целей за 30 суток уточнён до 4,65 ГБ, а с запасом на WAL и свободные страницы — 4,7–5 ГБ. Резервная копия создаётся онлайн средствами sqlite3 или после контрольной точки WAL.",
    # 9
    "Интерфейс русскоязычный: HTML-оболочки и статика на HTML, CSS и JavaScript, графики строятся в SVG, данные загружаются через REST API. На странице входа используются сессия с cookie HttpOnly и SameSite=Strict и CSRF-токен; роли admin и viewer разграничивают управление и только просмотр. Сводка показывает все цели, их состояние, время последней проверки и время ответа. На снимке — четыре цели во время длительного измерения: три внешних сайта и демо-стенд.",
    # 10
    "Карточка цели показывает параметры и состояние, действия администратора и экспорт CSV. Ниже расположены карточки доступности за 24 часа, 7 и 30 суток с числом успешных прогонов, средним, минимумом, максимумом и 95-м перцентилем, а также SVG-график времени ответа. На снимке цели «Интернет: ya.ru» доступность равна 100,00 % на всех трёх периодах; на той же странице выводятся последние прогоны и история инцидентов.",
    # 11
    "Здесь показан полный цикл инцидента на демо-стенде: после перевода стенда в режим ошибки HTTP 503 три прогона подряд завершились неуспешно, и в 14:28:48 открылся инцидент № 1, а цель перешла в состояние «Недоступна». В таблице последних прогонов видны четыре неуспешных попытки с причиной «HTTP(S): ошибка HTTP» при успешной TCP-проверке. После возврата стенда в норму два успешных прогона закрыли инцидент в 14:29:28, длительность составила 40 секунд; в журнале инцидент сохраняется закрытым.",
    # 12
    "Журнал инцидентов поддерживает фильтры по цели, состоянию и периоду и показывает длительность и причину закрытых инцидентов. Страница пользователей доступна только администратору: создание учётной записи, смена учётных данных и удаление. В целях безопасности применяются PBKDF2-HMAC-SHA256 с 200 000 итераций и солью 16 байт, ограничение пяти неудачных попыток входа за 300 секунд, сессии и CSRF-токены, CSP default-src 'self', защита от XSS и SQL-инъекций; сервер слушает только 127.0.0.1.",
    # 13
    "Тестирование многоуровневое: 133 модульных теста ядра, 84 теста веб-части, 49 тестов демонстрационного стенда и 20 системных сценариев S-01–S-20 — всего 286 тестов, все пройдены офлайн. Системные сценарии в таблице из восьми граф покрывают доступность, отказы 503, таймаут, отказ соединения и ошибку DNS, пороги N и M, перезапуск, вход, CSRF, XSS, SQL-инъекции, CSV, обслуживание базы, webhook, 50 целей и остановку. В ходе измерений выявлен дефект Д-01: график за 30 суток отвечал 1,28–1,42 секунды при пороге 1 секунда; после перехода к однопроходной агрегации chart_series он укладывается в 165–205 мс, p95 205,4 мс, требование NFR-06 выполнено. Замечание Д-02 — уточнение оценки объёма до 4,65 ГБ, а не дефект кода.",
    # 14
    "Семь измерений подтвердили выполнение числовых требований. Нагрузка: 50 целей с интервалом 30 секунд за 599 секунд из 600 дали 1000 из 1000 прогонов, без пропусков и наложений. Обнаружение и восстановление: 20 попыток из 20, открытие инцидента 2,94–3,08 секунды при среднем 2,987 и p95 3,069, закрытие 1,96–2,09 секунды, порог 3,5 секунды соблюдён. Джиттер: 25 из 25 прогонов, среднее отклонение 54,2 мс, p95 98,3 мс. При пяти целях память составила в среднем 30,77 МБ при пороге 150 МБ, загрузка ядра 0,292 % при пороге 5 %. Запуск и остановка занимают доли секунды, запись идёт со скоростью 786,54 прогона в секунду, а отклик API после исправления Д-01 — 34,9 мс для истории и 205,4 мс для графика за 30 суток.",
    # 15
    "Длительное измерение планировалось на 12 часов, но из-за перезапуска сервера монитор фактически проработал 9 часов 51 минуту 47 секунд: интервал 08:08:03–17:59:50 UTC 17 декабря, прогоны до 17:59:53, недовыполнено 2 часа 08 минут 10 секунд. Данные WAL сохранились, integrity_check = ok, открытый интервал закрыт по последнему heartbeat. Общая доступность — 99,76 %: ya.ru — 100,00 %, habr.com — 99,16 %, rbc.ru — 99,41 %, демо-стенд — 100,00 %. Все 17 отказов — таймауты 5 секунд по TCP и HTTP, DNS-проверки успешны все, максимальная серия отказов равна 2, поэтому порог N = 3 не достигнут и инцидентов 0. Крупные счётчики округлены вниз до сотен, проценты и миллисекунды точные; измерение короче 12 часов и не захватило открытый инцидент, который проверен в сквозном прогоне и системных тестах.",
    # 16
    "Цель работы достигнута, все задачи выполнены: 92 требования подтверждены проектом, реализацией и проверками, 286 автотестов пройдены, семь измерений и длительное измерение подтверждают работоспособность системы. Система написана на стандартной библиотеке Python, работает локально, а единый Monitor.exe размером 10,46 МБ и архив 10,99 МБ позволяют запустить её на другом компьютере без Python. Ограничения и направления развития зафиксированы открыто: повторное измерение 12–24 часа, несколько точек наблюдения, новые каналы уведомлений и LAN-доступ с TLS. Спасибо за внимание, готов ответить на вопросы.",
]


# --------------------------------------------------------------------------
# Слайды
# --------------------------------------------------------------------------
def slide_title(prs):
    s = new_slide(prs)
    # Верхняя линейка
    add_hline(s, ML, 0.42, SW - MR, 0.42, lw=3.0, color=BLACK)
    inst = META["institution"].replace("М.Ф. Решетнева", "М.Ф.\u00A0Решетнева")
    add_text(s, ML, 0.62, CW, 0.95, inst, size=19, bold=True,
             align=PP_ALIGN.CENTER, line_spacing=1.02)
    add_text(s, ML, 1.58, CW, 0.36,
             f'{META["faculty"]} · {META["department"]}',
             size=17, bold=False, align=PP_ALIGN.CENTER)
    add_hline(s, ML, 2.08, SW - MR, 2.08, lw=1.5, color=BLACK)

    # Тип работы и дисциплина
    add_box(s, ML, 2.36, 3.15, 0.56, fill=GRAY_FILL, lw=2.0)
    add_text(s, ML, 2.36, 3.15, 0.56, "КУРСОВАЯ РАБОТА", size=20, bold=True,
             align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
    add_text(s, 3.95, 2.36, 8.80, 0.56,
             f'по дисциплине «{META["discipline"]}»', size=20,
             anchor=MSO_ANCHOR.MIDDLE)

    # Тема
    add_text(s, ML, 3.12, CW, 1.72, META["title"], size=42, bold=True,
             align=PP_ALIGN.LEFT, line_spacing=0.98, anchor=MSO_ANCHOR.MIDDLE)
    add_hline(s, ML, 5.12, SW - MR, 5.12, lw=2.5, color=BLACK)

    # Исполнитель и руководитель
    left_paras = [
        {"runs": [("Выполнил: ", {"size": 20, "bold": True}),
                  (f'студент группы {META["course_group"]} {META["student"]}',
                   {"size": 20, "bold": False})], "space_after": 5},
        {"runs": [(f'Зачётная книжка: {META["record_book"]}',
                   {"size": 20, "bold": False})], "space_after": 5},
        {"runs": [("Руководитель: ", {"size": 20, "bold": True}),
                  (META["supervisor"], {"size": 20, "bold": False})]},
    ]
    add_rich(s, ML, 5.38, 8.20, 1.30, left_paras)
    add_text(s, SW - MR - 4.0, 6.08, 4.0, 0.45,
             f'{META["city"]} — {META["year"]}', size=20, bold=True,
             align=PP_ALIGN.RIGHT)
    add_hline(s, ML, 6.82, SW - MR, 6.82, lw=3.0, color=BLACK)
    add_notes(s, NOTES[0])


def slide_problem(prs):
    s = new_slide(prs)
    header(s, "01 · ПРОБЛЕМА И ЦЕЛЬ", "Проблема: доступность нужно измерять")
    lx, lw_ = ML, 6.20
    # Блок 1
    add_text(s, lx, 1.50, lw_, 0.38, "Цена простоя", size=24, bold=True)
    add_text(s, lx, 1.95, lw_, 0.50, "99,9 % → 43 мин 12 с", size=28, bold=True)
    add_text(s, lx, 2.45, lw_, 0.50, "99,99 % → 4 мин 19,2 с", size=28, bold=True)
    add_text(s, lx, 2.95, lw_, 0.30, "допустимый простой за 30 суток", size=18, color=GRAY_DARK)
    add_hline(s, lx, 3.34, lx + lw_, 3.34, lw=1.25, color=BLACK)
    # Блок 2
    add_text(s, lx, 3.48, lw_, 0.38, "Ручные проверки и логи", size=24, bold=True)
    add_text(s, lx, 3.92, lw_, 1.10,
             "Эпизодичны и не оставляют истории. Логи сервера не видят сбои DNS, сети и TLS — момент и уровень отказа неизвестны.",
             size=21, line_spacing=1.05)
    add_hline(s, lx, 5.12, lx + lw_, 5.12, lw=1.25, color=BLACK)
    # Блок 3
    add_text(s, lx, 5.26, lw_, 0.38, "Готовые платформы", size=24, bold=True)
    add_text(s, lx, 5.70, lw_, 1.12,
             "Zabbix, Prometheus, Nagios, Uptime Kuma, UptimeRobot: мощно, но нужны СУБД, Docker или Node.js — либо данные уходят в облако.",
             size=21, line_spacing=1.05)

    # Правая карточка
    rx, rw = 6.98, 5.80
    add_box(s, rx, 1.50, rw, 5.35, fill=WHITE, lw=2.5)
    add_text(s, rx + 0.20, 1.68, rw - 0.40, 0.42, "Что нужно небольшой организации",
             size=23, bold=True, align=PP_ALIGN.CENTER)
    add_hline(s, rx + 0.35, 2.22, rx + rw - 0.35, 2.22, lw=1.25, color=BLACK)
    add_bullets(s, rx + 0.30, 2.40, rw - 0.55, 3.20, [
        "локальный инструмент без внешних библиотек",
        "проверки DNS, ICMP, TCP, HTTP(S)",
        "пороги N / M и история прогонов",
        "показатели доступности и графики",
        "веб-интерфейс, API, роли, уведомления",
    ], size=21, gap=14, line_spacing=1.0)
    add_hline(s, rx + 0.35, 5.82, rx + rw - 0.35, 5.82, lw=1.25, color=BLACK)
    add_text(s, rx + 0.20, 5.98, rw - 0.40, 0.70,
             "Один компьютер · один файл SQLite · только 127.0.0.1",
             size=20, bold=True, align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
    footer(s, 2)
    add_notes(s, NOTES[1])


def slide_goal(prs):
    s = new_slide(prs)
    header(s, "01 · ПРОБЛЕМА И ЦЕЛЬ", "Цель и задачи работы")
    # Цель
    add_box(s, ML, 1.50, CW, 1.50, fill=GRAY_FILL, lw=2.5)
    add_text(s, ML + 0.22, 1.58, CW - 0.44, 0.26, "ЦЕЛЬ", size=15, bold=True)
    add_text(s, ML + 0.22, 1.86, CW - 0.44, 1.04,
             "Разработать компактную локальную систему мониторинга доступности веб-приложения: проверки, история, инциденты, показатели, уведомления.",
             size=21.5, bold=True, line_spacing=0.98)
    # Объект и предмет
    add_text(s, ML, 3.10, CW, 0.36,
             "Объект — процесс мониторинга доступности веб-приложений  ·  Предмет — методы проверок и показателей",
             size=18.5, color=GRAY_DARK)
    # 5 задач
    tasks = [
        ("1", "Анализ", "Предметная область, 5 аналогов, 92 требования"),
        ("2", "Проект", "Архитектура, модель данных, API, интерфейс, безопасность"),
        ("3", "Реализация", "Python stdlib, SQLite WAL, 4 проверки, веб и стенд"),
        ("4", "Тесты", "286 автотестов, 7 измерений, длительное измерение"),
        ("5", "Оценка", "Соответствие требованиям, ограничения, развитие"),
    ]
    gap = 0.16
    cw = (CW - 4 * gap) / 5.0
    for i, (num, head, body) in enumerate(tasks):
        x = ML + i * (cw + gap)
        add_box(s, x, 3.60, cw, 3.22, fill=WHITE, lw=2.0)
        add_text(s, x + 0.12, 3.70, cw - 0.24, 0.62, num, size=42, bold=True,
                 align=PP_ALIGN.LEFT)
        add_text(s, x + 0.12, 4.42, cw - 0.24, 0.38, head, size=21.5, bold=True)
        add_hline(s, x + 0.12, 4.86, x + cw - 0.12, 4.86, lw=1.0, color=GRAY_LINE)
        add_text(s, x + 0.12, 4.98, cw - 0.24, 1.72, body, size=19.5, line_spacing=1.0)
    footer(s, 3)
    add_notes(s, NOTES[2])


def slide_requirements(prs):
    s = new_slide(prs)
    header(s, "01 · ТРЕБОВАНИЯ И СТЕК", "Требования и выбор средств")
    lx, lw_ = ML, 6.20
    # KPI 58 / 24 / 10
    gap = 0.14
    kw = (lw_ - 2 * gap) / 3.0
    for i, (num, lab) in enumerate([("58", "FR · функции"), ("24", "NFR · ограничения"), ("10", "DOC · документы")]):
        x = lx + i * (kw + gap)
        add_box(s, x, 1.50, kw, 1.30, fill=WHITE, lw=2.2)
        add_text(s, x + 0.05, 1.55, kw - 0.10, 0.62, num, size=38, bold=True,
                 align=PP_ALIGN.CENTER)
        add_text(s, x + 0.03, 2.20, kw - 0.06, 0.34, lab, size=16, bold=True,
                 align=PP_ALIGN.CENTER)
    add_text(s, lx, 2.92, lw_, 0.30,
             "92 требования · матрица трассируемости без пустых ячеек",
             size=16.5, bold=True)
    add_text(s, lx, 3.32, lw_, 0.38, "Ключевые ограничения", size=22, bold=True)
    add_bullets(s, lx, 3.76, lw_, 2.95, [
        "≥ 50 целей, интервал 30 с (от 5 с), таймаут 5 с",
        "Обнаружение < N·I + T: < 95 с при N = 3",
        "Память ≤ 150 МБ, CPU ≤ 5 % ядра (5 целей, 30 с)",
        "Только 127.0.0.1; PBKDF2 ≥ 200 000; сессии, CSRF",
        "Сырые данные 30 суток + сводки; SQLite WAL",
    ], size=19.5, gap=8, line_spacing=1.0)

    rx, rw = 6.98, 5.80
    add_text(s, rx, 1.50, rw, 0.38, "Выбранный стек", size=23, bold=True)
    stack = [
        ("Python 3.10+", "только стандартная библиотека"),
        ("SQLite + WAL", "один файл, один писатель, чтение без блокировок"),
        ("http.server + HTML/CSS/JS", "SVG-графики, REST API из 20 методов"),
        ("ctypes IcmpSendEcho · unittest", "тесты офлайн; ping.exe — запасной вариант"),
        ("PyInstaller 6.22.3", "Monitor.exe 10,46 МБ · архив 10,99 МБ"),
    ]
    y = 1.96
    for head, sub in stack:
        add_box(s, rx, y, rw, 0.86, fill=WHITE, lw=2.0)
        add_text(s, rx + 0.16, y + 0.08, rw - 0.32, 0.36, head, size=21, bold=True)
        add_text(s, rx + 0.16, y + 0.46, rw - 0.32, 0.30, sub, size=17.5, color=GRAY_DARK)
        y += 0.96
    footer(s, 4)
    add_notes(s, NOTES[3])


def slide_architecture(prs):
    s = new_slide(prs)
    header(s, "02 · ПРОЕКТИРОВАНИЕ", "Архитектура системы")
    fig_w, fig_h = 12.23, 5.05
    add_generated_figure(s, make_arch_figure(), ML, 1.46, fig_w, fig_h, frame_lw=1.1)
    add_text(s, ML, 6.64, CW, 0.34,
             "MonitorService — единая точка входа · один писатель БД, чтение через WAL · веб и CLI не обращаются к БД напрямую",
             size=16, color=GRAY_DARK)
    footer(s, 5)
    add_notes(s, NOTES[4])


def slide_probes(prs):
    s = new_slide(prs)
    header(s, "02 · ПРОЕКТИРОВАНИЕ", "Проверки и состояния цели")
    # Таблица проверок слева
    rows = [
        ["Проверка", "Что проверяет", "Типовые ошибки"],
        ["DNS", "имя хоста → IP-адрес", "dns_error"],
        ["ICMP", "эхо-запрос: время, потери", "timeout, error"],
        ["TCP", "соединение с портом", "refused, timeout"],
        ["HTTP(S)", "GET, код 200–399, подстрока, TLS", "http_error, content_mismatch, timeout"],
    ]
    add_table(s, ML, 1.50, [1.30, 2.62, 1.98], rows,
              [0.50, 0.80, 0.80, 0.80, 0.94], body_size=16.5, header_size=17,
              first_col_bold=True)
    add_text(s, ML, 5.44, 5.90, 0.32,
             "Прогон успешен, только если успешны все проверки.",
             size=17.5, bold=True)
    add_text(s, ML, 5.82, 5.90, 0.32,
             "Порядок: DNS → ICMP → TCP → HTTP(S).",
             size=17.5)
    add_text(s, ML, 6.20, 5.90, 0.68,
             "Итог проверки: success · timeout · refused · dns_error · http_error · content_mismatch · error",
             size=16.5, color=GRAY_DARK, line_spacing=1.0)
    # Схема автомата справа
    add_generated_figure(s, make_states_figure(), 6.65, 1.50, 6.13, 4.55, frame_lw=1.1)
    add_text(s, 6.65, 6.14, 6.13, 0.70,
             "Состояние и счётчики хранятся в БД; не более одного открытого инцидента на цель.",
             size=17, bold=True, line_spacing=1.0)
    footer(s, 6)
    add_notes(s, NOTES[5])


def slide_incidents_logic(prs):
    s = new_slide(prs)
    header(s, "02 · ПРОЕКТИРОВАНИЕ", "Инциденты и уведомления")
    add_generated_figure(s, make_incident_figure(), ML, 1.48, 8.45, 4.95, frame_lw=1.1)
    add_text(s, ML, 6.52, 8.45, 0.34,
             "Обработка прогона: от результата проверки до открытия или закрытия инцидента",
             size=15.5, color=GRAY_DARK)
    rx, rw = 9.18, 3.60
    cards = [
        ("N = 3", "отказа подряд → инцидент открыт, цель DOWN, событие incident_opened", 1.50, 1.58),
        ("M = 2", "успеха подряд → инцидент закрыт, цель UP, событие incident_closed", 3.22, 1.58),
        ("Уведомления", "webhook и SMTP с повторами; ошибка доставки не влияет на расписание", 4.94, 1.91),
    ]
    for head, body, y, h in cards:
        add_box(s, rx, y, rw, h, fill=WHITE, lw=2.2)
        add_text(s, rx + 0.16, y + 0.10, rw - 0.32, 0.46, head, size=26, bold=True)
        add_text(s, rx + 0.16, y + 0.62, rw - 0.32, h - 0.72, body, size=17.5, line_spacing=0.98)
    footer(s, 7)
    add_notes(s, NOTES[6])


def slide_storage(prs):
    s = new_slide(prs)
    header(s, "02 · ПРОЕКТИРОВАНИЕ", "Хранение данных")
    add_generated_figure(s, make_data_figure(), ML, 1.48, 6.20, 4.60, frame_lw=1.1)
    add_text(s, ML, 6.18, 6.20, 0.34,
             "10 таблиц · 13 индексов · один писатель · чтение через WAL",
             size=17, bold=True)
    add_text(s, ML, 6.56, 6.20, 0.32,
             "Сырые данные — 30 суток, часовые сводки — постоянно",
             size=16.5, color=GRAY_DARK)

    rx, rw = 7.02, 5.76
    cards = [
        ("4,65 ГБ", "сырые данные за 30 суток: 50 целей × 4 проверки, 1076 байт/прогон; с запасом 4,7–5 ГБ", 1.50, 1.40, 25, 17.5),
        ("A = S / T × 100 %", "доступность; p95 — ближайший ранг: ceil(0,95·n)", 3.02, 1.00, 24, 17.5),
        ("30 суток", "сырые прогоны и проверки; часовые сводки хранятся постоянно", 4.14, 1.24, 25, 17),
        ("Резервная копия", "sqlite3 backup онлайн или после checkpoint WAL; integrity_check", 5.50, 1.35, 23, 17),
    ]
    for head, body, y, h, hs, bs in cards:
        add_box(s, rx, y, rw, h, fill=WHITE, lw=2.2)
        add_text(s, rx + 0.16, y + 0.07, rw - 0.32, 0.44, head, size=hs, bold=True)
        add_text(s, rx + 0.16, y + 0.54, rw - 0.32, h - 0.62, body, size=bs,
                 line_spacing=0.98)
    footer(s, 8)
    add_notes(s, NOTES[7])


def slide_interface_login_summary(prs):
    s = new_slide(prs)
    header(s, "03 · РЕАЛИЗАЦИЯ · ИНТЕРФЕЙС", "Интерфейс: вход и сводка")
    add_text(s, ML, 1.48, CW, 0.36,
             "Русскоязычный интерфейс: HTML/CSS/JS + SVG-графики, данные через REST API",
             size=20, bold=True)
    colw = (CW - 0.47) / 2.0
    lx, rx = ML, ML + colw + 0.47
    top, area_h = 1.98, 3.50
    # слева: вход (обрезка пустых полей вокруг карточки входа)
    add_shot_fit(s, SHOTS / "login.png", (290, 10, 1006, 460),
                 lx, top, colw, area_h)
    # справа: сводка (обрезка нижней пустой части, верхняя навигация целиком)
    add_shot_fit(s, SHOTS / "summary_live.png", (0, 0, 1296, 392),
                 rx, top, colw, area_h)
    add_text(s, lx, 5.58, colw, 0.38, "Страница входа", size=22, bold=True)
    add_text(s, rx, 5.58, colw, 0.38, "Сводка состояний", size=22, bold=True)
    add_text(s, lx, 6.04, colw, 0.82,
             "Вход по сессии: CSRF-токен, cookie HttpOnly и SameSite=Strict, роли admin и viewer.",
             size=18.5, line_spacing=1.0)
    add_text(s, rx, 6.04, colw, 0.82,
             "Четыре цели: состояние, время последней проверки и время ответа.",
             size=18.5, line_spacing=1.0)
    footer(s, 9)
    add_notes(s, NOTES[8])


def slide_target_card(prs):
    s = new_slide(prs)
    header(s, "03 · РЕАЛИЗАЦИЯ · ИНТЕРФЕЙС", "Карточка цели")
    colw = (CW - 0.47) / 2.0
    lx, rx = ML, ML + colw + 0.47
    top, area_h = 1.50, 3.77
    add_shot_fit(s, SHOTS / "target_ya_state.png", (62, 70, 1234, 692),
                 lx, top, colw, area_h)
    add_shot_fit(s, SHOTS / "target_ya_availability_chart.png", (62, 80, 1234, 842),
                 rx, top, colw, area_h)
    add_text(s, lx, 5.37, colw, 0.38, "Параметры и состояние цели", size=21, bold=True)
    add_text(s, rx, 5.37, colw, 0.38, "Доступность 100,00 % и SVG-график", size=21, bold=True)
    add_text(s, lx, 5.82, colw, 1.00,
             "Адрес, порты, виды проверок, интервал 30 с, таймаут 5 с, пороги 3 / 2; действия администратора и экспорт CSV.",
             size=18, line_spacing=1.0)
    add_text(s, rx, 5.82, colw, 1.00,
             "За 24 ч, 7 и 30 суток: среднее, минимум, максимум, p95; последние прогоны и история инцидентов.",
             size=18, line_spacing=1.0)
    footer(s, 10)
    add_notes(s, NOTES[9])


def slide_incident_ui(prs):
    s = new_slide(prs)
    header(s, "03 · РЕАЛИЗАЦИЯ · ИНТЕРФЕЙС", "Инцидент в интерфейсе")
    colw = (CW - 0.47) / 2.0
    lx, rx = ML, ML + colw + 0.47
    # слева: состояние цели при открытом инциденте (навигация целиком)
    add_shot_fit(s, SHOTS / "target_incident_status.png", (0, 0, 1281, 692),
                 lx, 1.50, colw, 3.47)
    add_text(s, lx, 5.06, colw, 0.38, "Открытый инцидент: состояние DOWN", size=21, bold=True)
    add_text(s, lx, 5.52, colw, 1.20,
             "Инцидент № 1, причина «HTTP(S): ошибка HTTP» — HTTP 503; четыре неуспешных прогона подряд.",
             size=18, line_spacing=1.0)
    # справа: таблица прогонов (без обрезанной сверху строки заголовка) и логика порогов
    add_shot_fit(s, SHOTS / "target_incident_runs.png", (75, 20, 1225, 452),
                 rx, 1.50, colw, 2.30)
    add_text(s, rx, 3.88, colw, 0.38, "Неуспешные прогоны", size=21, bold=True)
    add_box(s, rx, 4.42, colw, 2.25, fill=GRAY_FILL, lw=2.2)
    add_text(s, rx + 0.18, 4.52, colw - 0.36, 0.34, "Логика порогов", size=20, bold=True)
    add_bullets(s, rx + 0.18, 4.94, colw - 0.36, 1.65, [
        "14:28:48 — открыт после 3 отказов (N = 3)",
        "14:29:28 — закрыт после 2 успехов (M = 2)",
        "Длительность 40 с · при остановке инцидент сохраняется",
    ], size=17.5, gap=5, line_spacing=0.98)
    footer(s, 11)
    add_notes(s, NOTES[10])


def slide_incidents_users_ui(prs):
    s = new_slide(prs)
    header(s, "03 · РЕАЛИЗАЦИЯ · ИНТЕРФЕЙС", "Журнал инцидентов и пользователи")
    colw = (CW - 0.47) / 2.0
    lx, rx = ML, ML + colw + 0.47
    # слева: журнал инцидентов (навигация целиком)
    add_shot_fit(s, SHOTS / "incidents_all.png", (0, 0, 1296, 470),
                 lx, 1.50, colw, 2.31)
    add_text(s, lx, 3.88, colw, 0.38, "Журнал инцидентов", size=21, bold=True)
    add_box(s, lx, 4.42, colw, 2.42, fill=WHITE, lw=2.2)
    add_bullets(s, lx + 0.18, 4.56, colw - 0.36, 2.18, [
        "Роли: admin — управление, viewer — только просмотр",
        "PBKDF2-HMAC-SHA256: 200 000 итераций, соль 16 байт",
        "Вход: 5 неудач за 300 с; сессии и CSRF-токены",
        "CSP default-src 'self'; XSS и SQL-инъекции (S-11–S-13)",
    ], size=17.5, gap=5, line_spacing=0.98)
    # справа: пользователи (навигация целиком, без обрезанной снизу следующей карточки)
    add_shot_fit(s, SHOTS / "users.png", (0, 0, 1296, 628),
                 rx, 1.50, colw, 2.88)
    add_text(s, rx, 4.50, colw, 0.38, "Пользователи и роли", size=21, bold=True)
    add_text(s, rx, 4.94, colw, 1.30,
             "Создание учётной записи, смена учётных данных и удаление — только администратор. Сервер слушает только 127.0.0.1.",
             size=18, line_spacing=1.0)
    footer(s, 12)
    add_notes(s, NOTES[11])


def slide_testing(prs):
    s = new_slide(prs)
    header(s, "04 · ТЕСТИРОВАНИЕ И ОЦЕНКА", "Тестирование: 286 тестов")
    add_generated_figure(s, make_tests_chart(), ML, 1.48, 6.60, 3.45, frame_lw=1.1)
    add_text(s, ML, 4.98, 6.60, 0.34,
             "Распределение 286 автотестов по уровням — все пройдены",
             size=17.5, color=GRAY_DARK)
    rx, rw = 7.42, 5.36
    add_text(s, rx, 1.42, rw, 0.80, "286 / 286", size=52, bold=True)
    add_text(s, rx, 2.24, rw, 0.34,
             "тестов пройдено · 0 неуспешных · офлайн",
             size=18.5, bold=True)
    add_hline(s, rx, 2.72, rx + rw, 2.72, lw=1.5, color=BLACK)
    add_text(s, rx, 2.84, rw, 0.36,
             "20 системных сценариев S-01…S-20", size=21, bold=True)
    add_text(s, rx, 3.28, rw, 1.85,
             "Доступность и запись, отказы 503 / timeout / refused / dns_error, пороги N и M, перезапуск, вход и CSRF, XSS и SQL-инъекции, CSV, обслуживание БД, webhook, 50 целей, остановка. Таблица сценариев — 8 граф.",
             size=17.5, line_spacing=1.0)

    # Нижняя полоса: дефекты и замечания
    add_box(s, ML, 5.52, CW, 1.32, fill=GRAY_FILL, lw=2.5)
    add_text(s, ML + 0.20, 5.60, 3.0, 0.32, "Дефекты и замечания", size=20, bold=True)
    add_text(s, ML + 0.20, 5.96, 5.75, 0.82,
             "Д-01 — исправлен: график за 30 суток 1,28–1,42 с → 165–205 мс (p95 205,4 мс ≤ 1 с), NFR-06 выполнен.",
             size=17, line_spacing=0.98)
    add_text(s, 6.85, 5.96, 5.75, 0.82,
             "Д-02 — уточнение оценки объёма: 4,65 ГБ (4,7–5 ГБ с запасом), не дефект кода.",
             size=17, line_spacing=0.98)
    footer(s, 13)
    add_notes(s, NOTES[12])


def slide_measurements(prs):
    s = new_slide(prs)
    header(s, "04 · ТЕСТИРОВАНИЕ И ОЦЕНКА", "Измерения: требования выполнены")
    add_generated_figure(s, make_detection_chart(), ML, 1.48, 6.30, 3.65, frame_lw=1.1)
    add_text(s, ML, 5.20, 6.30, 0.70,
             "Открытие: 2,94–3,08 с (p95 3,069 с) · закрытие: 1,96–2,09 с · 20/20 попыток, порог 3,5 с",
             size=17, bold=True, line_spacing=0.98)
    add_text(s, ML, 6.00, 6.30, 0.86,
             "Джиттер: 25/25, среднее 54,2 мс, p95 98,3 мс · Память 30,77 МБ, CPU 0,292 % (5 целей) · Пуск 0,03–0,04 с, остановка 0,09–0,10 с.",
             size=16.5, color=GRAY_DARK, line_spacing=0.98)
    # Таблица справа
    rows = [
        ["Требование", "Факт", "Статус"],
        ["NFR-01 нагрузка", "1000 / 1000 прогонов за 599 с; 0 пропусков", "OK"],
        ["NFR-04 обнаружение", "открытие 2,987 с (p95 3,069); закрытие 2,015 с; 20/20", "OK"],
        ["FR-15 / 16 джиттер", "25/25; среднее 54,2 мс; p95 98,3 мс; наложений 0", "OK"],
        ["NFR-08 / 09 ресурсы", "память 30,77 МБ; CPU 0,292 % (5 целей, 30 с)", "OK"],
        ["NFR-07 пуск / стоп", "0,03–0,04 с / 0,09–0,10 с (порог 5 с)", "OK"],
        ["NFR-06 отклик API", "история p95 34,9 мс; график 30 сут p95 205,4 мс", "OK"],
        ["NFR-12 хранение", "786,54 прогонов/с; 3932,68 строк/с; integrity ok", "OK"],
    ]
    add_table(s, 7.10, 1.48, [1.58, 3.22, 0.88], rows,
              [0.46, 0.62, 0.62, 0.62, 0.62, 0.62, 0.62, 0.62],
              body_size=15.5, header_size=16, first_col_bold=True,
              col_aligns=[PP_ALIGN.LEFT, PP_ALIGN.LEFT, PP_ALIGN.CENTER],
              header_aligns=[PP_ALIGN.LEFT, PP_ALIGN.LEFT, PP_ALIGN.CENTER])
    add_text(s, 7.10, 6.38, 5.68, 0.50,
             "Все 7 измерений — «соответствует»; память и CPU измерены при 5 целях.",
             size=15.5, bold=True, line_spacing=0.98)
    footer(s, 14)
    add_notes(s, NOTES[13])


def slide_long_measurement(prs):
    s = new_slide(prs)
    header(s, "04 · ТЕСТИРОВАНИЕ И ОЦЕНКА", "Длительное измерение: 9 ч 51 мин")
    # Верхняя полоса KPI
    gap = 0.18
    kw = (CW - 2 * gap) / 3.0
    kpis = [
        ("12 ч → 9 ч 51 мин 47 с", "недобор 2 ч 08 мин 10 с"),
        ("99,76 %", "7100 прогонов · 17 таймаутов"),
        ("0 инцидентов", "DNS 1184/1184 · серия отказов ≤ 2"),
    ]
    for i, (big, small) in enumerate(kpis):
        x = ML + i * (kw + gap)
        add_box(s, x, 1.48, kw, 0.94, fill=WHITE, lw=2.2)
        add_text(s, x + 0.12, 1.54, kw - 0.24, 0.42, big, size=25, bold=True)
        add_text(s, x + 0.12, 1.99, kw - 0.24, 0.32, small, size=16, color=GRAY_DARK)
    # График слева
    add_generated_figure(s, make_long_chart(), ML, 2.58, 5.70, 3.90, frame_lw=1.1)
    add_text(s, ML, 6.54, 5.70, 0.38,
             "План 12 ч · факт 9 ч 51 мин 47 с · integrity_check = ok",
             size=15.5, color=GRAY_DARK)
    # Таблица справа
    rows = [
        ["Цель", "Прогонов", "Доступность", "p95", "Отказы"],
        ["ya.ru", "1100", "100,00 %", "382,31 мс", "0"],
        ["habr.com", "1100", "99,16 %", "607,18 мс", "10: http 4, tcp 6"],
        ["rbc.ru", "1100", "99,41 %", "433,13 мс", "7: http 3, tcp 4"],
        ["Демо-стенд", "3500", "100,00 %", "32,40 мс", "0"],
    ]
    add_table(s, 6.55, 2.58, [1.30, 1.03, 1.26, 1.00, 1.64], rows,
              [0.48, 0.56, 0.60, 0.58, 0.54], body_size=15, header_size=14.5,
              first_col_bold=True,
              col_aligns=[PP_ALIGN.LEFT, PP_ALIGN.CENTER, PP_ALIGN.CENTER,
                          PP_ALIGN.CENTER, PP_ALIGN.LEFT],
              header_aligns=[PP_ALIGN.LEFT, PP_ALIGN.CENTER, PP_ALIGN.CENTER,
                             PP_ALIGN.CENTER, PP_ALIGN.LEFT])
    add_text(s, 6.55, 5.52, 6.23, 1.38,
             "Все 17 отказов — таймауты 5 с (TCP/HTTP); инцидентов 0; DNS 1184/1184 успешно. Счётчики прогонов округлены вниз до сотен; проценты и мс точные. Измерение короче 12 ч и не захватило открытый инцидент — он проверен в G3 и тестах S-02, S-03, S-05.",
             size=15.5, line_spacing=0.98)
    footer(s, 15)
    add_notes(s, NOTES[14])


def slide_conclusions(prs):
    s = new_slide(prs)
    header(s, "05 · ИТОГИ", "Итоги и выводы")
    lw_ = 7.90
    gap = 0.18
    cw = (lw_ - gap) / 2.0
    kpis = [
        ("92", "требования: 58 FR · 24 NFR · 10 DOC"),
        ("286 / 286", "автотестов OK · офлайн · 0 неуспешных"),
        ("7 + 1", "измерений + длительное: 99,76 %"),
        ("10,46 МБ", "Monitor.exe · архив 10,99 МБ · без Python"),
    ]
    pos = [(ML, 1.46), (ML + cw + gap, 1.46), (ML, 2.86), (ML + cw + gap, 2.86)]
    for (x, y), (big, lab) in zip(pos, kpis):
        add_box(s, x, y, cw, 1.30, fill=WHITE, lw=2.2)
        add_text(s, x + 0.14, y + 0.06, cw - 0.28, 0.56, big, size=34, bold=True)
        add_text(s, x + 0.14, y + 0.66, cw - 0.28, 0.56, lab, size=17, bold=True,
                 line_spacing=0.95)
    # Ограничения и развитие
    add_text(s, ML, 4.26, cw, 0.36, "Ограничения", size=21, bold=True)
    add_bullets(s, ML, 4.68, cw, 2.12, [
        "окно 9 ч 51 мин < 24 ч",
        "одна точка наблюдения",
        "внешние сайты зависят от сети",
        "только 127.0.0.1; EXE без подписи (x64)",
    ], size=17, gap=4, line_spacing=0.98)
    add_text(s, ML + cw + gap, 4.26, cw, 0.36, "Развитие", size=21, bold=True)
    add_bullets(s, ML + cw + gap, 4.68, cw, 2.12, [
        "измерение 12–24 ч",
        "несколько точек мониторинга",
        "новые каналы уведомлений",
        "LAN-доступ с TLS и аутентификацией",
        "экспорт метрик и отчёты",
    ], size=17, gap=3, line_spacing=0.98)
    # Правая панель «Спасибо за внимание»
    rx, rw = 8.72, SW - MR - 8.72  # 4.06
    add_box(s, rx, 1.50, rw, 5.35, fill=GRAY_FILL, lw=3.0)
    add_text(s, rx + 0.18, 2.35, rw - 0.36, 1.75, "Спасибо за внимание!",
             size=35, bold=True, align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE,
             line_spacing=0.98)
    add_text(s, rx + 0.18, 4.25, rw - 0.36, 0.62, "Вопросы?",
             size=30, bold=True, align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
    add_hline(s, rx + 0.85, 5.12, rx + rw - 0.85, 5.12, lw=2.0, color=BLACK)
    add_text(s, rx + 0.25, 5.30, rw - 0.50, 0.85,
             "Цель достигнута,\nзадачи выполнены", size=20, bold=True,
             align=PP_ALIGN.CENTER, line_spacing=1.0)
    footer(s, 16)
    add_notes(s, NOTES[15])


# --------------------------------------------------------------------------
# Сборка
# --------------------------------------------------------------------------
def build():
    prs = Presentation()
    prs.slide_width = Inches(SW)
    prs.slide_height = Inches(SH)
    prs.core_properties.title = META["title"]
    prs.core_properties.author = f'{META["student"]}, {META["course_group"]}'
    prs.core_properties.subject = "Курсовая работа по дисциплине «Компьютерные сети и телекоммуникации»"
    prs.core_properties.comments = "Монохромная презентация к защите; сборка tools/build_presentation.py"

    slide_title(prs)
    slide_problem(prs)
    slide_goal(prs)
    slide_requirements(prs)
    slide_architecture(prs)
    slide_probes(prs)
    slide_incidents_logic(prs)
    slide_storage(prs)
    slide_interface_login_summary(prs)
    slide_target_card(prs)
    slide_incident_ui(prs)
    slide_incidents_users_ui(prs)
    slide_testing(prs)
    slide_measurements(prs)
    slide_long_measurement(prs)
    slide_conclusions(prs)

    assert len(prs.slides) == TOTAL_SLIDES, len(prs.slides)
    OUT_PPTX.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(OUT_PPTX))
    print(f"OK: {OUT_PPTX.relative_to(ROOT)} ({OUT_PPTX.stat().st_size} bytes, {len(prs.slides)} slides)")


def neutralize_pdf_colors(pdf_path: Path) -> None:
    """Убрать субпиксельный/ICC-сдвиг каналов в PDF после экспорта PowerPoint.

    PowerPoint выгружает нейтральные заливки серыми операторами `g`/`G`;
    при цветоуправляемом рендере ICC-профиль может давать сдвиг каналов на
    1 единицу (например, 241,242,241). Замена серых операторов на равные
    RGB-операторы (`r r r rg` / `RG`) даёт строго R=G=B на рендере при
    полном сохранении содержимого, текста и числа страниц.
    """
    import re
    import shutil
    import tempfile

    import pymupdf

    pat_g = re.compile(rb"(?<![\w.])([\d.]+)\s+g\b")
    pat_G = re.compile(rb"(?<![\w.])([\d.]+)\s+G\b")

    src = pdf_path.resolve()
    fd, tmp_name = tempfile.mkstemp(suffix=".pdf", dir=str(src.parent))
    import os

    os.close(fd)
    tmp = Path(tmp_name)
    try:
        doc = pymupdf.open(str(src))
        for page in doc:
            cont = page.read_contents()
            if b" g" not in cont and b" G" not in cont:
                continue
            new = pat_g.sub(lambda m: m.group(1) + b" " + m.group(1) + b" " + m.group(1) + b" rg", cont)
            new = pat_G.sub(lambda m: m.group(1) + b" " + m.group(1) + b" " + m.group(1) + b" RG", new)
            doc.update_stream(page.get_contents()[0], new)
        doc.save(str(tmp), garbage=3, deflate=True)
        doc.close()
        shutil.move(str(tmp), str(src))
    finally:
        if tmp.exists():
            tmp.unlink()
    print(f"OK: {pdf_path} — цвета приведены к строго нейтральным (R=G=B)")


if __name__ == "__main__":
    import sys as _sys

    if len(_sys.argv) >= 2 and _sys.argv[1] == "--neutralize-pdf":
        _target = Path(_sys.argv[2]) if len(_sys.argv) > 2 else DOCS / "Презентация_защита.pdf"
        neutralize_pdf_colors(_target)
    else:
        build()
