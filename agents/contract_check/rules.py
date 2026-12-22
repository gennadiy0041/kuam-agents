"""Проверки договора. Каждая возвращает замечания и ответ для сводной таблицы: что сошлось и на чём."""

from __future__ import annotations

import calendar
import datetime as dt
import re
from dataclasses import dataclass
from decimal import Decimal
from difflib import SequenceMatcher

from kuam_core.tables import norm as simplify
from kuam_core.tables import number, plural, to_decimal

from .numerals import has_numeral, parse_money, parse_number
from .reading import ADDENDUM, DATE, RANGE, UNTIL, Contract, Line, Party, date_range, day

HIGH, MEDIUM, HUMAN = "high", "medium", "low"         # low — «Проверить человеку»
WORDS, SPEC, BLANKS, DATES, PREPAY, PARTIES, TERMS = CHECKS = (
    "Суммы прописью", "Спецификация", "Пустые места", "Даты и сроки", "Предоплата", "Названия сторон",
    "Обязательные условия")
FINE, ABSENT, ASK = "сходится", "нет в тексте", "проверить человеку"
END, WORK, ACCEPT, PAY, OTHER = "Окончание договора", "Поставка или исполнение", "Приёмка", "Оплата", "Другой срок"
REFUSAL = "Последний день для отказа от продления"
NORMS = ("words", "spec", "sum_tolerance", "blanks", "dates", "renewal", "prepay_limit", "parties")


@dataclass(frozen=True)
class Remark:
    check: str
    severity: str
    title: str
    line: Line
    quote: str
    why: str
    fix: str
    norm: str                     # ключ нормы или основание словами из списка юриста


@dataclass(frozen=True)
class Event:
    date: dt.date | None          # None — срок идёт от события: подписания, акта, накладной
    what: str
    how: str
    line: Line


@dataclass(frozen=True)
class Condition:
    title: str
    signs: tuple[tuple[re.Pattern, ...], ...]
    kinds: frozenset[str]         # пусто — для всех видов
    severity: str
    fix: str
    norm: str


Answer = tuple[list[Remark], str]


def tenge(value: Decimal) -> str:
    return f"{_plain(value)}\u00a0₸"


def _plain(value: Decimal) -> str:
    return number(value, 0 if value == int(value) else 2)


def percent(value: Decimal) -> str:
    return f"{number(value, 0 if value == int(value) else 1)}\u00a0%"


# ---------- числа цифрами и прописью ----------
_NUMBER = r"(?<![\d.,№/-])(?:\d{1,3}(?:[ .,']\d{3}){1,4}(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)(?!\d)"
_UNIT = r"(?:тенге|теңге|тг|KZT|₸)"
_PAIR = re.compile(rf"(?P<n>{_NUMBER})\s*(?P<p>%\s*)?(?P<u1>{_UNIT}\.?)?\s*(?:(?P<c1>\d{{1,2}})\s*тиын\w*)?\s*\((?P<w>[^()]*)\)"
                   rf"\s*(?P<u2>{_UNIT})?\.?,?\s*(?:(?P<c2>\d{{1,2}})\s*тиын)?", re.I)


def check_words(c: Contract) -> Answer:
    remarks, matched, doubtful = [], 0, False
    for line in c.lines:
        for hit in _PAIR.finditer(line.text):
            if not has_numeral(hit["w"]):
                continue
            money = bool(hit["u1"] or hit["u2"] or hit["c1"] or re.search(r"тенге|теңге|тиын", hit["w"], re.I))
            if money and hit["p"]:                              # «16 % (сто тысяч тенге)» — ставка и сумма, это разные числа
                continue
            digits, words = to_decimal(hit["n"]), parse_money(hit["w"]) if money else parse_number(hit["w"])
            if words is None or digits is None:
                if money:                                       # «0,1 (ноль целых одна десятая)» — не деньги, не спорим
                    doubtful = True
                    remarks.append(Remark(WORDS, HUMAN, "Сумма прописью не прочитана", line, line.quote(hit.start()),
                                          "Агент не разобрал слова: возможна опечатка.",
                                          "Сверить сумму прописью с цифрами вручную", "words"))
                continue
            coins = Decimal(hit["c1"] or hit["c2"] or 0) / 100  # «2 300 000 (два миллиона триста тысяч) тенге 50 тиын»
            digits, words = (Decimal(v) + (coins if v == int(v) else 0) for v in (digits, words))
            if digits == words:
                matched += 1
                continue
            show, gap = (tenge, f", разница {tenge(abs(digits - words))}") if money else \
                (percent if hit["p"] else _plain, "")
            remarks.append(Remark(WORDS, HIGH if money else MEDIUM, "Число цифрами не равно числу прописью", line,
                                  line.quote(hit.start()), f"Цифрами {show(digits)}, прописью {show(words)}{gap}.",
                                  "Уточнить верное число и исправить второе", "words"))
    return remarks, ASK if doubtful else f"{FINE}: {matched}" if matched else ABSENT


