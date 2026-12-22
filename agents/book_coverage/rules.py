"""Правила: сопоставление с фондом, обеспеченность дисциплин, обновление фонда и закупка. Чистые функции."""

from __future__ import annotations

import datetime as dt
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from difflib import SequenceMatcher

from .parse import MAIN, NOT_BOOKS, Author, Book, code_key, fold, program_key

PAPER, EBS, BOTH = "печать", "только ЭБС", "печать и ЭБС"
CHECK, UNREAD, NOT_BOOK, FOREIGN = "проверить", "не разобрано", "не книга", "нет на языке обучения"
UNCOUNTED = "не указано число экземпляров"
EXPIRED, EMPTY, ABSENT = "доступ к ЭБС не действует", "нет экземпляров", "нет в фонде"
COVERED, WAITING = (PAPER, EBS, BOTH), (CHECK, UNREAD, UNCOUNTED)
FULL, PART = "обеспечена", "обеспечена, но доступны не все книги"
LACK, UNSURE = "не хватает основной литературы", "пока не определено"
OTHER_AUTHOR = "другой автор"
LANGUAGE_UNSEEN = "по записи не видно, на каком языке книга"
NO_YEAR = "нет года издания, и в фонде такая книга не нашлась"
NEAR_SURNAME = 0.8
TITLE_WORDS = 15

LANGUAGES = {"казахский": ("каз", "kaz", "kk", "kz", "qaz", "к о"), "русский": ("рус", "орыс", "ru", "р о"),
             "английский": ("англ", "агылшын", "en")}


def languages(value) -> frozenset[str]:
    """«каз., рус.» → {казахский, русский}. Незнакомое обозначение остаётся как есть и видно в результате."""
    found = set()
    text = re.sub(r"\b([кр])\s*/\s*о\b", r"\1 о", str(value or ""), flags=re.I)      # «к/о» — казахское отделение
    for part in re.split(r"[,;/+&]|\sи\s", text):
        name = fold(part)
        if name:
            found.add(next((lang for lang, starts in LANGUAGES.items() if name.startswith(starts)), name))
    return frozenset(found)


@dataclass(frozen=True)
class Unit:
    """Дисциплина на одном языке обучения."""
    code: str
    name: str
    program: str
    language: str

    @property
    def key(self) -> tuple:
        return code_key(self.code) or fold(self.name), program_key(self.program), self.language


@dataclass
class Edition:
    book: Book
    label: str
    languages: frozenset[str]
    ids: list[str]
    place: str
    copies: int = 0
    uncounted: bool = False                              # в выгрузке не указано число экземпляров
    electronic: bool = False
    until: dt.date | None = None


@dataclass(frozen=True)
class Decision:
    approved: bool
    edition: str = ""


@dataclass
class Entry:
    """Запись о литературе в силлабусе и то, что для неё нашлось."""
    unit: Unit
    kind: str
    text: str
    place: str
    book: Book
    trouble: str = ""
    said: dict[str, Decision] = field(default_factory=dict)              # решения библиотекаря: ID → решение
    found: list[Edition] = field(default_factory=list)
    doubts: list[tuple[Edition, str]] = field(default_factory=list)
    confirmed: bool = False
    status: str = ""

    def fits(self, electronic: bool) -> list[Edition]:
        """Найденные издания на языке обучения. Язык, не указанный в фонде, принимается только по решению человека."""
        return [e for e in self.found if e.electronic == electronic
                and (self.unit.language in e.languages or (self.confirmed and not e.languages))]

    def verdict(self, edition: Edition) -> bool | None:
        """Решение действует, пока под этим ID в фонде та же книга."""
        for i in edition.ids:
            if i in self.said and self.said[i].edition in ("", fold(edition.label)):
                return self.said[i].approved
        return None


# ---------- сопоставление ----------

def compare_authors(mine: tuple[Author, ...], theirs: tuple[Author, ...]) -> str:
    """Пустая строка — авторы совпали, иначе причина сомнения."""
    if not mine or not theirs:
        return "автор не указан " + ("в фонде" if mine else "в силлабусе" if theirs else "ни в силлабусе, ни в фонде")
    short, long = sorted((mine, theirs), key=len)
    if all(any(_same_person(a, b) for b in long) for a in short) \
            and (len(short) == len(long) or _same_person(short[0], long[0])):
        return ""
    if {a.surname for a in short} & {a.surname for a in long}:
        return "инициалы или состав авторов отличаются"
    if any(SequenceMatcher(None, a.surname, b.surname).ratio() >= NEAR_SURNAME for a in short for b in long):
        return "фамилия автора написана по-разному"
    return OTHER_AUTHOR


