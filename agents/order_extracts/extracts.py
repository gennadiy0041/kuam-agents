"""Пакет выписок DOCX: одна выписка начинается с новой страницы. Вид встроенный или по шаблону вуза с полями {номер}."""

from __future__ import annotations

import copy
import datetime as dt
import io
import re
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from docx.shared import Mm, Pt
from docx.text.paragraph import Paragraph

from kuam_core.contract import InputError
from kuam_core.export import cell_text
from kuam_core.norms import Norms
from kuam_core.tables import check_zip

from .parse import Order, Point
from .rules import Extract, strangers

MONTHS = {"ru": "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split(),
          "kk": "қаңтар ақпан наурыз сәуір мамыр маусым шілде тамыз қыркүйек қазан қараша желтоқсан".split()}
LABELS = {
    "ru": {"title": "ВЫПИСКА ИЗ ПРИКАЗА", "command": "ПРИКАЗЫВАЮ:", "basis": "Основание", "signed": "Подлинник подписал",
           "in_order": "указано в приказе", "sign": ("(должность)", "(подпись)", "(инициалы, фамилия)"),
           "day": "«___» ______________ 20___ г.", "stamp": "Место печати (при наличии)"},
    "kk": {"title": "БҰЙРЫҚТАН ҮЗІНДІ КӨШІРМЕ", "command": "БҰЙЫРАМЫН:", "basis": "Негіздеме", "signed": "Түпнұсқаға қол қойған",
           "in_order": "бұйрықта көрсетілген", "sign": ("(лауазымы)", "(қолы)", "(аты-жөні)"),
           "day": "20___ жылғы «___» ______________", "stamp": "Мөр орны (бар болса)"}}
FIELD = re.compile(r"\{([^{}\n]{1,30})\}")
FIELDS = ("номер", "дата", "заголовок", "фио", "группа", "подразделение", "пункт", "строка", "основание", "подписал",
          "организация")


def words_date(date: dt.date, lang: str) -> str:
    month = MONTHS[lang][date.month - 1]
    return f"{date.day} {month} {date.year} года" if lang == "ru" else f"{date.year} жылғы {date.day} {month}"


def point_text(point: Point) -> str:
    return f"{point.number}. {point.text}" if point.number else point.text


def basis(extract: Extract, preamble: str = "") -> str:
    """Основание из приказа. Если в нём перечислены чужие заявления, фамилии в выписку не попадают."""
    order = extract.order
    texts = dict.fromkeys(t for t in (order.basis, *(p.point.basis for p in extract.people)) if t)
    text = "; ".join(texts) or preamble
    return LABELS[order.lang]["in_order"] if text and strangers(text, extract.people, order.people) else text


def fields(extract: Extract) -> dict[str, str]:
    order, people = extract.order, extract.people
    points = list(dict.fromkeys(p.point for p in people))
    return {
        "номер": order.number, "дата": words_date(order.date, order.lang) if order.date else "", "заголовок": heading(extract),
        "фио": "\n".join(p.name for p in people),
        "группа": extract.group or ", ".join(dict.fromkeys(g for p in people for g in p.groups)),
        "подразделение": extract.unit, "пункт": "\n".join(point_text(p) for p in points),
        "строка": "\n".join(f"{p.number}. {p.row}" if p.number else p.row for p in people),
        "основание": basis(extract, extract.order.preamble), "подписал": order.signer, "организация": order.org}


def heading(extract: Extract) -> str:
    order = extract.order
    return "" if strangers(order.heading, extract.people, order.people) else order.heading


