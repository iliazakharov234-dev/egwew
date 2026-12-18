#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Постобработка документа Word курсовой работы (оформление по эталону).

Добавляет титульный лист (из docs/report_title.docx), страницу ЗАДАНИЕ,
страницу СОДЕРЖАНИЕ с полем TOC, секции с нумерацией страниц с ВВЕДЕНИЯ
(титул, задание и содержание — без номеров), оформляет основной текст,
заголовки, таблицы 12 pt, рисунки, списки, источники и приложения А–Ж.

Запуск: python tools/postprocess_docx.py --input build/report_raw.docx \
    --output docs/Курсовая_работа_Захаров.docx
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from pathlib import Path
from typing import Any, Iterator

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from docx.table import Table
from docx.text.paragraph import Paragraph

ROOT = Path(__file__).resolve().parent.parent

FONT = "Times New Roman"
BLACK = RGBColor(0, 0, 0)

# Поля эталона (см):
MARGINS_FRONT = (2.25, 1.25, 1.83, 2.36)       # основная часть, задание, содержание
MARGINS_TITLE = (3.0, 1.5, 2.0, 2.0)           # титульный лист по Титульник.docx
MARGINS_APPENDIX = (3.0, 1.5, 2.0, 2.0)        # приложения по эталону
FOOTER_DISTANCE_TWIPS = 1116                   # 1,97 см
TEXT_WIDTH_FRONT_TWIPS = round((21.0 - 2.25 - 1.25) / 2.54 * 1440)   # 9921
TEXT_WIDTH_APPENDIX_TWIPS = round((21.0 - 3.0 - 1.5) / 2.54 * 1440)  # 9354

TABLE_CAPTION_RE = re.compile(r"^Таблица\s+\d+\.\d+\s*[–-]")
CONT_TABLE_RE = re.compile(r"^Продолжение таблицы\s+\d+\.\d+")
FIGURE_CAPTION_RE = re.compile(r"^Рисунок\s+\d+\.\d+\s*[–-]")
TABLE_APPENDIX_RE = re.compile(r"^Таблица\s+[А-ЯЁ]\.\d+\s*[–-]")
FIG_APPENDIX_RE = re.compile(r"^Рисунок\s+[А-ЯЁ]\.\d+\s*[–-]")
LISTING_CAPTION_RE = re.compile(r"^Листинг\s+[А-ЯЁ]\.\d+")


def twips(cm: float) -> int:
    return int(round(cm / 2.54 * 1440))


def iter_block_items(doc: Any) -> Iterator[Any]:
    """Итерирует абзацы и таблицы тела документа в порядке следования."""
    parent_elm = doc.element.body
    for child in list(parent_elm.iterchildren()):
        if child.tag == qn("w:p"):
            yield Paragraph(child, doc)
        elif child.tag == qn("w:tbl"):
            yield Table(child, doc)


def set_run_font(run: Any, name: str = FONT, size: float | None = None,
                 bold: bool | None = None, italic: bool | None = None) -> None:
    run.font.name = name
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rfonts.set(qn(attr), name)
    if size is not None:
        run.font.size = Pt(size)
        szcs = rpr.find(qn("w:szCs"))
        if szcs is None:
            szcs = OxmlElement("w:szCs")
            rpr.append(szcs)
        szcs.set(qn("w:val"), str(int(round(size * 2))))
    if bold is not None:
        run.font.bold = bold
    if italic is not None:
        run.font.italic = italic
    run.font.color.rgb = BLACK


def set_paragraph_spacing(paragraph: Any, *, before: float = 0.0, after: float = 0.0,
                          line: float = 1.0, exact: float | None = None) -> None:
    pf = paragraph.paragraph_format
    pf.space_before = Pt(before)
    pf.space_after = Pt(after)
    if exact is not None:
        pf.line_spacing = Pt(exact)
        pf.line_spacing_rule = WD_LINE_SPACING.EXACTLY
    else:
        pf.line_spacing = line
        pf.line_spacing_rule = WD_LINE_SPACING.SINGLE if line == 1.0 else WD_LINE_SPACING.MULTIPLE


def has_drawing(paragraph: Any) -> bool:
    p = paragraph._p
    return bool(p.findall(".//" + qn("w:drawing"))) or bool(p.findall(".//" + qn("w:pict")))


def has_numbering(paragraph: Any) -> bool:
    ppr = paragraph._p.pPr
    return ppr is not None and ppr.find(qn("w:numPr")) is not None


def is_heading(paragraph: Any, level: int | None = None) -> bool:
    try:
        name = paragraph.style.name if paragraph.style is not None else ""
    except Exception:
        return False
    if not name.startswith("Heading "):
        return False
    return True if level is None else name == f"Heading {level}"


