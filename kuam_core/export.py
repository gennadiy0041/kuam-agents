"""Выгрузка результатов в XLSX и DOCX в едином оформлении."""

from __future__ import annotations

import datetime as dt
import math
import re
from decimal import Decimal
from pathlib import Path

from .contract import Table
from .tables import number

INK, LAKE, PALE = "12303B", "0B6E82", "EDF5F7"
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")      # с ними Word и Excel файл не откроют


def save_xlsx(path: Path, tables: list[Table], title: str = "") -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    book = Workbook()
    book.remove(book.active)
    border = Border(bottom=Side(style="thin", color="D5DFE3"))
    top_wrap, stripe = Alignment(wrap_text=True, vertical="top"), PatternFill("solid", fgColor=PALE)
    used: set[str] = set()
    for table in tables:
        sheet = book.create_sheet(_sheet_name(table.title, used))
        top = 1
        for text, size in ((title, 14), (table.title, 11), (table.note, 9)):
            if text:
                cell = sheet.cell(top, 1)
                _put(cell, text)
                cell.font = Font(bold=size > 9, size=size, color=INK)
                top += 1
        head = top + 1
        for c, name in enumerate(table.columns, start=1):
            cell = sheet.cell(head, c)
            _put(cell, name)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor=LAKE)
            cell.alignment = Alignment(wrap_text=True, vertical="center")
        for r, row in enumerate(table.rows, start=head + 1):
            for c, value in enumerate(row, start=1):
                cell = sheet.cell(r, c)
                _put(cell, value)
                cell.border, cell.alignment = border, top_wrap
                if (r - head) % 2 == 0:
                    cell.fill = stripe
        for c in range(1, len(table.columns) + 1):
            lengths = [len(cell_text(value)) for value in (table.columns[c - 1], *(row[c - 1] for row in table.rows[:500]))]
            sheet.column_dimensions[get_column_letter(c)].width = min(max(max(lengths) + 2, 11), 58)
        sheet.freeze_panes = sheet.cell(head + 1, 1)
        if table.rows:
            sheet.auto_filter.ref = f"A{head}:{get_column_letter(len(table.columns))}{head + len(table.rows)}"
        sheet.page_setup.orientation = "landscape"
        sheet.page_setup.fitToWidth, sheet.page_setup.fitToHeight = 1, 0
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
    if not book.worksheets:
        book.create_sheet("Нет данных")
    book.save(path)
    return path


def _put(cell, value) -> None:
    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, bool):
        value = "да" if value else "нет"
    if isinstance(value, (int, float)):
        cell.value = value
        whole = float(value).is_integer()
        cell.number_format = ("#,##0" if abs(value) >= 10000 else "0") if whole else "#,##0.00"
        return
    if isinstance(value, (dt.date, dt.datetime)):
        cell.value = value.replace(tzinfo=None) if isinstance(value, dt.datetime) else value
        cell.number_format = "DD.MM.YYYY"
        return
    text = _CONTROL.sub("", str(value if value is not None else ""))
    if len(text) > 32000:                                   # предел Excel — 32 767 знаков в ячейке
        text = text[:32000] + "… [обрезано: ячейка Excel не вмещает весь текст]"
    if text:
        cell.value = text
        cell.data_type = "s"          # текст из чужого файла никогда не становится формулой


def _sheet_name(title: str, used: set[str]) -> str:
    base = re.sub(r"[\[\]:*?/\\']", " ", title).strip()[:31].strip() or "Лист"
    name, n = base, 2
    while name.lower() in used:
        name, n = f"{base[:27]} {n}", n + 1
    used.add(name.lower())
    return name


def _digits(rows: list[list], column: int) -> int:
    """Сколько знаков после запятой нужно колонке, чтобы 3,7 и 3,15 стояли в ней одинаково. Больше двух не бывает."""
    values = [cell_text(row[column]) for row in rows if isinstance(row[column], (float, Decimal))]
    return max((len(v.partition(",")[2]) for v in values), default=0)


def _texts(table: Table) -> list[list[str]]:
    """Шапка и строки таблицы так, как они будут напечатаны."""
    digits = [_digits(table.rows, c) for c in range(len(table.columns))]
    return [[cell_text(name) for name in table.columns],
            *([cell_text(value, digits[c]) for c, value in enumerate(row)] for row in table.rows)]


