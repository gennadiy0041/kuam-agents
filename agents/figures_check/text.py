"""Слова, числа и даты в предложении. Год, номер пункта и код программы здесь же отделяются от значений."""

from __future__ import annotations

import calendar
import datetime as dt
import re
from dataclasses import dataclass
from decimal import Decimal

from kuam_core.tables import to_date, to_decimal

SPACE = "[ \u00a0\u2009\u202f]"
MAX_DIGITS = 15                         # длиннее бывает номер или слипшиеся колонки, но не показатель
YEAR = r"(?:19|20)\d\d"
_YEARS = r"(?:год\w*|гг?\b\.?|жыл\w*)"
_MONTH = (r"(?:январ|феврал|март|апрел|ма[йяе]\b|июн|июл|август|сентябр|октябр|ноябр|декабр|қаңтар|ақпан|наурыз|сәуір|"
          r"мамыр|маусым|шілде|тамыз|қыркүйе|қазан|қараша|желтоқсан)\w*")
_MONTHS = (("янв", "қаң"), ("фев", "ақп"), ("мар", "нау"), ("апр", "сәу"), ("май", "мая", "мае", "мам"),
           ("июн", "мау"), ("июл", "шіл"), ("авг", "там"), ("сен", "қыр"), ("окт", "қаз"), ("ноя", "қар"), ("дек", "жел"))
_REFS = (r"(?:пп?|(?:под)?пункт\w*|ст|статьи?|статьей|форм[аеуы]|таблиц[аеуы]|табл|рис|рисун\w+|приложени[еяюи]|раздел[аеу]?|"
         r"глав[аеуы]|стр|кабинет[аеу]?|каб|ауд|аудитори[яию]|критери[йяюи]|стандарт[аеу]?|индикатор[аеу]?|"
         r"приказ(?:ом|а|у|е)?|протокол(?:ом|а|у|е)?|вопрос[аеу]?)")
_TOKEN = re.compile("|".join((
    rf"(?P<day>\b\d{{1,2}}[./]\d{{1,2}}[./]{YEAR}\b|\b{YEAR}-\d\d-\d\d\b|\b\d{{1,2}}\s+{_MONTH}\s+{YEAR}(?:\s*{_YEARS})?|"
    rf"\b{YEAR}\s+{_YEARS}\s+\d{{1,2}}\s+{_MONTH})",
    rf"(?P<month>\b{_MONTH}\s+{YEAR}(?:\s*{_YEARS})?)",
    rf"(?P<study>\b{YEAR}(?:[-–—/]\d\d|\s*[-–—/]\s*20\d\d)\b(?:\s*(?:уч\w*\.?|оқу)\s*{_YEARS})?)",
    rf"(?P<year>\b{YEAR}\s*(?:уч\w*\.?\s*)?{_YEARS})",
    # номер пункта, формы, приказа; телефон; диапазон; «2-й»; код вроде 6B01101
    rf"(?P<ref>(?:\b{_REFS}\.?\s*(?:№\s*)?|№\s*)\d+(?:[./-]\d+)*|^\s*\d+(?:\.\d+)*[.)](?=\s)|^\s*\d+(?:\.\d+)+(?=\s)|"
    r"\b\d+(?:[-–—]\d+)+\b|\b\d+-[^\W\d_]+|\b\d+(?:\.\d+){2,}|\b(?!м[23]\b)[^\W\d_]+-?\d[\w-]*|\b\d+[^\W\d_]\w*)",
    rf"(?P<num>\d{{1,3}}(?:{SPACE}\d{{3}})+(?:[.,]\d+)?(?!\d)|\d+(?:[.,]\d+)?)",
    r"(?P<word>м2\b|[^\W\d_]+(?:[-\u2011][^\W\d_]+)*)", r"(?P<sign>\S)")), re.I)
# «м2», «71%» и «138чел» — это не коды: единица прижата к числу
_GLUED = re.compile(r"(?<=\d)(?=(?:%|чел\b|тыс\b|млн\b|млрд\b|тг\b|₸|ед\b|экз\b|кв\b|м[²2]\b))", re.I)

_ENDINGS = sorted(("иями", "ями", "ами", "ией", "иям", "ием", "иях", "ии", "ия", "ию", "ие", "ий", "ов", "ев", "ей", "ах",
                   "ях", "ам", "ям", "ом", "ем", "ой", "ый", "ая", "яя", "ое", "ее", "ые", "их", "ых", "ого", "его", "ому",
                   "ему", "ыми", "ими", "ым", "им", "ую", "юю", "ью", "а", "я", "о", "е", "и", "ы", "у", "ю", "ь", "й",
                   "ның", "нің", "дың", "дің", "тың", "тің"), key=len, reverse=True)


@dataclass(frozen=True)
class Token:
    kind: str                           # word | num | date | ref | sign
    text: str
    start: int
    end: int
    stem: str = ""
    value: Decimal | None = None
    digits: int = 0                     # знаков после запятой: с такой точностью число и сравниваем
    span: tuple[dt.date, dt.date] | None = None     # какие дни подходят под дату: день, месяц, год или учебный год