def make_sectpr(margins: tuple[float, float, float, float],
                footer_twips: int = FOOTER_DISTANCE_TWIPS) -> Any:
    left, right, top, bottom = margins
    sect = OxmlElement("w:sectPr")
    pgsz = OxmlElement("w:pgSz")
    pgsz.set(qn("w:w"), "11906")
    pgsz.set(qn("w:h"), "16838")
    sect.append(pgsz)
    pgmar = OxmlElement("w:pgMar")
    pgmar.set(qn("w:top"), str(twips(top)))
    pgmar.set(qn("w:right"), str(twips(right)))
    pgmar.set(qn("w:bottom"), str(twips(bottom)))
    pgmar.set(qn("w:left"), str(twips(left)))
    pgmar.set(qn("w:header"), "0")
    pgmar.set(qn("w:footer"), str(footer_twips))
    pgmar.set(qn("w:gutter"), "0")
    sect.append(pgmar)
    cols = OxmlElement("w:cols")
    cols.set(qn("w:space"), "708")
    sect.append(cols)
    grid = OxmlElement("w:docGrid")
    grid.set(qn("w:linePitch"), "381")
    sect.append(grid)
    return sect


def ensure_ppr(p_el: Any) -> Any:
    ppr = p_el.find(qn("w:pPr"))
    if ppr is None:
        ppr = OxmlElement("w:pPr")
        p_el.insert(0, ppr)
    return ppr


def attach_sectpr(p_el: Any, sect_pr: Any) -> None:
    ppr = ensure_ppr(p_el)
    for old in ppr.findall(qn("w:sectPr")):
        ppr.remove(old)
    ppr.append(sect_pr)


def replace_paragraph_text(paragraph: Any, text: str, *, bold: bool = False,
                           size: float = 14.0) -> None:
    for r in list(paragraph.runs):
        r._element.getparent().remove(r._element)
    run = paragraph.add_run(text)
    set_run_font(run, FONT, size, bold=bold)


def add_page_field_paragraph(footer: Any) -> None:
    ftr = footer._element
    for p in list(ftr.findall(qn("w:p"))):
        ftr.remove(p)
    p = OxmlElement("w:p")
    ppr = OxmlElement("w:pPr")
    jc = OxmlElement("w:jc")
    jc.set(qn("w:val"), "center")
    ppr.append(jc)
    spacing = OxmlElement("w:spacing")
    spacing.set(qn("w:before"), "0")
    spacing.set(qn("w:after"), "0")
    spacing.set(qn("w:line"), "240")
    spacing.set(qn("w:lineRule"), "auto")
    ppr.append(spacing)
    rpr_p = OxmlElement("w:rPr")
    rfonts = OxmlElement("w:rFonts")
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rfonts.set(qn(attr), FONT)
    rpr_p.append(rfonts)
    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), "28")
    rpr_p.append(sz)
    szcs = OxmlElement("w:szCs")
    szcs.set(qn("w:val"), "28")
    rpr_p.append(szcs)
    ppr.append(rpr_p)
    p.append(ppr)
    fld = OxmlElement("w:fldSimple")
    fld.set(qn("w:instr"), " PAGE ")
    r = OxmlElement("w:r")
    rpr = OxmlElement("w:rPr")
    rfonts = OxmlElement("w:rFonts")
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rfonts.set(qn(attr), FONT)
    rpr.append(rfonts)
    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), "28")
    rpr.append(sz)
    r.append(rpr)
    t = OxmlElement("w:t")
    t.text = "4"
    r.append(t)
    fld.append(r)
    p.append(fld)
    ftr.append(p)


def copy_title_blocks(title_path: Path, title_text: str) -> list[Any]:
    tdoc = Document(str(title_path))
    replaced = False
    for paragraph in tdoc.paragraphs:
        for run in paragraph.runs:
            if "Тема" in run.text:
                run.text = run.text.replace("Тема", title_text)
                replaced = True
                break
        if replaced:
            break
    if not replaced:
        for paragraph in tdoc.paragraphs:
            if paragraph.text.strip() == "Тема":
                if paragraph.runs:
                    paragraph.runs[0].text = title_text
                    for r in paragraph.runs[1:]:
                        r.text = ""
                    replaced = True
                    break
    if not replaced:
        raise RuntimeError("В шаблоне титульного листа не найдена заглушка «Тема»")
    blocks = []
    for child in tdoc.element.body:
        if child.tag == qn("w:sectPr"):
            continue
        blocks.append(copy.deepcopy(child))
    return blocks


def _task_run(p: Any, text: str, *, italic: bool = False, underline: bool = False,
              bold: bool = False, size: float = 13.0) -> None:
    run = p.add_run(text)
    set_run_font(run, FONT, size, bold=bold, italic=italic)
    if underline:
        run.font.underline = True


