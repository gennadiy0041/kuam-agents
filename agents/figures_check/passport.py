"""Паспорт показателей: утверждённые значения, другие названия, даты, допуски и формулы долей."""

from __future__ import annotations

import datetime as dt
import re
from calendar import monthrange
from dataclasses import dataclass, field, replace
from decimal import Decimal
from functools import cached_property

from kuam_core.tables import ROW, number, to_date, to_text

from .text import Token, stem, stems, tokenize

SCALES = {"тыс": 3, "тысяч": 3, "мың": 3, "млн": 6, "миллион": 6, "млрд": 9, "миллиард": 9}
KINDS = {"%": "percent", "процент": "percent", "пайыз": "percent", "тенг": "money", "тг": "money", "kzt": "money",
         "₸": "money", "м2": "area", "м²": "area", "га": "hectare"}
PIECES = {stem(w) for w in "чел человек адам адамды ед единиц шт штук экз экземпляров дана".split()}


@dataclass(frozen=True)
class Value:
    amount: Decimal                     # в основных единицах: «4 850 млн» → 4 850 000 000
    step: Decimal                       # точность записи: у «71,8» это 0,1
    day: dt.date | None                 # последний день: у «2026» это 31.12.2026
    tolerance: Decimal
    source: str
    owner: str
    row: int
    since: dt.date | None = None        # первый день: у «2026» это 01.01.2026, у точной даты — она сама
    when: str = ""                      # «на 01.10.2026», «за 2026 год», «за 2026/2027 уч. год»


@dataclass
class Indicator:
    name: str
    unit: str
    kind: str                           # percent | money | area | hectare | count
    scale: Decimal
    forms: list[tuple[str, ...]] = field(default_factory=list)
    values: list[Value] = field(default_factory=list)       # от новых к старым
    formula: str = ""

    @property
    def now(self) -> Value:
        return self.values[0]

    @cached_property
    def own(self) -> set[str]:
        """Слова, которые могут стоять сразу после числа: «6 240 студентов», «1 150 мест». Нужны, когда паспорт уже прочитан."""
        return {word for form in self.forms for word in form if len(word) > 2} | set(stems(self.unit))

    def show(self, amount: Decimal | None = None) -> str:
        return f"{self.digits(self.now.amount if amount is None else amount)}\u00a0{self.unit}".strip()

    def past(self, amount: Decimal) -> Value | None:
        """Прежнее значение паспорта, равное этому числу."""
        return next((v for v in self.values[1:] if v.amount == amount and v.day), None)

    def digits(self, amount: Decimal) -> str:
        """Число с той же точностью, что в паспорте: «3,0», а не «3»."""
        return number(amount / self.scale, max(0, -(self.now.step / self.scale).normalize().as_tuple().exponent))


@dataclass(frozen=True)
class Doubt:
    row: int
    name: str
    what: str


def plain(value: Decimal, digits: int = 3) -> str:
    text = number(value, digits)
    return text.rstrip("0").rstrip(",") if "," in text else text


def unit_of(text: str) -> tuple[str | None, Decimal | None]:
    """«млн тенге» → деньги, миллион. None — в тексте этого нет."""
    kind = scale = None
    for token in tokenize(text):
        key = token.stem or token.text
        if key in SCALES:
            scale = Decimal(10) ** SCALES[key]
        kind = kind or KINDS.get(key) or ("count" if key in PIECES else None)
    return ("area" if re.search(r"\bкв(?:адратн\w*)?\.?\s*м", text, re.I) else kind), scale


def is_unit(word: str) -> bool:
    return word in SCALES or word in KINDS or word in PIECES or word in ("кв", "м", "квадратн", "метр")


def single(text: str) -> tuple[Token, str | None, Decimal | None] | None:
    """Ячейка с одним числом и, может быть, единицей: «6 240 чел.», «4,85 млрд тенге»."""
    tokens = tokenize(text)
    numbers = [t for t in tokens if t.kind == "num"]
    if len(numbers) != 1 or any(t.kind in ("date", "ref") or t.kind == "word" and not is_unit(t.stem) for t in tokens):
        return None
    return numbers[0], *unit_of(text)