# ---------- сумма договора и спецификация ----------
_TOTAL = re.compile(r"\b(?:сумма|цена|стоимость)\s+(?:настоящего\s+)?(?:договора|контракта)"
                    r"|\bобщая\s+(?:сумма|стоимость|цена)|шарттың\s+(?:жалпы\s+)?(?:сомасы|құны)", re.I)
_MONEY = re.compile(rf"(?P<n>{_NUMBER})\s*(?:\([^()]*\)\s*{_UNIT}?|{_UNIT})[.,]?\s*(?:(?P<c>\d{{1,2}})\s*тиын)?", re.I)
_VAT = re.compile(r"без (?:уч[её]та )?ндс|кроме того,? ндс|не включ\w+ ндс|ндс сверх", re.I)
_PART = re.compile(r"в месяц|ежемесячн|за единицу|не более|не должна превышать|пен[яию]\b|неустойк|штраф", re.I)
_RATE = re.compile(r"\W*(?:в\s+месяц|ежемесячно|за\s+(?:единицу|кажд|один|одну|1\b))", re.I)
_SUM = re.compile(r"(?:сумма|всего|итого|общая (?:сумма|стоимость)|стоимость всего|жалпы (?:сома|құн)|сомасы)")
_PRICE = re.compile(r"цена|тариф|.*(?:бағасы|за единицу|за ед\b|за 1\b)")
_COUNT = re.compile(r"кол\b|к во\b|количество|саны|көлемі|объем")
_EXTRA = re.compile(r"месяц|мес\b|период|дней|часов|скидк|ндс|коэф")
_TOTAL_ROW = re.compile(r"(?:итого|всего|барлығы|жиыны)")


def contract_sum(c: Contract) -> tuple[Decimal, Line, str] | None:
    for line, text in c.sentences():
        key = _TOTAL.search(text)
        hit = _MONEY.search(text, key.end()) if key else None
        if hit and (_PART.search(text[:hit.start()]) or _RATE.match(text, hit.end())):
            hit = None                                          # «100 000 тенге в месяц» — ставка, а не сумма договора
        value = to_decimal(hit["n"]) if hit else None
        if value:
            return value + (Decimal(hit["c"] or 0) / 100 if value == int(value) else 0), line, text
    return None


@dataclass
class Spec:
    place: str
    items: Decimal = Decimal(0)
    totals: tuple[Decimal, ...] = ()                            # строки «Итого»: по разделам, без НДС, с НДС
    vat: Decimal = Decimal(0)     # строка «НДС»: налог сверху или в том числе
    rows: int = 0
    wrong: tuple[tuple[str, str, str], ...] = ()                # строки, где количество × цена не равно сумме
    unread: tuple[tuple[str, str], ...] = ()


