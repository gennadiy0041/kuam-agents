"""Поиск показателя и его числа в предложении, сравнение с паспортом, проверка долей «N из M».

Главное правило: «не сходится» агент говорит, только когда между названием и числом нет незнакомых слов. Совпавшее
число засчитывается и при вольном порядке слов, а несовпавшее в сомнительном месте уходит человеку.
"""

from __future__ import annotations

import datetime as dt
import re
from bisect import bisect_left
from dataclasses import dataclass, replace
from decimal import Decimal
from functools import cached_property
from itertools import takewhile

from kuam_core.tables import to_decimal

from .passport import PIECES, SCALES, Indicator, Value, is_unit, plain, unit_of
from .text import Token, sentences, stem, tokenize

OK, DIFF, DOUBT = "сошлось", "не сходится", "проверить"


def _stems(text: str) -> set[str]:
    return {stem(w) for w in text.split()}


# Слова, которые не меняют смысл показателя: «общая численность студентов университета составляет … человек».
GLUE = _stems("""составляет составил составила составило составили составляла составляло равна равен равно равняется достиг
достигла достигло достигает насчитывает насчитывается насчитывалось всего общая общий общее общем итого на по в во за из у нас к
году год г состоянию итогам начало начала конец конца факту фактическая фактически университет университета университете
университету вуз вуза вузе наш нашем нашего данный данная значение показатель имеется имеет есть является это этом при или
количество число численность сегодня сейчас ныне текущая текущий учебный учебного также таким образом ровно именно укажите
сколько каково какова какой свыше более больше около порядка примерно почти превышает превысил превысила превысило не менее
приблизительно оценочно штат штате состав и а же құрайды құрады барлығы жылы жылғы бойынша университетте біздің қазір
бүгін""")
VERBS = _stems("""обучается обучаются обучалось обучались учится учатся училось работает работают работало трудится трудятся
реализует реализуется реализуются реализовано предлагает ведет ведется подготовку подготовка осуществляет действует действуют
опубликовано опубликовали издано оқиды жұмыс істейді""")
TURNS = {"с", "со", "до"}                                   # «выросла с … до …»
KNOWN = GLUE | VERBS | TURNS
CHANGE = ("вырос", "увелич", "сниз", "сниж", "сократ", "сокращ", "уменьш", "прирост", "измен", "динамик", "повыс", "повыш",
          "упал", "прибав", "подня", "возрос", "өст")
PLAN = ("план", "прогноз", "целев", "норматив", "порог", "требован", "должн", "минимальн", "максимальн", "проектн",
        "мощност", "жоспар", "достигнет", "ожида", "потребност", "дефицит", "нехватк")
# Слова, которые сужают показатель до его части или говорят о чужих данных.
NARROW = ("факультет", "кафедр", "направлени", "специальност", "курс", "филиал", "магистр", "бакалавр", "доктор", "колледж",
          "женщин", "мужчин", "девуш", "юнош", "средн", "групп", "стран", "област", "регион", "город", "республик",
          "казахстан", "очн", "заочн", "дистанц", "грант", "платн", "договорн", "новых", "институт", "школ", "лаборатор",
          "сельск", "вузов", "университетов")
# Слова о том, что люди сделали: «в опросе участвовали 368 преподавателей» — это не численность.
# «Высшее образование получают 6 420 студентов» сюда не входит: это численность, и ошибку в ней нельзя пропустить.
ACTION = re.compile(r"\b(?:участ(?:ие|вов\w*|вуют)|прошли|прошло|обучен[оы]?|охвачен\w*|опрошен\w*|анкетир\w*|удостоен\w*|награжд\w*"
                    r"|зачислен\w*|отчислен\w*|приглашен\w*|получ\w+ (?:стипенди|грант|сертификат|скидк|наград)\w*)\b", re.I)
