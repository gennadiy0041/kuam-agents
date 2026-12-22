"""Разбор приказа на русском и казахском: реквизиты, пункты и люди. У каждой строки помним место в документе."""

from __future__ import annotations

import datetime as dt
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from kuam_core.contract import InputError
from kuam_core.docs import Block, read_blocks
from kuam_core.privacy import PATTERNS
from kuam_core.tables import norm, to_date

UP, LOW = "А-ЯЁӘҒҚҢӨҰҮҺІ", "а-яёәғқңөұүһі"
WORD = rf"(?:[{UP}][{LOW}]+|[{UP}]{{3,}})(?:-(?:[{UP}][{LOW}]+|[{UP}]{{2,}}))?"
INITIALS = rf"(?:[{UP}]\.\s?){{1,2}}"
FIO = [pattern for kind, pattern in PATTERNS if kind == "ФИО"]
# «214‑с» с неразрывным дефисом — тот же номер, невидимые знаки переноса не нужны
DASHES = str.maketrans(dict.fromkeys("\u2010\u2011\u2012\u2212", "-") | dict.fromkeys("\u00ad\u200b\ufeff"))
FOLD = str.maketrans("ёәғқңөұүһі", "еагкноуухи")                  # «Үлгібаева» и «Улгибаева» — одна фамилия

COMMAND = re.compile(r"(?<!\w)(?:П\s?Р\s?И\s?К\s?А\s?З\s?Ы\s?В\s?А\s?Ю|Б\s?Ұ\s?Й\s?Ы\s?Р\s?А\s?М\s?Ы\s?Н)(?!\w)\s*:?", re.I)
TITLE = re.compile(r"^\W*(?:п\s?р\s?и\s?к\s?а\s?з|б\s?ұ\s?й\s?р\s?ы\s?қ)(?!\w)", re.I)
HEADING = re.compile(r"^(?:об?\s+\w|.*\bтуралы\W*$)", re.I)
PREAMBLE = re.compile(r"^(?:на\s+основании|в\s+соответствии|во\s+исполнение|в\s+связи|в\s+цел|с\s+цел|согласно|руководству"
                      r"|рассмотрев)|негізінде|сәйкес|мақсатында", re.I)
REFERENCE = re.compile(r"основани|соответств|исполнени|согласно|руководству|негізінде|сәйкес", re.I)
# «№ 123 л/с» и «№ 45 к»: буквы после пробела — часть номера, если за ними конец строки, дата или графа
NUMBER = re.compile(rf"(?:№|\bNo?\b\.?|(?i:номер[іи]?|нөмірі)\s*:)\s*([\w/.-]*\d[\w/.]*(?:[-–][\w/]+|\s?[-–]\s?[{LOW}\d/]{{1,4}}(?!\w))*"
                    rf"(?:\s(?!от\b|г\b|ж\b)[{LOW}]{{1,2}}(?:/[{LOW}]{{1,2}})?(?=\s*(?:$|\||от\b|[«\"“\d]|г\.|ж\.)))?)")
NOT_NUMBER = re.compile(r"лицензи|\bбин\b|\bбсн\b|\bтел\b|телефон|\bиик\b", re.I)
CITY = re.compile(rf"(?:\bг(?:ор)?\.\s?{WORD}|{WORD}\s+қ(?:аласы|\.)|\|)")
DATE = re.compile(rf"(?<![\d.])(\d{{1,2}}[./]\d{{1,2}}[./](?:\d{{4}}|\d{{2}})|\d{{4}}-\d{{2}}-\d{{2}})(?!\d)"
                  rf"|(?<!\d)(\d{{1,2}})[»\"”]?\s+([{LOW}]+)\s+(\d{{4}})(?!\d)"
                  rf"|(?<!\d)(\d{{4}})\s*(?:жылғы|жылдың|жыл|ж\.)\s*[«\"“]?(\d{{1,2}})[»\"”]?\s+([{LOW}]+)", re.I)