def read_spec(rows: list, tolerance: Decimal) -> Spec | None:
    for top, (_, cells) in enumerate(rows[:4]):
        names = [simplify(x) for x in cells]
        price = next((i for i, n in enumerate(names) if _PRICE.match(n)), None)
        count = next((i for i, n in enumerate(names) if _COUNT.match(n)), None)
        sums = [i for i, n in enumerate(names) if i != price and (_SUM.match(n) or n.startswith("стоимость"))]
        if sums and (price is not None or count is not None):
            break
    else:
        return None                                             # график платежей и таблица подписей — не спецификация
    spec, column = Spec(rows[top][0].partition(",")[0]), sums[-1]
    scale = [1000 if re.search(r"\bтыс", n) else 1 for n in names]
    simple = price is not None and count is not None and not any(_EXTRA.search(n) for n in names)
    for place, cells in rows[top + 1:]:
        texts, value = [simplify(x) for x in cells], to_decimal(cells[column])
        value = None if value is None else value * scale[column]
        filled, shown = [to_decimal(x) for x in cells if x.strip()], " | ".join(x for x in cells if x)
        if not filled or filled == list(range(1, len(filled) + 1)):
            continue                                            # пустая строка или номера граф под шапкой
        if any(_TOTAL_ROW.match(t) for t in texts):
            spec.totals += () if value is None else (value,)
        elif any("ндс" in t for t in texts[:column]):
            spec.vat = value or spec.vat
        elif value is None:
            if any(i is not None and cells[i].strip() for i in (price, count)):
                spec.unread += ((place, shown),)
        else:
            spec.items, spec.rows = spec.items + value, spec.rows + 1
            factors = [to_decimal(cells[count]), to_decimal(cells[price])] if simple else [None]
            if None in factors:
                continue
            product, gap = factors[0] * factors[1] * scale[price], tolerance
            if factors[1] != int(factors[1]):                   # цена «12,34» округлена: на 2 400 штук это уже 12 тенге
                gap = max(gap, abs(factors[0]) * Decimal("0.005") * scale[price])
            if abs(product - value) > gap:
                spec.wrong += ((place, shown, f"{cells[count]} × {cells[price]} = {tenge(product)}, "
                                              f"а в строке {tenge(value)}."),)
    return spec if spec.rows or spec.unread else None


def check_spec(c: Contract, tolerance: Decimal) -> Answer:
    specs = [spec for rows in c.tables.values() if (spec := read_spec(rows, tolerance))]
    if not specs:
        mentioned = not c.word and any(re.search(r"спецификаци|\bсмет", x.text, re.I) for x in c.lines)
        return [], f"{ASK}: таблицы видны только в DOCX" if mentioned else ABSENT
    remarks = [Remark(SPEC, HUMAN, "Строка спецификации не прочитана", Line(text, place), f"«{text}»",
                      "Нет суммы числом, поэтому итог агент не сверял.", "Проверить строку и итог вручную", "spec")
               for spec in specs for place, text in spec.unread]
    remarks += [Remark(SPEC, HIGH, "В строке спецификации количество × цена не равно сумме", Line(text, place),
                       f"«{text}»", why, "Исправить количество, цену или сумму", "spec")
                for spec in specs for place, text, why in spec.wrong]
    if any(spec.unread for spec in specs):
        return remarks, ASK
    contract, total = contract_sum(c), sum(spec.items for spec in specs)
    known = [total, *(spec.items for spec in specs)]            # приложений бывает два: каждое сравниваем и отдельно
    for spec in specs:
        if not spec.totals:
            continue
        last = spec.totals[-1]
        known += spec.totals                                    # «Всего с НДС» или итог, о разнице с которым уже сказано
        if not any(abs(v - spec.items) <= tolerance for v in (*spec.totals, sum(spec.totals), last - spec.vat)):
            added = spec.vat if abs(last - spec.items - spec.vat) < abs(last - spec.items) else Decimal(0)
            remarks.append(Remark(SPEC, HIGH, "«Итого» спецификации не равно сумме строк", Line("", spec.place),
                                  f"«Итого»: {tenge(last)}",
                                  f"Сумма {plural(spec.rows, 'строки', 'строк', 'строк')}: {tenge(spec.items)}"
                                  f"{f' и НДС {tenge(added)}' if added else ''}, "
                                  f"разница {tenge(abs(last - spec.items - added))}.", "Исправить итог или строки", "spec"))
    if not contract:
        return remarks, f"{ASK}: сумма договора не найдена"
    amount, line, text = contract
    count = plural(sum(spec.rows for spec in specs), "строка", "строки", "строк")
    if min(abs(amount - v) for v in known) > tolerance:
        vat = any(_VAT.search(x.text) for x in c.lines)
        where = ", ".join(spec.place for spec in specs)
        remarks.append(Remark(
            SPEC, HUMAN if vat else HIGH, "Сумма договора не равна сумме строк спецификации", line,
            line.quote(line.text.find(text)),
            f"Сумма договора {tenge(amount)}, в спецификации ({where}) {count} на {tenge(total)}, "
            f"разница {tenge(abs(amount - total))}."
            + (" В тексте есть «без НДС»: возможно, разница в налоге." if vat else ""),
            "Исправить сумму договора или строки спецификации", "spec"))
    return remarks, f"{FINE}: {count}"


