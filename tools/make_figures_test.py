# -*- coding: utf-8 -*-
"""Рисунки к разделу 4 «Тестирование и оценка результатов» (matplotlib, Agg).

Читает JSON из docs\\test_results\\ и сохраняет PNG шириной ровно 1600 пикселей
в docs\\figures\\test_*.png. Запуск из корня проекта:
    python tools\\make_figures_test.py
"""
from __future__ import annotations

import json
import struct
import sys
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import Patch  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(errors="replace")

ROOT = Path(__file__).resolve().parents[1]
RESULTS_DIR = ROOT / "docs" / "test_results"
FIGURES_DIR = ROOT / "docs" / "figures"
WIDTH_PX = 1600
DPI = 100

plt.rcParams["font.family"] = "DejaVu Sans"
plt.rcParams["axes.unicode_minus"] = False
plt.rcParams["font.size"] = 13
plt.rcParams["axes.titlesize"] = 16.5
plt.rcParams["axes.labelsize"] = 14
plt.rcParams["legend.fontsize"] = 12
plt.rcParams["figure.titlesize"] = 20
plt.rcParams["text.color"] = "black"
plt.rcParams["axes.labelcolor"] = "black"
plt.rcParams["xtick.color"] = "black"
plt.rcParams["ytick.color"] = "black"
plt.rcParams["axes.edgecolor"] = "black"
plt.rcParams["axes.facecolor"] = "white"
plt.rcParams["figure.facecolor"] = "white"
plt.rcParams["savefig.facecolor"] = "white"
plt.rcParams["legend.frameon"] = True
plt.rcParams["legend.fancybox"] = False
plt.rcParams["legend.edgecolor"] = "black"
plt.rcParams["legend.facecolor"] = "white"
plt.rcParams["legend.framealpha"] = 1.0
plt.rcParams["hatch.color"] = "black"
plt.rcParams["hatch.linewidth"] = 1.2
plt.rcParams["lines.solid_capstyle"] = "butt"
plt.rcParams["lines.dash_capstyle"] = "butt"
plt.rcParams["lines.solid_joinstyle"] = "miter"
plt.rcParams["lines.dash_joinstyle"] = "miter"
plt.rcParams["patch.linewidth"] = 1.6

# Строго монохромная палитра: только чёрный, белый и нейтральные серые.
BLACK = "#000000"
WHITE = "#ffffff"
GRAY_LIGHT = "#f2f2f2"
GRAY_FILL = "#d9d9d9"
GRAY_MID = "#8c8c8c"
GRAY_DARK = "#404040"
GRID = "#bfbfbf"
INFO_BOX = {"boxstyle": "square,pad=0.35", "facecolor": "white",
            "edgecolor": "#000000", "linewidth": 1.0}