def build_task_page(meta: dict[str, Any]) -> list[Any]:
    """Страница ЗАДАНИЕ по образцу эталона (бланк-таблица)."""
    tmp = Document()
    for s in tmp.sections:
        s.page_width = Cm(21.0)
        s.page_height = Cm(29.7)
        s.left_margin = Cm(2.25)
        s.right_margin = Cm(1.25)
        s.top_margin = Cm(1.83)
        s.bottom_margin = Cm(2.36)

    def add_par(align, before=0.0, after=0.0, size=14.0, bold=False, text=None):
        p = tmp.add_paragraph()
        pf = p.paragraph_format
        pf.alignment = align
        pf.first_line_indent = Cm(0)
        pf.left_indent = Cm(0)
        pf.right_indent = Cm(0)
        set_paragraph_spacing(p, before=before, after=after, line=1.0)
        if text is not None:
            r = p.add_run(text)
            set_run_font(r, FONT, size, bold=bold)
        return p

    add_par(WD_ALIGN_PARAGRAPH.CENTER, after=0, size=14, text="Институт информатики и телекоммуникаций")
    add_par(WD_ALIGN_PARAGRAPH.CENTER, after=8, size=14, text="Кафедра информационно-управляющих систем")
    add_par(WD_ALIGN_PARAGRAPH.CENTER, after=8, size=14, bold=True, text="ЗАДАНИЕ")

    # Строки таблицы-бланка: (тип, содержимое, граница снизу, размер)
    # тип: "one" — объединённая строка; "two" — две ячейки; "blank" — пустая строка
    inst = meta.get("institution", "")
    student_name = "Захарову Илье Владимировичу"
    group = "БПА23-01"
    discipline = "Компьютерные сети и телекоммуникации"
    theme = "Разработка системы мониторинга сетевой доступности веб-приложения"
    rows: list[dict[str, Any]] = [
        {"kind": "one", "parts": [("на курсовую работу по дисциплине ", False, False), (discipline, True, True)], "border": True},
        {"kind": "one", "parts": [("Обучающемуся ", False, False), (student_name, True, True)], "border": True},
        {"kind": "two", "left": [("Группа ", False, False), (group, True, True)],
         "right": [("Форма обучения ", False, False), ("очная", True, True)], "border": True},
        {"kind": "one", "parts": [("Тема работы: ", False, False), (theme, True, True)], "border": True},
        {"kind": "one", "parts": [("Срок сдачи курсовой работы ", False, False), ("29.12.2026", True, True)], "border": True},
        {"kind": "one", "parts": [("Перечень вопросов, подлежащих разработке при написании теоретической части:", False, False)], "border": True},
        {"kind": "one", "parts": [("1. Анализ предметной области, типовых отказов веб-приложений и существующих решений мониторинга доступности;", True, False)], "border": True},
        {"kind": "one", "parts": [("2. Постановка задачи и функциональные и нефункциональные требования к системе;", True, False)], "border": True},
        {"kind": "one", "parts": [("3. Выбор средств разработки и проектирование архитектуры программной системы;", True, False)], "border": True},
        {"kind": "one", "parts": [("4. Проектирование базы данных, пользовательского интерфейса, REST API и механизмов безопасности.", True, False)], "border": True},
        {"kind": "blank", "border": True},
        {"kind": "one", "parts": [("Перечень вопросов, подлежащих разработке при написании практической части:", False, False)], "border": True},
        {"kind": "one", "parts": [("1. Реализация проверок DNS, ICMP, TCP и HTTP(S), планировщика и пула потоков;", True, False)], "border": True},
        {"kind": "one", "parts": [("2. Реализация автомата состояний цели, инцидентов с порогами N и M и расчёта показателей;", True, False)], "border": True},
        {"kind": "one", "parts": [("3. Реализация хранилища SQLite/WAL, часовых сводок, очистки и резервного копирования;", True, False)], "border": True},
        {"kind": "one", "parts": [("4. Реализация веб-интерфейса, REST API, ролей, безопасности, уведомлений и командной строки;", True, False)], "border": True},
        {"kind": "one", "parts": [("5. Реализация демонстрационного стенда, тестирование, измерения и оценка соответствия требованиям.", True, False)], "border": True},
        {"kind": "blank", "border": True},
        {"kind": "one", "parts": [("Дата выдачи задания: ", False, False), ("01.10.2026", True, True)], "border": True},
        {"kind": "one", "parts": [("Руководитель ", False, False), ("Ярум А.И.", True, True)], "border": True},
        {"kind": "one", "parts": [("(подпись)", False, False)], "border": False, "size": 9.0, "align": "center"},
        {"kind": "one", "parts": [("Задание принял к исполнению (дата) ", False, False), ("01.10.2026", True, True)], "border": True},
        {"kind": "one", "parts": [("(подпись обучающегося, И.О. Фамилия)", False, False)], "border": False, "size": 9.0, "align": "center"},
    ]

    table = tmp.add_table(rows=len(rows), cols=2)
    tbl = table._tbl
    tblPr = tbl.tblPr
    for tag in ("w:tblW", "w:tblInd", "w:tblLayout", "w:tblBorders", "w:tblCellMar", "w:jc"):
        for old in tblPr.findall(qn(tag)):
            tblPr.remove(old)
    tblW = OxmlElement("w:tblW")
    tblW.set(qn("w:w"), "9753")
    tblW.set(qn("w:type"), "dxa")
    tblPr.append(tblW)
    jc = OxmlElement("w:jc")
    jc.set(qn("w:val"), "left")
    tblPr.append(jc)
    tblInd = OxmlElement("w:tblInd")
    tblInd.set(qn("w:w"), "93")
    tblInd.set(qn("w:type"), "dxa")
    tblPr.append(tblInd)
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tblPr.append(layout)
    # Убираем все границы таблицы; линии задаются нижними границами ячеек
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "nil")
        borders.append(el)
    tblPr.append(borders)
    cellmar = OxmlElement("w:tblCellMar")
    for side, w in (("top", "30"), ("left", "57"), ("bottom", "30"), ("right", "57")):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:w"), w)
        el.set(qn("w:type"), "dxa")
        cellmar.append(el)
    tblPr.append(cellmar)
    grid = tbl.tblGrid
    for gc in list(grid.findall(qn("w:gridCol"))):
        grid.remove(gc)
    for width in ("2962", "6791"):
        gc = OxmlElement("w:gridCol")
        gc.set(qn("w:w"), width)
        grid.append(gc)

    def fill_cell(cell: Any, parts: list[tuple[str, bool, bool]], width: str,
                  border: bool, size: float, align: str = "left") -> None:
        tcPr = cell._tc.get_or_add_tcPr()
        for tag in ("w:tcW", "w:tcBorders", "w:tcMar"):
            for old in tcPr.findall(qn(tag)):
                tcPr.remove(old)
        tcW = OxmlElement("w:tcW")
        tcW.set(qn("w:w"), width)
        tcW.set(qn("w:type"), "dxa")
        tcPr.append(tcW)
        if border:
            tcb = OxmlElement("w:tcBorders")
            bottom = OxmlElement("w:bottom")
            bottom.set(qn("w:val"), "single")
            bottom.set(qn("w:sz"), "4")
            bottom.set(qn("w:space"), "0")
            bottom.set(qn("w:color"), "000000")
            tcb.append(bottom)
            tcPr.append(tcb)
        p = cell.paragraphs[0]
        for extra in cell.paragraphs[1:]:
            extra._p.getparent().remove(extra._p)
        pPr = p._p.get_or_add_pPr()
        pPr.clear()
        jc = OxmlElement("w:jc")
        jc.set(qn("w:val"), "center" if align == "center" else "both")
        pPr.append(jc)
        spacing = OxmlElement("w:spacing")
        spacing.set(qn("w:before"), "30")
        spacing.set(qn("w:after"), "30")
        spacing.set(qn("w:line"), "240")
        spacing.set(qn("w:lineRule"), "auto")
        pPr.append(spacing)
        ind = OxmlElement("w:ind")
        ind.set(qn("w:left"), "57")
        ind.set(qn("w:firstLine"), "0")
        pPr.append(ind)
        for text, italic, underline in parts:
            r = p.add_run(text)
            set_run_font(r, FONT, size, italic=italic)
            if underline:
                r.font.underline = True

    for ri, spec in enumerate(rows):
        tr = table.rows[ri]._tr
        trPr = tr.get_or_add_trPr()
        for old in trPr.findall(qn("w:trHeight")):
            trPr.remove(old)
        if spec["kind"] == "blank":
            h = OxmlElement("w:trHeight")
            h.set(qn("w:val"), "360")
            trPr.append(h)
        size = float(spec.get("size", 13.0))
        align = spec.get("align", "left")
        if spec["kind"] == "two":
            c0, c1 = table.cell(ri, 0), table.cell(ri, 1)
            fill_cell(c0, spec["left"], "2962", bool(spec.get("border", True)), size)
            fill_cell(c1, spec["right"], "6791", bool(spec.get("border", True)), size)
        else:
            cell = table.cell(ri, 0).merge(table.cell(ri, 1))
            parts = spec.get("parts", [])
            fill_cell(cell, parts, "9753", bool(spec.get("border", True)), size, align)

    # Минимальный завершающий абзац (к нему крепится разрыв секции)
    endp = tmp.add_paragraph()
    endpf = endp.paragraph_format
    endpf.alignment = WD_ALIGN_PARAGRAPH.LEFT
    endpf.first_line_indent = Cm(0)
    endpf.space_before = Pt(0)
    endpf.space_after = Pt(0)
    endpf.line_spacing = Pt(1)
    endpf.line_spacing_rule = WD_LINE_SPACING.EXACTLY
    er = endp.add_run("")
    set_run_font(er, FONT, 1.0)

    return [copy.deepcopy(c) for c in tmp.element.body if c.tag != qn("w:sectPr")]