LINE = re.compile(r"^(?:(?P<n>\d{1,3}(?:\.\d{1,3})*)(?:\s*[.)]?\s*(?=[^\d\s.)])|[.)]\s+(?=\d))|[-–—•*]\s*)?(?P<text>\S.*)$", re.S)
VERB = re.compile(rf"^(?:[{UP}{LOW}]+(?:ть|ти|ться)(?!\w)|контроль(?!\w))", re.I)
KK_VERB = re.compile(r"с[ыі]н\W*$", re.I)
CIPHER = rf"[A-Z{UP}]{{1,6}}[\s-]?\d{{2}}"                          # начало шифра группы: «ЭКО-24-1» — не отчество
NAME = re.compile(rf"^(?:{WORD}\s+{INITIALS}|{INITIALS}{WORD}"
                  rf"|{WORD}\s+{WORD}\s+(?:(?!{CIPHER}){WORD}(?:\s+(?:оглы|кызы|қызы|ұлы|улы))?|оглы|кызы|қызы|ұлы)(?!\w)"
                  rf"|{WORD}\s+{WORD}(?=\W*$|\s*[,;:(|–—]|\s+(?:гр|студент|\d|{CIPHER})))")
LATIN = re.compile(rf"^(?!{CIPHER})[A-Z][A-Za-z'’-]*\.?(?:\s+(?!{CIPHER})[A-Z][A-Za-z'’-]*\.?){{1,4}}(?![\w-])")
LIKE_NAME = re.compile(rf"^{WORD}(?:\s+{WORD}(?!\w)|\s*[,(–—]|\s+(?:гр|студент|{CIPHER}))")
WHO = re.compile(r"^(?:студент(?:а|у|ку|ка|ке)?|обучающ\w+|магистрант\w*|докторант\w*)\s+", re.I)      # «студента Образцова О. О.»
NOT_NAME = re.compile(r"^(?:факультет|высшая|школа|кафедра|группа|специальность|институт|департамент|список|приложение"
                      r"|образовательная|протокол|договор|служебная|деканам?|директор|начальник|главн|заведующ|қосымша"
                      r"|член\s|заместител|исполняющ|вице|басқарма|студентам\s|срок"
                      r"|тізім|курс|проректор|ректор|секретар|председател)", re.I)
BASIS = re.compile(r"^\W*(?:основани[ея]|негіздеме(?:сі)?|негізі?)\s*[:–—-]\s*(.*)$", re.I | re.S)
SIGNER = re.compile(r"^(?:и\.?\s?о\.?\s*|врио\s+|исполняющ\w+\s+обязанности\s*)?(?:(?:первый|бірінші)\s+)?"
                    r"(?:член\w?\s+правления\s*[-–—]\s*|басқарма\s+мүшесі\s*[-–—]\s*)?(?:(?:вице-?\s?|про)?ректора?|президента?"
                    r"|(?:вице-)?президента?|директора?|(?:заместител[ья]\s+)?председател[ья]\s+правления|басқарма\s+төрағасы\w*"
                    r"|төраға|(?<=обязанности)|(?<=обязанности\s))(?!\w)(?!\s+[а-я]+(?:ть|ти)(?!\w))", re.I)
APPENDIX = re.compile(r"^\W*(?:приложени[ея]|қосымша|.*\bқосымша(?:сы)?\W*$)", re.I)
BY_LIST = re.compile(r"приложени|қосымша|списк|список|тізім", re.I)
ADMIN = re.compile(r"^(?:контроль|возложить|довести|ознакомить|внести|обеспечить|разместить|деканам?|декану|бухгалтер"
                   r"|главному|начальнику|офису|руководител|департаменту|отделу|управлению)|бақылау.*жүктел"
                   r"|таныстыр|қамтамасыз\s+етілсін|енгізілсін", re.I)

GROUP = rf"[A-Z{UP}]{{1,6}}[\s-]?\d{{2,4}}(?:[-–/]\d{{1,3}})?(?:-?[A-Za-z{UP}{LOW}]{{1,2}})?(?![\w-])"
LABELLED = re.compile(rf"(?:(?i:групп\w*|гр\.|топ\w*)\s*[«\"]?({GROUP}))|({GROUP})[»\"]?\s+(?i:топ|тоб)")
BARE = re.compile(rf"(?<![№\w-])(?<!№\s){GROUP}")
COUNT = re.compile(r"(?<![\w/.–-])(\d{1,4})(?:-?(?:ти|х))?\s*(?:\([^)\d]*\)\s*)?(?:студент|обучающ|человек|чел(?!\w)|выпускник"
                   r"|магистрант|докторант|работник|сотрудник|преподавател|слушател|абитуриент|білім\s+алушы|адам(?!\w)"
                   r"|адамға|қызметкер|оқытушы|түлек)|(?:количеств\w*|саны)\s*[:–-]?\s*(\d{1,4})", re.I)