def load_json(name: str) -> dict[str, Any]:
    path = RESULTS_DIR / f"{name}.json"
    if not path.exists():
        raise FileNotFoundError(f"нет файла результатов измерений: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _to_grayscale(path: Path) -> None:
    """Строго серый PNG (режим L): R=G=B для каждого пикселя."""
    from PIL import Image

    im = Image.open(path)
    if im.mode in ("RGBA", "LA", "P"):
        rgba = im.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        im = Image.alpha_composite(bg, rgba)
    im = im.convert("L")
    im.save(path, format="PNG", optimize=True)


def save_figure(fig: plt.Figure, name: str) -> Path:
    FIGURES_DIR.mkdir(parents=True, exist_ok=True)
    path = FIGURES_DIR / f"{name}.png"
    fig.savefig(path, dpi=DPI, facecolor="white")
    plt.close(fig)
    _to_grayscale(path)
    with open(path, "rb") as handle:
        header = handle.read(24)
    width, height = struct.unpack(">II", header[16:24])
    if width != WIDTH_PX:
        raise RuntimeError(f"{path.name}: ширина {width} px, ожидалось {WIDTH_PX} px")
    print(f"  {path.name}: {width}x{height} px")
    return path


def style_axes(ax: plt.Axes) -> None:
    ax.grid(True, axis="y", color=GRID, linewidth=1.0, linestyle="--", alpha=1.0)
    ax.set_axisbelow(True)
    for spine in ("top", "right"):
        ax.spines[spine].set_visible(False)
    for spine in ("left", "bottom"):
        ax.spines[spine].set_color(BLACK)
        ax.spines[spine].set_linewidth(1.4)


def _fmt_ru(value: float, digits: int = 1) -> str:
    return f"{value:.{digits}f}".replace(".", ",")


# ---------------------------------------------------------------------------
# 1. Нагрузка: 50 целей, интервал 30 с, 10 минут
# ---------------------------------------------------------------------------
def fig_measure_load() -> None:
    data = load_json("measure_load")
    raw = data["raw"]
    params = data["parameters"]
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(16.0, 8.6), dpi=DPI, constrained_layout=True)
    fig.suptitle(
        f"Нагрузка: {params['targets']} целей с интервалом {params['interval_s']:.0f} с "
        f"за 10 минут (NFR-01)",
        fontweight="bold",
    )

    planned = int(params["planned_total"])
    executed = int(raw["executed_total"])
    missed = int(raw["missed_total"])
    overlaps = int(raw["overlaps_total"])
    successful = int(raw["successful_total"])
    labels = ["Запланировано", "Выполнено", "Пропущено", "Наложения", "Успешно"]
    values = [planned, executed, missed, overlaps, successful]
    fills = [WHITE, GRAY_FILL, GRAY_MID, WHITE, GRAY_LIGHT]
    hatches = ["", "///", "xxx", "...", "\\\\\\"]
    bars = ax1.bar(labels, values, color=fills, edgecolor=BLACK,
                   linewidth=1.8, hatch=hatches, width=0.62)
    ax1.set_title("Итоги окна измерения")
    ax1.set_ylabel("Число прогонов / событий")
    ax1.set_ylim(0, max(values + [1]) * 1.18)
    for bar, value in zip(bars, values):
        ax1.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height() + max(values + [1]) * 0.02,
            f"{value}",
            ha="center",
            va="bottom",
            fontweight="bold",
            fontsize=13.5,
        )
    ax1.tick_params(axis="x", rotation=12)
    style_axes(ax1)
    ax1.text(
        0.02,
        0.97,
        f"Окно: {raw.get('window_actual_s', params.get('window_actual_s', 0)):.1f} с\n"
        f"Статус NFR-01: {data['status']}",
        transform=ax1.transAxes,
        va="top",
        ha="left",
        fontsize=12,
        bbox=INFO_BOX,
    )

    per_target = raw["per_target"]
    ids = [item["target_id"] for item in per_target]
    counts = [int(item["runs"]) for item in per_target]
    ax2.bar(ids, counts, color=WHITE, edgecolor=BLACK, linewidth=1.8,
            hatch="///", width=0.8)
    ax2.axhline(
        int(params["planned_per_target"]),
        color=BLACK,
        linestyle="--",
        linewidth=2.0,
        label=f"План на цель: {params['planned_per_target']}",
    )
    ax2.set_title("Выполнено прогонов по каждой из 50 целей")
    ax2.set_xlabel("Идентификатор цели")
    ax2.set_ylabel("Прогонов за 10 минут")
    ax2.set_ylim(0, max(max(counts) + 4, int(params["planned_per_target"]) + 5))
    ax2.set_xticks([1, 10, 20, 30, 40, 50])
    ax2.legend(loc="lower right")
    style_axes(ax2)
    ax2.text(
        0.02,
        0.97,
        f"мин {raw['per_target_min']}, среднее {_fmt_ru(raw['per_target_avg'], 2)}, "
        f"макс {raw['per_target_max']}\n"
        f"Успешных прогонов: {successful} из {executed}",
        transform=ax2.transAxes,
        va="top",
        ha="left",
        fontsize=12,
        bbox=INFO_BOX,
    )
    save_figure(fig, "test_measure_load")