def period(raw) -> tuple[dt.date | None, dt.date | None, str]:
    """Дата паспорта: первый и последний день и как об этом сказать. Часто пишут только год или учебный год."""
    if date := to_date(raw):
        return date, date, f"на {date:%d.%m.%Y}"
    text = to_text(raw)
    spans = [t.span for t in tokenize(text) if t.kind == "date"]
    if len(spans) != 1:
        return None, None, ""
    return *spans[0], f"за {text} год" if text.isdigit() else f"за {text}"


_NAME_UNIT = re.compile(r"\s*(?:,\s*([^,()]+)|\(([^()]+)\))\s*$")


def split_name(name: str) -> tuple[str, str]:
    """«Численность студентов, чел.» → название и единица."""
    hit = _NAME_UNIT.search(name)
    tail = (hit[1] or hit[2]) if hit else ""
    if tail and any(unit_of(tail)) and all(t.kind != "word" or is_unit(t.stem) for t in tokenize(tail)):
        return name[:hit.start()], tail.strip()
    return name, "%" if re.match(r"(?:доля|процент|удельный вес)\b", name, re.I) else ""


def add_months(day: dt.date, months: int) -> dt.date:
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return dt.date(year, month + 1, min(day.day, monthrange(year, month + 1)[1]))


def parse(rows: list[dict], default: Decimal) -> tuple[list[Indicator], list[Doubt]]:
    """Строки паспорта → показатели. Несколько строк с одним названием — значения на разные даты."""
    found: dict[tuple, Indicator] = {}
    doubts: list[Doubt] = []
    for row in rows:
        (name, name_unit), raw = split_name(to_text(row["name"])), to_text(row["value"])
        cell = single(raw)
        if not name or not cell:
            what = f"значение «{raw or 'пусто'}» не читается как одно число" if name else "нет названия показателя"
            doubts.append(Doubt(row[ROW], name or "—", f"{what}, строка не сверялась"))
            continue
        token, kind, scale = cell
        item = found.get(stems(name))
        unit = to_text(row["unit"]) or raw[token.end:].strip() or name_unit or (item.unit if item else "")
        kind, scale = unit_of(unit)[0] or kind or "count", unit_of(unit)[1] or scale or Decimal(1)
        if item is None:
            item = found[stems(name)] = Indicator(name, unit, kind, scale, [stems(name)])
        elif (kind, scale) != (item.kind, item.scale):
            doubts.append(Doubt(row[ROW], name, f"единица «{unit}» отличается от «{item.unit}» в другой строке этого "
                                "показателя, строка не сверялась"))
            continue
        if kind == "percent" and isinstance(row["value"], float) and 0 < row["value"] < 1:
            token = replace(token, value=token.value * 100, digits=max(token.digits - 2, 0))    # так Excel хранит проценты
            doubts.append(Doubt(row[ROW], name, f"в ячейке {raw.replace('.', ',')}, прочитано как {plain(token.value)}\u00a0%, "
                                "проверьте"))
        since, day, when = period(row["day"])
        if day is None:
            doubts.append(Doubt(row[ROW], name, "дата не указана или не читается, значение принято как действующее"))
        tolerance = _tolerance(to_text(row["tolerance"]), token.value, item, default)
        if tolerance is None:
            doubts.append(Doubt(row[ROW], name, f"допуск «{to_text(row['tolerance'])}» не читается, принят {default}"))
            tolerance = default
        value = Value(token.value * scale, Decimal(1).scaleb(-token.digits) * scale, day, tolerance * scale,
                      to_text(row["source"]), to_text(row["owner"]), row[ROW], since, when)
        same = next((v for v in item.values if (v.since, v.day) == (since, day)), None)
        if same is None or same.amount != value.amount:
            item.values.append(value)
        if same and same.amount != value.amount:
            doubts.append(Doubt(row[ROW], name, f"{'на ту же дату' if day else 'без даты'} в строке {same.row} стоит другое значение, "
                                f"{item.show(same.amount)}; пока это не исправлено, при сверке подходит любое из двух"))
        item.formula = item.formula or to_text(row["formula"])
        _add_forms(item, name, to_text(row["aliases"]))
    items = [i for i in found.values() if i.values]
    for item in items:
        item.values.sort(key=lambda v: v.day or dt.date.max, reverse=True)
    doubts += _shared_forms(items)
    _add_synonyms(items)
    return items, doubts + _formula_doubts(items)