def build_toc_page() -> list[Any]:
    """Заголовок СОДЕРЖАНИЕ и абзац с полем TOC (обновляется в Word)."""
    from docx import Document as Doc
    tmp = Doc()
    # Заголовок
    p = tmp.add_paragraph()
    pf = p.paragraph_format
    pf.alignment = WD_ALIGN_PARAGRAPH.LEFT
    pf.first_line_indent = Cm(0)
    pf.left_indent = Cm(0)
    set_paragraph_spacing(p, before=0, after=12, line=1.0)
    r = p.add_run("СОДЕРЖАНИЕ")
    set_run_font(r, FONT, 14.0, bold=True)

    p2 = tmp.add_paragraph()
    pf2 = p2.paragraph_format
    pf2.alignment = WD_ALIGN_PARAGRAPH.LEFT
    pf2.first_line_indent = Cm(0)
    pf2.left_indent = Cm(0)
    set_paragraph_spacing(p2, before=0, after=0, line=1.0)
    pel = p2._p
    for child in list(pel):
        pel.remove(child)
    ppr = OxmlElement("w:pPr")
    spacing = OxmlElement("w:spacing")
    spacing.set(qn("w:before"), "0")
    spacing.set(qn("w:after"), "0")
    spacing.set(qn("w:line"), "240")
    spacing.set(qn("w:lineRule"), "auto")
    ppr.append(spacing)
    pel.append(ppr)
    r1 = OxmlElement("w:r")
    fc1 = OxmlElement("w:fldChar")
    fc1.set(qn("w:fldCharType"), "begin")
    fc1.set(qn("w:dirty"), "true")
    r1.append(fc1)
    r2 = OxmlElement("w:r")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = ' TOC \\o "1-2" \\h \\z \\u '
    r2.append(instr)
    r3 = OxmlElement("w:r")
    fc2 = OxmlElement("w:fldChar")
    fc2.set(qn("w:fldCharType"), "separate")
    r3.append(fc2)
    r4 = OxmlElement("w:r")
    t = OxmlElement("w:t")
    t.text = "Содержание обновляется при сборке (Word)."
    r4.append(t)
    r5 = OxmlElement("w:r")
    fc3 = OxmlElement("w:fldChar")
    fc3.set(qn("w:fldCharType"), "end")
    r5.append(fc3)
    for r in (r1, r2, r3, r4, r5):
        pel.append(r)
    return [copy.deepcopy(c) for c in tmp.element.body if c.tag != qn("w:sectPr")]