# ---------- пустые места ----------
_BLANK = re.compile(r"_{3,}|\.{6,}|…{2,}|\[(?!\s*далее)[^\[\]]*[^\W\d_]{3,}[^\[\]]*\]|<[^<>]*[^\W\d_]{3,}[^<>]*>"
                    r"|\b[XХ]{3,}\b|место для ввода", re.I)
_SIGNATURE = re.compile(                                       # линии для подписи, а не пропуски
    r"^\W*_+\W*(?:м\.\s?п\.?)?\W*$|\b[Мм]\.\s?[Пп]\.|\(\s*(?i:подпис|ф\.?\s?и\.?\s?о)|_{3,}\s*/|/\s*_{3,}"
    r"|(?i:подпись)\W{0,3}_{3,}|_{3,}\s*(?:[А-ЯЁ]\.\s?){1,2}[А-ЯЁ][а-яё]+|_{3,}\s*[А-ЯЁ][а-яё]+\s+[А-ЯЁ]\."
    r"|^\W*(?:(?i:заказчик|исполнитель|поставщик|покупатель|продавец|подрядчик|арендатор|арендодатель|директор|ректор"
    r"|университет|организация)[^\W_]*\W*_{3,}\W*)+$")
_ACCOUNT = re.compile(r"\b(?:бин|бсн|иин|иик|жск|бик|бск|кбе|банк\w*|адрес|мекенжай\w*|тел\w*|почта|e-?mail)\W{0,4}"
                      r"(?=_{3,}|\.{6,}|…{2,}|\[)", re.I)
_PERSON = re.compile(r"в лице\b|именуе|действующ|граждан", re.I)
_LATER = re.compile(r"\bк\s+(?:договору|контракту)|\bшартқа", re.I)


def check_blanks(c: Contract) -> tuple[list[Remark], str, list[str]]:
    """Третьим идёт то, что заполняют в день подписи: номер и дата в шапке и в приложении."""
    remarks, later, attached = [], [], 0
    for i, line in enumerate(c.lines):
        spots, short = list(_BLANK.finditer(line.text)), re.sub("_{4,}", "____", line.text)
        if spots and (i < c.head or _LATER.search(line.text)):
            later.append(line.text[:90])
            continue
        if i >= c.tail:                                         # среди реквизитов подчёркивания чаще всего для подписи
            if i >= c.appendix and spots and not _SIGNATURE.search(short):
                attached += 1                                   # бланк акта или пропуск, по словам не отличить
            spots = list(_ACCOUNT.finditer(line.text)) or [m for m in spots if m[0][0] not in "_.…"]
        elif _SIGNATURE.search(short) and not _PERSON.search(line.text):
            continue
        if spots:
            why = f"Незаполненных мест в строке: {len(spots)}." if len(spots) > 1 else "Сведения не указаны."
            remarks.append(Remark(BLANKS, MEDIUM, "Пустое место", line, line.quote(spots[0].start()), why,
                                  "Заполнить или убрать, если сведения не нужны", "blanks"))
    if attached:
        later.append(f"в приложениях {plural(attached, 'строка', 'строки', 'строк')} с пустыми местами: бланк или пропуск")
    return remarks, "не найдены", later


# ---------- даты, сроки, продление ----------
_SKIP = re.compile(r"гарант|доверенност|лиценз|сертификат|разрешени|удостоверени|свидетельств|аттестат|аккредитац|полис"
                   r"|страхов|обеспечени\w+\s+(?:исполнени|договор|аванс|заявк)|\bцен[аы]\w*\s+действ", re.I)
