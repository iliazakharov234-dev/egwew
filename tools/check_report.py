#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Проверка готовности курсовой работы (вызывается из check_report.ps1).

Проверяет: титульный лист, страницу ЗАДАНИЕ, содержание (поле TOC), отсутствие
раздела сокращений и шаблонов, нумерацию страниц (номера только с ВВЕДЕНИЯ,
первый номер равен физическому номеру страницы), объём 48–52 страницы,
заголовки и подразделы, таблицы и рисунки с нумерацией по разделам и ссылками,
источники, подраздел 4.4, приложения А–Ж, дословность фрагментов кода,
матрицу трассируемости и отсутствие пустых ячеек.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

from docx import Document

ROOT = Path(__file__).resolve().parent.parent

REQUIRED_H1 = [
    "ВВЕДЕНИЕ",
    "1 АНАЛИЗ ПРЕДМЕТНОЙ ОБЛАСТИ",
    "2 ПРОЕКТИРОВАНИЕ ПРОГРАММНОЙ СИСТЕМЫ",
    "3 РЕАЛИЗАЦИЯ ПРОГРАММНОЙ СИСТЕМЫ",
    "4 ТЕСТИРОВАНИЕ И ОЦЕНКА РЕЗУЛЬТАТОВ",
    "ЗАКЛЮЧЕНИЕ",
    "СПИСОК ИСПОЛЬЗОВАННЫХ ИСТОЧНИКОВ",
]
REQUIRED_H2_PREFIXES = [
    "1.1 Характеристика предметной области",
    "1.2 Анализ существующих программных решений",
    "1.3 Постановка задачи",
    "1.4 Функциональные и нефункциональные требования",
    "1.5 Выбор средств разработки",
    "1.6 Выводы по разделу",
    "2.1 Архитектура программной системы",
    "2.2 Проектирование функциональности",
    "2.3 Проектирование базы данных",
    "2.4 Проектирование пользовательского интерфейса",
    "2.5 Проектирование механизмов безопасности",
    "2.6 Выводы по разделу",
    "3.1 Структура программного проекта",
    "3.2 Реализация серверной части",
    "3.3 Реализация клиентской части",
    "3.4 Реализация работы с базой данных",
    "3.5 Развёртывание программного продукта",
    "3.6 Выводы по разделу",
    "4.1 Стратегия тестирования",
    "4.2 Разработка тестовых сценариев",
    "4.3 Результаты тестирования",
    "4.4 Оценка соответствия требованиям",
    "4.5 Ограничения и направления развития",
]
APPENDIX_LETTERS = "АБВГДЕЖ"

TABLE_CAPTION_RE = re.compile(r"^Таблица\s+(\d+)\.(\d+)\s*[–-]")
FIGURE_CAPTION_RE = re.compile(r"^Рисунок\s+(\d+)\.(\d+)\s*[–-]")
TABLE_APP_RE = re.compile(r"^Таблица\s+([А-ЯЁ])\.(\d+)\s*[–-]")
FIG_APP_RE = re.compile(r"^Рисунок\s+([А-ЯЁ])\.(\d+)\s*[–-]")


class Checker:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.info: dict[str, Any] = {}

    def fail(self, message: str) -> None:
        self.errors.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def check(self, condition: bool, message: str) -> bool:
        if not condition:
            self.fail(message)
        return condition


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\xa0", " ")).strip()


def is_heading(paragraph: Any, level: int | None = None) -> bool:
    try:
        name = paragraph.style.name if paragraph.style is not None else ""
    except Exception:
        return False
    if not name.startswith("Heading "):
        return False
    if level is None:
        return True
    return name == f"Heading {level}"