OTHER_UNITS = re.compile(r"час\w*|балл\w*|кредит\w*|месяц\w*|недел\w*|минут\w*|страниц\w*|этаж\w*|лет|раз|дн(?:ей|я)|га|км", re.I)
ABOVE = _stems("более больше свыше превышает превысил превысила превысило менее астам")       # «не менее»
APPROX = ABOVE | _stems("около порядка примерно почти приблизительно до шамамен")
SILENT = {"изменение": "это изменение, а не само значение", "план": "это план, норматив или потребность",
          "прежнее": "это прежнее значение без даты", "чужое": "это данные других организаций",
          "часть": "это данные части подразделений", "действие": "это число участников, а не весь состав"}


@dataclass(frozen=True)
class Found:
    """Число из документа, отнесённое к показателю."""
    item: Indicator
    status: str
    value: Value                        # с чем сравнивали
    amount: Decimal
    text: str                           # число так, как оно написано
    scale: Decimal
    reason: str
    quote: str
    at: int                             # где число в цитате; -1 — в отдельной ячейке таблицы
    place: str = ""
    doc: str = ""


@dataclass(frozen=True)
class Skipped:
    """Число рядом с названием показателя, которое агент не взял, и почему."""
    name: str
    text: str
    reason: str
    quote: str
    place: str = ""
    doc: str = ""


@dataclass(frozen=True)
class Sum:
    """Итог таблицы или доля «N из M», которые не сходятся сами с собой."""
    kind: str                           # total | share
    written: str
    real: str
    how: str
    quote: str
    place: str = ""
    doc: str = ""
    at: int = 0                         # где число в цитате


class Rules:
    def __init__(self, items: list[Indicator], today: dt.date, approx: Decimal, rounding: bool = True):
        self.items, self.today, self.approx, self.rounding = items, today, approx, rounding
        self.forms = sorted(((form, item) for item in items for form in item.forms), key=lambda x: -len(x[0]))


# ---------- сравнение с паспортом ----------
def pick(item: Indicator, day: tuple[dt.date, dt.date] | None) -> list[Value]:
    """Значения паспорта на дату из текста, новые первыми. «2026 году» подходят и два учебных года."""
    if day is None or item.now.day is None:
        return [v for v in item.values if (v.since, v.day) == (item.now.since, item.now.day)]
    whole_year = (day[1] - day[0]).days > 300 and day[0].month == 1
    after = day[1] + dt.timedelta(days=1)                       # итог года часто датируют 1 января следующего
    return [v for v in item.values if v.day and day[0] <= v.day and (v.since <= day[1] or whole_year and v.day == after)]


def match(value: Value, amount: Decimal, step: Decimal, rounding: bool) -> str | None:
    """None — не сошлось. Иначе пояснение, пустое при точном совпадении."""
    gap = abs(amount - value.amount)
    if gap <= value.tolerance or (step < value.step and gap <= value.step / 2):
        return "" if gap == 0 else "в пределах допуска"
    return "округлено" if rounding and step > value.step and gap <= step / 2 else None


def judge(rules: Rules, item: Indicator, amount: Decimal, step: Decimal, day, about: str = "") -> tuple[str | None, Value, str]:
    """Статус, значение паспорта и пояснение. Статус None — сравнивать не с чем."""
    now, options = item.now, pick(item, day)
    if not options:
        if day[0] > rules.today:
            return None, now, "это значение на будущее"
        if day[1] < now.since:
            return None, now, "в паспорте нет значения на эту дату"
        if match(now, amount, step, rules.rounding) is not None:
            return OK, now, f"в паспорте значение {now.when}"
        return DOUBT, now, f"дата в тексте позже, чем в паспорте ({now.when}): возможно, появилось новое значение"
    value = next((v for v in options if match(v, amount, step, rules.rounding) is not None), options[0])
    why = match(value, amount, step, rules.rounding)
    if why is not None:
        return OK, value, why or ("" if value is now or not value.when else f"значение {value.when}")
    if about and value.amount:
        near = abs(amount - value.amount) / value.amount * 100 <= rules.approx
        if near and (about not in ABOVE or amount < value.amount):
            return OK, value, "приблизительно"
        return DOUBT, value, "приблизительное число далеко от паспорта"
    if len({v.amount for v in options}) > 1:
        return DOUBT, value, "в паспорте за это время несколько значений"
    return DIFF, value, _hint(item, value, amount)