def _widths(rows: list[list[str]], total: float) -> tuple[list[float], float]:
    """Ширина колонок в миллиметрах и размер шрифта.

    Каждой колонке хватает места на самое длинное слово, остаток делят колонки с длинным текстом. Если слова
    не помещаются на лист и так, мельчает шрифт.
    """
    columns = list(zip(*rows))
    margin, room = 4, total - 4 * len(columns)
    words = [min(max(_length(w) for text in texts for w in re.split("[ \n-]", text)), 50) for texts in columns]
    if (needed := sum(words)) >= room:
        return [margin + room * w / needed for w in words], max(6.5, 10 * room / needed)
    wishes = [max(min(_length(text), 150) for text in texts) - w for texts, w in zip(columns, words)]
    spare, wished = room - needed, sum(wishes)
    if wished < spare:                                     # всё помещается в одну строку: растягиваем поровну
        return [margin + w + wish + (spare - wished) / len(words) for w, wish in zip(words, wishes)], 10
    return [margin + w + spare * wish / wished for w, wish in zip(words, wishes)], 10


def _length(text: str) -> float:
    """Примерная длина в миллиметрах для Times New Roman, 10 пт."""
    return sum(2.7 if c.isupper() or c in "мшщжюфыwm%№" else 1.9 for c in text)


def cell_text(value, digits: int | None = None) -> str:
    """Значение так, как его видит человек: одинаково на странице и в документе."""
    if isinstance(value, (dt.date, dt.datetime)):
        return value.strftime("%d.%m.%Y")
    if isinstance(value, bool):
        return "да" if value else "нет"
    if isinstance(value, (float, Decimal)) and math.isfinite(value) and abs(value) < 1e20:
        text = number(value, 2 if digits is None else digits)
        return text.rstrip("0").rstrip(",") if digits is None else text
    return _CONTROL.sub("", str(value if value is not None else ""))


def save_docx(path: Path, title: str, sections: list[tuple[str, list]], footer: str = "") -> Path:
    """sections: [(заголовок, [абзац или Table, ...]), ...]. Поля и шрифт — как в деловом документе."""
    import docx
    from docx.enum.section import WD_ORIENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Mm, Pt, RGBColor
    d = docx.Document()
    s = d.sections[0]
    s.page_width, s.page_height = Mm(210), Mm(297)
    tables = [item for _, items in sections for item in items if isinstance(item, Table)]
    if any(_widths(_texts(table), 170)[1] < 8 for table in tables):         # колонок много: лист кладём набок
        s.orientation, s.page_width, s.page_height = WD_ORIENT.LANDSCAPE, Mm(297), Mm(210)
    s.left_margin, s.right_margin, s.top_margin, s.bottom_margin = Mm(30), Mm(10), Mm(20), Mm(25)
    width = (s.page_width - s.left_margin - s.right_margin) / Mm(1)
    style = d.styles["Normal"]
    style.font.name, style.font.size = "Times New Roman", Pt(12)
    style.element.rPr.rFonts.set(qn("w:eastAsia"), "Times New Roman")
    style.paragraph_format.space_after = Pt(6)
    head = d.add_paragraph()
    head.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = head.add_run(cell_text(title))
    run.bold, run.font.size = True, Pt(14)
    for heading, items in sections:
        if heading:
            p = d.add_paragraph()
            p.paragraph_format.space_before, p.paragraph_format.keep_with_next = Pt(10), True
            p.add_run(cell_text(heading)).bold = True
        for item in items:
            if not isinstance(item, Table):
                d.add_paragraph(cell_text(item))
                continue
            texts = _texts(item)
            widths, size = _widths(texts, width)
            t = d.add_table(rows=len(texts), cols=len(widths))
            t.style, t.autofit = "Table Grid", False
            for column, mm in zip(t.columns, widths):
                column.width = Mm(mm)
            for n, (row, values) in enumerate(zip(t.rows, texts)):
                row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))         # строка не рвётся между страницами
                for cell, text, mm in zip(row.cells, values, widths):
                    cell.width = Mm(mm)
                    r = cell.paragraphs[0].add_run(text)
                    r.bold, r.font.size = n == 0 or None, Pt(size)
            t.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))       # шапка повторится на новой странице
            d.add_paragraph()
    if footer:
        r = d.add_paragraph().add_run(cell_text(footer))
        r.italic, r.font.size, r.font.color.rgb = True, Pt(9), RGBColor(0x5A, 0x6B, 0x72)
    d.save(path)
    return path
