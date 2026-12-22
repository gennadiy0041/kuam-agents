"""Как результат видит сотрудник: замечания, таблицы, файлы и черновики."""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from kuam_core.contract import Draft, Finding, Table
from kuam_core.export import save_docx, save_xlsx
from kuam_core.norms import Norms
from kuam_core.tables import number, plural

from .intake import Problem
from .parse import MAIN, fold, program_key
from .rules import (ABSENT, COVERED, EBS, EMPTY, EXPIRED, FOREIGN, FULL, LACK, NOT_BOOK, PART, UNREAD,
                    UNSURE, WAITING, Card, Edition, Entry, Need, Renewal, plain)

MAX_FINDINGS = 15
READY = (FULL, PART)
GREEN, YELLOW, RED = "D7EFDC", "FFF1C9", "F9D9D5"
COLOURS = {**dict.fromkeys((*COVERED, FULL, "норма выполнена"), GREEN),
           **dict.fromkeys((*WAITING, PART, UNSURE), YELLOW),
           **dict.fromkeys((FOREIGN, EXPIRED, EMPTY, ABSENT, LACK, "ниже нормы"), RED)}
WHY = {FOREIGN: "в фонде есть только на другом языке", ABSENT: "в фонде нет", EMPTY: "в фонде числится 0 экземпляров",
       EBS: "печатного издания нет", EXPIRED: "печатного издания нет, доступ к ЭБС не действует"}


@dataclass
class Facts:
    cards: list[Card]
    entries: list[Entry]
    needs: list[Need]
    renewal: list[Renewal]
    problems: list[Problem]
    since: dt.date
    today: dt.date
    min_titles: Decimal
    courses_norm: Decimal
    renewal_norm: Decimal
    max_age: int
    has_students: bool
    has_ebs: bool
    has_dates: bool
    fund_file: str

    def is_old(self, edition: Edition) -> bool:
        return bool(edition.book.year) and self.today.year - edition.book.year > self.max_age

    @property
    def to_buy(self) -> int:
        return sum(n.buy or 0 for n in self.needs)

    @property
    def analogs(self) -> int:
        return sum(n.buy or 0 for n in self.needs if n.analog)

    def with_status(self, *statuses: str) -> list[Entry]:
        return [e for e in self.entries if e.status in statuses]


def until(day: dt.date | None) -> str:
    return "нет" if day is None else "бессрочно" if day == dt.date.max else f"до {day:%d.%m.%Y}"


def in_language(language: str) -> str:
    return f"на {language[:-2]}ом языке" if language.endswith("кий") else f"на языке «{language}»"


def how_counted(f: Facts) -> str:
    return (f"Дисциплина обеспечена, если на языке обучения доступно изданий основной литературы не меньше "
            f"{plain(f.min_titles)}: экземпляр в фонде или действующая ЭБС. Каждый язык обучения считается отдельно. "
            "Хватает ли экземпляров на всех студентов, показывает лист закупки.")


def pairs(f: Facts) -> list[list]:
    """Одна строка на пару «запись — издание», даже если запись стоит в нескольких силлабусах."""
    result: dict[tuple, list] = {}
    for e in f.entries:
        for edition, reason in e.doubts:
            row = result.setdefault((fold(e.text), edition.ids[0]), [e.text, edition.ids[0], edition.label, reason, []])
            row[4].append(e.place)
    return [[*row[:4], "; ".join(row[4])] for row in result.values()]


# ---------- замечания ----------

def findings(f: Facts, norms: Norms) -> list[Finding]:
    found = [_lack(c, norms) for c in f.cards if c.verdict == LACK] + _renewal_findings(f, norms)
    if doubts := pairs(f):
        found.append(_group(
            "medium", f"Ждут проверки библиотекаря: {plural(len(doubts), 'пара', 'пары', 'пар')} книг",
            "Книги похожи, но отличаются годом, частью, автором или видом издания. До решения они не засчитаны "
            "и в закупку не входят.", [(f"«{r[0]}» и {r[1]} «{r[2]}»: {r[3]}", r[4]) for r in doubts],
            "Поставить «да» или «нет» в файле «Пары на подтверждение» и загрузить его при следующем запуске.",
            "Библиотека"))
    if expired := f.with_status(EXPIRED):
        rows = [(f"«{x.label}»: доступ {until(x.until) if x.until else 'без указанного срока'}", x.place)
                for e in expired for x in e.fits(True)]
        found.append(_group(
            "medium", f"Доступ к ЭБС не действует: {plural(len(rows), 'издание', 'издания', 'изданий')}",
            f"На {f.today:%d.%m.%Y} эти издания студентам недоступны, другой замены в фонде нет.", rows,
            "Продлить доступ или заказать печатное издание.", "Библиотека"))
    old = list({id(x): x for e in f.entries for x in e.found if f.is_old(x)}.values())
    if old:
        found.append(_group(
            "low", f"Старше {f.max_age} лет: {plural(len(old), 'издание', 'издания', 'изданий')} из силлабусов",
            f"Ориентир: {norms.ref('max_age')}. Правила обязательны для государственных организаций. "
            "В обеспеченность такие книги засчитаны.",
            [(f"«{x.label}»", x.place) for x in old], "Подобрать более новые издания.", "Авторы силлабусов"))
    if unread := unread_rows(f):
        found.append(_group(
            "low", f"Не разобрано или не учтено: {plural(len(unread), 'строка', 'строки', 'строк')}",
            "Агент не угадывает такие строки. Полный список — в таблице ниже.",
            [(f"«{r[1]}»: {r[2]}", r[0]) for r in unread], "Проверить строки и исправить те, где есть книга.",
            "Методический отдел"))
    return found