def _hint(item: Indicator, value: Value, amount: Decimal) -> str:
    """Откуда могла взяться ошибка: старое число, чужая единица, переставленные цифры."""
    twin = next((v for v in item.values if v is not value and v.amount == amount and v.day), None)
    if twin:
        return f"совпадает со значением паспорта {twin.when}"
    if ratio := _shifted(amount, value.amount):
        return f"отличается ровно в {ratio} раз: проверьте единицу измерения или пропущенный знак"
    digits = [sorted(plain(x / item.scale)) for x in (amount, value.amount)]
    return "те же цифры в другом порядке, похоже на опечатку" if digits[0] == digits[1] else ""


def _shifted(a: Decimal, b: Decimal) -> str:
    """Во сколько раз отличаются числа, если это ровно 10, 100, 1000…"""
    big, small = max(a, b), min(a, b)
    ratio = f"{(big / small).normalize():f}" if small > 0 else ""
    return plain(Decimal(ratio)) if re.fullmatch("10+", ratio) else ""


def soften(hit: Found, reason: str) -> Found:
    """Рядом есть верное число. Если второе — прошлогоднее из паспорта, это две колонки, иначе спросим человека."""
    past = hit.item.past(hit.amount)
    if past:
        return replace(hit, status=OK, value=past, reason=f"значение {past.when}")
    return replace(hit, status=DOUBT, reason=reason)


def alike(hit: Found) -> bool:
    """Похоже ли число на значение паспорта: разница меньше чем вдвое."""
    return hit.value.amount > 0 and Decimal("0.5") <= hit.amount / hit.value.amount <= 2


# ---------- предложение ----------
@dataclass(frozen=True)
class Span:
    start: int
    end: int
    item: Indicator


@dataclass(frozen=True)
class Link:
    span: Span
    n: int
    before: bool                        # число стоит перед названием: «6 240 студентов»
    why: str = ""                       # причина сомнения; пусто — связь надёжная


def locate(tokens: list[Token], rules: Rules) -> list[Span]:
    """Названия показателей в предложении. Длинное сильнее короткого: «доля преподавателей со степенью»."""
    spans: list[Span] = []
    words, taken = [t.stem if t.kind == "word" else "" for t in tokens], set()
    places: dict[str, list[int]] = {}
    for i, word in enumerate(words):
        places.setdefault(word, []).append(i)
    for form, item in rules.forms:
        for i in places.get(form[0], ()):
            span = range(i, i + len(form))
            if tuple(words[i:i + len(form)]) == form and taken.isdisjoint(span):
                spans.append(Span(i, i + len(form), item))
                taken.update(span)
    return sorted(spans, key=lambda s: s.start)


def first(places: list[int], low: int, high: int) -> int | None:
    """Первое место из отрезка [low, high). Места идут по порядку."""
    k = bisect_left(places, low)
    return places[k] if k < len(places) and places[k] < high else None