def _tolerance(text: str, value: Decimal, item: Indicator, default: Decimal) -> Decimal | None:
    if not text or text in "—-–":
        return default
    cell = single(re.sub(r"±|п\.?\s?п\.?", "", text))
    if not cell:
        return None
    relative = "%" in text and item.kind != "percent"           # «1 %» от числа людей — это часть значения
    return abs(value * cell[0].value / 100) if relative else cell[0].value


def _add_forms(item: Indicator, name: str, aliases: str) -> None:
    marks = r"[;\n]" if re.search(r"[;\n]", aliases) else ","
    for form in (re.sub(r"\(.*?\)", " ", name), *re.split(marks, aliases)):
        if (words := stems(form)) and words not in item.forms and max(map(len, words)) > 2:
            item.forms.append(words)


def _shared_forms(items: list[Indicator]) -> list[Doubt]:
    """Одно название у двух показателей: по нему нельзя понять, о чём речь. Основное название сильнее дополнительного."""
    doubts, owners = [], {}
    for item in items:
        for form in item.forms:
            owners.setdefault(form, []).append(item)
    for form, group in owners.items():
        if len(group) > 1:
            for item in group:
                if stems(item.name) != form:
                    item.forms.remove(form)
            names = " и ".join(f"«{i.name}»" for i in group)
            doubts.append(Doubt(group[-1].now.row, group[-1].name, f"одно и то же другое название стоит у показателей "
                                f"{names}, поэтому оно не использовано"))
    return doubts


_COUNT = tuple(stem(w) for w in ("численность", "количество", "число"))


def _add_synonyms(items: list[Indicator]) -> None:
    """«Общее количество программ» = «число программ». Название, которое подошло бы двум показателям, не добавляем."""
    busy = {form for item in items for form in item.forms}
    extra: dict[tuple, list[Indicator]] = {}
    for item in items:
        for form in item.forms:
            bare = form[1:] if form[0] in ("общ", "всег") else form
            variants = [(word, *bare[1:]) for word in _COUNT] if bare[0] in _COUNT else [bare]
            for variant in variants:
                if len(variant) > 1 and variant not in busy and item not in extra.setdefault(variant, []):
                    extra[variant].append(item)
    for form, owners in extra.items():
        if len(owners) == 1:
            owners[0].forms.append(form)


def parts(item: Indicator, items: list[Indicator]) -> tuple[Indicator, Indicator] | None:
    """«Преподаватели со степенью / Численность преподавателей × 100» → два показателя паспорта."""
    halves = re.split(r"\s*[/÷:]\s*", re.sub(r"[×xх*]\s*100\s*%?|[()=]", " ", item.formula))
    found = [next((i for i in items if stems(half) in i.forms), None) for half in halves]
    return (found[0], found[1]) if item.kind == "percent" and len(found) == 2 and all(found) else None


def _formula_doubts(items: list[Indicator]) -> list[Doubt]:
    """Доля в самом паспорте должна получаться из его же части и целого."""
    doubts = []
    for item in (i for i in items if i.formula):
        pair = parts(item, items)
        if not pair:
            doubts.append(Doubt(item.now.row, item.name, f"формула «{item.formula}» не разобрана: нужны два названия из "
                                "паспорта через дробь"))
            continue
        for value in item.values:
            part, whole = (next((v for v in p.values if v.day == value.day), p.now if value is item.now else None)
                           for p in pair)
            if part and whole and whole.amount:
                real = part.amount / whole.amount * 100
                if abs(real - value.amount) > max(value.tolerance, value.step / 2):
                    doubts.append(Doubt(value.row, item.name, f"в паспорте {item.show(value.amount)}, а по формуле "
                                        f"{pair[0].show(part.amount)} / {pair[1].show(whole.amount)} = {plain(real, 1)}\u00a0%"))
    return doubts