def _group(severity, title, detail, rows: list[tuple[str, str]], action, owner) -> Finding:
    """Одно замечание на группу одинаковых случаев: первые три целиком, остальные в таблице и в файле."""
    rest = f" И ещё {len(rows) - 3}." if len(rows) > 3 else ""
    return Finding(severity, title, detail, "; ".join(r[0] for r in rows[:3]) + "." + rest,
                   "; ".join(dict.fromkeys(r[1] for r in rows[:3])), action, owner)


def _lack(card: Card, norms: Norms) -> Finding:
    main = [e for e in card.entries if e.kind == MAIN and e.status != NOT_BOOK]
    return Finding(
        "high", f"«{card.unit.name}», {card.unit.language}: не хватает основной литературы",
        f"На языке обучения доступно изданий: {card.count(*COVERED, kind=MAIN)}, нужно не меньше "
        f"{norms.number('min_titles'):f}. Приказ требует обеспечить {norms.number('courses_share'):f} % дисциплин "
        f"({norms.ref('courses_share')}).",
        "; ".join(f"«{e.text}» — {e.status}" for e in main[:4]) or "в силлабусе нет ни одной книги основной литературы",
        "; ".join(dict.fromkeys(e.place for e in (main or card.entries)[:4])),
        f"Подобрать издания {in_language(card.unit.language)} и включить их в силлабус или в закупку.",
        "Методический отдел и библиотека")


def _renewal_findings(f: Facts, norms: Norms) -> list[Finding]:
    if not f.renewal or not f.has_dates:
        what = "даты поступления" if not f.has_dates else "образовательной программы"
        return [Finding("medium", "Обновление фонда рассчитать нельзя", f"Требование: {norms.ref('renewal_share')}.",
                        f"в выгрузке нет {what}", f.fund_file,
                        "Добавить в выгрузку колонки «Дата поступления» и «ОП».", "Библиотека")]
    found = []
    for r in f.renewal:
        verdict = r.conclusion(f.renewal_norm)
        if verdict == "норма выполнена":
            continue
        low = verdict == "ниже нормы"
        found.append(Finding(
            "high" if low else "medium",
            f"{program_name(f, r.program)}: обновление фонда " + ("ниже нормы" if low else "рассчитать нельзя"),
            f"За год нужно обновить не меньше {plain(f.renewal_norm)} % учебной литературы по каждой программе "
            f"({norms.ref('renewal_share')}).",
            f"{r.fresh} из {r.total} экз. поступили с {f.since:%d.%m.%Y}: {_share(r)} %; без даты {r.undated} экз.",
            f.fund_file + (f", без даты строки {', '.join(map(str, r.undated_rows[:5]))}" if r.undated_rows else "")
            + (" и ещё " + str(len(r.undated_rows) - 5) if len(r.undated_rows) > 5 else ""),
            "Включить в план закупки новые учебники для этой программы." if low
            else "Заполнить даты поступления в каталоге.", "Библиотека"))
    return found