def pdf_footer_texts(page: Any) -> list[str]:
    h = float(page.rect.height)
    out: list[str] = []
    try:
        blocks = page.get_text("blocks")
    except Exception:
        return out
    for b in blocks:
        if len(b) < 5:
            continue
        x0, y0, x1, y1, text = b[0], b[1], b[2], b[3], str(b[4])
        if y0 > h - 95:
            t = norm(text)
            if t:
                out.append(t)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--docx", required=True)
    parser.add_argument("--pdf", required=True)
    parser.add_argument("--total-pages", type=int, default=0)
    parser.add_argument("--pages-before-appendix", type=int, default=0)
    args = parser.parse_args(argv)

    c = Checker()
    docx_path = Path(args.docx)
    pdf_path = Path(args.pdf)
    c.check(docx_path.exists() and docx_path.stat().st_size > 20000,
            f"DOCX отсутствует или слишком мал: {docx_path}")
    c.check(pdf_path.exists() and pdf_path.stat().st_size > 20000,
            f"PDF отсутствует или слишком мал: {pdf_path}")
    if c.errors:
        for e in c.errors:
            print("ОШИБКА:", e)
        return 1

    doc = Document(str(docx_path))
    paragraphs = doc.paragraphs
    texts = [norm(p.text) for p in paragraphs]

    # 1. Страницы PDF, формат, нумерация
    pages_before = args.pages_before_appendix
    pdf_pages = None
    pages_text: list[str] = []
    intro_page = None
    try:
        import fitz  # pymupdf
        pdf = fitz.open(str(pdf_path))
        pdf_pages = pdf.page_count
        pages_text = [pdf[i].get_text() for i in range(pdf_pages)]
        c.info["pdf_pages"] = pdf_pages
        if args.total_pages and pdf_pages != args.total_pages:
            c.fail(f"Число страниц PDF ({pdf_pages}) не совпадает с Word ({args.total_pages})")
        c.check(48 <= pdf_pages <= 52, f"Объём курсовой работы {pdf_pages} с. вне 48–52")
        c.info["pages_total"] = pdf_pages
        # Формат A4
        page0 = pdf[0]
        w_cm = page0.rect.width * 2.54 / 72.0
        h_cm = page0.rect.height * 2.54 / 72.0
        c.check(20.5 <= w_cm <= 21.5 and 29.2 <= h_cm <= 30.2,
                f"Формат страницы не A4: {w_cm:.1f}×{h_cm:.1f} см")
        # Ищем страницу ВВЕДЕНИЯ
        for i, text in enumerate(pages_text):
            lines = [norm(x) for x in text.splitlines() if norm(x)]
            head = [x for x in lines if x][:12]
            if any(x.upper() == "ВВЕДЕНИЕ" for x in head):
                intro_page = i + 1
                break
        c.check(intro_page is not None, "В PDF не найдена страница ВВЕДЕНИЕ")
        if intro_page:
            c.info["intro_page"] = intro_page
            # До введения (титул, задание, содержание) номеров нет
            for pno in range(1, intro_page):
                foot = pdf_footer_texts(pdf[pno - 1])
                c.check(not any(re.fullmatch(r"\d+", x) for x in foot),
                        f"До ВВЕДЕНИЯ на странице {pno} напечатан номер: {foot}")
            # С введения номера совпадают с физическим номером страницы
            for pno in range(intro_page, pdf_pages + 1):
                foot = pdf_footer_texts(pdf[pno - 1])
                nums = [x for x in foot if re.fullmatch(r"\d+", x)]
                if pno == intro_page:
                    c.check(bool(nums) and nums[-1] == str(pno),
                            f"На странице ВВЕДЕНИЯ ({pno}) номер должен быть {pno}, получено {foot}")
                    c.info["first_printed_page_number"] = nums[-1] if nums else None
                else:
                    if not nums:
                        c.fail(f"На странице {pno} не найден номер страницы")
                    elif nums[-1] != str(pno):
                        c.fail(f"Номер страницы {pno} не совпадает: {nums}")
        # Титул, задание, содержание
        p1 = pages_text[0]
        for needle in ("КУРСОВАЯ РАБОТА", "Захаров", "Ярум", "Красноярск 2026"):
            c.check(needle.lower() in norm(p1).lower(), f"На титульном листе нет: {needle}")
        title = json.loads((ROOT / "docs" / "report_meta.json").read_text(encoding="utf-8"))["title"]
        c.check(norm(title).lower() in norm(p1).lower(), "На титульном листе нет полной темы работы")
        c.check("пояснительная записка" not in norm(p1).lower(), "Титул содержит «Пояснительная записка»")
        c.check(len(pages_text) >= 3 and "ЗАДАНИЕ" in norm(pages_text[1]).upper(),
                "Страница 2 не содержит ЗАДАНИЕ")
        if len(pages_text) >= 2:
            p2 = norm(pages_text[1])
            for needle in ("Компьютерные сети и телекоммуникации", "Захарову Илье Владимировичу",
                           "БПА23-01", "29.12.2026", "Ярум А.И.", "теоретической части",
                           "практической части"):
                c.check(needle.lower() in p2.lower(), f"На странице ЗАДАНИЕ нет: {needle}")
        if len(pages_text) >= 3:
            c.check("СОДЕРЖАНИЕ" in norm(pages_text[2]).upper(),
                    "Страница 3 не содержит СОДЕРЖАНИЕ")
        # Запрещённые разделы/следы старой записки
        all_pdf_text = "\n".join(pages_text)
        c.check("СПИСОК СОКРАЩЕНИЙ" not in all_pdf_text.upper(),
                "В PDF остался раздел СПИСОК СОКРАЩЕНИЙ")
        c.check("ПОЯСНИТЕЛЬНАЯ ЗАПИСКА" not in norm(pages_text[0]).upper(),
                "Титул оформлен как пояснительная записка")
        c.info["pages_before_appendix"] = pages_before
        pages_before = pages_before
    except ImportError:
        c.warn("pymupdf/fitz не установлен — проверка PDF по страницам ограничена")
        pdf_pages = args.total_pages or 0
    except Exception as exc:
        c.fail(f"Не удалось открыть/разобрать PDF: {exc}")

    pages_before = args.pages_before_appendix
    if 48 <= (pdf_pages or 0) <= 52:
        pass
    c.info["pages_before_appendix"] = pages_before

    # 2. Основные проверки DOCX
    # Титул
    first_text = norm(" ".join(texts[:45]))
    meta = json.loads((ROOT / "docs" / "report_meta.json").read_text(encoding="utf-8"))
    c.check(meta["title"].lower() in first_text.lower(), "В DOCX на титуле нет темы")
    for needle in ("захаров", "бпа23-01", "23151211", "ярум", "красноярск", "2026",
                   "решетнева", "информатики и телекоммуникации"):
        c.check(needle in first_text.lower(), f"На титуле нет данных: {needle}")
    c.check(any(t.upper() == "ЗАДАНИЕ" for t in texts[:90]), "В DOCX нет заголовка ЗАДАНИЕ")
    c.check(any("ЗАДАНИЕ" == t.upper() for t in texts[:90]), "Страница ЗАДАНИЕ не найдена")
    c.check(any(t.upper().startswith("СОДЕРЖАНИЕ") for t in texts[:120]), "Нет заголовка СОДЕРЖАНИЕ")
    c.check(not any("СПИСОК СОКРАЩЕНИЙ" in t.upper() for t in texts),
            "В DOCX остался раздел СПИСОК СОКРАЩЕНИЙ")
    c.check(not any(t.upper() == "АННОТАЦИЯ" for t in texts[:120]),
            "В DOCX осталась аннотация (в эталоне её нет)")

    # Секции, поля, колонтитулы
    sections = doc.sections
    c.check(len(sections) >= 5, f"Ожидалось не менее 5 секций, получено {len(sections)}")
    if len(sections) >= 5:
        for idx, label in ((0, "титул"), (1, "задание"), (2, "содержание")):
            sec = sections[idx]
            ftr_xml = sec.footer._element.xml if not sec.footer.is_linked_to_previous else ""
            c.check("PAGE" not in ftr_xml, f"У секции «{label}» есть поле номера страницы")
        for idx, label in ((3, "основная часть"), (4, "приложения")):
            sec = sections[idx]
            ftr_xml = sec.footer._element.xml
            c.check("PAGE" in ftr_xml, f"В колонтитуле секции «{label}» нет поля PAGE")
        main_sec = sections[3]
        c.check(abs(main_sec.left_margin.cm - 2.25) < 0.06 and abs(main_sec.right_margin.cm - 1.25) < 0.06
                and abs(main_sec.top_margin.cm - 1.83) < 0.06 and abs(main_sec.bottom_margin.cm - 2.36) < 0.08,
                "Поля основной части не соответствуют эталону (2,25/1,25/1,83/2,36)")
        app_sec = sections[-1]
        c.check(abs(app_sec.left_margin.cm - 3.0) < 0.06 and abs(app_sec.right_margin.cm - 1.5) < 0.06
                and abs(app_sec.top_margin.cm - 2.0) < 0.06 and abs(app_sec.bottom_margin.cm - 2.0) < 0.08,
                "Поля приложений не соответствуют эталону (3,0/1,5/2,0/2,0)")

    # Заголовки
    h1_list = []
    for p, t in zip(paragraphs, texts):
        if t and is_heading(p, 1):
            h1_list.append(t)
    norm_h1 = []
    for h in h1_list:
        m = re.match(r"^(\d+)\.\s+(.+)$", h)
        norm_h1.append(f"{m.group(1)} {m.group(2)}" if m else h)
    for req in REQUIRED_H1:
        c.check(req in norm_h1, f"Не найден раздел: {req}")
    for req in REQUIRED_H1[1:5]:
        num = req.split()[0]
        c.check(any(h.startswith(f"{num}. ") for h in h1_list),
                f"Заголовок раздела {num} должен быть с точкой: «{num}. …»")
    h2_list = [t for p, t in zip(paragraphs, texts) if t and is_heading(p, 2)]
    for prefix in REQUIRED_H2_PREFIXES:
        c.check(any(h.startswith(prefix) for h in h2_list),
                f"Не найден подраздел: {prefix}")
    conclusions = [h for h in h2_list if "Выводы по разделу" in h]
    c.check(len(conclusions) >= 3, "Подразделы «Выводы по разделу» найдены не во всех разделах")
    c.check(any(t.startswith("Выводы по разделу") for t in texts), "Нет абзаца «Выводы по разделу» в 4.5")

    # Приложения
    app_a_idx = None
    for i, (p, t) in enumerate(zip(paragraphs, texts)):
        if is_heading(p, 1) and t.upper().startswith("ПРИЛОЖЕНИЕ А"):
            app_a_idx = i
            break
    c.check(app_a_idx is not None, "Не найден заголовок ПРИЛОЖЕНИЕ А")
    if app_a_idx is None:
        app_a_idx = len(paragraphs)
    for letter in APPENDIX_LETTERS:
        found = [i for i, (p, t) in enumerate(zip(paragraphs, texts))
                 if is_heading(p, 1) and t.upper().startswith(f"ПРИЛОЖЕНИЕ {letter}")]
        c.check(bool(found), f"Не найдено приложение {letter}")
        if found and letter != "А":
            p = paragraphs[found[0]]
            ok_break = bool(p.paragraph_format.page_break_before)
            c.check(ok_break, f"Перед приложением {letter} нет разрыва страницы")
    # Ссылки на приложения в основном тексте
    main_text = " ".join(p.text for p in paragraphs[:app_a_idx] if not is_heading(p, 1) or not texts[paragraphs.index(p)].startswith("ПРИЛОЖЕНИЕ"))
    main_text = " ".join(texts[:app_a_idx])
    for letter in APPENDIX_LETTERS:
        pat = r"приложени\w*\s+[АA–\-–Ж]" if letter == "А" else rf"приложени\w*\s+{letter}\b"
        c.check(bool(re.search(pat, main_text, re.IGNORECASE)),
                f"В тексте нет ссылки на приложение {letter}")

    # Нет шаблонов/служебных пометок
    template_re = re.compile(r"\{\{(?:рис|табл|ref|ист|продолж|ROOT)|@@TOC@@|<!--")
    leftovers = []
    for i, p in enumerate(paragraphs):
        style = p.style.name if p.style is not None else ""
        if style == "Source Code":
            continue
        if template_re.search(p.text):
            leftovers.append((i, p.text[:60]))
    c.check(not leftovers, f"Найдены неразобранные шаблоны/пометки: {leftovers[:3]}")

    # TOC поле и записи
    body_xml = doc.element.body.xml
    c.check("TOC \\o" in body_xml or "TOC \\\\o" in body_xml or "TOC" in body_xml and "instrText" in body_xml,
            "В документе не найдено поле TOC")
    toc_entries: list[str] = []
    idx_content = None
    first_h1_after_toc = None
    for i, t in enumerate(texts):
        if t == "СОДЕРЖАНИЕ":
            idx_content = i
            break
    if idx_content is None:
        c.fail("Не найден заголовок СОДЕРЖАНИЕ")
    else:
        for i in range(idx_content + 1, len(paragraphs)):
            if is_heading(paragraphs[i], 1):
                first_h1_after_toc = i
                break
        if first_h1_after_toc is not None:
            toc_entries = [texts[i] for i in range(idx_content + 1, first_h1_after_toc) if texts[i]]
        else:
            c.fail("После СОДЕРЖАНИЯ не найден первый раздел")
    c.check(bool(toc_entries), "Содержание пусто (поле TOC не обновлено)")
    if toc_entries:
        with_page = [e for e in toc_entries if re.search(r"\d+\s*$", e)]
        c.check(len(with_page) >= max(10, len(toc_entries) - 2),
                "В содержании не у всех записей есть номера страниц")
        actual_headings = []
        for p, t in zip(paragraphs, texts):
            if t and (is_heading(p, 1) or is_heading(p, 2)):
                if t.upper() in ("СОДЕРЖАНИЕ", "ЗАДАНИЕ", "АННОТАЦИЯ"):
                    continue
                actual_headings.append(t)
        toc_norm = [re.sub(r"[\t. ]*\d+\s*$", "", e).strip() for e in toc_entries]
        toc_join = " | ".join(norm(x) for x in toc_norm)
        missing = [h for h in actual_headings if norm(h) not in toc_join]
        c.check(not missing, f"В содержании отсутствуют заголовки ({len(missing)}): {missing[:3]}")
        c.info["toc_entries"] = len(toc_entries)
        c.info["headings_l12"] = len(actual_headings)

    # Рисунки и таблицы: нумерация по разделам, подписи, ссылки
    main_figs: dict[str, list[int]] = {}
    main_tabs: dict[str, list[int]] = {}
    for i in range(app_a_idx):
        p = paragraphs[i]
        style = p.style.name if p.style is not None else ""
        if style == "Source Code":
            continue
        m = TABLE_CAPTION_RE.match(texts[i])
        if m:
            main_tabs.setdefault(m.group(1), []).append(int(m.group(2)))
        m = FIGURE_CAPTION_RE.match(texts[i])
        if m:
            main_figs.setdefault(m.group(1), []).append(int(m.group(2)))
    for chap, nums in main_tabs.items():
        c.check(nums == list(range(1, len(nums) + 1)),
                f"Нумерация таблиц раздела {chap} нарушена: {nums}")
    for chap, nums in main_figs.items():
        c.check(nums == list(range(1, len(nums) + 1)),
                f"Нумерация рисунков раздела {chap} нарушена: {nums}")
    caption_texts = {texts[i] for i in range(app_a_idx)
                     if TABLE_CAPTION_RE.match(texts[i]) or FIGURE_CAPTION_RE.match(texts[i])}
    main_prose_parts = []
    for i in range(app_a_idx):
        if texts[i] in caption_texts:
            continue
        style = paragraphs[i].style.name if paragraphs[i].style is not None else ""
        if style == "Source Code":
            continue
        main_prose_parts.append(paragraphs[i].text)
    prose = " ".join(main_prose_parts)
    low = prose.lower()
    for chap, nums in main_figs.items():
        for n in nums:
            refs = len(re.findall(rf"рисун\w*\s+{chap}\.{n}\b", low))
            c.check(refs >= 1, f"Нет ссылки в тексте на рисунок {chap}.{n}")
    for chap, nums in main_tabs.items():
        for n in nums:
            refs = len(re.findall(rf"таблиц\w*\s+{chap}\.{n}\b", low))
            c.check(refs >= 1, f"Нет ссылки в тексте на таблицу {chap}.{n}")
    c.info["figures_main"] = sum(len(v) for v in main_figs.values())
    c.info["tables_main"] = sum(len(v) for v in main_tabs.values())
    c.info["figures_by_chapter"] = {k: len(v) for k, v in main_figs.items()}
    c.info["tables_by_chapter"] = {k: len(v) for k, v in main_tabs.items()}

    # Источники
    try:
        src_start = next(i for i, t in enumerate(texts)
                         if t == "СПИСОК ИСПОЛЬЗОВАННЫХ ИСТОЧНИКОВ")
        src_end = next(i for i in range(src_start + 1, len(paragraphs))
                       if is_heading(paragraphs[i], 1))
        source_items = []
        for i in range(src_start + 1, src_end):
            p = paragraphs[i]
            if not texts[i]:
                continue
            ppr = p._p.pPr
            has_num = ppr is not None and ppr.find(
                "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}numPr") is not None
            if has_num or re.match(r"^\d+[.)]\s", texts[i]):
                source_items.append(texts[i])
        c.info["sources"] = len(source_items)
        c.check(len(source_items) >= 10, f"Слишком мало источников: {len(source_items)}")
        bad_sources = [s for s in source_items
                       if not any(mark in s for mark in ("URL:", "ISBN", "Текст :", "Электронный ресурс"))]
        c.check(not bad_sources, f"Источники без библиографических признаков: {bad_sources[:2]}")
        cited: set[int] = set()
        for i in range(0, src_start):
            style = paragraphs[i].style.name if paragraphs[i].style is not None else ""
            if style == "Source Code":
                continue
            for m in re.finditer(r"\[(\d+)\]", paragraphs[i].text):
                cited.add(int(m.group(1)))
        if source_items:
            n_src = len(source_items)
            bad_cites = [n for n in cited if n < 1 or n > n_src]
            c.check(not bad_cites, f"Ссылки на несуществующие источники: {bad_cites[:5]}")
            missing_cites = [n for n in range(1, n_src + 1) if n not in cited]
            c.check(not missing_cites, f"Источники без ссылки в тексте: {missing_cites[:5]}")
            stats_path = ROOT / "build" / "report_stats.json"
            if stats_path.exists():
                stats = json.loads(stats_path.read_text(encoding="utf-8"))
                c.check(len(source_items) == len(stats.get("sources", [])),
                        f"Число источников в DOCX ({len(source_items)}) не совпадает с подготовленным ({len(stats.get('sources', []))})")
    except StopIteration:
        c.fail("Не найден список использованных источников")

    # Подраздел 4.4
    sec44_text = None
    for i, p in enumerate(paragraphs):
        if is_heading(p, 2) and texts[i].startswith("4.4 "):
            parts = []
            for j in range(i + 1, len(paragraphs)):
                if is_heading(paragraphs[j], 1) or is_heading(paragraphs[j], 2):
                    break
                parts.append(paragraphs[j].text)
            sec44_text = " ".join(parts)
            break
    c.check(sec44_text is not None, "Не найден подраздел 4.4")
    if sec44_text is not None:
        low44 = sec44_text.lower().replace("\u00a0", " ")
        c.check(len(norm(sec44_text)) > 800, "Подраздел 4.4 слишком короткий")
        for needle in ("9 ч 51 мин", "99,76", "7100", "17700", "1100", "3500", "100",
                       "17", "0 инцидент"):
            c.check(needle in low44, f"В подразделе 4.4 не найдено ожидаемое значение: {needle}")
        for exact in ("7104", "17760", "1184", "3552", "135"):
            c.check(exact not in sec44_text, f"В подразделе 4.4 не округлён счётчик: {exact}")
        c.check("long_measurement_summary.json" in sec44_text,
                "В примечании к 4.4 нет ссылки на long_measurement_summary.json")

    # Таблица 4.1: 8 граф по DOC-05, сценарии S-01–S-20, продолжения
    exp_hdr = ["Номер теста", "Проверяемая функция", "Начальные условия", "Входные данные",
               "Шаги", "Ожидаемый результат", "Фактический результат", "Статус"]
    tables_41 = [t for t in doc.tables if t.rows and norm(t.rows[0].cells[0].text) == "Номер теста"]
    c.check(bool(tables_41), "В DOCX не найдена таблица 4.1 тестовых сценариев")
    for tb in tables_41:
        hdr = [norm(c.text) for c in tb.rows[0].cells]
        c.check(len(hdr) == 8 and hdr == exp_hdr,
                f"Таблица 4.1 должна иметь 8 граф по DOC-05, получено {len(hdr)}: {hdr[:3]}")
    s_ids = set()
    for tb in tables_41:
        for row in tb.rows[1:]:
            first = norm(row.cells[0].text)
            if re.fullmatch(r"S-\d\d", first):
                s_ids.add(first)
    missing_s = [f"S-{i:02d}" for i in range(1, 21) if f"S-{i:02d}" not in s_ids]
    c.check(not missing_s, f"В таблице 4.1 не хватает сценариев: {missing_s}")
    c.check(sum(1 for t in texts if t.startswith("Продолжение таблицы 4.1")) >= 1,
            "Нет подписей «Продолжение таблицы 4.1»")
    c.info["table41_rows"] = len(s_ids)

    # Расшифровки сокращений при первом употреблении (в тексте и таблицах)
    all_doc_text = " ".join(texts) + " " + " ".join(
        cell.text for tb in doc.tables for row in tb.rows for cell in row.cells
    )
    expansions = [
        "Domain Name System", "Internet Control Message Protocol", "Transmission Control Protocol",
        "HyperText Transfer Protocol", "Transport Layer Security", "JavaScript Object Notation",
        "Comma-Separated Values", "Simple Mail Transfer Protocol", "Content Security Policy",
        "Cross-Site Request Forgery", "Cross-Site Scripting", "Password-Based Key Derivation Function 2",
        "Write-Ahead Logging", "операционной системы", "оперативная память", "программного обеспечения",
        "системы управления базами данных",
    ]
    missing_exp = [e for e in expansions if e not in all_doc_text]
    c.check(not missing_exp, f"Нет расшифровок сокращений: {missing_exp}")
    md05 = ROOT / "docs" / "report_src" / "05_тестирование_и_оценка.md"
    if md05.exists():
        md05_text = md05.read_text(encoding="utf-8")
        c.check("<!-- Подраздел 4.4 заполняет Писатель -->" not in md05_text,
                "В главе 05 остался маркер подраздела 4.4")
        c.check("4.4 Оценка соответствия требованиям" in md05_text,
                "В главе 05 не найден подраздел 4.4")
    else:
        c.fail("Не найден файл docs/report_src/05_тестирование_и_оценка.md")

    # Фрагменты кода главы 3 — дословно
    md04_path = ROOT / "docs" / "report_src" / "04_технологический_раздел.md"
    code_fragments: list[tuple[str, str]] = []
    if md04_path.exists():
        md04 = md04_path.read_text(encoding="utf-8")
        for m in re.finditer(r"```(python|javascript)\n(.*?)\n```", md04, re.DOTALL):
            code_fragments.append((m.group(1), m.group(2)))
    source_texts: list[str] = []
    for directory in ("monitor", "demo"):
        for p in sorted((ROOT / directory).rglob("*")):
            if p.is_file() and p.suffix in (".py", ".js"):
                source_texts.append(p.read_text(encoding="utf-8").replace("\r\n", "\n"))
    matched = 0
    for lang, block in code_fragments:
        normalized = block.replace("\r\n", "\n").strip("\n")
        if any(normalized in src.replace("\r\n", "\n") for src in source_texts):
            matched += 1
        else:
            c.fail(f"Фрагмент кода ({lang}) не найден дословно: {normalized.splitlines()[0][:70]}")
    c.info["code_fragments"] = len(code_fragments)
    c.info["code_fragments_verbatim"] = matched
    c.check(len(code_fragments) >= 6,
            f"В главе 3 слишком мало фрагментов кода: {len(code_fragments)}")

    # Матрица трассируемости: полный md и приложение Ж
    trace_md = (ROOT / "docs" / "traceability.md").read_text(encoding="utf-8")
    trace_rows = [ln for ln in trace_md.splitlines()
                  if ln.strip().startswith("|") and not re.match(r"^\|[\s\-:|]+\|?\s*$", ln.strip())]
    empty_md_rows = []
    for ln in trace_rows[1:]:
        cells = [cell.strip() for cell in ln.strip().strip("|").split("|")]
        if len(cells) >= 4 and (not cells[-1] or cells[-1] in ("", "-")):
            empty_md_rows.append(ln[:60])
    c.check(not empty_md_rows,
            f"В docs/traceability.md есть строки с пустым столбцом теста: {len(empty_md_rows)}")
    c.info["traceability_rows"] = len(trace_rows) - 1
    trace_table = None
    appendix_d_ok = False
    for table in doc.tables:
        if table.rows and "Требования" in table.rows[0].cells[0].text:
            trace_table = table
        if table.rows and any("Тестов" in c.text for c in table.rows[0].cells):
            appendix_d_ok = True
    if c.check(trace_table is not None, "В DOCX не найдена таблица матрицы трассируемости (приложение Ж)"):
        empty_cells = 0
        for row in trace_table.rows[1:]:
            cells = [cell.text.strip() for cell in row.cells]
            if any(not x for x in cells):
                empty_cells += 1
        c.check(empty_cells == 0, f"В приложении Ж пустые ячейки в {empty_cells} строках")
    c.check(appendix_d_ok, "В приложении Д не найдена таблица с итогами тестов")

    # Старые файлы не должны оставаться в docs
    for old_name in ("Пояснительная_записка.docx", "Пояснительная_записка.pdf"):
        if (ROOT / "docs" / old_name).exists():
            c.warn(f"Старый файл ещё в docs: {old_name} (перенести в build/old_note/)")

    # Итоги
    print("=== ИТОГИ ПРОВЕРКИ КУРСОВОЙ РАБОТЫ ===")
    print(f"Страниц всего (с приложениями): {pdf_pages or args.total_pages}")
    print(f"Страниц до приложений:          {pages_before}")
    print(f"Первая напечатанная страница:   {c.info.get('intro_page')} (номер {c.info.get('first_printed_page_number')})")
    print(f"Рисунков (основная часть):      {c.info.get('figures_main', 0)} {c.info.get('figures_by_chapter', {})}")
    print(f"Таблиц (основная часть):        {c.info.get('tables_main', 0)} {c.info.get('tables_by_chapter', {})}")
    print(f"Источников:                     {c.info.get('sources', 0)}")
    print(f"Записей содержания:             {c.info.get('toc_entries', 0)} (заголовков: {c.info.get('headings_l12', 0)})")
    print(f"Фрагментов кода главы 3:        {c.info.get('code_fragments', 0)} (дословно: {c.info.get('code_fragments_verbatim', 0)})")
    print(f"Строк матрицы трассируемости:   {c.info.get('traceability_rows', 0)}")
    print(f"Неразобранных шаблонов:         {len(leftovers)}")
    if c.warnings:
        print("Предупреждения:")
        for w in c.warnings:
            print("  -", w)
    if c.errors:
        print(f"ОШИБКИ ({len(c.errors)}):")
        for e in c.errors:
            print("  -", e)
        return 1
    print("Все проверки пройдены.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