# ---------- встроенный вид ----------
class _Page:
    def __init__(self, document, first: bool):
        self.document, self.new_page = document, not first

    def line(self, text: str, bold: bool = False, center: bool = False, size: float = 12, before: float = 0,
             after: float = 6, keep: bool = False):
        p = self.document.add_paragraph()
        style = p.paragraph_format
        style.space_before, style.space_after, style.keep_with_next = Pt(before), Pt(after), keep
        if self.new_page:
            style.page_break_before, self.new_page = True, False
        if center:
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        self._run(p, text, bold, size)
        return p

    @staticmethod
    def _run(p, text: str, bold: bool, size: float) -> None:
        run = p.add_run(cell_text(text))
        run.bold, run.font.size, run.font.name = bold or None, Pt(size), "Times New Roman"

    def table(self, head: list[str], rows: list[list[str]], width: float) -> None:
        texts = [head, *rows]
        size = 12 if len(head) <= 5 else 10
        columns = list(zip(*texts))
        # «ПО-24-1» и дата не должны рваться по дефису: каждой графе хватает места на самое длинное слово
        words = [5 + size / 5 * max(len(w) for text in texts for w in (text.split() or [""])) for texts in columns]
        spare = [min(max(len(text) for text in texts), 40) for texts in columns]
        extra = max(width - sum(words), 0)
        widths = [(w + extra * s / sum(spare)) * min(1, width / sum(words)) for w, s in zip(words, spare)]
        table = self.document.add_table(rows=len(texts), cols=len(head))
        _borders(table._tbl.tblPr)
        for n, (row, values) in enumerate(zip(table.rows, texts)):
            row._tr.get_or_add_trPr().append(row._tr.makeelement(qn("w:cantSplit"), {}))
            for cell, text, mm in zip(row.cells, values, widths):
                cell.width = Mm(mm)
                cell.paragraphs[0].paragraph_format.space_after = Pt(2)
                self._run(cell.paragraphs[0], text, n == 0, size)
        self.document.add_paragraph().paragraph_format.space_after = Pt(0)


def _borders(properties) -> None:
    """Рамка прямо в таблице: стиля «Сетка таблицы» в шаблоне вуза может не быть."""
    frame = properties.makeelement(qn("w:tblBorders"), {})
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        frame.append(frame.makeelement(qn(f"w:{side}"), {qn("w:val"): "single", qn("w:sz"): "4", qn("w:color"): "000000"}))
    after = next((e for e in properties if e.tag in (qn("w:tblLayout"), qn("w:tblCellMar"), qn("w:tblLook"))), None)
    after.addprevious(frame) if after is not None else properties.append(frame)          # порядок задан форматом


def _builtin(document, extract: Extract, first: bool, norms: Norms, width: float) -> None:
    order, page = extract.order, _Page(document, first)
    text = LABELS[order.lang]
    if order.org:
        page.line(order.org, bold=True, center=True, after=14)
    page.line(text["title"], bold=True, center=True, size=14)
    day = page.line(f"{words_date(order.date, order.lang)}\t№ {order.number}", after=12)
    day.paragraph_format.tab_stops.add_tab_stop(Mm(width), WD_TAB_ALIGNMENT.RIGHT)
    if title := heading(extract):
        page.line(title, bold=True, after=12)
    if order.preamble and not strangers(order.preamble, extract.people, order.people):
        page.line(order.preamble)
    page.line(text["command"], bold=True, keep=True)
    for point in dict.fromkeys(p.point for p in extract.people):
        people = [p for p in extract.people if p.point is point]
        if any(p.text != point.text or p.head for p in people) and point.text:
            page.line(point_text(point), keep=True)
        for head, label in dict.fromkeys((tuple(p.head), p.label) for p in people):
            same = [p for p in people if (tuple(p.head), p.label) == (head, label)]
            if label:
                page.line(label, keep=True)
            if head:
                numbered = ["№"] if any(p.number for p in same) else []
                page.table([*numbered, *head], [[p.number for _ in numbered] + p.cells for p in same], width)
            else:
                for p in same:
                    page.line(point_text(point) if p.text == point.text else f"{p.number}. {p.text}" if p.number else p.text)
    if ground := basis(extract):
        page.line(f"{text['basis']}: {ground}", before=6)
    page.line(f"{text['signed']}: {order.signer}", before=6, after=26, keep=True)
    page.line(f"{norms.text('certify.' + order.lang)}:", keep=True, after=14)
    for left, middle, right in (("_" * 24, "_" * 16, "_" * 24), text["sign"]):
        p = page.line(f"\t{left}\t{middle}\t{right}", size=12 if left[0] == "_" else 9, after=0, keep=True)
        for place in (width / 6, width / 2, width * 5 / 6):
            p.paragraph_format.tab_stops.add_tab_stop(Mm(place), WD_TAB_ALIGNMENT.CENTER)
    page.line(text["day"], before=16, after=2, keep=True)
    page.line(text["stamp"], size=9)