def _same_person(a: Author, b: Author) -> bool:
    return a.surname == b.surname and bool(a.initials and b.initials) \
        and (a.initials.startswith(b.initials) or b.initials.startswith(a.initials))


def compare(mine: Book, edition: Edition, teaching: str, exact: Decimal, similar: Decimal) -> list[str] | None:
    """Пустой список — то же издание, причины — на проверку человеку, None — другая книга."""
    theirs = edition.book
    same_isbn = bool(mine.isbns & theirs.isbns)
    authors = compare_authors(mine.authors, theirs.authors)
    if authors == OTHER_AUTHOR and not same_isbn:
        return None
    titles = SequenceMatcher(None, mine.title, theirs.title, autojunk=False)
    share = Decimal(titles.quick_ratio() * 100)          # оценка сверху: точный счёт на большом фонде идёт минуты
    if share >= similar:
        share = Decimal(titles.ratio() * 100)
    same_year = bool(mine.year) and mine.year == theirs.year
    if not same_isbn:
        shortened = _abbreviated(mine.title, theirs.title) or (same_year and _continues(mine.title, theirs.title))
        if share < similar and not shortened:
            return None
        nameless = not mine.authors and not theirs.authors              # сборник или многотомник без автора
        if authors.startswith("автор не указан") and not same_year and not (nameless and share >= exact):
            return None
    reasons = []
    if share < (similar if same_isbn else exact):
        reasons.append("название отличается")
    if mine.volume != theirs.volume:
        reasons.append("отличается том или часть")
    if mine.kind and theirs.kind and mine.kind != theirs.kind:
        reasons.append(f"вид издания: {mine.kind} и {theirs.kind}")
    if not same_year:
        reasons.append(_other_year(mine, theirs))
    if mine.isbns and theirs.isbns and not same_isbn:
        reasons.append("ISBN отличается")
    if authors and not (same_isbn and authors.startswith("автор не указан")):
        reasons.append(authors)
    if not edition.languages:
        reasons.append("в фонде не указан язык издания")
    elif (mine.language or teaching) not in edition.languages:
        reasons.append("язык издания отличается" if mine.language else LANGUAGE_UNSEEN)
    return ["ISBN совпал", *reasons] if same_isbn and reasons else reasons


def _other_year(mine: Book, theirs: Book) -> str:
    return f"год: в силлабусе {mine.year or 'не указан'}, в фонде {theirs.year or 'не указан'}"


def _abbreviated(a: str, b: str) -> bool:
    """«бух учет в малом бизнесе» — сокращение «бухгалтерский учет в малом бизнесе»."""
    pairs = list(zip(a.split(), b.split()))
    return len(a.split()) == len(b.split()) and all(
        x == y or (min(len(x), len(y)) >= 3 and (x.startswith(y) or y.startswith(x))) for x, y in pairs)


def _continues(a: str, b: str) -> bool:
    short, long = sorted((a, b), key=len)
    return long.startswith(short + " ")


class Shelf:
    """Фонд или ЭБС с быстрым поиском похожих изданий."""

    def __init__(self, editions: list[Edition]):
        self.editions = editions
        self.by_id: dict[str, list[Edition]] = defaultdict(list)
        self._index: dict[str, list[int]] = defaultdict(list)
        for n, e in enumerate(editions):
            for i in e.ids:
                self.by_id[i].append(e)
            for key in self._keys(e.book):
                self._index[key].append(n)

    @staticmethod
    def _keys(book: Book) -> set[str]:
        return {"t:" + book.title, *("i:" + i for i in book.isbns), *("a:" + a.surname[:3] for a in book.authors)}

    def candidates(self, book: Book) -> list[Edition]:
        return [self.editions[n] for n in sorted({n for key in self._keys(book) for n in self._index.get(key, ())})]

    def mentioned(self, entry: "Entry") -> list[tuple[Edition, str]]:
        """Название и фамилия из каталога есть в записи, но автор в ней не распознан: пусть посмотрит человек."""
        words = fold(entry.text).split()
        strange = set(words) - {a.surname for a in entry.book.authors}
        parts = {" ".join(words[i:i + n]) for i in range(len(words)) for n in range(1, TITLE_WORDS + 1)}
        found = [self.editions[n] for n in sorted({n for part in parts for n in self._index.get("t:" + part, ())})]
        return [(e, "; ".join(["автор в записи не распознан"] + [_other_year(entry.book, e.book)] * (
            entry.book.year != e.book.year))) for e in found if strange & {a.surname for a in e.book.authors}]


