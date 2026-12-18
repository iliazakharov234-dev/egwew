#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Рисунки писателя к пояснительной записке.

Генерирует:
  * docs/figures/как_узнают_о_недоступности.png  — схема к подразделу 1.1.2;
  * docs/figures/виды_проверок_в_стеке.png      — схема к подразделу 1.1.4;
  * docs/figures/report_measure_availability.png — диаграмма по итогам
    длительного измерения (docs/test_results/long_measurement_summary.json).

Схемы строятся в стиле tools/make_figures_arch.py (SVG 1600×1000 → PNG
средствами Edge), диаграмма — matplotlib. Запуск из корня проекта:
    python tools/make_figures_report.py
    python tools/make_figures_report.py --no-png
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import make_figures_arch as arch  # noqa: E402

ROOT = TOOLS_DIR.parent
FIG_DIR = ROOT / "docs" / "figures"


def fig_how_learn() -> str:
    o = arch.svg_open("Как узнают о недоступности без системы мониторинга")
    boxes = [
        (120, "Жалобы пользователей", ["«Сайт не работает», задержка", "нет деталей и истории"], "white"),
        (270, "Ручная проверка", ["браузер или ping в момент проверки", "нерегулярно, без показателей"], "blue"),
        (420, "Журналы сервера и ОС", ["видны только дошедшие запросы", "сбой DNS, сети или TLS не виден"], "gray"),
        (570, "Случайное обнаружение", ["внешние системы или случайность", "нет сопоставимой истории"], "purple"),
    ]
    for y, title, lines, color in boxes:
        o.append(arch.box(70, y, 600, 125, title, lines, color=color, title_size=23, line_size=17))
    o.append(arch.arrow(675, 182, 965, 182, label="с задержкой", label_dy=-12, width=3.0))
    o.append(arch.arrow(675, 332, 965, 332, label="эпизодически", label_dy=-12, width=3.0))
    o.append(arch.arrow(675, 482, 965, 482, label="частично", label_dy=-12, width=3.0))
    o.append(arch.arrow(675, 632, 965, 632, label="случайно", label_dy=-12, width=3.0))
    o.append(arch.rect(985, 120, 540, 575, fill="#e6e6e6", stroke="#000000", rx=0, sw=3.0))
    o.append(arch.text(1255, 166, "Владелец и администратор", 25, weight="bold", fill="#000000"))
    right_lines = [
        "Узнают о недоступности с задержкой",
        "Нет объективной доступности за период",
        "Неясно, где сбой: DNS, сеть, порт, TLS или HTTP",
        "Кратковременный сбой неотличим от аварии",
        "Неизвестны время обнаружения и длительность",
    ]
    for i, line in enumerate(right_lines):
        o.append(arch.text(1255, 232 + i * 62, line, 19, fill="#000000"))
    o.append(arch.note(70, 760, 1455, 105, [
        "Без автоматического мониторинга нет регулярных измерений, измеримой истории и показателей доступности:",
        "отказ обнаруживается по косвенным признакам, а его причина и длительность остаются неизвестными.",
    ], color="gray", size=19))
    return arch.svg_close(o)