class Sentence:
    """Одно предложение. Всё, что нужно для каждой пары «название — число», считается один раз: строка без точек бывает
    длиной во всю страницу.
    """

    def __init__(self, text: str, rules: Rules):
        self.text, self.rules, self.tokens = text, rules, tokenize(text)
        self.spans = locate(self.tokens, rules)
        self.order = {s.start: k for k, s in enumerate(self.spans)}
        self.numbers = [i for i, t in enumerate(self.tokens) if t.kind == "num"]
        self.units = {n: self._after(n) for n in self.numbers}
        self.percents = {n for n in self.numbers if self.after(n)[0] == "percent"}
        self.inside = {i for s in self.spans for i in range(s.start, s.end)}

    def word(self, i: int) -> str:
        return self.tokens[i].stem if 0 <= i < len(self.tokens) else ""

    def starts(self, i: int, words: tuple[str, ...]) -> bool:
        return self.tokens[i].kind == "word" and i not in self.inside and self.tokens[i].text.lower().startswith(words)

    def named(self, i: int) -> Span | None:
        """Название, которое начинается с этого слова."""
        return self.spans[self.order[i]] if i in self.order else None

    # ---------- места слов: каждый список строится один раз ----------
    def _places(self, words: tuple[str, ...]) -> list[int]:
        return [i for i in range(len(self.tokens)) if self.starts(i, words)]

    changes = cached_property(lambda self: self._places(CHANGE))
    growth = cached_property(lambda self: sorted({*self.changes, *(i for i, t in enumerate(self.tokens) if t.stem == "рост")}))
    plans = cached_property(lambda self: self._places(PLAN))
    narrow = cached_property(lambda self: self._places(NARROW))
    # «на 5 факультетах», «на всех факультетах» — это весь вуз
    parts = cached_property(lambda self: [i for i in self.narrow if not (i and (
        self.tokens[i - 1].kind == "num" or self.word(i - 1) in ("все", "всех", "всем")))])
    some_of = cached_property(lambda self: [i for i in self.narrow if i > 1 and self.word(i - 2) == "из"
                                            and self.tokens[i - 1].kind == "num"])         # «в 3 из 5 факультетов»
    stops = cached_property(lambda self: [i for i, t in enumerate(self.tokens) if t.kind == "sign" and t.text not in ".%"])
    actions = cached_property(lambda self: [hit.start() for hit in ACTION.finditer(self.text)])
    others = cached_property(lambda self: bool(_OTHERS.search(self.text)))
    in_turn = cached_property(lambda self: "соответственно" in self.text)

    @cached_property
    def faculty(self) -> int:
        """Где кончается «на факультете». Нет таких слов — конец текста."""
        hit = _UNIT_OF_UNIVERSITY.search(self.text)
        return hit.end() if hit else len(self.text)

    @cached_property
    def segments(self) -> dict[str, list[int]]:
        result = {}
        for marks in (",;()", ",;:()"):
            start, result[marks] = 0, []
            for i, token in enumerate(self.tokens):
                result[marks].append(start)
                start = i + 1 if token.text in marks else start
        return result

    @cached_property
    def days(self) -> dict[int, tuple[dt.date, dt.date]]:
        """Дата относится к числу, если между ними нет другого числа и она в той же части предложения.

        Из соседней части годится дата без своего числа: «На 1 октября 2026 года, по данным АИС, 6 240» или «6 240 (2026)».
        Из двух дат берём ту, что не занята соседом.
        """
        part = self.segments[",;()"]
        busy = {part[k] for k in self.numbers}
        dates = [i for i, t in enumerate(self.tokens) if t.kind == "date"]
        edges = [0, *self.numbers, len(self.tokens)]
        near = {n: [d for d in dates[bisect_left(dates, left):bisect_left(dates, right)] if
                    part[d] == part[n] or part[d] not in busy and (d < n or self.tokens[part[d] - 1].text == "(")]
                for left, n, right in zip(edges, self.numbers, edges[2:])}
        taken = {options[0] for options in near.values() if len(options) == 1}
        result = {}
        for n, options in near.items():
            free = [d for d in options if len(options) == 1 or d not in taken] or options
            if free:
                result[n] = self.tokens[min(free, key=lambda d: abs(d - n))].span
        return result

    # ---------- единица и слова вокруг числа ----------
    def after(self, n: int) -> tuple[str | None, Decimal | None, int]:
        """Вид единицы, множитель и место первого слова после них."""
        return self.units[n]

    def _after(self, n: int) -> tuple[str | None, Decimal | None, int]:
        i, kind, scale = n + 1, None, None
        if self.word(i) in SCALES:
            scale, i = Decimal(10) ** SCALES[self.word(i)], i + 1
            i += i < len(self.tokens) and self.tokens[i].text == "."
        start = self.tokens[i].start if i < len(self.tokens) else len(self.text)
        if _POINTS.match(self.text, start):
            return "points", scale, i
        if (hit := _UNIT.match(self.text, start)) and (kind := unit_of(hit.group())[0]):
            end = hit.end()
            while i < len(self.tokens) and self.tokens[i].start < end:
                i += 1
        return kind, scale, i

    def fits(self, span: Span, n: int) -> str | None:
        """Подходит ли число по единице. None — чужое, пусто — подходит, иначе причина сомнения."""
        item, (kind, _, i) = span.item, self.after(n)
        if kind and kind != item.kind:
            return None
        if item.kind == "percent" and not kind and (self.percents or self.word(i) in {"из", *PIECES}):
            return None                                                     # «Остепенённость: 296 из 412»
        if kind or i >= len(self.tokens) or self.tokens[i].kind != "word" or span.start <= i < span.end:
            return ""
        if OTHER_UNITS.fullmatch(self.tokens[i].text) and self.tokens[i].stem not in item.own:
            return None                                                     # «нагрузка преподавателей — 680 часов»
        if self.tokens[i].stem in item.own or self.tokens[i].stem in KNOWN or self.tokens[i].stem in ("для", "от", "что", "чем"):
            return ""
        return None if i in self.inside else f"после числа стоит «{self.tokens[i].text}»"

    def strange(self, start: int, n: int, item: Indicator) -> list[str]:
        """Первое незнакомое слово или другое число между названием и числом. Закрытые скобки не мешают."""
        start = span.end if (span := self.named(start)) else start                          # «остепенённость ППС — …»
        depth, own = 0, item.own
        closed = any(t.text == ")" for t in self.tokens[start:n])
        for i in range(start, n):
            token = self.tokens[i]
            if token.text == "(" and closed:
                depth += 1
            elif token.text == ")":
                depth = 0
            elif token.kind == "num":
                dated = i in self.days and n in self.days and self.days[i] != self.days[n]      # «2025 г. — 5 980, 2026 г. — …»
                if not depth and not dated and not (n in self.percents and i not in self.percents):
                    return [token.text]
            elif token.kind == "word" and not depth and not (token.stem in GLUE | TURNS or is_unit(token.stem)
                                                              or token.stem in own or self.starts(i, CHANGE)):
                return [token.text]
        return []

    def segment(self, i: int, marks: str = ",;:()") -> int:
        """Начало части предложения, в которой стоит слово: части разделены запятыми."""
        return self.segments[marks][i]

    def narrowed(self, low: int, last: int) -> list[str]:
        """Сужающее слово до числа и сразу после него."""
        stop = first(self.stops, last, len(self.tokens))
        places = first(self.parts, 0, low), first(self.parts, last, len(self.tokens) if stop is None else stop)
        return [self.tokens[i].text for i in places if i is not None][:1]

    def lead(self, i: int, depth: int) -> list[str]:
        """Незнакомые слова перед числом или названием: «отчислено 120 студентов», «плановая численность»."""
        start = self.segment(i, ",;()")
        if start == i > 0 and self.tokens[i].kind == "num" and self.tokens[i - 1].text == ",":
            start = self.segment(i - 1, ",;()")                 # «стипендию получают 900 студентов, 120 студентов — …»
        return [self.tokens[k].text for k in range(i - 1, max(i - 1 - depth, start - 1), -1)
                if self.tokens[k].kind == "word" and k not in self.inside and self.word(k) not in KNOWN
                and not self.starts(k, CHANGE)]

    def paired(self, span: Span) -> bool:
        """«численность студентов и преподавателей — 6 240 и 412», но не «6 240 студентов, преподавателей — 412»."""
        k = self.order[span.start]
        pairs = zip(self.spans[max(k - 1, 0):k + 1], self.spans[max(k - 1, 0) + 1:k + 2])
        return any(a.end < b.start and {t.text for t in self.tokens[a.end:b.start]} <= {"и", ",", "/", "мен", "және"}
                   and not any(t.kind == "num" for t in self.tokens[max(a.start - 3, 0):a.start]) for a, b in pairs)

    # ---------- связь названия и числа ----------
    def link(self, span: Span, n: int) -> Link | None:
        """None — число чужое, сомневаться не в чем."""
        why = self.fits(span, n)
        if why is None:
            return None
        before, near = n < span.start, self.word(n - 1)
        if not before and (own := self.named(self.after(n)[2])) and own.item is span.item:
            return None                                         # «…2 310 студентов, 120 студентов»: у числа есть своё название
        low, high = min(n, span.start), max(n + 1, span.end)
        changed = self.growth[:1] and self.growth[0] < n
        if changed and (near == "на" or not before and near != "до"
                        and self.growth[bisect_left(self.growth, n) - 1] < span.start):
            return Link(span, n, before, "изменение")
        if first(self.plans, self.segment(low), high) is not None:
            return Link(span, n, before, "план")
        if self.others:
            return Link(span, n, before, "чужое")
        if self.some_of[:1] and self.some_of[0] < low or self.faculty <= self.tokens[n].start:
            return Link(span, n, before, "часть")
        if before and first(self.actions, self.tokens[self.segment(n)].start, self.tokens[n].start) is not None:
            return Link(span, n, before, "действие")
        if before:
            own = span.item.own
            gap = [t for t in self.tokens[self.after(n)[2]:span.start] if t.stem not in own]
            words = [t.text for t in gap if t.kind == "num"] or [t.text for t in gap if t.kind == "word"]
            if gap and not words:
                why = why or "число и название стоят в разных частях предложения"
            words += self.lead(n, 8)
            tail = self.tokens[span.end] if span.end < len(self.tokens) else None
            if tail and tail.kind == "word" and tail.stem not in KNOWN and tail.stem != "для":
                words.append(tail.text)
            why = why or ("после «на» обычно стоит норма, а не количество" if near == "на" else "")
        else:
            old = first(self.numbers, span.end, n)
            pair = old is not None and near == "до" and self.word(old - 1) in ("с", "со")
            words = self.strange(old + 1 if pair else span.end, n, span.item) + self.lead(span.start, 1)
            if near in ("с", "со") and changed and n not in self.days:
                return Link(span, n, before, "прежнее")
        words += self.narrowed(low, high)
        if words:
            odd = words[0]
            why = "рядом есть другое число" if odd[0].isdigit() else \
                f"рядом стоит «{odd}»: возможно, это другой показатель"
        if not why and (self.in_turn or self.paired(span)):
            why = "в предложении несколько показателей подряд"
        return Link(span, n, before, why)

    # ---------- итог по предложению ----------
    def pairs(self):
        """Название и числа рядом с ним. Если между ними больше FAR_NUMBERS чисел или FAR_NAMES названий, они не об одном."""
        starts = list(self.order)
        for k, span in enumerate(self.spans):
            at = bisect_left(self.numbers, span.start)
            for n in self.numbers[max(at - FAR_NUMBERS, 0):at + FAR_NUMBERS]:
                if abs(bisect_left(starts, n) - k) <= FAR_NAMES:
                    yield span, n

    def result(self) -> tuple[list[Found], list[Skipped]]:
        every = {(s.start, n): self.link(s, n) for s, n in self.pairs()}
        near: dict[int, list[Link]] = {s.start: [] for s in self.spans}
        for (start, _), link in every.items():
            near[start] += [link] if link else []
        chosen = self._resolve([x for x in every.values() if x and not x.why])
        busy, answered = {x.n for x in chosen}, {x.span.start for x in chosen}
        found = {}
        for link in chosen:
            hit = self.compare(link)
            if hit and hit.status == DIFF and self._equal_nearby(near[link.span.start], busy, hit.value):
                if self.table_row and not hit.item.past(hit.amount):
                    continue                                    # «Остепенённость, % 70,1 71,8»: строка таблицы из PDF
                hit = soften(hit, "в этом же предложении есть число, которое сходится с паспортом")
            if hit:
                found[link.n] = hit
        for span in self.spans:
            if span.start not in answered:
                found.update(self._loose([x for x in near[span.start] if x.n not in found]))
        right = {x.item.name for x in found.values() if x.status == OK}
        found = {n: x for n, x in found.items() if x.reason != FAR or x.item.name not in right}   # «6 240 студентов, 120 студентов — …»
        return list(found.values()), self._skipped(every, set(found))

    @cached_property
    def table_row(self) -> bool:
        """Только название, единицы и числа — ни глагола, ни тире."""
        return all(i in self.inside or t.kind == "num" or t.text in ",.%()" or is_unit(t.stem) for i, t in enumerate(self.tokens))

    def _resolve(self, strict: list[Link]) -> list[Link]:
        """Одно число — одному показателю. Число прямо перед названием важнее числа после него."""
        result, groups = [], {}
        for link in strict:
            groups.setdefault(link.n, []).append(link)
        for _, group in sorted(groups.items()):
            good = [x for x in group if (hit := self.compare(x)) and hit.status == OK]
            result += good[:1] or [x for x in group if x.before][:1] or group[-1:]
        ahead = {x.span.start for x in result if x.before}
        return [x for x in result if x.before or x.span.start not in ahead]

    def _equal_nearby(self, links: list[Link], busy: set[int], value: Value) -> bool:
        return any((hit := self.compare(x)) and hit.status == OK and hit.value is value for x in links if x.n not in busy)

    def _loose(self, links: list[Link]) -> dict[int, Found]:
        """Вольный порядок слов: совпавшее число берём, похожее показываем человеку, далёкое не трогаем."""
        doubts = {}
        for link in sorted(links, key=lambda x: abs(x.n - x.span.start)):
            hit = self.compare(link)
            if hit and hit.status == OK and (hit.amount == hit.value.amount or alike(hit) and link.why not in SILENT):
                return {link.n: hit}
            if hit and link.why not in SILENT and alike(hit) and not doubts:
                doubts[link.n] = replace(hit, status=DOUBT, reason=link.why)
        return doubts

    def compare(self, link: Link) -> Found | None:
        token, item = self.tokens[link.n], link.span.item
        amount, step, scale = self.measure(link)
        about = next((w for k in (link.n - 1, link.n - 2) if (w := self.word(k)) in APPROX), "")
        if about == "до" and first(self.changes, 0, link.n) is not None:
            about = ""
        status, value, why = judge(self.rules, item, amount, step, self.days.get(link.n), about)
        if status is None:
            return None
        if status == DIFF and _two_numbers(token.text, item):
            status, why = DOUBT, "похоже на два числа, записанных подряд"
        found = Found(item, status, value, amount, token.text, scale, why, self.text, token.start)
        if status == DIFF and link.before and link.span.end - link.span.start == 1 and far(found):
            return replace(found, status=DOUBT, reason=FAR)
        return found

    def measure(self, link: Link) -> tuple[Decimal, Decimal, Decimal]:
        """Число и точность в основных единицах. Без единицы считаем, что она как в названии перед числом или в паспорте."""
        token, item = self.tokens[link.n], link.span.item
        kind, scale, _ = self.after(link.n)
        if scale is None and kind is None:
            label = [] if link.before else takewhile(lambda t: t.kind in ("word", "sign"), self.tokens[link.span.end:link.n])
            scale = ([Decimal(10) ** SCALES[t.stem] for t in label if t.stem in SCALES] or [item.scale])[-1]
        scale = scale or Decimal(1)
        value, digits = token.value, token.digits
        if digits == 3 and (value * 1000 * scale == item.now.amount or item.kind == "count" and scale == 1):
            value, digits = value * 1000, 0                                     # «6,240» и «6.240» — это 6 240
        return value * scale, Decimal(1).scaleb(-digits) * scale, scale

    def _skipped(self, links: dict[tuple[int, int], Link | None], used: set[int]) -> list[Skipped]:
        result, starts = [], list(self.order)
        for n in self.numbers:
            if n in used:
                continue
            k = bisect_left(starts, n)
            span = min(self.spans[max(k - 1, 0):k + 1], key=lambda s: min(abs(n - s.start), abs(n - s.end)))
            link = links.get((span.start, n))
            if (span.start, n) not in links:
                why = DISTANT
            elif link is None:
                why = "другая единица или другой предмет счёта"
            else:
                status, _, no_base = judge(self.rules, span.item, *self.measure(link)[:2], self.days.get(n))
                why = no_base if status is None else SILENT.get(link.why, link.why) or "второе число при том же названии"
            result.append(Skipped(span.item.name, self.tokens[n].text, why, self.text))
        return result

    # ---------- «286 из 412 (69,4 %)» ----------
    def _explains(self, p: int) -> bool:
        """Процент поясняет дробь: «(69,4 %)», «или 69,4 %», «что составляет 69,4 %». А «рост до 85 %» — уже о другом."""
        k = p - 1
        while k > 0 and self.word(k) in _stems("около примерно почти порядка"):
            k -= 1
        return self.tokens[k].text in "(,—–-=:" or self.word(k) in _stems("или составляет составил составило составили это есть")

    def shares(self) -> list[Sum]:
        result = []
        for a, b, p in zip(self.numbers, self.numbers[1:], self.numbers[2:]):
            part, whole, percent = (self.tokens[k] for k in (a, b, p))
            if self.word(b - 1) != "из" or b - a > 4 or p - b > 8 or p not in self.percents or not self._explains(p):
                continue
            if part.digits or whole.digits or not 0 < part.value <= whole.value:
                continue
            real = part.value / whole.value * 100
            if abs(real - percent.value) > Decimal(1).scaleb(-percent.digits):      # отбросить знак тоже можно
                result.append(Sum("share", f"{percent.text}\u00a0%", f"{plain(real, max(percent.digits, 1))}\u00a0%",
                                  f"{part.text} / {whole.text} = {plain(real, 2)}\u00a0%", self.text, at=percent.start))
        return result