def set_table_borders(table: Any) -> None:
    tbl_pr = table._tbl.tblPr
    for old in tbl_pr.findall(qn("w:tblBorders")):
        tbl_pr.remove(old)
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "4")
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), "000000")
        borders.append(el)
    tbl_pr.append(borders)


def _column_widths(table: Table, target: int) -> list[int]:
    """Подбирает ширины столбцов по объёму текста (сумма = target twips)."""
    ncols = len(table.columns)
    if ncols == 0:
        return []
    col_texts: list[list[str]] = [[] for _ in range(ncols)]
    for ri, row in enumerate(table.rows):
        cells = row.cells
        for ci in range(ncols):
            if ci < len(cells):
                txt = " ".join(cells[ci].text.split())
                col_texts[ci].append(txt)
    weights: list[float] = []
    mins: list[float] = []
    for ci in range(ncols):
        vals = col_texts[ci][1:] or col_texts[ci]
        avg = sum(len(v) for v in vals) / max(1, len(vals))
        hdr = len(col_texts[ci][0]) if col_texts[ci] else 0
        w = max(4.0, min(95.0, 0.75 * avg + 0.25 * hdr))
        weights.append(w)
        if ncols == 2 and ci == 0:
            mins.append(twips(4.2))
        elif ncols == 3 and ci == 0:
            mins.append(twips(3.1))
        elif avg <= 10.0:
            mins.append(twips(1.9 if ncols > 3 else 1.8))
        else:
            mins.append(twips(1.8))
    maxs = [target * (0.44 if ncols > 2 else 0.85) for _ in range(ncols)]
    total_w = sum(weights) or 1.0
    widths = [target * w / total_w for w in weights]
    # Итеративно удерживаем минимумы и максимумы, перераспределяя остаток
    for _ in range(20):
        clamped = False
        for i in range(ncols):
            if widths[i] < mins[i]:
                widths[i] = mins[i]
                clamped = True
            elif widths[i] > maxs[i]:
                widths[i] = maxs[i]
                clamped = True
        free = [i for i in range(ncols) if mins[i] < widths[i] < maxs[i]]
        fixed_sum = sum(widths[i] for i in range(ncols) if i not in free)
        if not free:
            break
        free_sum = sum(weights[i] for i in free)
        rem = max(0.0, target - fixed_sum)
        new_free = {i: rem * weights[i] / free_sum for i in free}
        for i, val in new_free.items():
            widths[i] = val
        if not clamped:
            break
    result = [int(round(w)) for w in widths]
    diff = target - sum(result)
    if result:
        result[-1] += diff
    return result