NAME_COLUMN = re.compile(r"\bфио\b|\bф и о\b|\bт а ә\b|\bтаә\b|фамилия|аты жөні|\bтегі\b|студент|обучающ|білім алушы"
                         r"|қызметкер|работник|сотрудник|преподаватель")
NAME_PARTS = (("фамилия", "тегі"), ("имя", "аты"), ("отчество", "әкесінің аты"))
GROUP_COLUMN = re.compile(r"групп|\bтоп|\bтоб")
PROGRAM_COLUMN = re.compile(r"программ|специальност|бағдарлама|мамандық|\bоп\b|\bбб\b")
UNIT_COLUMN = re.compile(r"подразделени|факультет|деканат|кафедра|высшая школа|бөлімше|жоғары мектеб")
PAPER_COLUMN = re.compile(r"заявлени|основани|договор|протокол|өтініш|негіз|шарт|хаттама")
NOTE_COLUMN = re.compile(r"примечани|комментари|ескерту")
SKIP_COLUMN = re.compile(r"количеств|\bсаны\b|число")
APPROVAL = re.compile(r"\bподпись|\bқолы\b|\bвиза\b|согласован")
ACTIONS = (("отчисление", r"отчисл|уволить|(?:оқудан|оқу\s+қатарынан|жұмыстан)\s+(?:шығар|босат)"),
           ("зачисление", r"зачисл|восстанов|принять|қабылда"),
           ("академический отпуск", r"академическ\w+\s+отпуск|академиялық\s+демалыс"),
           ("перевод", r"перевести|переводе?|ауыстыр"),
           ("стипендия или грант", r"стипенди|грант|шәкіртақы"),
           ("направление", r"направ(?:ить|лени)|командир|іссапар|жіберілсін"))
OTHER = "другое"
# «1. Образцова О. О. отчислить с 11.01.2027»: имя впереди, но это самостоятельный пункт, а не строка списка
OWN_VERB = re.compile(r"(?<!\w)(?:(?:от|за)числить|восстановить|перевести|предоставить|назначить|принять|уволить|направить"
                      r"|командировать|допустить|считать|объявить|поощрить|наградить|премировать|присвоить|освободить|снять"
                      r"|продлить|установить|выплатить|оказать|возложить|включить|исключить|выдать)(?!\w)", re.I)
ANNEX = re.compile(r"(?:приложени\w*|қосымша\w*)\s*((?:№\s*)?\d+(?:\s*(?:,|и|және)\s*(?:№\s*)?\d+(?!\d*\s*[а-яё]))*)"
                   r"|(\d+)\s*-?\s*қосымша", re.I)


@dataclass(eq=False)
class Point:
    number: str
    text: str
    place: str
    people: list["Person"] = field(default_factory=list)
    basis: str = ""
    lost: int = 0                                      # строки списка без ФИО: люди там есть, но кто — неизвестно
    unclear: bool = False                              # список из приложения, а какой пункт на него ссылается — непонятно


@dataclass(eq=False)
class Person:
    name: str
    point: Point
    place: str
    number: str = ""
    head: list[str] = field(default_factory=list)      # графы таблицы, кроме номера; общий список на всю таблицу
    cells: list[str] = field(default_factory=list)
    text: str = ""                                     # строка списка или сам пункт, если таблицы нет
    groups: list[str] = field(default_factory=list)
    program: str = ""
    unit: str = ""
    label: str = ""                                    # «Группа ПО-24-1» отдельной строкой над списком
    order: "Order | None" = None

    def __post_init__(self) -> None:
        words = name_words(self.name)
        self.plain, self.stems = [plain(w) for w in words], [stem(w) for w in words]

    @property
    def short(self) -> str:
        return short(self.name)

    @property
    def row(self) -> str:
        row = "; ".join(f"{h}: {c}" for h, c in zip(self.head, self.cells) if c) or self.text
        return f"{self.label.rstrip(': ')}: {row}" if self.label else row