FAR_NUMBERS, FAR_NAMES = 30, 10          # столько между названием и его числом бывает только в строке без точек на страницу
DISTANT = f"между названием и числом больше {FAR_NUMBERS} других чисел"
FAR = "число отличается больше чем вдвое: возможно, речь о части, а не обо всём вузе"
_POINTS = re.compile(r"п\.?\s?п\b|процентн\w+\s+пункт", re.I)
_UNIT = re.compile(r"кв(?:адратн\w*)?\.?\s*м\w*\.?|%|₸|[^\W_]+\.?", re.I)
_UNIT_OF_UNIVERSITY = re.compile(r"\b(?:на|в|по)\s+(?:[^\W\d_]+\s+)?(?:кафедре|факультете|филиале|колледже|лаборатории)\b", re.I)
_OTHERS = re.compile(r"(?<!чем у )(?<!чем в )(?<!как и в )(?<!среди )\b(?:друг|сторонн|зарубежн|ины)\w*\s+(?:вуз|университет|организац|учебн)", re.I)


def far(hit: Found) -> bool:
    """Больше чем вдвое и не на 10, 100, 1000 раз: такое число скорее о части вуза, чем с ошибкой."""
    return not alike(hit) and not _shifted(hit.amount, hit.value.amount) and not hit.item.past(hit.amount)


def _two_numbers(text: str, item: Indicator) -> bool:
    """В тексте PDF «398 412» бывает двумя ячейками: прошлогодним и новым значением."""
    pieces = text.split()
    joined = {to_decimal("".join(piece)) for i in range(1, len(pieces)) for piece in (pieces[i:], pieces[:i])}
    return any(v.amount / item.scale in joined for v in item.values)


def read_text(text: str, rules: Rules) -> tuple[list[Found], list[Skipped], list[Sum]]:
    found, skipped, sums = [], [], []
    for piece in sentences(text):
        sentence = Sentence(piece, rules)
        sums += sentence.shares()
        if sentence.spans and sentence.numbers:
            good, bad = sentence.result()
            found, skipped = found + good, skipped + bad
    return found, skipped, sums