_CONTRACT_ENDS = re.compile(r"\b(?:договор|контракт|соглашение|меморандум)\b[^.]{0,80}\bдейств", re.I)
_NOUN = r"(?:получени|подписани|поступлени|предоставлени|заключени|завершени|окончани|выполнени|оказани|поставк|выставлени" \
        r"|перечислени|оплат|предоплат|аванс|приемк|передач)"
# «в течение 30 дней с даты получения предоплаты»: событие, от которого считают, а не то, что наступает
_AFTER = re.compile(rf"\b(?:после|до момента|с (?:даты|момента|дня)|со дня)\s+(?:(?:его|ее|их|полной|фактическ\w+)\s+)?{_NOUN}\w*"
                    r"(?:\s+(?:акт|накладн|предоплат|аванс|счет|товар|работ|услуг|договор|оплат|денежн|средств|обеих|обеими|сторон"
                    r"|выполненн|оказанн)\w*){0,4}", re.I)
_ACT = re.compile(r"\bакт(\w{0,2})\s+(?:выполненн|оказанн|сдачи|прием|сверк|возврат)\S*(?:\s*[-–—]\s*\S+)?(?:\s+(?:работ|услуг|взаиморасч)\w*)?",
                  re.I)
_KIND = ((PAY, re.compile(r"оплат|оплач|платеж|выплач|\bаванс|перечисл|взаиморасч", re.I)),
         (END, re.compile(r"\bдейств(?:ует|ителен)|срок\w*\s+(?:действия|аренды|найма|договора)|\bна срок|вступает в силу", re.I)),
         (ACCEPT, re.compile(r"\bакт(?:а|у|ом|ы|ов)?\b|приемк|накладн|принима", re.I)),
         (WORK, re.compile(r"постав|выполн|оказ|заверш|оконч|\bсда[тчюе]|переда|проведе|проводи", re.I)))
_PERIOD = re.compile(r"в течение\s+(?:\d+|[а-яё]+)\s*(?:\([^)]*\)\s*)?(?:[а-яё]+\s+)?"
                     r"(?:дн\w+|день|месяц\w*|недел\w+|год\w*|лет)", re.I)
_FINE_CLAUSE = re.compile(r"пен[яию]\b|штраф|неустойк|просроч", re.I)
_RENEW = re.compile(r"автоматическ\w+\s+(?:\w+\s+)?(?:продл|пролонг)|(?:продл|пролонг)\w*\s+(?:\w+\s+)?автоматическ"
                    r"|считается\s+(?:\w+\s+){0,3}(?:продл|пролонг)|(?:продл[её]?в|пролонгир)[^.]{0,120}если\s+ни\s+одна"
                    r"|если\s+ни\s+одна[^.]{0,160}(?:продлевается|пролонгируется)", re.I)
# «не уведомит о намерении не продлевать» — это как раз продление, поэтому неопределённую форму не берём
_NO_RENEW = re.compile(r"\bне\s+(?:\w+\s+){0,3}?(?:продлева[ею]тся|продл[её]н|пролонгиру[ею]тся|пролонгирован)"
                       r"|(?:продлени|пролонгаци)\w*\s+не\s+|без\s+(?:\w+\s+)?(?:продл|пролонг)", re.I)
_REFUSE = re.compile(r"отказ|уведом|прекращ|не продл|предупре|заяв", re.I)
_NOTICE = re.compile(r"\b(?:за|не позднее|не менее)\s+(?:(?P<n>\d+|[а-яё]+(?:\s[а-яё]+)?)\s*)??(?:\([^)]*\)\s*)?"
                     r"(?P<k>(?:рабоч|календарн|банковск)\w+\s+)?(?P<u>дн\w+|день|месяц\w*|недел\w+)", re.I)
_UNITS = {"д": ("день", "дня", "дней"), "м": ("месяц", "месяца", "месяцев"), "н": ("неделя", "недели", "недель")}


def date_kind(before: str) -> str | None:
    """Что это за срок, по словам перед датой. Гарантии, доверенности и лицензии живут по своим срокам."""
    before = _event(before)
    if _SKIP.search(before) and not _CONTRACT_ENDS.search(before):
        return None
    kind = next((kind for kind, sign in _KIND if sign.search(before)), OTHER)
    return WORK if kind == ACCEPT and _delivery(before) and not re.search("принима|приемк", before, re.I) else kind