@dataclass(eq=False)
class Order:
    path: Path
    lang: str = "ru"
    org: str = ""
    number: str = ""
    date: dt.date | None = None
    heading: str = ""
    preamble: str = ""
    basis: str = ""
    signer: str = ""
    signer_place: str = ""
    points: list[Point] = field(default_factory=list)
    unread: list[tuple[str, str]] = field(default_factory=list)       # место и причина
    partial: list[str] = field(default_factory=list)                  # неполные имена из этих строк: «Ким, гр. ПО-24-1»
    trouble: dict[str, str] = field(default_factory=dict)             # что именно не так с номером, датой или подписью
    commands: int = 1

    @property
    def people(self) -> list[Person]:
        return [person for point in self.points for person in point.people]

    @property
    def label(self) -> str:
        number = f"№ {self.number}" if self.number else f"«{self.path.stem}»"
        return f"{number} от {self.date:%d.%m.%Y}" if self.date else number

    def action(self, point: Point) -> str:
        return next((name for text in (point.text, self.heading) for name, words in ACTIONS
                     if re.search(words, text, re.I)), OTHER)


# ---------- имена ----------
def plain(word: str) -> str:
    return word.lower().translate(FOLD)


def stem(word: str) -> str:
    """Основа без падежного окончания: «Образцову», «Образцовым» → «образцов». Нужна, чтобы узнать человека в списке."""
    word = plain(word)
    if hit := re.match(r"\w+?(?:улы|кызы)", word):
        return hit.group()
    for _ in range(2):
        cut = re.sub(r"(?:[аеийоуыьэюя]+|ог|ом|ем|ым)$", "", word)
        word = cut if len(cut) > 1 else word
    return word


# окончания после FOLD, русские и казахские: Образцов|ым, Подлинск|ого, Мари|и, Серикбай|дын
CASE = re.compile(r"[аеийоуыэюя]{0,3}|[ое][гм][оу]|[аеиоыя][мх]|[аиыя]ми|[днт][аеиы]н?|[гк][ае]|н|[бмп]ен")


def alike(first: str, second: str) -> bool:
    """Одно ли это слово в разных падежах: «Ким» и «Кима», «Цой» и «Цоя», «Павел» и «Павла». При сомнении — да."""
    a, b = (plain(word).replace("ь", "") for word in (first, second))
    if a == b or min(len(a), len(b)) < 3:
        return a == b
    short_a, short_b = (re.sub(r"(?<=.)[ео](?=[^аеийоуыэюя]$)", "", word) for word in (a, b))        # Павел → Павл|а
    for x, y in ((a, b), (short_a, b), (a, short_b)):
        common = os.path.commonprefix((x, y))
        if len(common) < max(2, min(3, len(x) - 1, len(y) - 1)):
            continue
        for n in (len(common), max(min(3, len(common)), len(common.rstrip("аеийоуыэюя")))):     # Подлинск|ий, Подлинск|им
            if CASE.fullmatch(x[n:]) and CASE.fullmatch(y[n:]):
                return True
    return False


def name_words(name: str) -> list[str]:
    """Фамилия, имя, отчество или инициалы. «Назначить О. О. Образцова» → Образцова, О, О."""
    words = re.findall(r"[^\W\d_]+(?:-[^\W\d_]+)*", name)
    if len(words) > 2 and len(words[1]) == 1 and len(words[-1]) > 1:
        words = words[1:]
    return words[-1:] + words[:-1] if len(words[0]) == 1 else words


def short(name: str) -> str:
    words = name_words(name)
    return " ".join([words[0].capitalize() if words[0].isupper() else words[0], *(f"{w[0]}." for w in words[1:3])])


