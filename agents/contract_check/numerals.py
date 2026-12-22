"""Числительные словами → число: «Два миллиона триста тысяч пятьдесят тенге 50 тиын» → 2 300 050,50.

Понимает падежи («десяти», «двухсот»), слитное написание и казахские числительные. Если слово незнакомо
или порядок слов невозможен («двести триста»), возвращает None: такую сумму смотрит человек.
"""

from __future__ import annotations

import re
from decimal import Decimal

_FORMS = {
    0: "ноль нуль ноля нуля нөл", 1: "один одна одно одного одной одному одну одним одном бір",
    2: "два две двух двум двумя екі", 3: "три трех трем тремя үш", 4: "четыре четырех четырем четырьмя төрт",
    5: "пять пяти пятью бес", 6: "шесть шести шестью алты", 7: "семь семи семью жеті",
    8: "восемь восьми восьмью восемью сегіз", 9: "девять девяти девятью тоғыз", 10: "десять десяти десятью он",
    20: "двадцать двадцати двадцатью жиырма", 30: "тридцать тридцати тридцатью отыз", 40: "сорок сорока қырық",
    50: "пятьдесят пятидесяти пятьюдесятью елу", 60: "шестьдесят шестидесяти шестьюдесятью алпыс",
    70: "семьдесят семидесяти семьюдесятью жетпіс", 80: "восемьдесят восьмидесяти восьмьюдесятью сексен",
    90: "девяносто девяноста тоқсан", 100: "сто ста", 200: "двести двухсот двумстам двумястами двухстах",
    300: "триста трехсот тремстам тремястами трехстах", 400: "четыреста четырехсот четыремстам четырьмястами четырехстах",
}
_TEENS = "один две три четыр пят шест сем восем девят"
_FORMS |= {n: " ".join(f"{stem}надцат{end}" for end in ("ь", "и", "ью")) for n, stem in enumerate(_TEENS.split(), start=11)}
_FORMS |= {n * 100: f"{one}сот {many}сот {many}стам {inst}юстами {many}стах" for n, one, many, inst in (
    (5, "пять", "пяти", "пять"), (6, "шесть", "шести", "шесть"), (7, "семь", "семи", "семь"),
    (8, "восемь", "восьми", "восьмь"), (9, "девять", "девяти", "девять"))}
WORDS = {word: n for n, words in _FORMS.items() for word in words.split()}
_SCALE = re.compile(r"(?P<k>тысяч\w{0,3}|мың)|(?P<m>миллион\w{0,3}|млн)|(?P<b>миллиард\w{0,3}|млрд)")
_SCALES = {"k": 1000, "m": 10**6, "b": 10**9}
_COUNTED = {"календарных", "рабочих", "банковских", "календарный", "рабочий", "дней", "дня", "день", "месяцев", "месяца",
            "месяц", "месяцы", "процентов", "процента", "процент", "лет", "года", "год", "недель", "недели", "неделя"}
_TENGE = re.compile(r"\b(?:тенге|теңге|тг)\b", re.I)
_TIYN = re.compile(r"(\d{1,2}|[^\W\d_]+(?:\s+[^\W\d_]+)?)\s*тиын", re.I)


def _known(token: str) -> bool:
    return token in WORDS or token == "жүз" or bool(_SCALE.fullmatch(token))


def _pieces(token: str) -> list[str] | None:
    """«двестипятьдесят» → «двести», «пятьдесят»."""
    if _known(token) or len(token) > 60:
        return [token] if _known(token) else None
    for cut in range(len(token) - 2, 2, -1):
        if _known(token[:cut]) and (rest := _pieces(token[cut:])):
            return [token[:cut], *rest]
    return None


def _tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[^\W_]+", text.lower().replace("ё", "е")) if t not in _COUNTED]


def has_numeral(text: str) -> bool:
    return any(_pieces(t) for t in _tokens(text))


def parse_number(text: str) -> int | None:
    """Целое число словами или None."""
    tokens: list[str] = []
    for token in _tokens(text):
        if (pieces := _pieces(token)) is None:
            return None
        tokens += pieces
    if not tokens:
        return None
    total, group, room, scale_before = 0, 0, 1000, 10**12        # room: какое число ещё может идти следом
    for token in tokens:
        if scale := _SCALE.fullmatch(token):
            size = _SCALES[scale.lastgroup]
            if size >= scale_before or (room < 1000 and group == 0):
                return None
            total, group, room, scale_before = total + (group or 1) * size, 0, 1000, size
        elif token == "жүз":                                     # в казахском сотни составные: «екі жүз»
            if group >= 10:
                return None
            group, room = (group or 1) * 100, 100
        else:
            value = WORDS[token]
            if value >= room or (value == 0 and len(tokens) > 1):
                return None
            group += value
            room = 100 if value >= 100 else 10 if value >= 20 or token == "он" else 1
    return total + group


def parse_money(text: str) -> Decimal | None:
    """Сумма словами вместе с тиынами: «… тенге 50 тиын», «… тенге пятьдесят тиын»."""
    unit = _TENGE.search(text)
    head, tail = (text[:unit.start()], text[unit.end():]) if unit else (text, "")
    if not unit and (coins := _TIYN.search(text)):
        head, tail = text[:coins.start()], text[coins.start():]
    whole = parse_number(head)
    coins = _TIYN.search(tail)
    if whole is None or not coins:
        return None if whole is None else Decimal(whole)
    part = int(coins[1]) if coins[1].isdigit() else parse_number(coins[1])
    return None if part is None or part > 99 else whole + Decimal(part) / 100