def stem(word: str) -> str:
    """Слово без падежного окончания: «численности» и «численность» — одно и то же."""
    word = word.lower().replace("ё", "е").replace("\u2011", "-")
    if len(word) > 6 and word.endswith(("ся", "сь")):
        word = word[:-2]
    for ending in _ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word[:-len(ending)].rstrip("ь")              # «статья», «статьи» и «статей»
    return word[:-2] + "к" if len(word) > 5 and word.endswith("вок") else word      # «ставок» и «ставки»


def stems(text: str) -> tuple[str, ...]:
    return tuple(stem(w) for w in re.findall(r"[^\W_]+(?:-[^\W_]+)*", text))


def tokenize(text: str) -> list[Token]:
    result, added = [], 0
    text = text.replace("\u200b", " ")                      # в тексте с сайта такой знак бывает и свой
    for hit in _TOKEN.finditer(_GLUED.sub("\u200b", text)):
        kind, piece = hit.lastgroup, hit.group()
        if piece == "\u200b":                               # нужен только для разбора: место в исходном тексте считаем без него
            added += 1
            continue
        start, end = hit.start() - added, hit.end() - added
        if kind == "num" and sum(map(str.isdigit, piece)) > MAX_DIGITS:
            kind = "ref"
        if kind == "num":
            result.append(Token("num", piece, start, end, value=to_decimal(piece),
                                digits=len(re.split("[.,]", piece)[1]) if re.search("[.,]", piece) else 0))
        elif kind == "word":
            result.append(Token("word", piece, start, end, stem(piece)))
        elif kind in ("sign", "ref"):
            result.append(Token(kind, piece, start, end))
        else:
            span = _span(kind, piece)
            result.append(Token("date" if span else "ref", piece, start, end, span=span))
    return [_bare_year(t, result[i + 1] if i + 1 < len(result) else None) for i, t in enumerate(result)]


def _bare_year(token: Token, after: Token | None) -> Token:
    """«за 2026» — это год, а «2015 студентов» и «2 026» — количество."""
    if token.kind != "num" or not re.fullmatch(YEAR, token.text):
        return token
    if after and (after.kind == "word" and len(after.text) > 3 or after.text in "%₸" or after.stem in ("чел", "тыс", "млн")):
        return token
    year = int(token.text)
    return Token("date", token.text, token.start, token.end, span=(dt.date(year, 1, 1), dt.date(year, 12, 31)))


def _span(kind: str, text: str) -> tuple[dt.date, dt.date] | None:
    year = int(re.search(YEAR, text).group())
    if kind in ("month", "day"):
        word = re.search(_MONTH, text, re.I)
        month = next((i for i, m in enumerate(_MONTHS, 1) if word and word.group().lower().startswith(m)), 0)
        if kind == "month":
            return dt.date(year, month, 1), dt.date(year, month, calendar.monthrange(year, month)[1])
        try:
            date = dt.date(year, month, int(re.search(r"(?<!\d)\d{1,2}(?!\d)", text).group())) if word else to_date(text)
        except ValueError:
            return None
        return (date, date) if date else None
    if kind == "study" or re.search("уч|оқу", text, re.I):
        last = int(re.search(r"\d\d(?=\D*$)", text).group()) if kind == "study" else (year + 1) % 100
        if last != (year + 1) % 100:
            return dt.date(year, 1, 1), dt.date(year // 100 * 100 + last, 12, 31)       # «2024–2026»: несколько лет
        return dt.date(year, 9, 1), dt.date(year + 1, 8, 31)
    return dt.date(year, 1, 1), dt.date(year, 12, 31)


_ABBR = re.compile(r"(?:^|[\s(])(?:п|пп|ст|им|т|е|д|др|кв|уч|проф|доц|рис|табл|стр|см|напр|г)\.$", re.I)
_UNIT = re.compile(r"\d\s*(?:тыс|млн|млрд|чел|ед|экз|кв|г|гг|м)\.$", re.I)


def sentences(text: str) -> list[str]:
    """Предложения. Точка после «чел.» и «г.» заканчивает предложение, только если дальше заглавная буква."""
    parts, start = [], 0
    for hit in re.finditer(r"[.!?;…]\s+|\n+", text):
        # для сокращения и номера пункта хватает нескольких последних знаков
        before, after = text[max(start, hit.start() - 40):hit.start() + 1], text[hit.end():hit.end() + 1]
        if hit.group()[0] == "." and (_UNIT.search(before) or _ABBR.search(before)):
            if not (_UNIT.search(before) and after.isupper()):
                continue
        elif hit.group()[0] == "." and re.fullmatch(r"\s*\d+(?:\.\d+)*\.", before):
            continue                                                # «4.12. Численность…» — номер пункта
        elif hit.group()[0] == "." and not (after.isupper() or after.isdigit() or after in "«\"("):
            continue
        parts.append(text[start:hit.start() + 1])
        start = hit.end()
    return [p.strip() for p in (*parts, text[start:]) if p.strip()]