def same(a: Person, b: Person) -> bool:
    """В таблицах ФИО стоят в именительном падеже и сравниваются целиком, в списках и тексте — по основам."""
    first, second = (a.plain, b.plain) if a.head and b.head else (a.stems, b.stems)
    return len(first) > 1 < len(second) and first[0] == second[0] and all(
        x == y or (min(len(x), len(y)) == 1 and x[0] == y[0]) for x, y in zip(first[1:], second[1:]))


def names_in(text: str) -> list[str]:
    found: list[tuple[int, str]] = []
    for pattern in FIO:
        text = pattern.sub(lambda m: found.append((m.start(), m.group())) or "·" * len(m.group()), text)
    return [name for _, name in sorted(found)]


# ---------- даты, номера, группы ----------
def find_dates(text: str) -> list[tuple[dt.date, int]]:
    found = []
    for m in DATE.finditer(text):
        whole, day, month, year, year_kk, day_kk, month_kk = m.groups()
        date = to_date(whole or f"{day or day_kk} {(month or month_kk).lower()} {year or year_kk}")
        if date:
            found.append((date, m.start()))
    return found


def basis_dates(text: str) -> list[dt.date]:
    """Даты самих документов: «заявление от 12.01.2027». Сроки договора и начала учёбы сюда не попадают."""
    dates = find_dates(text)
    if len(dates) == 1 and re.fullmatch(r"\W*[\d.]+\s*(?:г|года|ж)?\W*", text):                    # в графе только дата
        return [dates[0][0]]
    return [date for date, start in dates
            if re.search(r"\bот\s*[«\"“]?$", text[:start]) or re.match(r"[^№]{0,40}(?:дағы|дегі|тағы|тегі)", text[start:])]


def find_groups(text: str, bare: bool = True) -> list[str]:
    found = [a or b for a, b in LABELLED.findall(text)] or (BARE.findall(text) if bare else [])
    return list(dict.fromkeys(" ".join(g.split()) for g in found))


def stated_counts(text: str) -> list[int]:
    return [int(a or b) for a, b in COUNT.findall(text)]


def annexes(text: str) -> list[str]:
    """Номера приложений: «согласно приложениям № 1 и № 2» → 1, 2."""
    return [n for a, b in ANNEX.findall(text) for n in re.findall(r"\d+", a or b)]


# ---------- приказ ----------
def clean(text: str) -> str:
    return " ".join(text.translate(DASHES).split())


def read_order(path: Path) -> Order:
    blocks = [Block(clean(b.text), b.place, tuple(clean(c) for c in b.cells)) for b in read_blocks(path)]
    starts = [i for i, b in enumerate(blocks) if COMMAND.search(b.text)]
    if not starts:
        raise InputError(f"В файле «{path.name}» нет слова «ПРИКАЗЫВАЮ» или «БҰЙЫРАМЫН». Нужен приказ в формате DOCX, "
                         "а не скан и не готовая выписка.")
    order, first = Order(path, commands=len(starts)), blocks[starts[0]]
    hit = COMMAND.search(first.text)
    order.lang = "kk" if hit.group().upper().startswith("Б") else "ru"
    _read_head(order, [*blocks[:starts[0]], Block(first.text[:hit.start()].strip(), first.place)])
    body = blocks[starts[0] + 1:]
    if rest := first.text[hit.end():].strip():
        body.insert(0, Block(rest, first.place))
    _Body(order).read(body)
    return order


def _read_head(order: Order, blocks: list[Block]) -> None:
    blocks = [b for b in blocks if b.text.strip(" |")]
    start = next((i for i, b in enumerate(blocks) if PREAMBLE.search(b.text)), len(blocks))
    order.preamble = " ".join(b.text for b in blocks[start:])
    title = next((i for i, b in enumerate(blocks[:start]) if TITLE.match(b.text)), 0)
    order.org = " ".join(b.text.replace(" | ", " / ") for b in blocks[:title] if not NUMBER.search(b.text)
                         and not find_dates(b.text) and not NOT_NUMBER.search(b.text))
    numbers: dict[str, bool] = {}                      # номер → стоит ли в той же строке дата
    dates: list[tuple[dt.date, bool]] = []
    for block in blocks[:start]:
        text = re.sub(r"^\W*(?:приказ|бұйрық)\w*\s*", "", block.text, flags=re.I)
        if NOT_NUMBER.search(text):
            continue
        own = NUMBER.search(text), find_dates(text)
        if order.heading and not re.match(r"[№«\"\d]", text) or HEADING.match(text):    # «О внесении изменений в приказ № 5»
            if not CITY.match(text):
                order.heading = f"{order.heading} {text}".strip()
            continue
        if own[0]:
            numbers[re.sub(r"\s*([-–/])\s*", r"\1", own[0][1]).strip(" ._-")] = bool(own[1])
            if title := re.search(r"\sОб?\s+[а-яё].+", text):                   # «ПРИКАЗ № 5 от 11.01.2027 О зачислении»
                order.heading = title.group().strip()
        dates += [(date, bool(own[0])) for date, _ in own[1]]
    order.number = _only(order, "number", list(numbers))
    beside = {d for d, near in dates if near}
    order.date = _only(order, "date", sorted(beside or {d for d, _ in dates}))