def format_table(table: Any, in_appendix: bool) -> None:
    tbl = table._tbl
    tbl_pr = tbl.tblPr
    total_width = TEXT_WIDTH_APPENDIX_TWIPS if in_appendix else TEXT_WIDTH_FRONT_TWIPS
    target_width = total_width - 93
    new_vals = _column_widths(table, target_width)
    # Ширины столбцов: синхронизируем gridCol и tcW по расчётным значениям
    grid = tbl.tblGrid
    if grid is not None:
        cols = grid.findall(qn("w:gridCol"))
        while len(cols) < len(new_vals):
            gc = OxmlElement("w:gridCol")
            grid.append(gc)
            cols = grid.findall(qn("w:gridCol"))
        for gc, v in zip(cols, new_vals):
            gc.set(qn("w:w"), str(v))
    for tag in ("w:tblW", "w:tblInd", "w:jc", "w:tblBorders", "w:tblLayout", "w:tblCellMar", "w:tblLook", "w:tblStyle"):
        for old in tbl_pr.findall(qn(tag)):
            tbl_pr.remove(old)
    tblW = OxmlElement("w:tblW")
    tblW.set(qn("w:w"), str(target_width))
    tblW.set(qn("w:type"), "dxa")
    tbl_pr.append(tblW)
    jc = OxmlElement("w:jc")
    jc.set(qn("w:val"), "left")
    tbl_pr.append(jc)
    tblInd = OxmlElement("w:tblInd")
    tblInd.set(qn("w:w"), "93")
    tblInd.set(qn("w:type"), "dxa")
    tbl_pr.append(tblInd)
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "4")
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), "000000")
        borders.append(el)
    tbl_pr.append(borders)
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tbl_pr.append(layout)
    cellmar = OxmlElement("w:tblCellMar")
    for side, w in (("top", "25"), ("left", "70"), ("bottom", "25"), ("right", "70")):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:w"), w)
        el.set(qn("w:type"), "dxa")
        cellmar.append(el)
    tbl_pr.append(cellmar)

    nrows = len(table.rows)
    for ri, row in enumerate(table.rows):
        trPr = row._tr.get_or_add_trPr()
        for old in trPr.findall(qn("w:trHeight")):
            trPr.remove(old)
        if trPr.find(qn("w:cantSplit")) is None:
            trPr.append(OxmlElement("w:cantSplit"))
        if ri == 0 and trPr.find(qn("w:tblHeader")) is None:
            trPr.append(OxmlElement("w:tblHeader"))
        for ci, cell in enumerate(row.cells):
            tcPr = cell._tc.get_or_add_tcPr()
            for tag in ("w:shd", "w:vAlign"):
                for old in tcPr.findall(qn(tag)):
                    tcPr.remove(old)
            # Ширина ячейки по столбцу (с учётом объединённых ячеек)
            if ci < len(new_vals):
                for old in tcPr.findall(qn("w:tcW")):
                    tcPr.remove(old)
                tcW = OxmlElement("w:tcW")
                span = tcPr.find(qn("w:gridSpan"))
                if span is not None:
                    try:
                        nspan = int(span.get(qn("w:val")) or 1)
                    except Exception:
                        nspan = 1
                    width = sum(new_vals[ci:ci + nspan])
                else:
                    width = new_vals[ci]
                tcW.set(qn("w:w"), str(width))
                tcW.set(qn("w:type"), "dxa")
                tcPr.append(tcW)
            for paragraph in cell.paragraphs:
                pf = paragraph.paragraph_format
                pf.alignment = WD_ALIGN_PARAGRAPH.LEFT
                pf.first_line_indent = Cm(0)
                pf.left_indent = Cm(0)
                pf.right_indent = Cm(0)
                set_paragraph_spacing(paragraph, before=0, after=0, line=1.0)
                for run in paragraph.runs:
                    set_run_font(run, FONT, 12.0, bold=(False if ri == 0 else None))