# ---------------------------------------------------------------------------
# 2. Обнаружение отказа и восстановления (20 попыток)
# ---------------------------------------------------------------------------
def fig_detection() -> None:
    data = load_json("measure_detection")
    raw = data["raw"]
    params = data["parameters"]
    metrics = data["metrics"]
    attempts = raw["attempts"]
    xs = list(range(1, len(attempts) + 1))
    open_s = [float(a["open_latency_s"]) for a in attempts]
    close_s = [float(a["close_latency_s"]) for a in attempts]
    bound = float(params["bound_s"])

    fig, ax = plt.subplots(figsize=(16.0, 8.6), dpi=DPI, constrained_layout=True)
    fig.suptitle(
        "Время обнаружения отказа (503) и восстановления цели: 20 попыток (NFR-04)",
        fontweight="bold",
    )
    ax.plot(
        xs, open_s, marker="s", markersize=5.5, linewidth=2.2, color=BLACK,
        label="Открытие инцидента после перевода в error 503",
    )
    ax.plot(
        xs, close_s, marker="s", markersize=5.0, linewidth=2.0, color=BLACK,
        linestyle="--", markerfacecolor=WHITE, markeredgecolor=BLACK,
        label="Закрытие инцидента после возврата в normal",
    )
    ax.axhline(
        bound,
        color=GRAY_DARK,
        linestyle=":",
        linewidth=2.2,
        label=f"Граница N×I+T = {_fmt_ru(bound, 1)} с (N=3, I=1 с, T=0,5 с)",
    )
    ax.set_xlabel("Номер попытки")
    ax.set_ylabel("Время, с")
    ax.set_xticks(xs)
    ax.set_xlim(0.3, len(xs) + 0.7)
    y_max = max(max(open_s), max(close_s), bound) * 1.22
    ax.set_ylim(0, y_max)
    ax.legend(loc="lower right")
    style_axes(ax)

    m_open = metrics["open_latency_s"]
    m_close = metrics["close_latency_s"]
    box_text = (
        f"Открытие: мин {_fmt_ru(m_open['min'], 2)} с, "
        f"среднее {_fmt_ru(m_open['avg'], 2)} с, макс {_fmt_ru(m_open['max'], 2)} с\n"
        f"Закрытие: мин {_fmt_ru(m_close['min'], 2)} с, "
        f"среднее {_fmt_ru(m_close['avg'], 2)} с, макс {_fmt_ru(m_close['max'], 2)} с\n"
        f"Статус NFR-04: {data['status']}; попыток: {metrics['completed_attempts']['value']}/{params['attempts']}\n"
        f"Метки БД (дискретность 1 с): открытие ~{_fmt_ru(metrics['open_latency_db_s']['max'], 0)} с, "
        f"закрытие ~{_fmt_ru(metrics['close_latency_db_s']['max'], 0)} с"
    )
    ax.text(
        0.015,
        0.97,
        box_text,
        transform=ax.transAxes,
        va="top",
        ha="left",
        fontsize=12,
        bbox={"boxstyle": "square,pad=0.4", "facecolor": "white",
              "edgecolor": "#000000", "linewidth": 1.0},
    )
    save_figure(fig, "test_detection")