# ---------- шаблон вуза ----------
FETCH = ("DDE", "DDEAUTO", "LINK", "INCLUDEPICTURE", "INCLUDETEXT", "INCLUDE", "IMPORT", "DATABASE", "RD")
PICTURE = ("картинка подгружается по ссылке", "удалите её и вставьте из файла: «Вставка» → «Рисунки», кнопка «Вставить», "
           "а не «Связать с файлом»")
LINKS = {"image": PICTURE,
         "attachedTemplate": ("к документу привязан другой шаблон Word", "скопируйте всё содержимое в новый пустой документ"),
         "mailMergeSource": ("подключён список рассылки", "выберите «Рассылки» → «Начать слияние» → «Обычный документ Word»"),
         "aFChunk": ("внутрь вложен другой файл", "откройте шаблон в Word и сохраните заново в DOCX")}
OTHER_LINK = ("есть связь с другим файлом или сайтом", "«Файл» → «Сведения» → «Изменить связи с файлами» → «Разорвать связь», "
              "а если такого пункта нет, удалите связанный объект")
ADDRESS = re.compile(r"(?!data:)[a-z][\w+.-]*:|[\\/]{2}", re.I)


def outside(package) -> dict[str, str]:
    """Что в шаблоне заставит Word при открытии выписок обратиться к чужому файлу или сайту → как это убрать.

    Обычная гиперссылка не мешает: по ней переходит сам человек.
    """
    kinds = [(rel.reltype.rpartition("/")[2], rel.is_external) for rel in package.iter_rels()]
    found = [LINKS.get(kind, OTHER_LINK) for kind, external in kinds if external and kind != "hyperlink" or kind == "aFChunk"]
    for part in package.iter_parts():
        if part.content_type.endswith("xml"):
            root = parse_xml(part.blob)
            found += [PICTURE for e in root.iter("{urn:schemas-microsoft-com:vml}*")
                      if any(ADDRESS.match(e.get(name, "")) for name in ("src", "{urn:schemas-microsoft-com:office:office}href"))]
            found += [PICTURE for e in root.iter() if e.get(qn("r:link"))]
            codes = _codes(root)
            names = [name[1].upper() for code in codes if (name := re.match(r"\W*(\w+)", code))]
            if any(name == "QUOTE" for name in names):           # имя поля можно собрать из текста внутри другого поля
                names += re.findall(r"[A-Z]+", " ".join(codes).upper())
            found += [(f"поле {name}", "нажмите Alt+F9, найдите его в тексте или колонтитуле, выделите и нажмите Ctrl+Shift+F9: "
                       "останется обычный текст или картинка") for name in names if name in FETCH]
    return dict(found)


def _codes(root) -> list[str]:
    """Коды полей Word. Код бывает разбит на несколько кусков, а поле — вложено в другое."""
    codes, opened = [], []
    for e in root.iter(*map(qn, ("w:fldChar", "w:instrText", "w:delInstrText", "w:fldSimple"))):
        kind = e.get(qn("w:fldCharType"))
        if e.tag == qn("w:fldSimple"):
            codes.append(e.get(qn("w:instr"), ""))
        elif kind == "begin":
            opened.append(len(codes))
            codes.append("")
        elif kind == "end" and opened:
            opened.pop()
        elif kind is None:
            if not opened:
                codes.append("")
            codes[opened[-1] if opened else -1] += e.text or ""
    return codes