def format_headings_and_body(doc: Document) -> None:
    started = False
    in_appendix = False
    current_h1 = ""
    first_main_h1 = True
    first_appendix = True
    prev_appendix_marker = False
    paragraphs_to_remove: list[Any] = []

    for block in iter_block_items(doc):
        if isinstance(block, Table):
            if started:
                format_table(block, in_appendix)
            continue
        paragraph = block
        p_el = paragraph._p
        try:
            style_name = paragraph.style.name if paragraph.style is not None else ""
        except Exception:
            style_name = ""
        text = paragraph.text.strip()

        if not started:
            if style_name == "Heading 1" and text.upper() == "ВВЕДЕНИЕ":
                started = True
            else:
                continue

        if not text and not has_drawing(paragraph):
            paragraphs_to_remove.append(p_el)
            continue

        pf = paragraph.paragraph_format

        # Заголовок приложения: ПРИЛОЖЕНИЕ X (справа) и название (слева)
        if prev_appendix_marker and style_name != "Heading 1":
            upper = text.upper()
            replace_paragraph_text(paragraph, upper, bold=True, size=14.0)
            pf.alignment = WD_ALIGN_PARAGRAPH.LEFT
            pf.first_line_indent = Cm(0)
            pf.left_indent = Cm(0)
            pf.right_indent = Cm(0)
            set_paragraph_spacing(paragraph, before=0, after=12, line=1.0)
            pf.keep_with_next = True
            prev_appendix_marker = False
            continue

        if style_name == "Heading 1":
            upper = text.upper()
            if upper.startswith("ПРИЛОЖЕНИЕ "):
                replace_paragraph_text(paragraph, upper, bold=True, size=14.0)
                pf.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                pf.first_line_indent = Cm(0)
                pf.left_indent = Cm(0)
                pf.right_indent = Cm(0)
                set_paragraph_spacing(paragraph, before=0, after=6, line=1.0)
                pf.keep_with_next = True
                pf.page_break_before = not first_appendix
                first_appendix = False
                in_appendix = True
                current_h1 = upper
                prev_appendix_marker = True
            else:
                m = re.match(r"^(\d+)\s+(.+)$", upper)
                if m:
                    upper = f"{m.group(1)}. {m.group(2)}"
                replace_paragraph_text(paragraph, upper, bold=True, size=14.0)
                pf.alignment = WD_ALIGN_PARAGRAPH.LEFT
                pf.first_line_indent = Cm(0)
                pf.left_indent = Cm(0.5) if m else Cm(0)
                pf.right_indent = Cm(0)
                set_paragraph_spacing(paragraph, before=0, after=18 if m else 12, line=1.0)
                pf.keep_with_next = True
                if first_main_h1 and upper == "ВВЕДЕНИЕ":
                    pf.page_break_before = False
                else:
                    pf.page_break_before = True
                first_main_h1 = False
                in_appendix = False
                current_h1 = upper
                prev_appendix_marker = False
            continue

        if style_name in ("Heading 2", "Heading 3"):
            replace_paragraph_text(paragraph, text, bold=True, size=14.0)
            pf.alignment = WD_ALIGN_PARAGRAPH.LEFT
            pf.first_line_indent = Cm(1.25)
            pf.left_indent = Cm(0)
            pf.right_indent = Cm(0)
            if style_name == "Heading 2":
                set_paragraph_spacing(paragraph, before=8, after=4, line=1.0)
            else:
                set_paragraph_spacing(paragraph, before=6, after=2, line=1.0)
            pf.keep_with_next = True
            continue

        if style_name == "Source Code":
            size = 10.0
            if in_appendix:
                size = 7.8 if current_h1.startswith("ПРИЛОЖЕНИЕ Е") else 8.5
            pf.alignment = WD_ALIGN_PARAGRAPH.LEFT
            pf.first_line_indent = Cm(0)
            pf.left_indent = Cm(1.25)
            pf.right_indent = Cm(0)
            pf.keep_together = False
            set_paragraph_spacing(paragraph, before=0, after=0, line=1.0)
            for run in paragraph.runs:
                set_run_font(run, FONT, size, bold=False, italic=True)
            continue

        if has_drawing(paragraph):
            pf.alignment = WD_ALIGN_PARAGRAPH.CENTER
            pf.first_line_indent = Cm(0)
            pf.left_indent = Cm(0)
            pf.right_indent = Cm(0)
            pf.keep_with_next = True
            set_paragraph_spacing(paragraph, before=4, after=0, line=1.0)
            for run in paragraph.runs:
                set_run_font(run, FONT, 14.0)
            continue

        if LISTING_CAPTION_RE.match(text):
            pf.alignment = WD_ALIGN_PARAGRAPH.LEFT
            pf.left_indent = Cm(0)
            pf.first_line_indent = Cm(0)
            pf.right_indent = Cm(0)
            pf.keep_with_next = True
            set_paragraph_spacing(paragraph, before=6, after=2, line=1.0)
            for run in paragraph.runs:
                set_run_font(run, FONT, 12.0, bold=False, italic=False)
            continue

        if TABLE_CAPTION_RE.match(text) or TABLE_APPENDIX_RE.match(text):
            pf.alignment = WD_ALIGN_PARAGRAPH.LEFT
            pf.left_indent = Cm(0.25)
            pf.first_line_indent = Cm(1.25)
            pf.right_indent = Cm(0)
            pf.keep_with_next = True
            set_paragraph_spacing(paragraph, before=5, after=2, line=1.0)
            for run in paragraph.runs:
                set_run_font(run, FONT, 12.0, bold=False, italic=None)
            continue

        if CONT_TABLE_RE.match(text):
            pf.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            pf.first_line_indent = Cm(0)
            pf.left_indent = Cm(0)
            pf.right_indent = Cm(0.75)
            pf.keep_with_next = True
            pf.page_break_before = True
            set_paragraph_spacing(paragraph, before=0, after=2, line=1.0)
            for run in paragraph.runs:
                set_run_font(run, FONT, 12.0, bold=False)
            continue

        if FIGURE_CAPTION_RE.match(text) or FIG_APPENDIX_RE.match(text):
            pf.alignment = WD_ALIGN_PARAGRAPH.CENTER
            pf.first_line_indent = Cm(0)
            pf.left_indent = Cm(0)
            pf.right_indent = Cm(0)
            pf.keep_with_next = False
            set_paragraph_spacing(paragraph, before=2, after=6, line=1.0)
            for run in paragraph.runs:
                set_run_font(run, FONT, 12.0, bold=False)
            continue

        # Списки (в т. ч. список источников)
        if has_numbering(paragraph) or style_name == "Compact":
            is_sources = current_h1.startswith("СПИСОК ИСПОЛЬЗОВАННЫХ")
            pf.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            if is_sources:
                pf.left_indent = Cm(2.5)
                pf.first_line_indent = Cm(-1.25)
            else:
                pf.left_indent = Cm(2.0)
                pf.first_line_indent = Cm(-0.6)
            pf.right_indent = Cm(0)
            set_paragraph_spacing(paragraph, before=0, after=0, line=1.0)
            for run in paragraph.runs:
                set_run_font(run, FONT, 14.0)
            continue

        # Примечание под таблицей
        if text.startswith("Примечание."):
            pf.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            pf.first_line_indent = Cm(1.25)
            pf.left_indent = Cm(0)
            pf.right_indent = Cm(0)
            set_paragraph_spacing(paragraph, before=2, after=4, line=1.0)
            for run in paragraph.runs:
                set_run_font(run, FONT, 12.0)
            continue

        # Обычный абзац основного текста
        pf.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        pf.first_line_indent = Cm(1.25)
        pf.left_indent = Cm(0)
        pf.right_indent = Cm(0)
        set_paragraph_spacing(paragraph, before=0, after=0, line=1.0)
        for run in paragraph.runs:
            set_run_font(run, FONT, 14.0)

    for p_el in paragraphs_to_remove:
        parent = p_el.getparent()
        if parent is not None:
            parent.remove(p_el)