# ---------------------------------------------------------------------------
# 3. Ресурсы при 5 целях и интервале 30 с
# ---------------------------------------------------------------------------
def fig_resources() -> None:
    data = load_json("measure_resources")
    raw = data["raw"]
    params = data["parameters"]
    metrics = data["metrics"]
    samples = raw["samples"]
    times = [float(s["t_s"]) for s in samples]
    mem = [float(s["working_set_mb"]) for s in samples]
    cpu = [float(s["cpu_pct_window"]) for s in samples]
    memory_limit = float(params["memory_limit_mb"])
    cpu_limit = float(params["cpu_limit_pct_one_core"])

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(16.0, 8.6), dpi=DPI, constrained_layout=True)
    fig.suptitle(
        f"Ресурсы системы: {params['targets']} целей с интервалом {params['interval_s']:.0f} с, "
        f"окно {params['duration_s']:.0f} с (NFR-08, NFR-09)",
        fontweight="bold",
    )
    ax1.plot(times, mem, color=BLACK, linewidth=2.2, label="Рабочий набор (Working Set)")
    ax1.axhline(memory_limit, color=GRAY_DARK, linestyle="--", linewidth=2.0, label=f"Предел {memory_limit:.0f} МБ")
    ax1.set_title("Потребление памяти процессом")
    ax1.set_xlabel("Время от начала окна, с")
    ax1.set_ylabel("Память, МБ")
    ax1.set_ylim(0, memory_limit * 1.12)
    ax1.legend(loc="center right")
    style_axes(ax1)
    ax1.text(
        0.02,
        0.97,
        f"Максимум: {_fmt_ru(metrics['memory_max_mb']['value'], 1)} МБ\n"
        f"Среднее: {_fmt_ru(metrics['memory_max_mb']['avg_mb'], 1)} МБ\n"
        f"Статус NFR-08: {metrics['memory_max_mb']['status']}",
        transform=ax1.transAxes,
        va="top",
        ha="left",
        fontsize=12,
        bbox=INFO_BOX,
    )

    ax2.plot(times, cpu, color=BLACK, linewidth=2.0, label="Загрузка за окно ~1 с")
    ax2.axhline(
        float(metrics["cpu_avg_pct_one_core"]["value"]),
        color=GRAY_DARK,
        linestyle="-.",
        linewidth=2.0,
        label=f"Среднее: {_fmt_ru(metrics['cpu_avg_pct_one_core']['value'], 2)} %",
    )
    ax2.axhline(cpu_limit, color=BLACK, linestyle="--", linewidth=2.0, label=f"Предел {cpu_limit:.0f} %")
    ax2.set_title("Загрузка одного ядра процессора")
    ax2.set_xlabel("Время от начала окна, с")
    ax2.set_ylabel("Загрузка, % одного ядра")
    ax2.set_ylim(0, max(cpu_limit * 1.35, max(cpu) * 1.2 if cpu else 1.0))
    ax2.legend(loc="upper right")
    style_axes(ax2)
    ax2.text(
        0.02,
        0.97,
        f"Среднее: {_fmt_ru(metrics['cpu_avg_pct_one_core']['value'], 2)} %\n"
        f"Максимум за 1 с: {_fmt_ru(raw['max_1s_window_pct'], 2)} %\n"
        f"Статус NFR-09: {metrics['cpu_avg_pct_one_core']['status']}",
        transform=ax2.transAxes,
        va="top",
        ha="left",
        fontsize=12,
        bbox=INFO_BOX,
    )
    save_figure(fig, "test_resources")