def match(entry: Entry, shelf: Shelf, exact: Decimal, similar: Decimal) -> None:
    """Найти издание для записи. Решение библиотекаря важнее правил."""
    approved = {id(e): e for i in entry.said for e in shelf.by_id.get(i, ()) if entry.verdict(e)}
    if approved:
        entry.found += approved.values()
        entry.confirmed, entry.trouble = True, ""
        return
    if entry.trouble:
        return
    sure, doubts = [], []
    for edition in shelf.candidates(entry.book):
        reasons = compare(entry.book, edition, entry.unit.language, exact, similar)
        if reasons is None or entry.verdict(edition) is False:
            continue
        if reasons:
            doubts.append((edition, "; ".join(reasons)))
        else:
            sure.append(edition)
    rivals = sure + [e for e, reason in doubts if reason == LANGUAGE_UNSEEN]
    if sure and len(rivals) == 1:
        entry.found += sure
    elif sure:
        entry.doubts += [(e, "подходит несколько изданий") for e in rivals]
    else:
        doubts = doubts or [d for d in shelf.mentioned(entry) if entry.verdict(d[0]) is not False]
        entry.doubts += sorted(doubts, key=lambda d: d[1].count(";"))[:3]


def status(entry: Entry, today: dt.date) -> str:
    paper = any(e.copies > 0 for e in entry.fits(False))
    ebs = any(e.until and e.until >= today for e in entry.fits(True))
    if paper or ebs:
        return BOTH if paper and ebs else PAPER if paper else EBS
    if entry.trouble:
        return NOT_BOOK if entry.trouble in NOT_BOOKS else UNREAD
    if entry.doubts:
        return CHECK
    if entry.fits(False):
        return UNCOUNTED if any(e.uncounted for e in entry.fits(False)) else EMPTY
    if entry.fits(True):
        return EXPIRED
    return FOREIGN if entry.found else ABSENT


def nearest(text: str, shelf: Shelf, limit: int = 8) -> list[Edition]:
    """Издания с похожими словами: из них ИИ может предложить пару. Сравниваются первые буквы слов."""
    starts = {w[:3] for w in fold(text).split() if len(w) > 2}
    scored = [(len(starts & {w[:3] for w in fold(e.label).split() if len(w) > 2}), n)
              for n, e in enumerate(shelf.editions)]
    best = sorted((s for s in scored if s[0] >= 2), key=lambda s: (-s[0], s[1]))[:limit]
    return [shelf.editions[n] for _, n in best]


# ---------- обеспеченность ----------

@dataclass
class Card:
    unit: Unit
    entries: list[Entry]
    verdict: str = ""

    def count(self, *statuses: str, kind: str = "") -> int:
        return sum(e.status in statuses and kind in ("", e.kind) for e in self.entries)

    @property
    def books(self) -> int:
        return len(self.entries) - self.count(NOT_BOOK)


def cards(units: dict[tuple, Unit], entries: list[Entry], min_titles: Decimal) -> list[Card]:
    groups: dict[tuple, list[Entry]] = {key: [] for key in units}
    for e in entries:
        groups[e.unit.key].append(e)
    result = [Card(units[key], group) for key, group in groups.items()]
    for card in result:
        ready, waiting = card.count(*COVERED, kind=MAIN), card.count(*WAITING, kind=MAIN)
        if ready >= min_titles:
            card.verdict = FULL if card.count(*COVERED) == card.books else PART
        else:
            card.verdict = UNSURE if ready + waiting >= min_titles or not card.entries else LACK
    return result


def percent(part, total) -> int:
    """Проценты вниз: 99,6 % не должны выглядеть как 100."""
    return math.floor(Decimal(part) * 100 / Decimal(total)) if total else 0


# ---------- обновление фонда ----------

@dataclass
class Renewal:
    program: str
    total: int = 0
    fresh: int = 0
    undated: int = 0
    undated_rows: list[int] = field(default_factory=list)

    def conclusion(self, norm: Decimal) -> str:
        if self.fresh * 100 >= norm * self.total:
            return "норма выполнена"
        if (self.fresh + self.undated) * 100 >= norm * self.total:
            return "рассчитать нельзя, не у всех книг есть дата поступления"
        return "ниже нормы"