def resize_inline_shapes(doc: Document) -> None:
    max_width = Cm(15.5)
    max_height = Cm(8.2)
    for shape in doc.inline_shapes:
        try:
            width = shape.width
            height = shape.height
            if width is None or height is None or width <= 0 or height <= 0:
                continue
            ratio = min(1.0, max_width / width, max_height / height)
            if ratio < 1.0:
                shape.width = int(width * ratio)
                shape.height = int(height * ratio)
        except Exception:
            continue


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Постобработка DOCX курсовой работы.")
    parser.add_argument("--input", default=str(ROOT / "build" / "report_raw.docx"))
    parser.add_argument("--output", default=str(ROOT / "docs" / "Курсовая_работа_Захаров.docx"))
    parser.add_argument("--meta", default=str(ROOT / "docs" / "report_meta.json"))
    parser.add_argument("--title", default=str(ROOT / "docs" / "report_title.docx"))
    args = parser.parse_args(argv)

    input_path = Path(args.input)
    output_path = Path(args.output)
    meta = json.loads(Path(args.meta).read_text(encoding="utf-8"))
    title_text = str(meta.get("title", "")).strip()
    if not title_text:
        raise RuntimeError("В report_meta.json не задано поле title")

    doc = Document(str(input_path))
    body = doc.element.body
    final_sect = body.find(qn("w:sectPr"))
    raw_children = [c for c in list(body) if c is not final_sect]
    split_idx = None
    for idx, child in enumerate(raw_children):
        if child.tag != qn("w:p"):
            continue
        ppr = child.find(qn("w:pPr"))
        pstyle = ppr.find(qn("w:pStyle")) if ppr is not None else None
        style_val = pstyle.get(qn("w:val")) if pstyle is not None else ""
        txt = "".join(t.text or "" for t in child.iter(qn("w:t"))).strip().upper()
        if txt.startswith("ПРИЛОЖЕНИЕ А") and style_val.lower().startswith("heading"):
            split_idx = idx
            break
    if split_idx is None:
        raise RuntimeError("В сводном документе не найден заголовок ПРИЛОЖЕНИЕ А")
    main_children = raw_children[:split_idx]
    appendix_children = raw_children[split_idx:]
    if not main_children:
        raise RuntimeError("Основная часть документа пуста")

    # Удаляем старое содержимое тела (оставляем только финальный sectPr)
    for child in list(body):
        if child is not final_sect:
            body.remove(child)

    # 1. Титульный лист
    title_blocks = copy_title_blocks(Path(args.title), title_text)
    attach_sectpr(title_blocks[-1], make_sectpr(MARGINS_TITLE, footer_twips=708))
    for el in title_blocks:
        body.append(el)

    # 2. ЗАДАНИЕ
    task_blocks = build_task_page(meta)
    attach_sectpr(task_blocks[-1], make_sectpr(MARGINS_FRONT))
    for el in task_blocks:
        body.append(el)

    # 3. СОДЕРЖАНИЕ
    toc_blocks = build_toc_page()
    attach_sectpr(toc_blocks[-1], make_sectpr(MARGINS_FRONT))
    for el in toc_blocks:
        body.append(el)

    # 4. Основная часть
    last_main_p = None
    for el in reversed(main_children):
        if el.tag == qn("w:p"):
            last_main_p = el
            break
    if last_main_p is None:
        raise RuntimeError("В основной части не найден абзац для разрыва секции")
    attach_sectpr(last_main_p, make_sectpr(MARGINS_FRONT))
    for el in main_children:
        body.append(el)

    # 5. Приложения
    for el in appendix_children:
        body.append(el)
    # Финальный sectPr — секция приложений
    if final_sect is not None:
        body.remove(final_sect)
    body.append(make_sectpr(MARGINS_APPENDIX))

    # Колонтитулы с номерами страниц: только основная часть и приложения
    sections = doc.sections
    if len(sections) < 5:
        raise RuntimeError(f"Ожидалось 5 секций документа, получено {len(sections)}")
    for idx in (3, 4):
        sec = sections[idx]
        sec.footer_distance = Cm(1.97)
        footer = sec.footer
        footer.is_linked_to_previous = False
        add_page_field_paragraph(footer)
    # У секций 0–2 колонтитулов нет (номера не печатаются)

    format_headings_and_body(doc)
    resize_inline_shapes(doc)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_path))
    print(f"Сохранено: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