def _event(text: str) -> str:
    return _ACT.sub(r"акт\1", _AFTER.sub(" ", text.replace("ё", "е")))


def _delivery(text: str) -> bool:
    """Сдача товара или работ. Акт, возврат помещения и сверка расчётов после окончания договора — обычное дело."""
    return bool(_KIND[3][1].search(re.sub(r"\bпо окончани\w+|\bвозвра\w+", " ", _event(text), flags=re.I)))


def check_dates(c: Contract) -> tuple[list[Remark], str, list[Event]]:
    remarks, dated, undated, seen, due = [], {}, [], 0, set()
    for line, text in c.sentences():
        for hit in DATE.finditer(text):
            seen += day(hit[0]) is not None
            if _impossible(hit[0]):
                remarks.append(Remark(DATES, MEDIUM, "Такой даты нет в календаре", line,
                                      line.quote(line.text.find(hit[0])), f"«{hit[0].strip()}» — несуществующий день.",
                                      "Исправить дату", "dates"))
        for hit in RANGE.finditer(text):
            start, end = date_range(hit)
            if start and end and end < start:
                remarks.append(Remark(DATES, HIGH, "Срок заканчивается раньше, чем начинается", line,
                                      line.quote(line.text.find(hit[0])),
                                      f"Начало {start:%d.%m.%Y}, окончание {end:%d.%m.%Y}.",
                                      "Проверить год в обеих датах", "dates"))
        for hit in UNTIL.finditer(text):
            if (date := day(hit["end"])) and (kind := date_kind(text[:hit.start()])):
                event = dated.setdefault((date, kind), Event(date, kind, "дата из договора", line))
                if kind in (WORK, ACCEPT) and _delivery(text[:hit.start()]):
                    due.add(event)
        if (hit := _PERIOD.search(text)) and not _FINE_CLAUSE.search(text) and date_kind(text) != OTHER and date_kind(text):
            undated.append(Event(None, date_kind(text), hit[0], line))
    end = next((e for e in dated.values() if e.what == END), None)
    wrong = {r.line for r in remarks}                           # к ошибочным датам остальные сроки не привязываем
    if end and end.line not in wrong:
        if c.signed and end.date < c.signed:
            remarks.append(Remark(DATES, HIGH, "Договор заканчивается раньше даты договора", end.line, end.line.quote(),
                                  f"Дата договора {c.signed:%d.%m.%Y}, окончание {end.date:%d.%m.%Y}.",
                                  "Проверить обе даты", "dates"))
        else:
            remarks += [Remark(DATES, HIGH, "Срок поставки или работ позже окончания договора", e.line, e.line.quote(),
                               f"Срок {e.date:%d.%m.%Y}, договор действует до {end.date:%d.%m.%Y} ({end.line.short}): "
                               f"позже на {plural((e.date - end.date).days, 'день', 'дня', 'дней')}.",
                               "Продлить договор или перенести срок", "dates")
                        for e in dated.values() if e in due and e.date > end.date and e.line not in wrong]
    more, refusal = _renewal(c, end)
    status = ASK if c.kazakh_only else f"{FINE}: {plural(seen, 'дата', 'даты', 'дат')}" if seen else ABSENT
    return remarks + more, status, [*dated.values(), *refusal, *undated]


def _impossible(text: str) -> bool:
    """«31.06.2027» — ошибка в дате, а «12.34.5678» — номер документа, который к датам не относится."""
    parts = [int(x) for x in re.findall(r"\d+", text)]
    if day(text) or parts[0] > 31:
        return False
    return len(parts) == 2 if re.search("[а-я]", text, re.I) else 1 <= parts[1] <= 12 and parts[0] > 0