def fig_probe_stack() -> str:
    o = arch.svg_open("Где в сетевом стеке работают виды проверок")
    layers = [
        (120, 180, "Прикладной уровень", "HTTP, HTTPS (TLS), DNS", "HTTP(S): код ответа, время, содержимое, сертификат; DNS: имя → IP", "blue"),
        (315, 180, "Транспортный уровень", "TCP, UDP", "TCP: установка соединения с портом, время установления", "green"),
        (510, 180, "Межсетевой уровень", "IP, ICMP", "ICMP: эхо-запрос и эхо-ответ, время оборота, потери", "orange"),
        (700, 140, "Канальный уровень", "Ethernet, Wi-Fi", "отдельной проверки нет; доступность проверяется выше", "gray"),
    ]
    for y, h, title, proto, desc, color in layers:
        fill, stroke = arch.COL[color]
        o.append(arch.rect(70, y, 880, h, fill=fill, stroke=stroke, rx=14, sw=2.2))
        o.append(arch.text(100, y + 44, title, 23, anchor="start", weight="bold", fill="#111827"))
        o.append(arch.text(100, y + 82, proto, 18, anchor="start", weight="bold", fill="#334155"))
        o.append(arch.text(100, y + 120, desc, 16, anchor="start", fill="#1f2937"))
    # Правая колонка: виды проверок
    probes = [
        (145, "DNS-проверка", "разрешение имени", "blue"),
        (240, "HTTP(S)-проверка", "GET-запрос к адресу", "teal"),
        (360, "TCP-проверка", "соединение с портом", "green"),
        (555, "ICMP-проверка", "эхо-запрос к узлу", "orange"),
        (735, "Без проверки", "канальный уровень", "gray"),
    ]
    for y, title, sub, color in probes:
        fill, stroke = arch.COL[color]
        o.append(arch.rect(1070, y, 450, 82, fill=fill, stroke=stroke, rx=12, sw=2.2))
        o.append(arch.text(1295, y + 35, title, 21, weight="bold", fill="#111827"))
        o.append(arch.text(1295, y + 64, sub, 16, fill="#334155"))
    # Стрелки от проверок к уровням
    for y, ly in ((186, 210), (281, 300), (401, 405), (596, 600), (776, 760)):
        o.append(arch.arrow(1060, y, 960, ly, color="#000000", width=3.0, marker="arrowB"))
    o.append(arch.note(70, 860, 1450, 85, [
        "Проверки идут от нижнего уровня к верхнему: DNS → ICMP → TCP → HTTP(S);",
        "успешный прогон требует успеха всех включённых проверок, а причина отказа локализуется по первой неуспешной.",
    ], color="gray", size=18))
    return arch.svg_close(o)


def _save_grayscale_png(path: Path) -> None:
    """Привести сохранённый matplotlib PNG к строго серому режиму L."""
    from PIL import Image

    im = Image.open(path)
    if im.mode in ("RGBA", "LA", "P"):
        rgba = im.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        im = Image.alpha_composite(bg, rgba)
    im = im.convert("L")
    im.save(path, format="PNG", optimize=True)


