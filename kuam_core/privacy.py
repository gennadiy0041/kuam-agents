"""Обезличивание текста перед отправкой во внешнюю языковую модель.

Закон РК «О персональных данных и их защите» требует хранить персональные данные в Казахстане
и ограничивает их передачу за рубеж. Поэтому ядро само заменяет их метками, а после ответа
модели возвращает исходные значения. Замена выполняется внутри ядра, агент её не отключает.

Распознавание по форме записи не идеально: имя без отчества в свободном тексте можно пропустить.
Агент, который знает ФИО из входных файлов, обязан передать их списком names.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_UP = "А-ЯЁӘҒҚҢӨҰҮҺІ"
_LO = "а-яёәғқңөұүһі"
_NAME = rf"[{_UP}][{_LO}]+(?:-[{_UP}][{_LO}]+)?"
# «Основной», «Условной», «Дневной», «Қаулысы», «Денсаулық» — не отчества
_NOT_PATR = "(?!(?:Осн|Усл|Верх|Дух|Церк|Угол|Гр|Кр|Р|Сосл|Люб)овн|(?:Дн|Ежедн|Повседн|Душ|Плач|Дер)евн|(?:Қа|Қар|Да)улы)"
_KK = r"(?:ұлы|улы|қызы|кызы)(?:ның|на|нда|нан|н|мен)?"
_KK_PATR = rf"{_NOT_PATR}[{_UP}][{_LO}]+{_KK}"
_PATR = (rf"(?:{_NOT_PATR}[{_UP}][{_LO}]*(?:(?:ович|евич|ьич)(?:а|у|е|ем)?|(?:овн|евн)(?:а|ы|е|у|ой))"
         rf"|(?:Ильин|Никит|Кузьмин|Лукин|Фомин|Савв)ичн(?:а|ы|е|у|ой)|{_KK_PATR})")
_CAPS = rf"[{_UP}]{{2,}}(?:-[{_UP}]{{2,}})?"
_CAPS_PATR = (rf"(?!ҚАУЛЫ)[{_UP}]{{2,}}(?:(?:ОВИЧ|ЕВИЧ|ЬИЧ)(?:А|У|Е|ЕМ)?|(?:ОВН|ЕВН|ИЧН)[АЫЕУ]"
              r"|(?:ҰЛЫ|УЛЫ|ҚЫЗЫ|КЫЗЫ)(?:НЫҢ|НА|НДА|НАН|Н|МЕН)?)")
_INITIALS = rf"(?:[{_UP}]\.\s?){{1,3}}"
# «Университет имени Ш. Уалиханова», «Қ. Сәтбаев көшесі» — название, а «по имени А. Петров» — человек
_NOT_TITLE = "(?<!(?<!по )[Ии]мени )(?<!им\\. )(?<!им\\.)" + "".join(
    rf"(?<!{word} )" for word in ("ул\\.", "улица", "улице", "улицы", "пр\\.", "проспект", "проспекте"))
_NAMED_AFTER = r"\s+(?:атындағы|көшесі|даңғылы)"
_NOT_TITLE_KK = rf"(?!{_INITIALS}{_NAME}{_NAMED_AFTER})"

PATTERNS: list[tuple[str, re.Pattern]] = [
    ("ПОЧТА", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("СЧЁТ", re.compile(r"\bKZ\d{2}[A-Z0-9 ]{16,22}\b")),
    ("КАРТА", re.compile(r"(?<!\d)[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)")),        # с нуля начинается ORCID
    # первые шесть цифр ИИН — дата рождения: номер заявки 202600001234 на неё не похож
    ("ИИН", re.compile(r"(?<!\d)\d{2}(?:0\d|1[0-2])(?:[0-2]\d|3[01])[ -]?\d{6}(?!\d)")),
    ("ТЕЛЕФОН", re.compile(r"(?<!\d)(?:\+?7|8)[\s(-]*(?:\d{3}[\s)-]*\d{3}|\d{4}[\s)-]*\d{2}|\d{5}[\s)-]*\d)"
                           r"[\s-]*\d{2}[\s-]*\d{2}(?!\d)")),
    ("ТЕЛЕФОН", re.compile(r"(?<![\d-])\(?7\d{2}[\s)-]+\d{3}[\s-]*\d{2}[\s-]*\d{2}(?!\d)")),
    ("ТЕЛЕГРАМ", re.compile(r"(?<![\w@])@[A-Za-z][A-Za-z0-9_]{4,31}\b")),
    ("ТЕЛЕГРАМ", re.compile(r"\b(?:telegram|телеграм\w*|tg|тг|instagram|инстаграм\w*|инста)\W+(?=[\w.]*[\d_])[a-z][\w.]{3,}",
                            re.I)),
    ("ФИО", re.compile(rf"\b{_NOT_TITLE}{_NAME}\s+{_NAME}\s+{_PATR}\b(?!{_NAMED_AFTER})")),
    ("ФИО", re.compile(rf"\b{_NOT_TITLE}{_NAME}\s+{_PATR}\b(?!{_NAMED_AFTER})(?:\s+{_NAME}\b)?")),
    ("ФИО", re.compile(rf"\b(?:{_KK_PATR}\s+{_NAME}|{_CAPS}(?:ҰЛЫ|ҚЫЗЫ)\s+{_CAPS})\b")),      # «Серікұлы Асхат»
    ("ФИО", re.compile(rf"\b{_NAME}\s+{_NAME}(?:\s+{_NAME})?\s+оглы\b")),
    ("ФИО", re.compile(rf"\b(?:{_CAPS}\s+)?{_CAPS}\s+{_CAPS_PATR}\b")),
    # «Проректору А. Б. Иванову»: слева может стоять должность, поэтому фамилию справа тоже закрываем
    ("ФИО", re.compile(rf"\b(?!(?:[Ии]мени|[Уу]лица|[Пп]роспект)\s){_NAME}\s+{_NOT_TITLE_KK}[{_UP}]\.\s?(?:[{_UP}]\.)?"
                       rf"(?:\s?{_NAME}\b)?")),
    ("ФИО", re.compile(rf"\b(?<![{_UP}]\.)(?<![{_UP}]\.\s){_NOT_TITLE}{_NOT_TITLE_KK}{_INITIALS}{_NAME}\b")),
]
_LABEL = re.compile(r"\[[А-ЯЁ]+-\d+\]")


@dataclass
class Masked:
    text: str
    mapping: dict[str, str] = field(default_factory=dict)

    def restore(self, value):
        """Вернуть исходные значения в строку, список или словарь."""
        if isinstance(value, str):
            return _LABEL.sub(lambda m: self.mapping.get(m.group(0), m.group(0)), value)
        if isinstance(value, list):
            return [self.restore(v) for v in value]
        if isinstance(value, dict):
            return {k: self.restore(v) for k, v in value.items()}
        return value

    def counts(self) -> dict[str, int]:
        result: dict[str, int] = {}
        for label in self.mapping:
            kind = label[1:].rsplit("-", 1)[0]
            result[kind] = result.get(kind, 0) + 1
        return result


def mask(text: str, names: list[str] | None = None) -> Masked:
    """Заменить персональные данные метками вида [ФИО-1]."""
    mapping: dict[str, str] = {}
    reverse: dict[tuple[str, str], str] = {}
    counters: dict[str, int] = {}

    def label(kind: str, original: str) -> str:
        key = (kind, original)
        if key not in reverse:
            counters[kind] = counters.get(kind, 0) + 1
            tag = f"[{kind}-{counters[kind]}]"
            reverse[key] = tag
            mapping[tag] = original
        return reverse[key]

    known = sorted({n.strip() for n in (names or []) if n and len(n.strip()) > 2}, key=len, reverse=True)
    if known:
        text = re.sub(rf"(?<!\w)(?:{'|'.join(map(re.escape, known))})(?!\w)", lambda m: label("ФИО", m.group(0)), text)
    for kind, pattern in PATTERNS:
        text = pattern.sub(lambda m, k=kind: label(k, m.group(0)), text)
    return Masked(text, mapping)


def mask_iin(value) -> str:
    """Показ ИИН на экране и в отчётах: видны только последние четыре цифры."""
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) == 12:
        return f"********{digits[-4:]}"
    return "****" if digits else ""