def _share(r: Renewal) -> str:
    return number(Decimal(r.fresh * 1000 // r.total) / 10, 1)          # вниз: 2,97 % — это ещё не 3 %


def program_name(f: Facts, key: str) -> str:
    return next((c.unit.program for c in f.cards if key and program_key(c.unit.program) == program_key(key)), key) \
        or "Программа не указана"


# ---------- таблицы ----------

def card_table(f: Facts) -> Table:
    rows = [[c.unit.name, c.unit.language or "не указан", c.unit.program, c.books, c.count(*COVERED),
             c.count(*WAITING), c.verdict] for c in f.cards]
    return Table("Карта по дисциплинам", ["Дисциплина", "Язык обучения", "ОП", "Записей", "Доступно",
                                          "Проверить", "Вывод"], rows, how_counted(f))


def _need_title(n: Need) -> str:
    first = n.entries[0]
    if n.analog:
        return f"Аналог {in_language(n.language)} для книги «{first.found[0].label}»"
    return first.found[0].label if first.found else first.text


def _need_reason(f: Facts, n: Need) -> str:
    old = any(f.is_old(x) for x in n.entries[0].found)
    advice = "; издание устарело, лучше заказать новое" if old else ""
    return WHY.get(n.entries[0].status, "не хватает экземпляров") + advice


def need_table(f: Facts) -> Table:
    rows = [[_need_title(n), "; ".join(dict.fromkeys(f"{e.unit.name} ({e.kind})" for e in n.entries)),
             n.students if n.buy is not None else "—", n.have, n.buy if n.buy is not None else "—",
             until(n.ebs_until) if f.has_ebs else "не проверен", f"{_need_reason(f, n)}: {n.formula}"] for n in f.needs]
    return Table("Лист закупки", ["Издание", "Дисциплины", "Студентов", "Есть", "Купить", "Доступ в ЭБС",
                                  "Основание и расчёт"], rows,
                 "Сначала основная литература, затем книги без замены в ЭБС, затем по числу студентов")


def renewal_table(f: Facts) -> Table:
    rows = [[program_name(f, r.program), r.total, r.fresh, r.undated, _share(r), r.conclusion(f.renewal_norm)]
            for r in f.renewal]
    return Table("Обновление фонда по ОП", ["ОП", "Экземпляров", "Поступило", "Без даты", "Доля, %", "Вывод"],
                 rows, f"Поступления с {f.since:%d.%m.%Y} по {f.today:%d.%m.%Y}, норма {plain(f.renewal_norm)} %. "
                 "Норма относится к учебной литературе, а посчитаны все строки фонда, где указана ОП")


def unread_rows(f: Facts) -> list[list[str]]:
    return [[e.place, e.text, e.trouble] for e in f.with_status(UNREAD, NOT_BOOK)] + [list(p) for p in f.problems]


def unread_table(f: Facts) -> Table:
    return Table("Не разобрано или не учтено", ["Где", "Что написано", "Причина"], unread_rows(f))


def screen_tables(f: Facts) -> list[Table]:
    tables = [card_table(f), need_table(f),
              Table("Пары на подтверждение", ["Запись из силлабуса", "ID фонда", "Издание в фонде", "Почему сомнение",
                                              "Где указана"], pairs(f)),
              renewal_table(f), unread_table(f)]
    return [t for t in tables if t.rows]


def record_table(f: Facts) -> Table:
    rows = []
    for e in f.entries:
        paper, ebs = ([x for x in e.found if x.electronic == kind] for kind in (False, True))
        rows.append([e.unit.name, e.unit.language, e.unit.program, e.kind, e.text, e.status,
                     "; ".join(x.label for x in e.found), "; ".join(i for x in e.found for i in x.ids),
                     sum(x.copies for x in paper), "; ".join(until(x.until) for x in ebs),
                     f"старше {f.max_age} лет" if any(f.is_old(x) for x in e.found) else "", e.place])
    return Table("Записи силлабусов", ["Дисциплина", "Язык обучения", "ОП", "Вид", "Запись", "Вывод", "Найдено", "ID",
                                       "Экземпляров", "Доступ в ЭБС", "Возраст", "Где указана"], rows)


# ---------- файлы ----------

def files(f: Facts, folder: Path, found: list[Finding]) -> list[Path]:
    notes = Table("Замечания", ["Что найдено", "Подробности", "Основание", "Источник", "Что сделать"],
                  [[x.title, x.detail, x.evidence, x.source, x.action] for x in found])
    tables = [card_table(f), record_table(f), renewal_table(f), unread_table(f), notes]
    card = save_xlsx(folder / "Карта книгообеспеченности.xlsx", tables, "Карта книгообеспеченности (черновик)")
    result = [_paint(card),
              save_xlsx(folder / "Лист закупки.xlsx", [need_table(f)], "Лист закупки литературы (черновик)")]
    if rows := pairs(f):
        blank = Table("Пары на подтверждение", ["Запись из силлабуса", "ID фонда", "Издание в фонде", "Решение", "Дата",
                                                "Почему сомнение", "Где указана"],
                      [[*r[:3], "", "", *r[3:]] for r in rows],
                      "В колонке «Решение» поставьте «да», если это та же книга, или «нет». "
                      "Файл загрузите в поле «Решения по парам»")
        result.append(save_xlsx(folder / "Пары на подтверждение.xlsx", [blank]))
    return result + [_summary_docx(f, folder / "Сводка по программам.docx")]


def _paint(path: Path) -> Path:
    """Цветовая отметка выводов: зелёный — доступно, жёлтый — нужна проверка, красный — не хватает."""
    from openpyxl import load_workbook
    from openpyxl.styles import PatternFill
    book = load_workbook(path)
    for cell in (c for sheet in book for row in sheet.iter_rows() for c in row if c.value in COLOURS):
        cell.fill = PatternFill("solid", fgColor=COLOURS[cell.value])
    book.save(path)
    return path


def _summary_docx(f: Facts, path: Path) -> Path:
    groups: dict[str, list[Card]] = defaultdict(list)
    for c in f.cards:
        groups[program_key(c.unit.program)].append(c)
    updates = {program_key(r.program): r for r in f.renewal}
    sections = []
    for key, group in groups.items():
        ready = sum(c.verdict in READY for c in group)
        rows = [[c.unit.name, c.unit.language, f"{c.count(*COVERED)} из {c.books}", c.verdict] for c in group]
        items = [f"Обеспечено дисциплин: {ready} из {len(group)}.",
                 Table("", ["Дисциплина", "Язык обучения", "Доступно книг", "Вывод"], rows)]
        if key in updates:
            r = updates[key]
            items.append(f"Обновление фонда с {f.since:%d.%m.%Y}: {r.fresh} из {r.total} экземпляров, {_share(r)} % "
                         f"при норме {plain(f.renewal_norm)} %. Вывод: {r.conclusion(f.renewal_norm)}.")
        if f.has_students:
            count = sum(n.buy or 0 for n in f.needs if any(program_key(e.unit.program) == key for e in n.entries))
            items.append(f"Купить для дисциплин программы: {plural(count, 'экземпляр', 'экземпляра', 'экземпляров')}. "
                         "Книга, общая для нескольких программ, указана в каждой.")
        sections.append((program_name(f, group[0].unit.program), items))
    return save_docx(path, "Обеспеченность литературой по образовательным программам", sections,
                     f"Черновик на {f.today:%d.%m.%Y}. {how_counted(f)} Карту утверждает методический отдел, "
                     "решение о закупке принимает вуз.")


# ---------- черновики ----------

def drafts(f: Facts, norms: Norms) -> list[Draft]:
    result = []
    if bought := [n for n in f.needs if n.buy]:
        lines = [f"{i}. {_need_title(n)} — {n.buy} экз. ({n.formula})"
                 for i, n in enumerate(bought[:20], start=1)]
        if len(bought) > 20:
            lines.append(f"Остальные позиции: {len(bought) - 20}, см. «Лист закупки.xlsx».")
        if f.analogs:
            lines.append(f"\nАналоги, всего {f.analogs} экз.: книга из силлабуса есть только на другом языке, "
                         "поэтому библиотека сначала подбирает издание на языке обучения.")
        result.append(Draft(
            "document", "Заявка на закупку литературы",
            f"Для учебного процесса не хватает {plural(f.to_buy, 'экземпляра', 'экземпляров', 'экземпляров')} "
            f"({plural(len(bought), 'издание', 'издания', 'изданий')}). Просим рассмотреть закупку:\n\n"
            + "\n".join(lines), "Руководство университета",
            f"Лист закупки на {f.today:%d.%m.%Y}. Норма вуза на одного студента: основная литература "
            f"{norms.text('copies_main')}, дополнительная {norms.text('copies_extra')} экз."))
    if rows := pairs(f):
        shown = [f"{i}. {r[0]}\n   В фонде: {r[1]}, {r[2]}\n   Сомнение: {r[3]}"
                 for i, r in enumerate(rows[:10], start=1)]
        more = f"\nЕщё пар в файле: {len(rows) - 10}." if len(rows) > 10 else ""
        result.append(Draft(
            "task", f"Проверить пары книг: {len(rows)}",
            "Проверьте, одна ли это книга, и поставьте «да» или «нет» в файле «Пары на подтверждение.xlsx».\n\n"
            + "\n".join(shown) + more, "Библиотека",
            f"Издания похожи, но совпали не полностью ({'; '.join(dict.fromkeys(r[1] for r in rows))})"))
    poor, unread = [c for c in f.cards if c.verdict == LACK], f.with_status(UNREAD)
    if poor or unread:
        body = [f"- {c.unit.name}, {c.unit.language}: нужна основная литература на языке обучения." for c in poor]
        body += [f"- {e.place}: «{e.text}» — {e.trouble}." for e in unread[:10]]
        if unread:
            body.append("\nЕсли это книги, укажите автора, название и год издания.")
        result.append(Draft("message", "Уточнить литературу в силлабусах",
                            "Просим до начала семестра уточнить списки литературы:\n\n" + "\n".join(body),
                            "Авторы силлабусов", "Карта книгообеспеченности (" + "; ".join(
                                [c.unit.name for c in poor] + [e.place for e in unread[:3]]) + ")"))
    return result