class Template:
    def __init__(self, path: Path):
        check_zip(path)
        try:
            self.document = Document(io.BytesIO(path.read_bytes()))
            links = outside(self.document.part.package)
        except Exception as exc:
            raise InputError(f"Шаблон «{path.name}» не открывается как документ Word. Сохраните его заново в DOCX.") from exc
        if links:
            raise InputError(f"Шаблон «{path.name}» при открытии обращается к другому файлу или сайту, а в выписках стоят ФИО. "
                             "Уберите это, сохраните шаблон и загрузите ещё раз. "
                             + "; ".join(f"{what[0].upper()}{what[1:]}: {how}" for what, how in links.items()) + ".")
        body = self.document.element.body
        self.elements = [e for e in body if e.tag != qn("w:sectPr")]
        text = "".join(t.text or "" for e in self.elements for t in e.iter(qn("w:t")))
        used = {f.strip().lower() for f in FIELD.findall(text)}
        edges = "".join(p.text for s in self.document.sections for part in (s.header, s.footer) for p in part.paragraphs)
        if FIELD.search(edges):
            raise InputError(f"Шаблон «{path.name}»: поле в верхнем или нижнем колонтитуле. Колонтитул один на весь пакет, "
                             "перенесите поле в текст.")
        if unknown := sorted(used - set(FIELDS)):
            raise InputError(f"Шаблон «{path.name}»: неизвестное поле {{{unknown[0]}}}. Можно: {', '.join(FIELDS)}.")
        if missing := [names for names in (("номер",), ("дата",), ("фио", "строка")) if not used & set(names)]:
            raise InputError(f"Шаблон «{path.name}»: нет поля {{{missing[0][0]}}}. Без него выписка будет неполной.")
        self.lang = "kk" if re.search(r"бұйрық|үзінді|көшірме", text, re.I) else "ru"
        for element in self.elements:
            body.remove(element)

    def add(self, extract: Extract, first: bool) -> None:
        values, end = fields(extract), self.document.element.body.sectPr
        new = [copy.deepcopy(e) for e in self.elements]
        if not first and new[0].tag != qn("w:p"):
            new.insert(0, self.document.element.body.makeelement(qn("w:p"), {}))
        for element in new:
            end.addprevious(element) if end is not None else self.document.element.body.append(element)
            for p in element.iter(qn("w:p")):
                _fill(Paragraph(p, self.document), values)
        if not first:
            Paragraph(new[0], self.document).paragraph_format.page_break_before = True


def _fill(paragraph: Paragraph, values: dict[str, str]) -> None:
    def put(text: str) -> str:
        return FIELD.sub(lambda m: cell_text(values.get(m[1].strip().lower(), m[0])), text)

    for run in paragraph.runs:
        if FIELD.search(run.text):
            run.text = put(run.text)
    if FIELD.search(paragraph.text) and paragraph.runs:                # Word разбил поле на части: собираем абзац целиком
        whole = put("".join(r.text for r in paragraph.runs))
        for run in paragraph.runs[1:]:
            run.text = ""
        paragraph.runs[0].text = whole


def save(path: Path, extracts: list[Extract], norms: Norms, template: Template | None) -> Path:
    if template:
        document = template.document
    else:
        document = Document()
        section = document.sections[0]
        section.page_width, section.page_height = Mm(210), Mm(297)
        section.left_margin, section.right_margin, section.top_margin, section.bottom_margin = Mm(30), Mm(10), Mm(20), Mm(20)
    section = document.sections[0]
    width = (section.page_width - section.left_margin - section.right_margin) / Mm(1)
    body, ready = document.element.body, []
    for n, extract in enumerate(extracts):
        if template and template.lang == extract.order.lang:
            template.add(extract, n == 0)
        else:
            _builtin(document, extract, n == 0, norms, width)
        for element in [e for e in body if e.tag != qn("w:sectPr")]:       # в длинном документе каждая вставка всё дольше
            body.remove(element)
            ready.append(element)
    end = body.sectPr
    for element in ready:
        end.addprevious(element) if end is not None else body.append(element)
    document.save(path)
    return path