# ---------------------------------------------------------------------------
# 4. Отклонение запуска проверок от расписания (джиттер)
# ---------------------------------------------------------------------------
def fig_jitter() -> None:
    data = load_json("measure_jitter")
    raw = data["raw"]
    params = data["parameters"]
    metrics = data["metrics"]
    samples = raw["samples"]
    indices = [int(s["index"]) + 1 for s in samples]
    deviations = [float(s["deviation_ms"]) for s in samples]
    interval_points = [
        (int(s["index"]) + 1, float(s["actual_interval_s"]))
        for s in samples
        if s.get("actual_interval_s") is not None
    ]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(16.0, 8.6), dpi=DPI, constrained_layout=True)
    fig.suptitle(
        f"Отклонение фактического запуска проверок от планового момента "
        f"(интервал {params['interval_s']:.0f} с, FR-15)",
        fontweight="bold",
    )
    ax1.bar(indices, deviations, color=WHITE, edgecolor=BLACK, linewidth=1.8,
            hatch="///", width=0.7)
    avg = float(metrics["deviation_avg_ms"]["value"])
    p95 = float(metrics["deviation_p95_abs_ms"]["value"])
    ax1.axhline(avg, color=BLACK, linestyle="--", linewidth=2.0, label=f"Среднее: {_fmt_ru(avg, 1)} мс")
    ax1.axhline(p95, color=GRAY_DARK, linestyle=":", linewidth=2.2, label=f"p95(|d|): {_fmt_ru(p95, 1)} мс")
    ax1.set_title("Отклонение факт − план по прогонам")
    ax1.set_xlabel("Номер прогона")
    ax1.set_ylabel("Отклонение, мс")
    ax1.set_xticks(indices)
    ax1.set_ylim(0, max(deviations + [1.0]) * 1.22)
    ax1.legend(loc="upper right")
    style_axes(ax1)
    ax1.text(
        0.02,
        0.97,
        f"мин {_fmt_ru(metrics['deviation_min_ms']['value'], 1)} мс, "
        f"среднее {_fmt_ru(avg, 1)} мс, макс {_fmt_ru(metrics['deviation_max_ms']['value'], 1)} мс\n"
        f"Прогонов: {params['runs_measured']}/{params['runs_planned']}; "
        f"наложений: {metrics['overlaps']['value']}\n"
        f"Квант периода диспетчера: {params['scheduler_tick_s']} с",
        transform=ax1.transAxes,
        va="top",
        ha="left",
        fontsize=12,
        bbox=INFO_BOX,
    )

    xs = [p[0] for p in interval_points]
    ys = [p[1] for p in interval_points]
    ax2.plot(xs, ys, marker="s", markersize=5.0, linewidth=2.0, color=BLACK)
    ax2.axhline(
        float(params["interval_s"]),
        color=GRAY_DARK,
        linestyle="--",
        linewidth=2.0,
        label=f"Плановый интервал {params['interval_s']:.0f} с",
    )
    ax2.set_title("Фактические интервалы между запусками")
    ax2.set_xlabel("Номер прогона")
    ax2.set_ylabel("Интервал, с")
    low = min(ys)
    high = max(ys)
    margin = max(0.02, (high - low) * 0.35)
    ax2.set_ylim(low - margin, high + margin)
    ax2.set_xticks(xs)
    ax2.legend(loc="lower right")
    style_axes(ax2)
    ax2.text(
        0.02,
        0.97,
        f"мин {_fmt_ru(raw['actual_interval_s']['min'], 3)} с, "
        f"среднее {_fmt_ru(raw['actual_interval_s']['avg'], 3)} с, "
        f"макс {_fmt_ru(raw['actual_interval_s']['max'], 3)} с",
        transform=ax2.transAxes,
        va="top",
        ha="left",
        fontsize=12,
        bbox=INFO_BOX,
    )
    save_figure(fig, "test_jitter")