def _renewal(c: Contract, end: Event | None) -> tuple[list[Remark], list[Event]]:
    body = c.lines[c.head:c.tail]
    for i, line in enumerate(body):
        found = _RENEW.search(line.text)
        if not found or _NO_RENEW.search(line.text):
            continue
        near = [line, *(x for x in body[i + 1:i + 3] if re.search("продл|пролонг", x.text, re.I) and _REFUSE.search(x.text))]
        notice = next((n for x in near for m in _NOTICE.finditer(x.text) if (n := read_notice(m))), None)
        if notice is None:
            return [Remark(DATES, MEDIUM, "Автоматическое продление без понятного срока отказа", line,
                           line.quote(found.start()), "Агент не нашёл, за сколько дней предупреждать об отказе.",
                           "Указать: «если сторона не заявит об отказе за ___ дней до окончания»", "renewal")], []
        count, unit, working = notice
        words = plural(count, "рабочий день", "рабочих дня", "рабочих дней") if working else plural(count, *_UNITS[unit])
        if working or end is None:                              # рабочие дни считают по календарю вуза, а не агентом
            return [], [Event(None, REFUSAL, f"за {words.replace('неделя', 'неделю')} до окончания договора", line)]
        date, how = refusal_day(end.date, count, unit), f"{end.date:%d.%m.%Y} минус {words}"
        if date.weekday() > 4:
            how += f"; это выходной, лучше отправить до {date - dt.timedelta(date.weekday() - 4):%d.%m.%Y}, пятницы"
        return [], [Event(date, REFUSAL, how, line)]
    return [], []


def read_notice(hit: re.Match) -> tuple[int, str, bool] | None:
    raw = hit["n"]
    count = 1 if not raw else int(raw) if raw.isdigit() else parse_number(raw)
    return (count, hit["u"][0].lower(), bool(re.match("рабоч|банк", hit["k"] or "", re.I))) if count else None


def refusal_day(end: dt.date, count: int, unit: str) -> dt.date:
    """Последний день, когда уведомление ещё вовремя: «за 30 дней» до 31.12.2027 → 01.12.2027."""
    if unit != "м":
        return end - dt.timedelta(count * (7 if unit == "н" else 1))
    year, month = divmod(end.year * 12 + end.month - 1 - count, 12)
    return dt.date(year, month + 1, min(end.day, calendar.monthrange(year, month + 1)[1]))


# ---------- предоплата ----------
_ADVANCE = re.compile(r"предоплат|\bаванс|предварительн\w+\s+оплат", re.I)
_NO_ADVANCE = re.compile(r"пен[яию]\b|неустойк|штраф|возвра|\bне\s+(?:предусм|производ|выплач|осуществ|допуск|требу|предостав|взима)"
                         r"|без\s+(?:\w+\s+)?(?:аванс|предоплат|предварит)|обеспечени|гаранти|за\s+вычетом|за\s+минусом"
                         r"|удерж|зач[её]т|погаш|ранее\s+(?:вы|о|у)плач", re.I)
_TAX = re.compile(r"ндс\W{0,3}(?:в размере\s+)?\d+(?:[.,]\d+)?\s*%", re.I)
_PERCENT = re.compile(r"(\d{1,3}(?:[.,]\d+)?)\s*(?:\([^)]*\)\s*)?(?:%|процент)", re.I)


def check_prepay(c: Contract, limit: Decimal) -> Answer:
    total, best, unclear = contract_sum(c), None, False
    for line, text in c.sentences():
        text = _TAX.sub(lambda m: "·" * len(m[0]), text)       # ставка налога — не доля предоплаты
        key = _ADVANCE.search(text)
        if not key or _NO_ADVANCE.search(text):
            continue
        after, before = _PERCENT.search(text, key.start()), _PERCENT.findall(text[:key.start()])
        share, how = to_decimal(after[1] if after else before[-1]) if after or before else None, ""
        if share is None and total and (money := _MONEY.search(text, key.start())):
            paid = to_decimal(money["n"])
            share, how = paid * 100 / total[0], f" ({tenge(paid)} из {tenge(total[0])})"
        share = None if share is None else round(share, 2)
        if share is None or share > 100:
            unclear = True
        elif best is None or share > best[0]:
            best = share, how, line, max(line.text.find(text[:key.start()]), 0) + key.start()
    if best is None:
        return [], f"{ASK}: размер не найден" if unclear else ABSENT
    share, how, line, at = best
    shown, allowed = percent(share), percent(limit)
    if share <= limit:
        return [], f"{FINE}: {shown}"
    return [Remark(PREPAY, MEDIUM, "Предоплата выше порога", line, line.quote(at),
                   f"Предоплата {shown}{how}, порог {allowed}.",
                   f"Снизить предоплату до {allowed}, попросить обеспечение или согласовать исключение",
                   "prepay_limit")], ""