def render_measure_chart() -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    summary_path = ROOT / "docs" / "test_results" / "long_measurement_summary.json"
    data = json.loads(summary_path.read_text(encoding="utf-8"))
    targets = data["targets"]
    labels = []
    for t in targets:
        name = t["name"]
        if name.startswith("Интернет:"):
            labels.append(name.split(":", 1)[1].strip())
        else:
            labels.append(name)
    availability = [t["availability_pct"] for t in targets]
    avg = [t["response_ms_success_runs"]["avg_ms"] for t in targets]
    p95 = [t["response_ms_success_runs"]["p95_ms"] for t in targets]

    with plt.rc_context({
        "font.family": "DejaVu Sans",
        "font.size": 13,
        "text.color": "black",
        "axes.edgecolor": "black",
        "axes.labelcolor": "black",
        "axes.facecolor": "white",
        "figure.facecolor": "white",
        "savefig.facecolor": "white",
        "xtick.color": "black",
        "ytick.color": "black",
        "axes.linewidth": 1.6,
        "hatch.color": "black",
        "hatch.linewidth": 1.2,
        "legend.frameon": False,
        "legend.fancybox": False,
        "axes.unicode_minus": False,
    }):
        fig, axes = plt.subplots(2, 1, figsize=(12, 8), dpi=150)
        fig.suptitle(
            "Итоги длительного измерения 17.12.2026 (фактически 9 ч 51 мин)",
            fontsize=19, fontweight="bold", color="black",
        )
        ax1 = axes[0]
        fills = ["#ffffff", "#d9d9d9", "#ffffff", "#d9d9d9"]
        hatches = ["", "///", "...", "xxx"]
        bars = ax1.bar(labels, availability, width=0.56, color=fills,
                       edgecolor="black", linewidth=2.0, hatch=hatches, zorder=3)
        ax1.set_ylim(98.5, 100.40)
        ax1.set_ylabel("Доступность, %", fontsize=14, fontweight="bold")
        ax1.set_title("Доступность по целям, %", fontsize=16.5, fontweight="bold", pad=10)
        ax1.grid(axis="y", linestyle="--", color="#bdbdbd", linewidth=1.0, zorder=0)
        ax1.set_axisbelow(True)
        ax1.tick_params(axis="both", labelsize=13.5)
        for bar, value in zip(bars, availability):
            ax1.text(bar.get_x() + bar.get_width() / 2, value + 0.045,
                     f"{value:.2f} %".replace(".", ","), ha="center", va="bottom",
                     fontsize=13.5, fontweight="bold", color="black")
        for side in ("top", "right"):
            ax1.spines[side].set_visible(False)

        ax2 = axes[1]
        x = list(range(len(labels)))
        width = 0.36
        bars_avg = ax2.bar([i - width / 2 for i in x], avg, width=width,
                           label="Среднее", color="#ffffff", edgecolor="black",
                           linewidth=2.0, hatch="///", zorder=3)
        bars_p95 = ax2.bar([i + width / 2 for i in x], p95, width=width,
                           label="95-й перцентиль", color="#c8c8c8", edgecolor="black",
                           linewidth=2.0, hatch="...", zorder=3)
        ax2.set_xticks(x)
        ax2.set_xticklabels(labels)
        ax2.set_ylim(0, max(max(avg), max(p95)) * 1.16)
        ax2.set_ylabel("Время ответа, мс", fontsize=14, fontweight="bold")
        ax2.set_title("Время ответа успешных прогонов: среднее и 95-й перцентиль",
                      fontsize=16.5, fontweight="bold", pad=10)
        ax2.grid(axis="y", linestyle="--", color="#bdbdbd", linewidth=1.0, zorder=0)
        ax2.set_axisbelow(True)
        ax2.tick_params(axis="both", labelsize=13.5)
        ax2.legend(fontsize=13, loc="upper right", frameon=False)
        for group in (bars_avg, bars_p95):
            for bar in group:
                value = bar.get_height()
                ax2.text(bar.get_x() + bar.get_width() / 2, value + max(max(avg), max(p95)) * 0.015,
                         f"{value:.2f}".replace(".", ","), ha="center", va="bottom",
                         fontsize=11.5, color="black")
        for side in ("top", "right"):
            ax2.spines[side].set_visible(False)
        fig.tight_layout(rect=(0, 0, 1, 0.95))
        out_path = FIG_DIR / "report_measure_availability.png"
        fig.savefig(out_path, facecolor="white")
        plt.close(fig)
    _save_grayscale_png(out_path)
    print(f"PNG  {out_path} ({out_path.stat().st_size} байт)")


def main() -> int:
    parser = argparse.ArgumentParser(description="Рисунки писателя к записке.")
    parser.add_argument("--no-png", action="store_true", help="только SVG схем")
    parser.add_argument("--out-dir", default=None)
    args = parser.parse_args()

    out_dir = Path(args.out_dir) if args.out_dir else FIG_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    svg_items = [
        ("как_узнают_о_недоступности", fig_how_learn),
        ("виды_проверок_в_стеке", fig_probe_stack),
    ]
    svg_files = []
    for name, func in svg_items:
        svg_path = out_dir / f"{name}.svg"
        svg_path.write_text(func(), encoding="utf-8", newline="\n")
        print(f"SVG  {svg_path}")
        svg_files.append((name, svg_path))

    if not args.no_png:
        edge = arch.find_edge()
        if not edge:
            print("Edge не найден — PNG схем не созданы, SVG сохранены.", file=sys.stderr)
            return 2
        failed = 0
        for name, svg_path in svg_files:
            png_path = out_dir / f"{name}.png"
            ok, info = arch.render_png(edge, svg_path, png_path)
            if ok:
                print(f"PNG  {png_path} ({png_path.stat().st_size} байт)")
            else:
                failed += 1
                print(f"FAIL {png_path}: {info}", file=sys.stderr)
        if failed:
            return 1

    render_measure_chart()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
