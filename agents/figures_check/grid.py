"""Таблицы документов: показатель в названии строки или колонки, число в ячейке, проверка строки «Итого»."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, replace
from decimal import Decimal

from kuam_core.tables import to_date

from .passport import Indicator, is_unit, plain, single, unit_of
from .rules import (DIFF, DOUBT, GLUE, NARROW, OK, Found, Rules, Skipped, Sum, _stems, alike, far, judge, locate, read_text,
                    soften)
from .text import tokenize

IN_LABEL = GLUE | _stems("том числе них оның ішінде")
SKIP_COLUMN = ("план", "прогноз", "цел", "норматив", "порог", "измен", "прирост", "отклон", "динамик", "темп", "код", "№",
               "прошл", "предыдущ", "жоспар", "стр", "пункт", *NARROW)
NOT_SUM = ("%", "дол", "средн", "балл", "индекс", "коэф", "возраст", "процент", "рейтинг", "№", "код", "год", "дата")
TOTAL = re.compile(r"\s*(итого|всего|барлығы|жиыны)(\s+по\s+(университету|вузу))?\s*[:.]?\s*", re.I)
SUBTOTAL = re.compile(r"\s*(итого|всего|барлығы|жиыны)\b", re.I)
NESTED = re.compile(r"\s*[-–—]?\s*(в том числе|из них|в т\.\s?ч|оның ішінде)", re.I)


@dataclass(frozen=True)
class Row:
    place: str
    cells: list[str]


@dataclass(frozen=True)
class Label:
    item: Indicator
    extra: str                          # уточняющее слово: «…студентов магистратуры»


def read_label(text: str, rules: Rules) -> Label | None:
    """Показатель в названии строки или колонки."""
    tokens = tokenize(re.sub(r"\([^()]*\)", " ", text))
    spans = locate(tokens, rules)
    if not spans:
        return None
    inside = range(spans[0].start, spans[0].end)
    extra = [t.text for i, t in enumerate(tokens) if t.kind == "word" and i not in inside
             and t.stem not in IN_LABEL | spans[0].item.own and not is_unit(t.stem)]
    return Label(spans[0].item, extra[0] if extra else "")


def day_of(text: str) -> tuple[dt.date, dt.date] | None:
    """Дата в шапке или в ячейке: «2026 год», «на 01.10.2026»."""
    if date := to_date(text):
        return date, date
    spans = [t.span for t in tokenize(text) if t.kind == "date"]
    return spans[0] if len(spans) == 1 else None


def is_prose(text: str) -> bool:
    return len(text) > 25 and not single(text) and any(t.kind == "num" for t in tokenize(text))


class Grid:
    """Одна таблица. Шапка — строки до первой строки с числом."""

    def __init__(self, rows: list[Row], rules: Rules):
        self.rules = rules
        rows = [r for r in rows if not self._numbering(r)]
        first = next((i for i, r in enumerate(rows) if any(single(c) or i and is_prose(c) for c in r.cells[1:])), len(rows))
        self.rows, self.width = rows[first:], max((len(r.cells) for r in rows), default=0)
        head = [r for r in rows[:first] if sum(bool(c.strip()) for c in r.cells) > 1]          # без названия таблицы
        names = [[self.cell(r, c) for c in range(self.width)] for r in head]
        for row in names[:-1]:                          # «2025» над «план» и «факт» относится к обеим колонкам
            for c in range(1, self.width):
                row[c] = row[c] or row[c - 1]
        self.head = [", ".join(dict.fromkeys(filter(None, column))) for column in zip(*names)] or [""] * self.width

    @staticmethod
    def _numbering(row: Row) -> bool:
        """Строка «1 | 2 | 3 | 4» под шапкой."""
        filled = [c.strip() for c in row.cells if c.strip()]
        return len(filled) > 2 and filled == [str(i) for i in range(1, len(filled) + 1)]

    @staticmethod
    def cell(row: Row, c: int) -> str:
        return row.cells[c].strip() if c < len(row.cells) else ""

    def result(self) -> tuple[list[Found], list[Skipped], list[Sum]]:
        found, skipped, sums = [], [], self.totals()
        for row in self.rows:
            hit = next(((c, label) for c in range(self.width) if not is_prose(self.cell(row, c))
                        and not single(self.cell(row, c)) and (label := read_label(self.cell(row, c), self.rules))), None)
            good, bad = self._line(row, *hit) if hit else self._columns(row)
            for c, text in enumerate(row.cells):
                if is_prose(text):                                              # ответ анкеты: «6 240, в том числе …»
                    name = f"{self.cell(row, hit[0])} — " if hit and not read_label(text, self.rules) else ""
                    a, b, s = read_text(name + text, self.rules)
                    good, bad, sums = good + a, bad + b, sums + s
            found += [replace(x, place=row.place) for x in good]
            skipped += [replace(x, place=row.place) for x in bad]
            sums = [replace(x, place=x.place or row.place) for x in sums]
        return found, skipped, sums

    # ---------- показатель в строке ----------
    def _line(self, row: Row, at: int, label: Label) -> tuple[list[Found], list[Skipped]]:
        """«Численность студентов | чел. | 5 980 | 6 240»."""
        name = self.cell(row, at)
        others = [c for i, c in enumerate(row.cells) if i != at and c.strip() and not single(c) and len(c) < 25]
        units = [unit_of(c) for c in others if all(t.kind != "word" or is_unit(t.stem) for t in tokenize(c))]
        row_day = next(filter(None, map(day_of, others)), None) or day_of(name)
        numbers = [c for c in range(self.width) if c != at and single(self.cell(row, c)) and "№" not in self.head[c]]
        numbers = [c for c in numbers if TOTAL.fullmatch(self.head[c])] or numbers      # «Бакалавриат | Магистратура | Всего»
        good, bad = [], []
        for c in numbers:
            head, number = self.head[c], single(self.cell(row, c))[0].text
            if any(w.startswith(SKIP_COLUMN) for w in re.findall(r"[^\W\d_]+|№", head.lower())):
                hit, why = None, f"колонка «{head}»"
            else:
                day = day_of(head) or row_day
                hit, why = self._compare(label, row, c, [*units, unit_of(name), unit_of(head)], day, name)
            if hit:
                good.append((hit, day))
            else:
                bad.append(Skipped(label.item.name, number, why, _line_text(row)))
        loose = [x for x, day in good if day is None]
        if len(loose) > 1 and any(x.status == DIFF for x in loose):     # какая из колонок без даты нужна, решит человек
            same = any(x.status == OK for x in loose)
            for x in (x for x in loose if x.status == DIFF):
                good.remove((x, None))
                if same and x.item.past(x.amount) or not same and alike(x):
                    good.append((soften(x, "в строке несколько чисел без даты"), None))
                else:
                    bad.append(Skipped(x.item.name, x.text, "в строке несколько чисел", x.quote))
        return [x for x, _ in good], bad

    # ---------- показатель в шапке ----------
    def _columns(self, row: Row) -> tuple[list[Found], list[Skipped]]:
        """Берём только строку «Итого», строку с датой или единственную строку: остальные — это части."""
        first = next((c for c in row.cells if re.search(r"[^\W\d_]|\d{4}", c)), "").strip()
        day = day_of(first)
        good, bad = [], []
        if TOTAL.fullmatch(first) or day or len(self.rows) == 1:
            for c in range(self.width):
                label, cell = read_label(self.head[c], self.rules), single(self.cell(row, c))
                if label and cell:
                    name = self.head[c] if len(self.rows) == 1 else f"{self.head[c]}, {first}"
                    hit, why = self._compare(label, row, c, [unit_of(self.head[c])], day or day_of(self.head[c]), name)
                    if hit and hit.status == DIFF and not day and len(self.rows) > 1 and not hit.item.past(hit.amount):
                        why = "таблица может быть не обо всём вузе"       # «Итого» по одному факультету или форме обучения
                        hit = None if far(hit) else replace(hit, status=DOUBT, reason=why)
                    if hit:
                        good.append(hit)
                    else:
                        bad.append(Skipped(label.item.name, cell[0].text, why, _line_text(row)))
        return good, bad

    def _compare(self, label: Label, row: Row, c: int, context: list, day, name: str) -> tuple[Found | None, str]:
        token, own_kind, scale = single(self.cell(row, c))
        item, value, digits = label.item, token.value, token.digits
        kind = own_kind or next((k for k, _ in context if k), None)
        if kind and kind != item.kind:
            return None, "другая единица"
        scale = scale or next((s for _, s in context if s), None) or (Decimal(1) if kind else item.scale)
        if item.kind == "percent" and 0 < value <= 1 < item.now.amount and not own_kind:
            value, digits = value * 100, max(digits - 2, 0)                     # Excel хранит 71,8 % как 0,718
        amount, step = value * scale, Decimal(1).scaleb(-digits) * scale
        status, base, why = judge(self.rules, item, amount, step, day)
        if status is None:
            return None, why
        hit = Found(item, status, base, amount, token.text, scale, why, f"{name}: {self.cell(row, c)}", -1)
        if label.extra and amount != base.amount:
            if not alike(hit):
                return None, f"в названии есть «{label.extra}»: это другой показатель"
            return replace(hit, status=DOUBT, reason=f"в названии есть «{label.extra}»: возможно, это другой показатель"), ""
        return hit, ""

    # ---------- строка «Итого» ----------
    def totals(self) -> list[Sum]:
        """Сумма строк против итога. Таблицу со строками «в том числе» не проверяем: в ней есть повторы."""
        labels = [next((c for c in r.cells if re.search(r"[^\W\d_]", c)), "") for r in self.rows]
        if not any(map(SUBTOTAL.match, labels)) or any(map(NESTED.match, labels)):
            return []
        return [x for c in range(self.width) if not any(w in self.head[c].lower() for w in NOT_SUM)
                for x in self._column(c, labels)]

    def _column(self, c: int, labels: list[str]) -> list[Sum]:
        every, since, subtotals, result = [], [], [], []
        for row, label in zip(self.rows, labels):
            text = self.cell(row, c)
            cell = single(text)
            if not cell and text not in ("", "-", "–", "—") or cell and cell[1] == "percent":
                return []                                                   # в колонке текст или доли: складывать нечего
            value = cell[0].value * (cell[2] or 1) if cell else Decimal(0)
            if not SUBTOTAL.match(label):
                every.append(value)
                since.append(value)
                continue
            options = [x for x in (since, every, subtotals) if sum(v != 0 for v in x) > 1]
            blur = Decimal(len(every)) / 2 * Decimal(1).scaleb(-cell[0].digits) if cell and cell[0].digits else 0
            # итог меньше самой большой строки — это среднее, а не сумма
            if cell and options and all(abs(sum(x) - value) > blur for x in (*options, _top_level(every))) and value > max(every):
                rows = options[0]
                shown = " + ".join(map(plain, rows)) if len(rows) <= 8 else f"сумма {len(rows)} строк"
                result.append(Sum("total", plain(value), plain(sum(rows)), f"{shown} = {plain(sum(rows))}",
                                  f"{self.head[c] or f'колонка {c + 1}'}, {label.strip(' :')}: {text}", row.place))
            subtotals.append(value)
            since = []
        return result


def _top_level(values: list[Decimal]) -> list[Decimal]:
    """«Факультет 30, его кафедры 10 и 20»: строку, равную сумме следующих, считаем, а сами эти строки — нет."""
    result, i = [], 0
    while i < len(values):
        result.append(values[i])
        total, end = Decimal(0), i + 1
        while values[i] and end < len(values) and total < values[i]:
            total, end = total + values[end], end + 1
        i = end if values[i] and total == values[i] else i + 1
    return result


def _line_text(row: Row) -> str:
    return " | ".join(c.strip() for c in row.cells if c.strip())[:200]