# ---------------------------------------------------------------------------
# 5. Автотесты по уровням
# ---------------------------------------------------------------------------
def fig_tests_by_level() -> None:
    data = load_json("test_run_summary")
    levels = data["levels"]
    total = data["total"]
    names = [item["level"] for item in levels]
    passed = [int(item["passed"]) for item in levels]
    failed = [int(item["failed"]) for item in levels]
    totals = [int(item["tests"]) for item in levels]

    fig, ax = plt.subplots(figsize=(16.0, 8.6), dpi=DPI, constrained_layout=True)
    fig.suptitle(
        f"Результаты автотестов по уровням: всего {total['tests']}, "
        f"пройдено {total['passed']}, не пройдено {total['failed']}",
        fontweight="bold",
    )
    y_positions = list(range(len(names)))
    bars = ax.barh(y_positions, passed, color=WHITE, edgecolor=BLACK,
                   linewidth=1.8, hatch="///", height=0.55, label="Пройдено")
    if any(failed):
        ax.barh(y_positions, failed, left=passed, color=GRAY_MID, edgecolor=BLACK,
                linewidth=1.8, hatch="xxx", height=0.55, label="Не пройдено")
    ax.set_yticks(y_positions)
    ax.set_yticklabels([n if len(n) <= 34 else n.replace(" (", "\n(") for n in names],
                       linespacing=0.95)
    # сверху оставлена полоса под поясняющий блок, снизу — под легенду
    ax.set_ylim(len(names) - 0.15, -1.05)
    ax.set_xlabel("Число тестов")
    ax.set_xlim(0, max(totals + [1]) * 1.28)
    ax.grid(True, axis="x", color=GRID, linewidth=1.0, linestyle="--")
    ax.set_axisbelow(True)
    for spine in ("top", "right"):
        ax.spines[spine].set_visible(False)
    for spine in ("left", "bottom"):
        ax.spines[spine].set_color(BLACK)
        ax.spines[spine].set_linewidth(1.4)
    for bar, p, f, t in zip(bars, passed, failed, totals):
        ax.text(
            p + f + max(totals) * 0.015,
            bar.get_y() + bar.get_height() / 2,
            f"{p} из {t}" + (f" (не пройдено {f})" if f else ""),
            va="center",
            ha="left",
            fontsize=12.5,
            fontweight="bold",
        )
    ax.legend(loc="lower right")
    ax.text(
        0.015,
        0.97,
        f"Всего тестов: {total['tests']}; пройдено: {total['passed']}; "
        f"не пройдено: {total['failed']}\n"
        "Уровни: модульные (ядро, веб-часть), стенд, системные сценарии S-01–S-20",
        transform=ax.transAxes,
        va="top",
        ha="left",
        fontsize=12,
        bbox=INFO_BOX,
    )
    save_figure(fig, "test_tests_by_level")


