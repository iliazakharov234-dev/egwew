#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Сборка курсовой работы одной командой из корня проекта.

Шаги:
  1) tools/prepare_report.py  — сводный Markdown build/report.md;
  2) pandoc                    — build/report_raw.docx по docs/report_template.docx;
  3) tools/postprocess_docx.py — docs/Курсовая_работа_Захаров.docx
     (титульный лист, задание, содержание, колонтитулы, оформление);
  4) tools/check_report.ps1    — обновление полей Word, проверка критериев,
     экспорт docs/Курсовая_работа_Захаров.pdf.

Запуск: python tools/build_report.py
Параметры: --skip-check (не запускать Word-проверку и экспорт PDF).
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run(cmd: list[str], cwd: Path | None = None) -> int:
    print("$", " ".join(str(x) for x in cmd))
    proc = subprocess.run(cmd, cwd=str(cwd or ROOT))
    return proc.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Сборка курсовой работы.")
    parser.add_argument("--skip-check", action="store_true",
                        help="пропустить шаг Word (check_report.ps1) и экспорт PDF")
    args = parser.parse_args(argv)

    python = sys.executable

    # Шаг 1. Подготовка Markdown
    code = run([python, str(ROOT / "tools" / "prepare_report.py")], ROOT)
    if code != 0:
        print("ОШИБКА: prepare_report.py завершился с кодом", code)
        return code
    combined = ROOT / "build" / "report.md"
    if not combined.exists():
        print("ОШИБКА: не создан build/report.md")
        return 1

    # Шаг 2. Pandoc
    pandoc = shutil.which("pandoc")
    if not pandoc:
        print("ОШИБКА: pandoc не найден в PATH")
        return 1
    raw_docx = ROOT / "build" / "report_raw.docx"
    code = run([
        pandoc, str(combined),
        "-o", str(raw_docx),
        "--reference-doc", str(ROOT / "docs" / "report_template.docx"),
        "--resource-path", str(ROOT),
    ], ROOT)
    if code != 0:
        print("ОШИБКА: pandoc завершился с кодом", code)
        return code

    # Шаг 3. Постобработка DOCX
    final_docx = ROOT / "docs" / "Курсовая_работа_Захаров.docx"
    code = run([
        python, str(ROOT / "tools" / "postprocess_docx.py"),
        "--input", str(raw_docx),
        "--output", str(final_docx),
    ], ROOT)
    if code != 0:
        print("ОШИБКА: postprocess_docx.py завершился с кодом", code)
        return code

    if args.skip_check:
        print("Сборка DOCX завершена без проверки Word (--skip-check).")
        return 0

    # Шаг 4. Word: обновление полей, проверка, PDF
    ps = shutil.which("powershell") or "powershell"
    code = run([
        ps, "-ExecutionPolicy", "Bypass", "-File",
        str(ROOT / "tools" / "check_report.ps1"),
        "-DocxPath", str(final_docx),
    ], ROOT)
    if code != 0:
        print("ОШИБКА: check_report.ps1 завершился с кодом", code)
        return code
    print("Сборка и проверка курсовой работы завершены успешно.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
