"""Разбор файлов: учебный план — в дисциплины, паспорт и силлабус — в поля, разделы и строки таблиц."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from decimal import Decimal
from itertools import groupby
from pathlib import Path

from kuam_core.contract import Column, InputError
from kuam_core.docs import Block
from kuam_core.tables import norm, read_rows, read_table, to_decimal, to_text

PLAN_COLUMNS = (
    Column("name", "Дисциплина", (
        "наименование дисциплины", "наименование дисциплин", "наименование учебной дисциплины",
        "наименование учебных дисциплин", "название дисциплины", "название дисциплин", "наименование", "название",
        "дисциплины", "учебная дисциплина", "пән", "пәндер", "пәннің атауы", "пән атауы", "пәндердің атауы")),
    Column("credits", "Кредиты", (
        "кредит", "кредитов", "количество кредитов", "кол-во кредитов", "всего кредитов", "объем кредитов",
        "объем в кредитах", "академические кредиты", "количество академических кредитов", "кредиты ects", "ects",
        "кредит саны", "кредиттер", "кредиттер саны", "кредит көлемі", "академиялық кредит саны")),
    Column("code", "Код", ("код дисциплины", "код дисциплин", "шифр", "шифр дисциплины", "пән коды", "пәннің коды"),
           required=False),
    Column("cycle", "Цикл", ("цикл дисциплины", "цикл дисциплин", "цикл компонент", "цикл оод бд пд"), required=False),
    Column("component", "Компонент", ("компонент дисциплины", "компонент ок вк кв", "компоненті"), required=False),
    Column("semester", "Семестр", ("семестры", "семестр обучения", "семестр изучения", "сем"), required=False),
    Column("hours", "Часы всего", (
        "часы", "всего часов", "количество часов", "кол-во часов", "общее количество часов", "объем в часах",
        "академические часы", "сағат", "сағат саны", "барлық сағат", "барлық сағат саны", "жалпы сағат саны"),
        required=False),
    Column("control", "Форма контроля", (
        "контроль", "вид контроля", "итоговый контроль", "форма итогового контроля", "форма аттестации",
        "бақылау түрі", "бақылау нысаны", "қорытынды бақылау", "қорытынды бақылау түрі"), required=False),
    Column("outcomes", "РО", (
        "коды ро", "код ро", "ро оп", "формируемые ро", "результаты обучения", "результаты обучения коды", "он",
        "оқыту нәтижелері", "оқу нәтижелері"), required=False),
    Column("prerequisites", "Пререквизиты", ("пререквизит", "пререквизиттер"), required=False),
    Column("choice", "Группа выбора", ("группа по выбору",), required=False),
)
WORD_COLUMNS = (Column("group", "Группа"), Column("name", "Название"), Column("variants", "Варианты"))
# Регистр важен: иначе «про 2 темы» читается как ПРО2. «РО» и «ОН» набирают и латинскими буквами.
_CODE = r"\b(?:ПРО|[РP][ОOоo]|[ОO][НH]|P?LO)[\s№–-]*"
_NUMBERS = re.compile(rf"(?<!\d)(\d{{1,2}})(?!\d)(?:\.\d+)?(?:\s*[–-]\s*(?:{_CODE})?(\d{{1,2}})(?!\d))?")
_CODE_LIST = re.compile(rf"{_CODE}\d{{1,2}}(?!\d)(?:\s*(?:[,;–-]|и|және)\s*(?:{_CODE})?\d{{1,2}}(?!\d))*")
_CODE_CELL = re.compile(rf"\W*{_CODE}(\d{{1,2}})\W*")
_UP = "A-ZА-ЯЁӘҒҚҢӨҰҮҺІ"
# Код в начале строки, иногда после номера строки таблицы, или внутри текста перед заглавной буквой.
_DEFINITION = re.compile(rf"^\W*(?:\d{{1,2}}\s+)?{_CODE}(\d{{1,2}})(?!\d)(?:\.\d+)*[\s.:)–-]*"
                         rf"|(?:(?<=;)\s*|\s+){_CODE}(\d{{1,2}})(?:\.\d+)*[\s.:)–-]+(?=[«\"]?[{_UP}])", re.M)
_NUMBERED = re.compile(rf"^\W*(\d{{1,2}})(?:\s*[.)]\s*|\s+)(?=[«\"]?[{_UP}])", re.M)
_ROW_NUMBER = re.compile(r"\n\d{1,2}\.?[ \t]*(?:\n.*)?$", re.S)
# «3. Кредиты» и «3 Кредиты», но не «5 ECTS» и не «150 часов»
_LIST_NUMBER = re.compile(rf"^\W*\d+(?:\.\d+)*(?:[.)]\s*|\s+(?=[{_UP}][^\W\d_{_UP}]))")
_TOPIC_NUMBER = re.compile(
    r"^\W*(?:(?:тема|неделя|лекция|тақырып|апта|дәріс)\s*№?\s*\d+"
    r"|\d+\s*[-–]?\s*(?:тема|неделя|лекция|тақырып|апта|дәріс)\b|\d+(?=[\s.):–-]))[\s.):–-]*", re.I)
_EXCEL_DATE = re.compile(
    r"\d{1,2}[./-](?:\d{1,2}[./-]\d{2,4}|(?:янв|фев|мар|апр|ма[йя]|июн|июл|авг|сен|окт|ноя|дек)\w*)", re.I)
_COURSE = re.compile(r"(\d+)\s*[–-]?\s*(?:й|ый|ой|ші|шы)?\s*курс\w*|\bкурс\w*\W{0,3}(\d+)", re.I)
_CALENDAR_YEAR = re.compile(r"\b\d{4}(?:\s*[/–-]\s*\d{2,4})?\b")
_LEADING_CODE = re.compile(
    rf"([{_UP}][A-Za-zА-Яа-яЁё]{{0,6}}[\s-]?\d{{3,5}}[A-Za-zА-Яа-я]?)[\s.,:–—-]+(\S.*)", re.S)
_LOOKALIKE = str.maketrans("АВЕКМНОРСТУХІ", "ABEKMHOPCTYXI")
_SECTION_WORDS = {"цикл", "циклы", "дисциплин", "дисциплины", "компонент", "раздел", "блок", "кредитов", "в", "том",
                  "числе", "по", "и"}
_TOPIC_HEAD = {"тема", "темы", "неделя", "часы", "лекции", "практика", "сро", "срс", "наименование", "тақырып", "апта",
               "сағат"}
PAIRS = {"код", "дисциплина", "кредиты", "часы", "семестр", "форма контроля"}      # их пишут по две в строке
NO_VALUE = {"", "нет", "жоқ"}
MIN_OUTCOME = 10              # короче — не формулировка, а отметка в таблице


class Words:
    """Словарь вариантов написания: группа → вариант → принятое название."""

    def __init__(self, path: Path):
        self.groups: dict[str, dict[str, str]] = {}
        for row in read_table(path, WORD_COLUMNS):
            for variant in filter(None, map(norm, to_text(row["variants"]).split(","))):
                self.groups.setdefault(norm(row["group"]), {})[variant] = to_text(row["name"])
        if missing := {"поле", "цикл", "компонент", "контроль", "уровень", "ии", "итог"} - set(self.groups):
            raise InputError(f"В словаре «{path.name}» нет групп: {', '.join(sorted(missing))}. "
                             "Возьмите за основу words.csv из папки агента.")
        self.openings = {v[:i] for v in self.groups["поле"] for i, c in enumerate(v) if c == " "}

    def field(self, text: str) -> str:
        """Название поля по подписи: «3. Кредиты (ECTS)» → «кредиты»."""
        return self.groups["поле"].get(norm(re.sub(r"\(.*?\)", " ", _LIST_NUMBER.sub("", text))), "")

    def field_start(self, text: str) -> tuple[str, str]:
        """Поле в начале строки и остаток: «Кредиты 5» → («кредиты», «5»)."""
        parts = _LIST_NUMBER.sub("", text).split()
        for size in range(min(8, len(parts) - 1), 0, -1):
            rest = " ".join(parts[size:])
            name = self.field(" ".join(parts[:size]))
            # Одно слово — подпись, только если дальше значение, а не продолжение фразы: «Семестр 3», «Язык Казахский».
            if name and (size > 1 or len(parts[0]) > 2 and _is_value(rest)):
                return name, rest
        return "", ""

    def is_head(self, text: str) -> bool:
        """Заголовок таблицы одной строкой, как его отдаёт PDF: «Код Дисциплина Кредиты»."""
        labels = sum(bool(self.field(word)) for word in text.split())
        return labels > 2 and not self.field(text) and not re.search(r"\d", text)

    def find_all(self, group: str, text) -> set[str]:
        """Все названия, длинные раньше: «дифференцированный зачёт» — это не «зачёт»."""
        padded, found = f" {norm(text)} ", set()
        for variant, name in sorted(self.groups[group].items(), key=lambda item: -len(item[0])):
            if f" {variant} " in padded:
                found.add(name)
                padded = padded.replace(f" {variant} ", "  ")
        return found

    def find(self, group: str, text) -> str:
        """Самый длинный вариант, который есть в тексте целыми словами: «БД/ВК» → «БД» в группе «цикл»."""
        padded = f" {norm(text)} "
        hits = [(len(v), name) for v, name in self.groups[group].items() if f" {v} " in padded]
        return max(hits)[1] if hits else ""

    def about_ai(self, text: str) -> bool:
        """Основа слова подходит в начале слова, сокращение («ИИ», «AI») — только целиком."""
        padded = f" {norm(text)} "
        return any(f" {stem}" + (" " if len(stem) < 4 else "") in padded for stem in self.groups["ии"])

    def is_total(self, text: str) -> bool:
        return any(f"{norm(text)} ".startswith(f"{word} ") for word in self.groups["итог"])

    def is_section(self, text: str) -> bool:
        """«Цикл базовых дисциплин (БД)», «Вузовский компонент» — раздел плана, а не дисциплина."""
        rest = f" {norm(text)} "
        for variant, name in sorted([*self.groups["цикл"].items(), *self.groups["компонент"].items()],
                                    key=lambda item: -len(item[0])):
            if name != "ИА":                                        # аттестация — самостоятельная строка с кредитами
                rest = rest.replace(f" {variant} ", "  ")
        return rest.strip() != norm(text) and all(w in _SECTION_WORDS or w.isdigit() for w in rest.split())


@dataclass(frozen=True)
class Discipline:
    code: str
    name: str
    credits: Decimal | None
    place: str
    cycle: str = ""
    component: str = ""
    semesters: tuple[int, ...] = ()
    hours: Decimal | None = None
    control: str = ""
    outcomes: tuple[int, ...] = ()
    prerequisites: str = ""
    choice: str = ""
    raw_credits: str = ""
    garbled: bool = False     # РО указаны, но не прочитаны: «3-4» Excel превратил в дату, «1,3» — в дробь

    @property
    def key(self) -> str:
        return code_key(self.code) or norm(self.name)


@dataclass
class Plan:
    file: str
    rows: list[Discipline]
    unread: list[Discipline] = field(default_factory=list)        # нет названия или кредиты не распознаны
    totals: list[Discipline] = field(default_factory=list)        # строки «Итого»
    subtotals: list[Discipline] = field(default_factory=list)     # разделы, у которых указана сумма кредитов
    headings: list[Discipline] = field(default_factory=list)      # заголовки разделов и подписи
    shared: list[Discipline] = field(default_factory=list)        # одна ячейка кредитов на несколько строк


@dataclass
class Document:
    file: str
    blocks: list[Block]
    fields: dict[str, Block] = field(default_factory=dict)
    sections: dict[str, list[Block]] = field(default_factory=dict)
    rows: list[dict[str, Block]] = field(default_factory=list)    # строки таблиц, у которых распознан заголовок
    unread: list[Block] = field(default_factory=list)             # строки перечня дисциплин без названия
    topics: list[Block] = field(default_factory=list)             # ячейки колонки «Тема»

    @property
    def pdf(self) -> bool:
        """В PDF нет ячеек: таблица читается как строки текста, подписи и значения могут перемешаться."""
        return any(b.place.startswith("с. ") for b in self.blocks)

    def text(self, name: str) -> str:
        return self.fields[name].text if name in self.fields else ""

    def whole(self, name: str) -> str:
        """Весь раздел: в PDF значение бывает на второй или третьей строке после подписи."""
        return " ".join([self.text(name), *(b.text for b in self.sections.get(name, []))])

    def place(self, name: str) -> str:
        return self.fields[name].place if name in self.fields else "весь документ"

    def open(self, name: str, value: str = "", place: str = "") -> str:
        """Начать раздел; значение рядом с подписью — его первые строки."""
        section = self.sections.setdefault(name, [])
        if value:
            section += [Block(line, place) for line in value.splitlines()]
            self.fields.setdefault(name, Block(" ".join(value.split()), place))
        return name


def code_key(code: str) -> str:
    """Коды сравнивают без пробелов и дефисов; русские и латинские буквы-двойники равны."""
    return re.sub(r"[\W_]+", "", code).upper().translate(_LOOKALIKE)


def split_code(name: str) -> tuple[str, str]:
    """«IS2208 Базы данных» → («IS2208», «Базы данных»)."""
    match = _LEADING_CODE.fullmatch(name.strip())
    return (match[1], match[2]) if match else ("", name)


def outcome_codes(text: str, prefix_required: bool = False) -> tuple[int, ...]:
    """«РО1, РО3–РО5; 7» → (1, 3, 4, 5, 7). В силлабусе номера без приставки «РО» не берут."""
    found = set()
    for part in _CODE_LIST.findall(text) if prefix_required else [text]:
        for first, last in _NUMBERS.findall(part):
            found.update(range(int(first), int(last or first) + 1))
    return tuple(sorted(found - {0}))


def semesters(text: str) -> tuple[int, ...]:
    """«1–2», «1, 2», «3 семестр, 2 курс» → номера семестров. Excel превращает «1-2» в дату: её не угадываем."""
    if _EXCEL_DATE.fullmatch(text):
        return ()
    found, course = set(), _COURSE.search(text)
    for first, last in re.findall(r"(\d+)(?:\s*[–-]\s*(\d+))?", _CALENDAR_YEAR.sub(" ", _COURSE.sub(" ", text))):
        found.update(range(int(first), int(last or first) + 1) if int(last or first) <= 12 else ())
    if course and found <= {1, 2}:                                  # «2 курс, 1 семестр» — третий семестр программы
        found = {2 * (int(course[1] or course[2]) - 1) + n for n in found}
    return tuple(sorted(found - {0}))


def numbers(text: str) -> list[Decimal]:
    return [to_decimal(n) for n in re.findall(r"\d+(?:[.,]\d+)?", text)]


# ---------- учебный план ----------
def read_plan(path: Path, words: Words) -> Plan:
    plan, cells = Plan(path.name, []), dict(read_rows(path))
    # Семестр из объединённой ячейки нужен каждой строке. Кредиты в такой ячейке одни на все строки: считаем их раз.
    own_credits, top = {row["_row"]: row["credits"] for row in read_table(path, PLAN_COLUMNS)}, ""
    for row in read_table(path, PLAN_COLUMNS, merged_numbers=True):
        text = {column.key: to_text(row[column.key]) for column in PLAN_COLUMNS}
        both, place = f"{text['cycle']} {text['component']}", f"строка {row['_row']}"
        shared = own_credits[row["_row"]] is None and row["credits"] is not None
        top = top if shared else place
        item = Discipline(
            code=text["code"], name=text["name"], credits=_credits(row["credits"]), place=place,
            cycle=words.find("цикл", both) or ("ИА" if words.find("цикл", text["name"]) == "ИА" else ""),
            component=words.find("компонент", both), semesters=semesters(text["semester"]),
            hours=to_decimal(row["hours"]), control=text["control"], outcomes=outcome_codes(text["outcomes"]),
            prerequisites=text["prerequisites"], choice=text["choice"] or (top if shared else ""),
            raw_credits=text["credits"])
        if _garbled(row["outcomes"]) or not item.outcomes and norm(text["outcomes"]) not in NO_VALUE:
            item = replace(item, outcomes=(), garbled=True)
        # «Итого» часто стоит в колонке с номером строки, которой среди колонок агента нет.
        first = next(filter(None, map(to_text, cells[row["_row"]])), "")
        total = next(filter(words.is_total, (item.code, item.name, first)), "")
        one_label = not (item.code and item.name)
        silent = not any(value for key, value in text.items() if key not in ("code", "name"))
        if total:
            plan.totals.append(replace(item, name=total))
        elif one_label and not item.semesters and words.is_section(item.code or item.name):
            (plan.subtotals if item.credits else plan.headings).append(item)
        elif silent and (one_label or plan.totals):                 # после «Итого» идут подписи
            plan.headings.append(item)
        elif not item.name or item.credits is None or item.credits <= 0:
            plan.unread.append(item)
        else:
            plan.rows.append(item)
            if shared:
                plan.shared.append(item)
    if not plan.rows:
        raise InputError(f"В файле «{path.name}» нет ни одной дисциплины с кредитами. "
                         "Заполните колонку «Кредиты» числами и загрузите план ещё раз.")
    groups = {r.choice for r in plan.shared}
    plan.rows = [replace(r, choice=r.place) if r.place in groups and not r.choice else r for r in plan.rows]
    _move_subtotals(plan)
    return plan


def _credits(value) -> Decimal | None:
    """Число или единственное число рядом с пометкой: «5*», «5 кр.»."""
    found = numbers(to_text(value))
    return to_decimal(value) or (found[0] if len(found) == 1 else None)


def _garbled(value) -> bool:
    return isinstance(value, dt.date) or isinstance(value, float) and not value.is_integer() \
        or bool(_EXCEL_DATE.fullmatch(to_text(value)))


def _move_subtotals(plan: Plan) -> None:
    """«Модуль 1 — 20 кредитов» над своими дисциплинами удвоил бы сумму.

    Раздел узнают по двум признакам сразу: нет ни кода, ни семестра, хотя у других строк они есть,
    и число равно сумме строк под ним.
    """
    plain = [not r.code and not r.semesters for r in plan.rows]
    if 2 * sum(plain) >= len(plan.rows):
        return
    found = []
    for i in (i for i, is_plain in enumerate(plain) if is_plain):
        row, total = plan.rows[i], Decimal(0)
        for below, is_plain in zip([*plan.rows[i + 1:], None], [*plain[i + 1:], True]):
            if is_plain and total == row.credits:
                found.append(row)
            if total >= row.credits:
                break
            total += 0 if is_plain else below.credits
    plan.subtotals += found
    plan.rows = [r for r in plan.rows if r not in found]


# ---------- паспорт и силлабус ----------
def parse(file: str, blocks: list[Block], words: Words) -> Document:
    """Собрать поля «подпись — значение», разделы под заголовками и таблицы."""
    lines = [Block(line, b.place, b.cells) for b in blocks for line in ([b.text] if b.cells else b.text.splitlines())]
    doc = Document(file, lines)
    if doc.pdf:
        doc.blocks = _pdf_lines(lines, words)
    reader = _Reader(doc, words)
    for table, group in groupby(doc.blocks, key=lambda b: b.cells and b.place.split(",")[0]):
        if table:
            reader.table(list(group))
        else:
            for block in group:
                reader.line(block)
    for name, section in doc.sections.items():
        if not section and reader.tails.get(name):                  # «Форма контроля экзамен»: значение строчными
            section.append(reader.tails[name])
        if section and not section[0].cells:                        # значение под подписью, а не рядом
            doc.fields.setdefault(name, section[0])
    return doc


def _pdf_lines(lines: list[Block], words: Words) -> list[Block]:
    """Склеить подпись, разорванную на строки («Форма итогового» + «контроля Экзамен»), и разделить пары в строке."""
    result, i = [], 0
    while i < len(lines):
        size, text = 1, lines[i].text
        for n in range(1, min(4, len(lines) - i)):
            ahead, last = " ".join(b.text for b in lines[i:i + n]), lines[i + n].text
            if norm(_LIST_NUMBER.sub("", ahead)) not in words.openings:
                break
            name, rest = words.field_start(f"{ahead} {last}")
            if words.field(f"{ahead} {last}") or name and len(rest) < len(last):
                size, text = n + 1, f"{ahead} {last}"
        result += [Block(part, lines[i].place) for part in _split_pairs(text, words)]
        i += size
    return result


def _split_pairs(text: str, words: Words) -> list[str]:
    """«Кредиты 5 Часы 150» → «Кредиты 5», «Часы 150»."""
    own, value = words.field_start(text)
    parts = [] if words.is_head(text) else value.split()
    for i in range(1, len(parts)):
        name, rest = words.field_start(" ".join(parts[i:]))
        if name in PAIRS - {own} and _is_value(rest):
            return [" ".join(text.split()[:i - len(parts)]), *_split_pairs(" ".join(parts[i:]), words)]
    return [text]


def _is_value(text: str) -> bool:
    return text[:1].isdigit() or text.lstrip("«\"")[:1].isupper()


def _label(text: str, words: Words, exact: bool = False, longest: int = 8) -> tuple[str, str, str]:
    """Поле, значение и хвост заголовка: «Кредиты: 5», «Кредиты – 5», «Кредиты 5», «Результаты обучения по дисциплине».

    Хвост строчными буквами может оказаться и значением («Форма контроля экзамен»), это решает parse.
    """
    if name := words.field(text):
        return name, "", ""
    for mark in (r":", r"\s[–—-]\s", r"\t"):
        label, *value = re.split(mark, text, maxsplit=1)
        name = words.field(label) or ("" if exact else words.field_start(label)[0])
        if value and name:
            return name, value[0].strip(), ""
    name, rest = ("", "") if exact else words.field_start(text)
    if name and _is_value(rest):
        return name, rest, ""
    return (name, "", rest) if name and len(text.split()) <= longest else ("", "", "")


class _Reader:
    """Идёт по документу сверху вниз и раскладывает строки по полям и разделам."""

    def __init__(self, doc: Document, words: Words):
        self.doc, self.words = doc, words
        self.current = ""                                           # открытый раздел
        self.tails: dict[str, Block] = {}

    def line(self, block: Block) -> None:
        if self.doc.pdf and self.words.is_head(block.text):
            self.current = ""
            return
        # Тема и название книги могут начинаться со слов из словаря: там подпись узнают только целиком.
        name, value, tail = _label(block.text, self.words, exact=self.current in ("темы", "литература"))
        control = (name, self.current) == ("форма контроля", "оценивание")
        if control and value:                                       # форма контроля внутри раздела об оценивании
            self.doc.fields.setdefault(name, Block(value, block.place))
        if not name or name == "тема" or control or self._is_code_column(name, value):
            if self.current:
                self.doc.sections[self.current].append(block)
        elif self.doc.pdf and self.doc.sections.get(name) and name != self.current:
            self.current = ""                                       # раздел уже был: это колонка таблицы
        else:
            self.current = self.doc.open(name, value, block.place)
            if tail:
                self.tails.setdefault(name, Block(tail, block.place))

    def _is_code_column(self, name: str, value: str) -> bool:
        """«Код | Результат обучения» — заголовок таблицы результатов, а не код дисциплины."""
        return name == "код" and self.current == "результаты обучения" and not re.search(r"\d", value)

    def table(self, blocks: list[Block]) -> None:
        head, above = self._header([b.cells for b in blocks]), self.current
        for block in blocks[:head]:
            self._facts(block)
        if above and not self.doc.sections[above]:                  # таблица под заголовком — его содержание
            self.doc.sections[above].append(blocks[0])
        if head is None:
            return
        names = [self.words.field(c) for c in blocks[head].cells]
        if "тема" in names:
            self.current = self.doc.open("темы")
        data = []
        for i, block in enumerate(blocks[head + 1:], start=head + 1):
            row = {n: Block(c, block.place) for n, c in reversed([*zip(names, block.cells)]) if n and c}
            if any(self.words.field(b.text) == n for n, b in row.items()):
                continue                                            # второй этаж шапки или шапка на новой странице
            if "тема" in names and self.words.field(block.cells[0]):
                self.table(blocks[i:])                              # темы кончились, дальше другие разделы
                break
            if self.current:
                self.doc.sections[self.current].append(block)
            if "тема" not in row and sum(map(bool, block.cells)) == 1:
                row = {"раздел": Block(next(filter(None, block.cells)), block.place)}
            elif "дисциплина" in names and "дисциплина" not in row and not any(map(self.words.is_total, block.cells)):
                self.doc.unread.append(block)
            data.append(row)
        if "тема" in names:
            self.doc.topics += [row["тема"] for row in data if "тема" in row]
        elif len(data) == 1:                                        # сведения об одной дисциплине, записанные в строку
            for name, block in data[0].items():
                self.doc.open(name, block.text, block.place)
        self.doc.rows += data

    def _header(self, rows: list[tuple[str, ...]]) -> int | None:
        """Номер строки-заголовка: в ней названия полей, а под ней — значения, а не другие названия."""
        for i, cells in enumerate(rows[:-1]):
            names, below = [self.words.field(c) for c in cells], rows[i + 1:]
            paired = any(name and re.search(r"\d", value) and not _CODE_CELL.fullmatch(value)
                         for name, value in zip(names, cells[1:]))      # «Кредиты | 5»
            facts = 2 * sum(bool(self.words.field(r[0])) for r in below) > len(below)
            if "тема" in names or sum(map(bool, names)) > 1 and not (paired or facts or self.words.field(below[0][0])):
                return i
        return None

    def _facts(self, block: Block) -> None:
        """Строка таблицы «подпись | значение», в том числе две пары в одной строке."""
        cells = [c for c in block.cells if c]
        if len(cells) > 1 and not cells[0].strip(" .)0123456789"):  # первая колонка — номер строки
            cells = cells[1:]
        if len(cells) < 2:
            for line in "".join(cells).splitlines():
                self.line(Block(line, block.place))
            return
        labels = [_label(cells[0], self.words, exact=self.current == "темы", longest=99)]
        for cell in cells[1:]:
            name, value, _ = _label(cell, self.words, exact=True)
            labels.append((name, value, "") if value or len(cells) > 2 else ("", "", ""))   # вторая из двух — значение
        first, text_only = labels[0][0], self.current in ("темы", "литература")
        starts = [i for i, label in enumerate(labels) if label[0]]           # «Факультет | ИТ | Кредиты | 5»
        if not starts or first == "тема" or not first and text_only or self._is_code_column(first, cells[1]):
            if self.current:
                self.doc.sections[self.current].append(block)
            return
        for start, end in zip(starts, [*starts[1:], len(cells)]):
            value = "\n".join(filter(None, [labels[start][1], *cells[start + 1:end]]))
            self.current = self.doc.open(labels[start][0], value, block.place)


# ---------- результаты обучения, перечень дисциплин, темы ----------
def outcome_texts(doc: Document) -> dict[int, Block]:
    """Формулировки результатов обучения из паспорта: номер → текст и место."""
    section = doc.sections.get("результаты обучения", [])
    if doc.pdf:
        return _outcomes_in_pdf(section, _DEFINITION) or _outcomes_in_pdf(section, _NUMBERED)
    return _outcomes_in_columns(doc.blocks) or _definitions(p for b in doc.blocks for p in _coded(b)) \
        or _definitions(p for b in section for p in _numbered(b))


def _definitions(parts: Iterable[tuple[int, Block]]) -> dict[int, Block]:
    """Первая настоящая формулировка для каждого номера."""
    found: dict[int, Block] = {}
    for n, part in parts:
        text = " ".join(part.text.split()).strip(" .;")
        if n not in found and len(text) >= MIN_OUTCOME and text.lstrip("«\"")[:1].isalpha() \
                and not _CODE_LIST.match(text):
            found[n] = Block(text, part.place)
    return found


def _outcomes_in_columns(blocks: list[Block]) -> dict[int, Block]:
    """«РО1 | РО2 | РО3» в строке, формулировки — в строке под ней."""
    for head, body in zip(blocks, blocks[1:]):
        codes = [_CODE_CELL.fullmatch(c) for c in head.cells]
        if sum(map(bool, codes)) > 1:
            if found := _definitions((int(m[1]), Block(t, body.place)) for m, t in zip(codes, body.cells) if m):
                return found
    return {}


def _outcomes_in_pdf(lines: list[Block], mark: re.Pattern) -> dict[int, Block]:
    """Формулировка занимает несколько строк, а код может стоять на отдельной строке."""
    text, places = "\n".join(b.text for b in lines), [b.place for b in lines for _ in range(len(b.text) + 1)]
    parts = [(n, Block(_ROW_NUMBER.sub("", body), places[start])) for n, start, body in _split(text, mark)]
    found = _definitions(parts)
    return found if 2 * len(found) > len(parts) else {}             # коды стоят отдельно от формулировок


def _split(text: str, mark: re.Pattern) -> list[tuple[int, int, str]]:
    """Номер, начало и текст каждой формулировки: от своего кода до следующего."""
    marks = [*mark.finditer(text)]
    ends = [*(m.start() for m in marks[1:]), len(text)]
    return [(int(m[m.lastindex]), m.start(), text[m.end():end]) for m, end in zip(marks, ends)]


def _coded(block: Block) -> list[tuple[int, Block]]:
    """«РО1. Применяет…», «3 | РО1 | Применяет…», «РО1 Применяет…; РО2 Проектирует…»."""
    codes = [(i, int(m[1])) for i, c in enumerate(block.cells) if (m := _CODE_CELL.fullmatch(c))]
    if codes:
        i, n = codes[0]
        return [(n, Block(max(block.cells[i + 1:], key=len, default=""), block.place))] if len(codes) == 1 else []
    return [(n, Block(t, block.place)) for c in block.cells or (block.text,) for n, _, t in _split(c, _DEFINITION)]


def _numbered(block: Block) -> list[tuple[int, Block]]:
    if block.cells and block.cells[0].strip(" .)").isdigit():
        return [(int(block.cells[0].strip(" .)")), Block(max(block.cells[1:], key=len, default=""), block.place))]
    return [(n, Block(t, block.place)) for c in block.cells or (block.text,) for n, _, t in _split(c, _NUMBERED)]


def listed_disciplines(doc: Document, words: Words) -> list[Discipline]:
    """Перечень дисциплин из таблицы паспорта. Компонент бывает указан не в колонке, а в строке раздела."""
    result, component = [], ""
    for row in doc.rows:
        text = {name: " ".join(block.text.split()) for name, block in row.items()}
        name = text.get("дисциплина", "")
        if heading := text.get("раздел") or (name if words.is_section(name) else ""):
            component = words.find("компонент", heading)
        elif name and not words.is_total(name):
            own = words.find("компонент", f"{text.get('цикл', '')} {text.get('компонент', '')}")
            result.append(Discipline(text.get("код", ""), name, next(iter(numbers(text.get("кредиты", ""))), None),
                                     row["дисциплина"].place, component=own or component))
    return result


def topics(doc: Document) -> list[Block]:
    """Темы силлабуса без номеров недель. Есть таблица с колонкой «Тема» — берут только её."""
    blocks = doc.topics or [Block(part, b.place) for b in doc.sections.get("темы", [])
                            for part in re.split(r"\s*[;\n]\s*", max(b.cells or (b.text,), key=len))]
    numbered = 2 * sum(bool(_TOPIC_NUMBER.match(b.text)) for b in blocks) > len(blocks)
    result: list[Block] = []
    for block in blocks:
        whole = " ".join(block.text.split())
        text = _TOPIC_NUMBER.sub("", whole).strip()
        if set(norm(text).split()) <= _TOPIC_HEAD:
            continue
        if doc.pdf and numbered and result and text == whole:       # перенос строки
            result[-1] = Block(f"{result[-1].text} {text}", result[-1].place)
        else:
            result.append(Block(text, block.place))
    return result


def authors(doc: Document) -> list[str]:
    """Имена разработчиков целиком и по словам: ядро заменит их метками до обращения к ИИ."""
    names = [n.strip() for block in doc.sections.get("автор", [])[:5] for n in re.split(r"[,;|]", block.text)]
    return names + [word for n in names for word in re.findall(r"[^\W\d_]{3,}", n) if word[0].isupper()]