def renewal(rows: list[dict], since: dt.date, today: dt.date) -> list[Renewal]:
    """Доля экземпляров, поступивших с даты since, по каждой образовательной программе."""
    result: dict[str, Renewal] = {}
    for row in rows:
        for name in filter(None, (p.strip() for p in re.split(r"[;,]", row["program"]))):
            item = result.setdefault(program_key(name), Renewal(name))
            item.total += row["copies"]
            if row["received"] is None or row["received"] > today:
                item.undated += row["copies"]
                item.undated_rows.append(row["row"])
            elif row["received"] >= since:
                item.fresh += row["copies"]
    return [r for r in result.values() if r.total]


# ---------- закупка ----------

@dataclass(frozen=True)
class Group:
    """Строка контингента: сколько студентов изучают дисциплину на этом языке."""
    number: int
    code: str
    name: str
    program: str
    language: str
    students: int

    def studies(self, unit: Unit) -> bool:
        same = self.code == code_key(unit.code) if self.code and unit.code else self.name == fold(unit.name)
        program = program_key(unit.program)
        return same and self.language == unit.language and (not self.program or not program or self.program == program)


@dataclass
class Need:
    entries: list[Entry]
    main: bool
    students: int
    have: int
    buy: int | None                     # None: контингент неизвестен
    formula: str
    ebs_until: dt.date | None

    @property
    def language(self) -> str:
        return self.entries[0].unit.language

    @property
    def analog(self) -> bool:
        """В фонде книга только на другом языке: покупать нужно не её, а аналог на языке обучения."""
        return self.entries[0].status == FOREIGN


def needs(entries: list[Entry], groups: list[Group], per_student: dict[str, Decimal], today: dt.date) -> list[Need]:
    """Лист закупки: сначала основная литература, затем то, чему нет замены в ЭБС, затем по числу студентов."""
    wanted: dict[tuple, list[Entry]] = defaultdict(list)
    for e in entries:
        paper = e.fits(False)
        waits = e.doubts and not paper                   # пока пара не проверена, книга может оказаться в фонде
        if e.status not in (UNREAD, NOT_BOOK) and not waits and not any(x.uncounted for x in paper):
            # двуязычное издание одно на оба языка обучения: его экземпляры нельзя вычесть дважды
            wanted[tuple(sorted(x.ids[0] for x in paper)) or (e.book.key(), e.unit.language)].append(e)
    result = [n for n in (_need(group, groups, per_student, today) for group in wanted.values()) if n]
    return sorted(result, key=lambda n: (n.buy is None, not n.main, n.ebs_until is not None, -n.students))


def _need(entries: list[Entry], groups: list[Group], per_student: dict[str, Decimal], today: dt.date) -> Need | None:
    rates: dict[int, tuple[int, Decimal]] = {}          # каждая строка контингента считается один раз
    for e in entries:
        for g in groups:
            if g.studies(e.unit):
                rate = max(per_student[e.kind], rates.get(g.number, (0, Decimal(0)))[1])
                rates[g.number] = (g.students, rate)
    have = sum(x.copies for x in entries[0].fits(False))
    demand = sum((n * rate for n, rate in rates.values()), Decimal(0))
    buy = max(0, math.ceil(demand) - have) if rates else None
    if buy == 0 or (buy is None and have):
        return None
    active = [x.until for e in entries for x in e.fits(True) if x.until and x.until >= today]
    return Need(entries, any(e.kind == MAIN for e in entries), sum(n for n, _ in rates.values()), have, buy,
                _formula(rates, demand, have, buy), max(active, default=None))


def _formula(rates: dict[int, tuple[int, Decimal]], demand: Decimal, have: int, buy: int | None) -> str:
    if buy is None:
        return "нет данных о числе студентов"
    by_rate: dict[Decimal, int] = defaultdict(int)
    for students, rate in rates.values():
        by_rate[rate] += students
    left = " + ".join(f"{n} × {plain(rate)}" for rate, n in by_rate.items())
    tail = "" if demand - have == buy else f"{plain(demand - have)}, вверх до "
    return f"{left} − {have} = {tail}{buy}"


def plain(value: Decimal) -> str:
    return f"{value.normalize():f}".replace(".", ",")
