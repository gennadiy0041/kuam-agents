"""Договор из файла: строки с местом и пунктом, вид, стороны, таблицы. Выводов здесь нет, они в rules.py."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path

from kuam_core.docs import Block, read_blocks
from kuam_core.privacy import mask_iin
from kuam_core.tables import to_date

FREE, SUPPLY, WORKS, LEASE, SERVICES = "безвозмездный", "поставка", "подряд", "аренда", "услуги"
TEACHING = "обучение"                                          # студент акт оказанных услуг не подписывает
ADDENDUM = "дополнительное соглашение"
_KINDS = {ADDENDUM: r"дополнительн\w+\s+соглашени|қосымша келісім",
          FREE: r"безвозмезд|сотрудничеств|практик|меморандум|ынтымақтастық",
          TEACHING: r"образовательн\w+\s+услуг|\bобучени|білім беру",
          SUPPLY: r"постав|купл|закуп\w*\s+(?:товар|№)|жеткізу|сатып алу",
          WORKS: r"подряд|закуп\w*\s+работ|выполнени\w+\s+(?:\w+\s+){0,3}?работ|мердігер",
          LEASE: r"аренд|имущественн\w+\s+най|жалға|жалдау", SERVICES: r"услуг|обслуживан|қызмет"}
_CLAUSE = re.compile(r"(?:п\.\s*)?(\d{1,2}(?:\.\d{1,3})+\.?|\d{1,2}[.)])\s+")
_TITLE = re.compile(r"\b(?:договор|контракт|соглашени|меморандум|шарт)", re.I)
_PREAMBLE = re.compile(r"именуе|в лице\b|бұдан әрі|заключили", re.I)
_REQUISITES = re.compile(r"(?:статья|раздел|глава)?[\s\dIVX.)]*(?:(?:юридические|банковские|почтовые)\s+)?(?:адреса|реквизиты|подписи)\b"
                         r"|[\d.)\s]*тараптардың.{0,40}(?:деректемелер|мекенжай)", re.I)
_PLACE = re.compile(r"[\d.)\s]*(?:юридическ\w+\s+адрес|место\s?нахождени\w+)\b", re.I)
_BANK_LINE = re.compile(r"\b(?:бин|бсн|иик|жск)\b", re.I)
_APPENDIX = re.compile(r"(?:приложение|спецификация|смета|қосымша)\b|\d+\s*-?\s*қосымша", re.I)
_CITY = re.compile(r"(?:г\.|[\w-]+\s+қ\.).*(?:\d{4}|_)\s*(?:г\.?|год[а]?|ж\.?|жыл[ғы]*)?$", re.I)     # строка с городом и датой
_ABBREVIATION = re.compile(r"(?:^|[\s(«])(?:им|ст|п|пп|ул|д|т|стр|г|[А-ЯЁӘІҢҒҮҰҚӨҺ])\.$")
_YEAR_END = re.compile(r"\d{4}\s*г\.$")

_MONTH = r"(?:январ|феврал|март|апрел|ма[яй]|июн|июл|август|сентябр|октябр|ноябр|декабр)[а-я]*"
_DATE = rf"\d{{1,2}}\.\d{{1,2}}\.(?:\d{{4}}|\d\d(?=\s*г))|\d{{4}}-\d\d-\d\d|[«\"“„]?\s?\d{{1,2}}\s?[»\"”“]?\s+{_MONTH}(?:\s+\d{{4}})?"
DATE = re.compile(rf"(?<![\d.]){_DATE}(?![\d.]\d)", re.I)
UNTIL = re.compile(rf"\b(?:до|по|не позднее|к)\s+(?P<end>{_DATE})", re.I)
RANGE = re.compile(rf"\b[сc]\s+(?P<start>{_DATE})\s*(?:г(?:ода|\.)?)?,?\s*(?:по|до)\s+(?P<end>{_DATE})", re.I)

_FORMS = {"тоо": "товарищество с ограниченной ответственностью", "ао": "акционерное общество",
          "нао": "некоммерческое акционерное общество", "ип": "индивидуальный предприниматель",
          "чу": "частное учреждение", "оо": "общественное объединение", "оф": "общественный фонд",
          "учреждение": "учреждение", "кх": "крестьянское хозяйство", "кфх": "крестьянское хозяйство", "ассоциация": "ассоциация",
          **{x: x for x in ("ргп", "ркгп", "ргкп", "гкп", "гккп", "кгп", "кгкп", "ргу", "кгу", "гу", "аоо")}}
_FORM = "|".join(sorted({*_FORMS, *_FORMS.values()}, key=len, reverse=True))
_PARTY = re.compile(rf"\b(?P<form>{_FORM})(?:\s+на\s+ПХВ|\s+образования)?\s*[«\"“„](?P<name>[^»\"”]{{2,150}})[»\"”]", re.I)
_PERSON = re.compile(r"\b(?P<form>ИП|Индивидуальный предприниматель)\s+(?P<name>[А-ЯЁӘІҢҒҮҰҚӨҺ][\w.-]+"
                     r"(?:\s+[А-ЯЁӘІҢҒҮҰҚӨҺ][\w.-]*){0,2})")


def squeeze(text: str) -> str:
    return " ".join(text.split())


@dataclass(frozen=True)
class Line:
    text: str
    place: str
    clause: str = ""

    @property
    def where(self) -> str:
        return f"п. {self.clause} ({self.place})" if self.clause else self.place

    @property
    def short(self) -> str:
        return f"п. {self.clause}" if self.clause else self.place

    def quote(self, at: int = 0, size: int = 170) -> str:
        """Цитата вокруг нужного места. ИИН и БИН в ней закрыты."""
        start = max(0, min(at - size // 3, len(self.text) - size))
        part = self.text[start:start + size]
        part = re.sub(r"(?<!\d)\d{12}(?!\d)", lambda m: mask_iin(m[0]), part)
        part = re.sub(r"(?<=\d) (?=\d{3}(?!\d))", "\u00a0", part)                  # «3 600 000» не рвётся на строки
        return f"«{'…' if start else ''}{part.strip().rstrip('.;')}{'…' if start + size < len(self.text) else ''}»"


@dataclass(frozen=True)
class Party:
    form: str
    name: str
    shown: str
    line: Line


@dataclass
class Contract:
    file: str
    lines: list[Line]
    tables: dict[str, list[tuple[str, tuple[str, ...]]]]       # «таблица 2» → [(место, графы)]
    word: bool                                                  # DOCX: только в нём видны графы таблиц
    label: str = ""
    kind: str = ""
    is_contract: bool = True
    kazakh_only: bool = False
    head: int = 0                                               # номер строки, с которой начинается преамбула
    tail: int = 0                                               # начало реквизитов
    appendix: int = 0                                           # начало приложений
    signed: dt.date | None = None
    parties: list[Party] = field(default_factory=list)
    written: list[Party] = field(default_factory=list)          # стороны в реквизитах

    def sentences(self):
        """Предложения между шапкой и реквизитами и в приложениях."""
        for line in (*self.lines[self.head:self.tail], *self.lines[self.appendix:]):
            for text in sentences(line.text):
                yield line, text


def sentences(text: str) -> list[str]:
    result: list[str] = []
    for part in re.split(r"(?<=[.;!?])\s+(?=[«\"(]?[А-ЯЁA-ZӘІҢҒҮҰҚӨҺ])", text):
        glue = result and _ABBREVIATION.search(result[-1]) and not _YEAR_END.search(result[-1])
        if glue:
            result[-1] += " " + part
        else:
            result.append(part)
    return result


def day(text: str) -> dt.date | None:
    return to_date(squeeze(re.sub(r"[«»\"“”„]", " ", text)))


def date_range(hit: re.Match) -> tuple[dt.date | None, dt.date | None]:
    """«с 1 февраля по 30 июня 2027 года»: год начала берём из окончания, ошибкой порядок таких дат не считаем."""
    start, end = day(hit["start"]), day(hit["end"])
    if start is None and end and not re.search(r"\d{4}", hit["start"]):
        start = day(f"{hit['start']} {end.year}")
        if start and start > end:
            start = day(f"{hit['start']} {end.year - 1}")
    return start, end


def read_contract(path: Path) -> Contract:
    word, blocks = path.suffix.lower() == ".docx", read_blocks(path)
    lines, tables = [], {}
    for block in blocks if word else _join(blocks):
        if block.cells:
            tables.setdefault(block.place.partition(",")[0], []).append((block.place, block.cells))
        for cell in dict.fromkeys(block.cells or (block.text,)):
            for text in filter(None, map(squeeze, cell.splitlines())):
                hit = _CLAUSE.match(text)
                lines.append(Line(text, block.place, hit[1].rstrip(".)") if hit else ""))
    contract = Contract(path.name, lines, tables, word)
    _parts(contract)
    _title(contract)
    contract.parties = _names(_preamble(contract))
    contract.written = _names(lines[contract.tail:contract.appendix])
    letters = re.findall(r"[а-яёәіңғүұқөһ]", " ".join(x.text for x in lines).lower())
    share = sum(x in "әіңғүұқөһ" for x in letters) / max(len(letters), 1)
    contract.kazakh_only = share > 0.05 and not any(re.search(r"\bдоговор", x.text, re.I) for x in lines)
    return contract


def _join(blocks: list[Block]) -> list[Block]:
    """В PDF и TXT абзац разрезан на строки. Склеиваем длинную строку без точки в конце с её продолжением.

    Первую строку не трогаем: это название договора."""
    result: list[Block] = []
    last = 0
    for block in blocks:
        if len(result) > 1 and last >= 50 and not re.search(r"[.;:]$", result[-1].text) and not _CLAUSE.match(block.text) \
                and not _CITY.match(result[-1].text):
            result[-1] = Block(f"{result[-1].text} {block.text}", result[-1].place)
        else:
            result.append(block)
        last = len(block.text)
    return result


def _parts(c: Contract) -> None:
    c.head = next((i for i, x in enumerate(c.lines) if _PREAMBLE.search(x.text)),
                  next((i for i, x in enumerate(c.lines) if x.clause), 0))
    after = range(c.head + 1, len(c.lines))
    found = [i for i in after if _REQUISITES.match(c.lines[i].text)] or \
            [i for i in after if _BANK_LINE.match(c.lines[i].text)][:1] or [i for i in after if _PLACE.match(c.lines[i].text)][-1:]
    # подписи бывают и под приложением: настоящий раздел тот, где дальше идут БИН или названия сторон
    real = [i for i in found if any(_BANK_LINE.search(x.text) or _PARTY.search(x.text) for x in c.lines[i:i + 15])]
    named = [i for i in real if "реквизит" in c.lines[i].text.lower()]              # «1.3. Адреса оказания услуг» — ещё не раздел
    c.tail = (named[:1] or real[:1] or found[-1:] or [len(c.lines)])[0]
    if found and c.tail > 0 and _REQUISITES.match(c.lines[c.tail - 1].text):
        c.tail -= 1
    c.appendix = next((i for i in range(c.tail + 1, len(c.lines)) if _APPENDIX.match(c.lines[i].text)), len(c.lines))


def _title(c: Contract) -> None:
    top = c.lines[:c.head + 1]
    index = next((i for i, x in enumerate(top) if _TITLE.search(x.text)), None)
    c.is_contract = index is not None
    title = "" if index is None else top[index].text
    if index is not None and len(title) < 12 and index + 1 < c.head:              # «ДОГОВОР» отдельной строкой
        title = f"{title} {top[index + 1].text}"
    name, sign, number = title.split(", именуе")[0].partition("№")
    title = (name.lower() if name.isupper() else name) + sign + number
    filled = title and len(title) <= 110 and not re.search(r"_{2,}|\[|…", title)
    c.label = title[:1].upper() + title[1:] if filled else Path(c.file).stem
    subject = next((x.text for x in c.lines if "обязу" in x.text.lower()), "")
    below = "" if index is None else " ".join(x.text for x in top[index + 1:-1] if len(x.text) < 150)  # «на оказание услуг»
    for text in (title, below, subject):
        hits = [(m.start(), kind) for kind, sign in _KINDS.items() if (m := re.search(sign, text, re.I))]
        if hits:
            c.kind = min(hits)[1]
            break
    c.signed = next((d for x in top[:-1] for m in DATE.finditer(x.text) if (d := day(m[0]))), None)


def _preamble(c: Contract) -> list[Line]:
    body = c.lines[c.head:c.tail]
    stop = next((i for i, x in enumerate(body) if i and (x.clause or re.match(r"предмет", x.text, re.I))), 4)
    return body[:stop] if body and _PREAMBLE.search(body[0].text) else []


_LATIN = str.maketrans("aceopxykmhtb", "асеорхукмнтв")


def _plain_name(text: str) -> str:
    """Без кавычек и регистра. Латинские «C» и «O» внутри русского слова на глаз не видны, «им.» и «имени» — одно и то же."""
    text = squeeze(re.sub("[«»\"“”„]", "", text)).lower().replace("ё", "е")
    text = re.sub(r"\S*[а-я]\S*", lambda m: m[0].translate(_LATIN), text)
    text = re.sub(r"\bим\.\s*|\bимени\s+", "им. ", text)
    return re.sub(r"\s*[-–—]\s*", "-", re.sub(r"\.\s*(?=\w)", ". ", text))


def _names(lines: list[Line]) -> list[Party]:
    found = {}
    for line in lines:
        for hit in sorted((*_PARTY.finditer(line.text), *_PERSON.finditer(line.text)), key=lambda m: m.start()):
            form = hit["form"].lower()
            name = _plain_name(hit["name"])
            shown = squeeze(hit[0])
            found.setdefault((form, name), Party(_FORMS.get(form, form), name.rstrip("."), shown, line))
    return list(found.values())