# ---------------------------------------------------------------------------
# 6. Хранилище: скорость записи и оценка объёма
# ---------------------------------------------------------------------------
def fig_storage() -> None:
    data = load_json("measure_storage")
    raw = data["raw"]
    params = data["parameters"]
    metrics = data["metrics"]
    projected = float(metrics["projected_30d_size_gb"]["value"])
    estimate = float(raw["arch_estimate_gb"])
    low, high = [float(v) for v in raw["arch_range_gb"]]
    measured_rows_s = float(metrics["write_speed_rows_per_s"]["value"])
    measured_runs_s = float(metrics["write_speed_runs_per_s"]["value"])
    required_rows_s = float(raw["required_rows_per_s"])
    required_runs_s = float(raw["required_runs_per_s"])

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(16.0, 8.6), dpi=DPI, constrained_layout=True)
    fig.suptitle(
        "Хранилище SQLite: оценка объёма за 30 суток и скорость записи "
        "(NFR-01, NFR-05)",
        fontweight="bold",
    )
    lo_patch = ax1.axhspan(low, high, facecolor=GRAY_LIGHT, edgecolor=BLACK,
                           linewidth=1.2, linestyle="--", hatch="...",
                           label=f"Диапазон оценки 2.3: {_fmt_ru(low, 1)}–{_fmt_ru(high, 1)} ГБ")
    ax1.axhline(estimate, color=BLACK, linestyle="--", linewidth=2.0, label=f"Оценка 2.3: ~{_fmt_ru(estimate, 1)} ГБ")
    in_range = low <= projected <= high
    bars = ax1.bar(
        ["Измеренный\nпрогноз", "Оценка\nподраздела 2.3"],
        [projected, estimate],
        color=[WHITE if in_range else GRAY_MID, WHITE],
        edgecolor=BLACK,
        linewidth=1.8,
        hatch=["///" if in_range else "xxx", "\\\\\\"],
        width=0.5,
        zorder=3,
    )
    ax1.set_title(
        f"Сырые данные за 30 суток: {params['projection_preconditions']['targets']} целей × "
        f"{params['projection_preconditions']['runs_per_day_per_target']} прогонов/сутки"
    )
    ax1.set_ylabel("Объём, ГБ (10⁹ байт)")
    ax1.set_ylim(0, max(projected, estimate, high) * 1.25)
    for bar, value in zip(bars, [projected, estimate]):
        ax1.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height() + max(projected, estimate, high) * 0.03,
            f"{_fmt_ru(value, 2)} ГБ",
            ha="center",
            va="bottom",
            fontweight="bold",
            fontsize=13.5,
            zorder=5,
            bbox={"boxstyle": "square,pad=0.25", "facecolor": "white",
                  "edgecolor": "none"},
        )
    ax1.legend(loc="upper right", bbox_to_anchor=(0.99, 0.86), fontsize=11,
               frameon=True, fancybox=False, facecolor="white",
               edgecolor=BLACK, framealpha=1.0)
    style_axes(ax1)
    ax1.text(
        0.02,
        0.97,
        f"Измерено: {params['synthetic_runs']} прогонов × {params['probes_per_run']} проверки, "
        f"файл БД {_fmt_ru(raw['db_size_final_mb'], 2)} МБ\n"
        f"Байт на прогон с 4 проверками: {_fmt_ru(raw['bytes_per_run'], 1)}\n"
        f"Статус NFR-05 (оценка объёма): {metrics['projected_30d_size_gb']['status']}",
        transform=ax1.transAxes,
        va="top",
        ha="left",
        fontsize=12,
        bbox=INFO_BOX,
    )

    labels = ["Измерено\nстрок/с", "Требуется\nстрок/с", "Измерено\nпрогонов/с", "Требуется\nпрогонов/с"]
    values = [measured_rows_s, required_rows_s, measured_runs_s, required_runs_s]
    fills = [WHITE, GRAY_FILL, WHITE, GRAY_FILL]
    hatches = ["///", "", "...", "xxx"]
    bars2 = ax2.bar(labels, values, color=fills, edgecolor=BLACK, linewidth=1.8,
                    hatch=hatches, width=0.6)
    ax2.set_yscale("log")
    ax2.set_title("Скорость записи и требуемый темп 50 целей × 30 с")
    ax2.set_ylabel("Значение, лог. шкала")
    ax2.set_ylim(0.5, max(values) * 30)
    for bar, value in zip(bars2, values):
        ax2.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height() * 1.15,
            _fmt_ru(value, 1),
            ha="center",
            va="bottom",
            fontsize=12,
            fontweight="bold",
        )
    ax2.tick_params(axis="x", labelsize=11)
    ax2.grid(True, axis="y", color=GRID, linewidth=1.0, linestyle="--", alpha=1.0)
    ax2.set_axisbelow(True)
    for spine in ("top", "right"):
        ax2.spines[spine].set_visible(False)
    for spine in ("left", "bottom"):
        ax2.spines[spine].set_color(BLACK)
        ax2.spines[spine].set_linewidth(1.4)
    ax2.text(
        0.02,
        0.97,
        f"Измерено за {_fmt_ru(raw['elapsed_s'], 2)} с: {raw['saved_runs']} прогонов\n"
        f"Статус скорости: {metrics['write_speed_rows_per_s']['status']}\n"
        f"Целостность БД: {raw['integrity_check']}",
        transform=ax2.transAxes,
        va="top",
        ha="left",
        fontsize=12,
        bbox=INFO_BOX,
    )
    save_figure(fig, "test_storage")


def main() -> int:
    print("Создание рисунков раздела 4 (ширина 1600 px):")
    fig_measure_load()
    fig_detection()
    fig_resources()
    fig_jitter()
    fig_tests_by_level()
    fig_storage()
    print("Готово: 6 рисунков в docs/figures/test_*.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