def _only(order: Order, key: str, found: list):
    """Номер и дата должны определяться однозначно: из двух разных агент не выбирает."""
    if len(found) > 1:
        order.trouble[key] = "в шапке найдено: " + ", ".join(f"{x:%d.%m.%Y}" if isinstance(x, dt.date) else x for x in found)
    return found[0] if len(found) == 1 else ("" if key == "number" else None)


class _Body:
    """Пункты приказа по порядку. Люди бывают в таблице, в списке под пунктом, в приложении и в самом тексте."""

    def __init__(self, order: Order):
        self.order, self.point = order, None
        self.head: list[str] | None = None
        self.columns: list[int] = []
        self.table = self.skipped = self.label = self.pending = ""
        self.signed = self.appendix = False
        self.annex: Point | None = None                 # пункт, к которому относится текущее приложение
        self.annex_number = ""
        self.bases: list[tuple[Point | None, str]] = []

    def read(self, blocks: list[Block]) -> None:
        for block in blocks:
            if self.pending and not self.order.signer:
                self._signer(f"{self.pending} {block.text}", self.order.signer_place)
                if self.order.signer or SIGNER.match(block.text):      # должность бывает на двух строках
                    continue
                self.pending = ""
            self._row(block) if block.cells else self._paragraph(block)
        order = self.order
        for point in order.points:
            if not point.people and not ADMIN.search(point.text):
                self._inline(point)
        self._share_bases()
        for person in order.people:
            person.order = order

    def _share_bases(self) -> None:
        """Одно основание в конце — общее. Если ниже него есть пункты с людьми, оно относится только к своему пункту."""
        points = self.order.points
        if len(self.bases) == 1:
            point, text = self.bases[0]
            if not point or not any(p.people for p in points[points.index(point) + 1:]):
                self.order.basis = text
                return
        for point, text in self.bases:
            if point:
                point.basis = f"{point.basis} {text}".strip()

    # ---------- таблицы ----------
    def _row(self, block: Block) -> None:
        cells, table = list(block.cells), block.place.partition(",")[0]
        filled = [c for c in cells if c]
        names = [norm(c) for c in cells]
        if table == self.skipped:
            return
        if self.head and len(self.head) == len(cells) and norm(self.head[self.columns[0]]) == names[self.columns[0]]:
            self._second_storey(cells)
        elif table != self.table and (columns := self._name_columns(names)):
            if any(APPROVAL.search(n) for n in names):
                self.skipped = table                                   # лист согласования, а не список людей
            else:
                self.head, self.columns, self.table = cells, columns, table
        elif self.head and len(cells) == len(self.head) and not self._outside(cells):
            self._person_row(cells, filled, block.place)
        elif self._paragraph(Block(" ".join(filled), block.place), table=True) is False and not self.signed:
            self.order.unread.append((table, "таблица без графы с ФИО"))
            self.skipped = table

    @staticmethod
    def _name_columns(names: list[str]) -> list[int]:
        if any(re.search(r"\d", n) for n in names):                       # строка с данными: «преподаватель» бывает и должностью
            return []
        parts = [i for words in NAME_PARTS for i, name in enumerate(names) if name in words]
        if len(parts) > 1:
            return parts
        found = [i for i, n in enumerate(names) if NAME_COLUMN.search(n) and len(n) < 60 and not GROUP_COLUMN.search(n)
                 and not SKIP_COLUMN.search(n)]
        return found[:1] if sum(bool(n) for n in names) > 1 or names[:1] in (["фио"], ["ф и о"], ["аты жөні"]) else []

    def _second_storey(self, cells: list[str]) -> None:
        """«Группа» над «из» и «в». Шапка, повторённая на новой странице, ничего не меняет."""
        left = ""
        for i, (top, low) in enumerate(zip(list(self.head), cells)):
            left = top or left
            self.head[i] = top if low in ("", top) else f"{left}: {low}".strip(": ")

    @staticmethod
    def _outside(cells: list[str]) -> bool:
        text = " ".join(c for c in cells if c)
        return bool(SIGNER.match(text) or BASIS.match(text))

    def _person_row(self, cells: list[str], filled: list[str], place: str) -> None:
        name = " ".join(cells[i] for i in self.columns if cells[i])
        if all(c.isdigit() for c in filled) and name:                                      # строка «1 | 2 | 3» под шапкой
            return
        if norm(filled[0]).split()[0:1] in (["итого"], ["всего"], ["барлығы"]):
            return
        if len(filled) == 1 and not filled[0].isdigit() and (not name or NOT_NAME.match(name) or BARE.search(name)):
            self.label = filled[0]                                                         # «Группа ПО-24-1» на всю ширину
            return
        point = self._target()
        if len(name_words(name) if re.search(r"[^\W\d_]", name) else []) < 2:
            point.lost += 1
            self.order.unread.append((place, "в графе с ФИО неполное имя" if name else "графа с ФИО пустая"))
            self.order.partial.append(name)
            return
        titles = [norm(h) for h in self.head]
        skip = {i for i, t in enumerate(titles) if t in ("№", "п п", "р с", "№ п п", "№ р с")}

        def values(pattern: re.Pattern) -> list[str]:
            return [cells[i] for i, t in enumerate(titles) if cells[i] and pattern.search(t)]

        groups = [g for v in values(GROUP_COLUMN) for g in (find_groups(v) or [v])]
        if not any(GROUP_COLUMN.search(t) for t in titles):
            groups = find_groups(self.label) or find_groups(point.text, bare=False)
        elif not groups:                                       # «Группа ПО-24-1» над строками, а своя графа пустая
            groups = find_groups(self.label)
        label = self.label if groups and groups == find_groups(self.label) else ""
        number = next((cells[i] for i in sorted(skip) if cells[i]), "").rstrip(".")
        head = [h for i, h in enumerate(self.head) if i not in skip]
        point.people.append(Person(name, point, place, number, head, [c for i, c in enumerate(cells) if i not in skip], "",
                                   list(dict.fromkeys(groups)), *(next(iter(values(p)), "") for p in
                                                                  (PROGRAM_COLUMN, UNIT_COLUMN)), label))

    # ---------- абзацы ----------
    def _paragraph(self, block: Block, table: bool = False) -> bool:
        """False — строка не относится ни к пункту, ни к подписи, ни к основанию."""
        text = block.text
        if self.signed:
            if APPENDIX.match(text):
                self.appendix, self.head, self.label, self.annex = True, None, "", None
                self.annex_number = next(iter(annexes(text)), "")
                return True
            if not self.appendix:
                return True
        elif basis := BASIS.match(text):
            self.bases.append((self.point, basis[1].strip()))
            return True
        elif SIGNER.match(text) and not LINE.match(text)["n"]:
            self._signer(text, block.place)
            return True
        line = LINE.match(text)
        rest = line["text"].strip()
        listing = self.appendix or bool(self.point and (self.point.text.endswith(":") or any(
            p.text != self.point.text for p in self.point.people)))
        maybe = listing or bool(self.point and not self.point.people and not self.point.text.endswith((".", ";")))
        groups = find_groups(rest)
        latin = maybe and (groups or text != rest and (self.appendix or not ADMIN.search(self.point.text)))
        person = not table and not VERB.match(rest) and not NOT_NAME.match(rest) and (
            NAME.match(WHO.sub("", rest)) or latin and LATIN.match(rest))
        # «2. Образцова О. О. отчислить» после списка пункта 1 — это уже следующий пункт
        following = self.point and self.point.number.isdigit() and re.match(rf"{int(self.point.number) + 1}\s*\.(?!\d)", text)
        if person and not self.appendix and (not listing or following) and (OWN_VERB.search(rest) or KK_VERB.search(rest)):
            self.point = Point(line["n"] or str(len(self.order.points) + 1), rest, block.place)
            self.order.points.append(self.point)
            self.head, self.label = None, ""
            self.point.people.append(Person(person.group().strip(), self.point, block.place, text=rest, groups=groups))
        elif person:
            point = self._target()
            label = "" if groups else self.label
            groups = groups or find_groups(label) or find_groups(point.text, bare=False)
            name = person.group().strip()
            point.people.append(Person(name, point, block.place, line["n"] or "", text=rest, groups=groups, label=label))
        elif maybe and not table and text != rest and self._lost_row(rest, listing):
            self._target().lost += 1
            self.order.unread.append((block.place, "строка списка, в которой не распознано ФИО"))
            self.order.partial += [hit.group() for hit in [LIKE_NAME.match(rest)] if hit]
        elif self.appendix or table:
            self.label = rest if BARE.search(rest) else self.label
            return False
        elif self.bases and not self.bases[-1][1]:                                 # «Основание:» и список под ним
            self.bases[-1] = (self.bases[-1][0], rest)
        elif line["n"] or VERB.match(rest) or KK_VERB.search(rest) or ADMIN.search(rest):
            counted = str(len(self.order.points) + 1)                              # нумерацию Word в тексте не видно
            self.point = Point(line["n"] or counted, rest, block.place)
            self.order.points.append(self.point)
            self.head, self.label = None, ""
        elif len(rest) < 60 and BARE.search(rest):
            self.label = rest
        elif self.point and not self.point.people:
            self.point.text += f" {rest}"
        else:
            self.order.unread.append((block.place, "строка вне пунктов приказа"))
        return True

    @staticmethod
    def _lost_row(rest: str, listing: bool) -> bool:
        """Строка похожа на человека из списка, но ФИО в ней не читается: «4) Образцов, гр. ПО-24-1»."""
        return not (VERB.match(rest) or KK_VERB.search(rest) or ADMIN.search(rest) or OWN_VERB.search(rest)
                    or NOT_NAME.match(rest)) and bool(LIKE_NAME.match(rest) or listing and BARE.search(rest))

    def _annexed(self) -> Point:
        """Пункт, который ссылается на это приложение. Если таких несколько или ни одного, агент не выбирает."""
        points = self.order.points
        found = [p for p in points if BY_LIST.search(p.text)]
        if found and self.annex_number:
            found = ([p for p in found if self.annex_number in annexes(p.text)]
                     or [p for p in found if not annexes(p.text)])
        elif not found:
            found = [p for p in points if not p.people and not ADMIN.search(p.text)]
        if len(found) != 1:
            found = [Point("", "", "", unclear=True)]
            points += found
        return found[0]

    def _target(self) -> Point:
        """Пункт, к которому относится список."""
        points = self.order.points
        if self.appendix:
            self.annex = self.annex or self._annexed()
            return self.annex
        if not self.point:                                       # «1. Образцова О. О. зачислить…»: пункт и есть строка
            self.point = Point("", "", "")
            points.append(self.point)
        return self.point

    def _signer(self, text: str, place: str) -> None:
        text = " ".join(re.sub(r"[_|]+|\(подпись\)|\(қолы\)", " ", text, flags=re.I).split())
        self.signed, self.order.signer_place = True, place
        if len(text) < 160 and re.search(rf"{INITIALS}\s?{WORD}|{WORD}\s+{INITIALS}|(?:{WORD}\s+){{2}}{WORD}", text):
            self.order.signer = text
        else:
            self.pending = text
            self.order.trouble["sign"] = "должность есть, фамилии подписавшего рядом нет"

    def _inline(self, point: Point) -> None:
        for name in names_in(point.text):
            point.people.append(Person(name, point, point.place, text=point.text, groups=find_groups(point.text)))