# ---------- стороны и обязательные условия ----------
def check_parties(c: Contract) -> Answer:
    if len(c.parties) < 2 or c.tail == len(c.lines):
        return [], f"{ASK}: названия не выделены"
    details = " ".join(x.text for x in c.lines[c.tail:c.appendix])                  # «ТОО Пример» пишут и без кавычек
    for other in c.written:
        details = details.replace(other.shown, " ")
    details = simplify(details)
    exact, given = {(p.form, p.name) for p in c.written}, {(p.form, p.name) for p in c.parties}
    rest = [p for p in c.written if (p.form, p.name) not in given and not re.search("банк|bank", p.name)]
    remarks = []
    for party in (p for p in c.parties if (p.form, p.name) not in exact and not any(_same_person(p, x) for x in c.written)):
        close = max(rest, key=lambda p: _alike(p, party), default=None)
        if close and _alike(close, party) >= 0.6:
            remarks.append(Remark(PARTIES, HIGH, "Название стороны в реквизитах другое", close.line, close.shown,
                                  f"В начале договора {party.shown} ({party.line.where}), в реквизитах {close.shown}".rstrip(".") + ".",
                                  "Сверить название со справкой о регистрации и исправить", "parties"))
        elif simplify(party.name) not in details:
            remarks.append(Remark(PARTIES, HUMAN, "Сторона не найдена в реквизитах", party.line, party.shown,
                                  "Название из начала договора в реквизитах не встретилось.",
                                  "Проверить, чьи реквизиты указаны", "parties"))
    if remarks and all(r.severity == HUMAN for r in remarks) and len(remarks) == len(c.parties):
        return [], f"{ASK}: в реквизитах нет названий"          # раздел без названий — не расхождение
    return remarks, f"{FINE}: {len(c.parties)}"


def _same_person(a: Party, b: Party) -> bool:
    """«Тестбаев Тест Тестович» и «Тестбаев Т. Т.» — один человек."""
    x, y = (re.findall(r"\w+", p.name) for p in (a, b))
    return a.form == b.form == "индивидуальный предприниматель" and x[:1] == y[:1] and \
        all(p.startswith(q) or q.startswith(p) for p, q in zip(x[1:], y[1:]))


def _alike(a: Party, b: Party) -> float:
    return SequenceMatcher(None, a.name, b.name).ratio()


def parse_signs(text: str) -> tuple[tuple[re.Pattern, ...], ...]:
    """«срок оплаты, оплат + дней»: через запятую — любой признак, через плюс — оба слова в одном абзаце."""
    return tuple(tuple(re.compile(rf"(?<!\w){re.escape(part.strip())}") for part in sign.split("+") if part.strip())
                 for sign in text.lower().replace("ё", "е").split(",") if sign.strip(" +"))


def check_terms(c: Contract, conditions: list[Condition]) -> Answer:
    if c.kind == ADDENDUM:                                      # остальные условия — в основном договоре
        return [], "не проверяются в дополнительном соглашении"
    texts = [DATE.sub(" дата ", x.text).lower().replace("ё", "е").replace("с ограниченной ответственностью", "")
             for x in c.lines]
    needed = [x for x in conditions if not x.kinds or c.kind in x.kinds]
    missing = [x for x in needed if not any(all(p.search(t) for p in sign) for sign in x.signs for t in texts)]
    return [Remark(TERMS, x.severity, f"Не найдено условие «{x.title}»", Line("", "весь текст"),
                   f"Признаков условия нет: просмотрено {plural(len(texts), 'абзац', 'абзаца', 'абзацев')}",
                   "Возможно, условие записано другими словами: проверьте.", x.fix, x.norm)
            for x in missing], f"{FINE}: {len(needed)}"
