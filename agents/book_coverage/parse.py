"""Разбор библиографических записей и раздела литературы силлабуса. Чистые функции без файлов и сети."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field, replace
from functools import lru_cache

ARTICLE = "статья из журнала или сборника"
LAW = "нормативный акт"
SITE = "ссылка на сайт"
NOT_BOOKS = (ARTICLE, LAW, SITE)
UP = "A-ZА-ЯЁӘҒҚҢӨҰҮҺІ"
MAIN, EXTRA = "основная", "дополнительная"

_CYRILLIC = re.compile("[А-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі]")
_TO_CYRILLIC = str.maketrans("ABCEHKMOPTXYaceopxyi", "АВСЕНКМОРТХУасеорхуі")
_TO_LATIN = str.maketrans("АВСЕНКМОРТХУ", "ABCEHKMOPTXY")
_KAZAKH = str.maketrans("ёәғқңөұүһі", "еагкноуухи")


@lru_cache(maxsize=100_000)
def fold(text) -> str:
    """Текст для сравнения. Казахские буквы сведены к русским: в каталогах их часто нет."""
    text = unicodedata.normalize("NFC", str(text or "")).replace("\u00ad", "")
    text = re.sub(r"\w+", lambda m: m[0].translate(_TO_CYRILLIC) if _CYRILLIC.search(m[0]) else m[0], text)
    return " ".join(re.findall(r"[\w+#]+", text.lower().translate(_KAZAKH)))


@lru_cache(maxsize=10_000)
def code_key(text) -> str:
    """«ВМ 1201» русскими буквами и «BM1201» латинскими — один код."""
    return re.sub(r"[\W_]", "", str(text or "").upper().translate(_TO_LATIN))


@lru_cache(maxsize=10_000)
def program_key(text) -> str:
    found = re.search(r"\d[BMD]\d{5}", code_key(text))
    return found[0] if found else fold(text)


# ---------- авторы ----------

@dataclass(frozen=True)
class Author:
    surname: str
    initials: str
    written: str = field(default="", compare=False)      # фамилия как в тексте: нужна для обезличивания


_SURNAME = rf"[{UP}][\w'’]+(?:-[{UP}][\w'’]+)?"
_INITIAL = rf"(?![ЧТ]\.\s*[\dIVX]+\b)[{UP}]\."              # «Ч. 1» и «Т. 2» — это том, а не инициалы
_INITIALS = rf"{_INITIAL}(?:\s*-?{_INITIAL}){{0,2}}"
_PATRONYMIC = rf"[{UP}]\w*(?:вич|вна|ична|ұлы|улы|қызы|кызы)"
_ONE = rf"(?:{_SURNAME},?\s+{_INITIALS}|{_INITIALS}\s*{_SURNAME}|{_SURNAME},?\s+{_SURNAME}\s+{_PATRONYMIC}\b)"
_AUTHOR = re.compile(rf"(?P<s1>{_SURNAME}),?\s+(?P<i1>{_INITIALS})|(?P<i2>{_INITIALS})\s*(?P<s2>{_SURNAME})"
                     rf"|(?P<s3>{_SURNAME}),?\s+(?P<i3>{_SURNAME}\s+{_PATRONYMIC})\b")
_LEAD = re.compile(rf"(?:[Пп]од\s+(?:общ\w*\.?\s+)?ред\w*\.?\s+)?(?:{_ONE}[\s,;&]*(?:(?:и|және|and)\s+(?=[{UP}]))?)+"
                   r"(?:(?:и\s+др(?:угие)?|(?:және\s+)?т\.\s*б|et\s+al)\b\.?)?"
                   r"(?:\s*\((?:ред|сост|құраст|eds?)\.?\))?[\s.,:]*")
_EDITOR = re.compile(r"\b(?:под|ред|редакци\w+|сост\w*|құраст\w*)\b", re.I)


def named(text: str) -> list[Author]:
    """Авторы, записанные узнаваемо: «Фамилия И.О.», «И.О. Фамилия» или полностью с отчеством."""
    found = []
    for m in _AUTHOR.finditer(text):
        surname = m["s1"] or m["s2"] or m["s3"]
        initials = m["i1"] or m["i2"] or "".join(word[0] for word in m["i3"].split())
        found.append(Author(fold(surname), fold(initials).replace(" ", ""), surname))
    return found


def parse_authors(text) -> tuple[Author, ...]:
    """Поле «Автор» каталога: кроме обычной записи понимает «Фамилия Имя» и инициалы без точек."""
    text = str(text or "")
    found = named(text)
    if not found:
        for words in (part.split() for part in re.split(r"[;,]", text)):
            if words and fold(words[0]):
                rest = (w if w.isupper() and len(w) <= 3 else w[:1] for w in words[1:3])
                found.append(Author(fold(words[0]), fold("".join(rest)), words[0]))
    return tuple({a.surname + a.initials: a for a in found}.values())


# ---------- запись о книге ----------

@dataclass(frozen=True)
class Book:
    title: str                                           # приведённое название без слов «учебник», «2-е изд.»
    authors: tuple[Author, ...] = ()
    year: int | None = None
    kind: str = ""
    volume: str = ""
    isbns: frozenset[str] = frozenset()
    language: str = ""                                   # если он виден по самой записи

    def key(self) -> tuple:
        return self.title, self.volume, self.year, tuple(a.surname for a in self.authors[:1])


_KINDS = (("учебно-методическое пособие", r"\bучеб(?:но)? метод\w* пос(?:обие)?\b|\bоку адистемелик\w* курал\w*\b"),
          ("учебное пособие", r"\bуч(?:еб|ебное)? пос(?:обие)?\b|\bоку куралы\b"),
          ("учебник", r"\bучебник\b|\bокулык\b|\btextbook\b"))
_KAZAKH_TEXT = re.compile(r"[әғқңөұүһі]|\bоку(?:лык| куралы)\b", re.I)
_KAZAKH_PAGES = re.compile(r"\d\s*б(?:ет)?\b")
_RUSSIAN_TEXT = re.compile(r"\b(?:учебн\w*|учеб|пособие|задач\w*|лекций|и|в|на|по|для|об?)\b", re.I)
_NOISE = re.compile(r"\bдля (?:студентов )?(?:вузов|высших учебных заведений)\b|\b\d+ (?:ши |шы )?басылым\w*\b"
                    r"|\b(?:\d+ (?:е )?изд\w*|изд\w* \d+(?: е)?\b)(?: (?:испр|перераб|доп|стер)\w*| и\b)*"
                    r"|\b\d+(?:st|nd|rd|th) ed(?:ition)?\b")
_VOLUME = re.compile(r"\b(?:ч|часть|т|том|кн|книга|vol|volume|part) (\d{1,2}|[ivx]{1,4})\b"
                     r"|\b(\d{1,2}) (?:болим|т|том|китап|часть)\b")
_SET = re.compile(r"\bв \d{1,2} (?:т|томах|ч|частях|кн|книгах)\b"
                  r"|\b(?:\d{1,2}|еки|уш|торт|бес|алты|жети|сегиз|тогыз|он) томдык\w*")
_ROMAN = dict(zip("i ii iii iv v vi vii viii ix x".split(), map(str, range(1, 11))))

_NUMBER = re.compile(rf"^\s*(?:\d{{1,3}}[.)]\s*|\d{{1,3}}\s+(?=[{UP}])|[•·▪*–—-]\s+)")
_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)
_VISITED = re.compile(r"\(?\s*дата обращения[^)]*\)?", re.I)
_ISBN = re.compile(r"ISBN(?:-1[03])?[\s:№]*([\dXxХх][\dXxХх\s–—-]+)", re.I)
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d|\s*(?:с|б|p)\b)")
_DASH = rf"\.\s*[–—-]\s|(?<=\w\w)\.[–—-](?=[{UP}])"          # «учебник.-Алматы» пишут и без пробелов
_EDITED = r"[.,]\s+(?=[Пп]од\s+(?:общ\w*\.?\s+)?ред)"               # «Экономика. Под ред. А. Б. Примерова»
_SLASH = rf"\s*/(?!/)(?:(?<=\s/)|(?=\s|[{UP}]\.))"         # «/ А. Б. Примеров», «учебник /А.Б.Примеров»
_BREAK = re.compile(rf"{_SLASH}|//|\s=\s|{_EDITED}|{_DASH}|\s[–—-]\s(?=\d+-?е\b)"
                    rf"|(?:[.,]|\s[–—-])\s+(?=(?P<city>[{UP}][\w-]*(?: [{UP}][\w-]*)?)(?:\s*қ)?\.?"
                    r"(?:\s*[:;,]|[\s–—-]+(?:19|20)\d\d\b))"
                    # год издания — последний: «История края, 1991 год. – Алматы, 2015» здесь не обрезается
                    r"|[.,(]\s*(?=(?P<year>(?:19|20)\d\d)\b(?!\s*[–—-]\s*\d|.*(?<!\d)(?:19|20)\d\d(?!\d)))")
_PAGES = re.compile(r"\d\s*(?:с|б|p|стр|бет)\b\.?")
_COMPLETE = re.compile(r"(?:\d\s*(?:с|б|p)|(?:19|20)\d\d)\.?$")
_LAW = re.compile(r"(?:\w+ )?кодекс\b|(?:закон|конституция|приказ|постановление|указ)\b"
                  r"|(?:кр|казакстан республикасы)\w* .*(?:зан|кодекс|конституция|буйрык)"
                  r"|.*\b(?:приказ|постановлени|закон)\w* .*\bот \d")


def find_isbns(text) -> frozenset[str]:
    """ISBN с верной контрольной цифрой, приведённые к 13 знакам."""
    found = set()
    text = re.sub(r"\s[–—-]\s", ";", str(text or ""))        # «ISBN … – 320 с.»: число страниц не часть номера
    for run in re.findall(r"(?<!\d)\d[\d\s–—-]{7,16}[\dXxХх](?!\d)", text):
        digits = re.sub(r"[^\dX]", "", run.upper().replace("Х", "X"))
        if len(digits) == 10 and sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(digits)) % 11 == 0:
            digits = "978" + digits[:9]
            digits += str(-sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(digits)) % 10)
        if len(digits) == 13 and digits.isdigit() \
                and sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(digits)) % 10 == 0:
            found.add(digits)
    return frozenset(found)


def find_year(text, last: int) -> int | None:
    """Последний подходящий год: в названии тоже бывают годы, а год издания стоит после них."""
    years = [int(y) for y in _YEAR.findall(str(text or "")) if int(y) <= last]
    return years[-1] if years else None


def strip_number(text: str) -> str:
    return _NUMBER.sub("", " ".join(text.split()), count=1)


def parse_record(text: str, last_year: int, words: dict[str, str], printed: int | None = None) -> tuple[Book, str]:
    """Разобрать запись. Вторым значением возвращается причина, если это не похоже на книгу.

    printed — год издания из отдельной колонки каталога: любой другой год в тексте принадлежит названию.
    """
    body = " ".join(re.sub(r"\[[^\]]*\]", " ", strip_number(text)).split())
    isbns = find_isbns(" ".join(_ISBN.findall(body)))
    clean = _ISBN.sub(" ", _VISITED.sub(" ", _URL.sub(" ", body)))
    lead = _LEAD.match(clean)
    rest = re.sub(r"^\(\s*(?:19|20)\d\d\w?\s*\)[\s.,]*", "", clean[lead.end():] if lead else clean)
    # После точки название может продолжаться, поэтому обрезаем его только перед известным городом издания
    cut = next((m for m in _BREAK.finditer(rest) if (not m["city"] or words.get(fold(m["city"])) == "город")
                and (not m["year"] or printed in (None, int(m["year"])))), None)
    title, tail = (rest[:cut.start()], rest[cut.start():]) if cut else (rest, "")
    authors = _all_authors(lead[0] if lead else "", tail)
    book = _book(title, tail, authors, find_year(clean, last_year), isbns)
    imprint = bool(cut and not cut["year"] or _PAGES.search(tail))
    return book, _trouble(book, clean, bool(_URL.search(body)), imprint)


def _all_authors(lead: str, tail: str) -> tuple[Author, ...]:
    """Авторы перед названием и после косой черты. Редактор считается автором, только если авторов нет."""
    head = tuple(named(lead))
    if not re.match(rf"\s*/(?!/)|{_EDITED}", tail):
        return head
    statement = re.split(f"{_DASH}|;", tail)[0]
    if _EDITOR.search(statement) and head:
        return head
    known = {a.surname for a in head}
    return head + tuple(a for a in named(statement) if a.surname not in known)


def _book(title: str, tail: str, authors, year, isbns) -> Book:
    key, kind = fold(title), ""
    # «в 3 т. Т. 1» и «Т. 1» — один том, а «в 3 т.» без номера — это всё издание целиком
    one = _SET.sub(" ", key)
    volume = _VOLUME.search(one) or _VOLUME.search(_SET.sub(" ", fold(tail)))
    key = _NOISE.sub(" ", _VOLUME.sub(" ", one) if volume else key)
    for name, pattern in _KINDS:
        if re.search(pattern, key):
            key, kind = re.sub(pattern, " ", key), name
            break
    number = (volume[1] or volume[2]) if volume else ""
    return Book(" ".join(key.split()), authors, year, kind, _ROMAN.get(number, number), isbns,
                _language(title, tail, authors))


def _language(title: str, tail: str, authors) -> str:
    if _KAZAKH_TEXT.search(title) or _KAZAKH_PAGES.search(tail):
        return "казахский"
    if _RUSSIAN_TEXT.search(title):
        return "русский"
    # «Примеров А.Б. SQL» — латиницей написано только название, сама книга на английском не обязательно
    return "" if _CYRILLIC.search(title + "".join(a.written for a in authors)) else "английский"


def _trouble(book: Book, clean: str, has_url: bool, imprint: bool) -> str:
    before, _, after = clean.partition("//")
    if after.strip(" .") and not _YEAR.search(before):                # у книги из ЭБС год стоит до «//»
        return ARTICLE
    if not book.authors and not book.isbns and _LAW.match(fold(clean)):
        return LAW
    if len(book.title) >= 3 and (book.authors or book.isbns or book.year and imprint):
        return ""
    return SITE if has_url else "не видно автора, выходных данных и ISBN"


def catalogue_book(author, title, year, isbn, words: dict[str, str]) -> Book:
    """Строка каталога разбирается теми же правилами, что и запись силлабуса: иначе названия не совпадут."""
    printed = find_year(year, 9999)
    book, _ = parse_record(str(title), 9999, words, printed)
    return replace(book, title=book.title if len(book.title) >= 3 else fold(title),
                   authors=parse_authors(author) or book.authors, year=printed or book.year,
                   isbns=find_isbns(isbn) | book.isbns)


# ---------- силлабус ----------

FIELDS = ("код", "дисциплина", "программа", "язык")
SECTIONS = (MAIN, EXTRA, "стоп", "шапка")
SERVICE = "подписи, протокол или контакты: это не книги"
RESOURCES = "раздел электронных ресурсов агент не проверяет, книги из него перенесите в список литературы"

_SIGNED = re.compile(r"(?:составител[ьи]|разработчики?|составил[аи]?|разработал[аи]?|рассмотрен[оаы]?|обсужден[оаы]?"
                     r"|утвержд(?:ен[оаы]?|аю)|согласован[оаы]?|протокол \d+|зав(?:едующ\w+)? каф\w*|декан|курастыр\w+"
                     r"|азирлеген|бекитил\w+|каралды|кафедра менгеруши\w*)\b")
_POST = re.compile(r"\b(?:преподаватель|доцент|профессор|ассистент|лектор|окытушы|phd)\b")
_CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.\w|(?<!\d)(?:\+7|8)[\s(-]*7\d\d[\s)-]*\d{3}[\s-]*\d\d")


def _is_service(line: str) -> bool:
    """Подпись, протокол или контакты после списка литературы: это не книга и персональные данные."""
    key = fold(strip_number(line))
    return bool(_SIGNED.match(key) or _CONTACT.search(line) or (_POST.search(key) and not _YEAR.search(line)))


def read_syllabus(blocks, words: dict[str, str]) -> tuple[dict[str, str], list[tuple[str, str, str]],
                                                          list[tuple[str, str]]]:
    """Сведения о дисциплине, записи раздела литературы (вид, текст, место) и пропущенные строки (место, причина).

    words: фраза → её значение.
    """
    about, lines, skipped, section = {}, [], [], ""
    for block in blocks:
        block_text = block.text.replace("\xa0", " ")
        for name, value in _labels(block_text, words):
            about.setdefault(name, value)
        written = " | ".join(block.cells) if block.cells else block.text       # в ячейке Word записи стоят абзацами
        for n, line in enumerate(written.replace("\xa0", " ").split("\n")):
            kind, rest = _heading(line, words)
            if kind == "шапка":
                continue
            section = RESOURCES if kind == "стоп" and "ресурс" in fold(line) else kind or section
            text = _join_cells(rest)
            if text and section == RESOURCES:
                skipped.append((block.place, RESOURCES))
            elif text and section in (MAIN, EXTRA):
                if _is_service(text):
                    skipped.append((block.place, SERVICE))
                else:
                    lines.append((section, text, block.place, n > 0))
    return about, assemble(lines), skipped


def _labels(text: str, words: dict[str, str]):
    cells = [c.strip() for c in re.split(r"[|:\n]", text) if c.strip()]
    for cell, following in zip(cells, cells[1:] + [""]):
        name, _, value = cell.partition(" – ")
        kind, value = words.get(fold(re.sub(r"^[\d\s.)]+", "", name))), value or following
        if kind in FIELDS and value and words.get(fold(value)) not in FIELDS:
            yield kind, value


def _heading(line: str, words: dict[str, str]) -> tuple[str, str]:
    """«7. Основная литература (печатная): …» → («основная», «…»). Обычная строка → («», строка)."""
    head, rest = re.fullmatch(r"((?:[\d\s.]*\|)?[^:|]*)[:|]?(.*)", line, re.S).groups()
    kind = words.get(fold(re.sub(r"\([^)]*\)|^[\d\s.)|]+", " ", head)), "")
    if kind not in SECTIONS:
        return "", line
    inner = _heading(rest, words) if rest.strip() else ("", "")          # «Литература | Основная литература»
    return inner if inner[0] else (kind, rest)


def _join_cells(text: str) -> str:
    cells = [c.strip() for c in text.split(" | ")]
    if len(cells) > 1 and re.fullmatch(r"[\d\s.]*", cells[0]):
        cells = cells[1:]
    return ", ".join(c for c in cells if c).strip(" |")


def assemble(lines: list[tuple[str, str, str, bool]]) -> list[tuple[str, str, str]]:
    """Строки раздела → записи: переносы склеить, несколько записей в одной ячейке разделить.

    Последнее поле — строка продолжает ту же ячейку.
    """
    result: list[tuple[str, str, str]] = []
    for kind, text, place, same_cell in lines:
        wrapped = same_cell or place.startswith(("с.", "строка"))      # в PDF, TXT и ячейке Excel запись переносится по строкам
        if wrapped and result and result[-1][0] == kind and not _starts_record(text, result[-1][1]):
            before = result[-1][1]
            joined = before[:-1] + text if re.search(r"\w-$", before) and text[0].islower() else f"{before} {text}"
            result[-1] = (kind, joined, result[-1][2])
        else:
            parts = split_records(text)
            result += [(kind, part, f"{place}, запись {n}" if len(parts) > 1 else place)
                       for n, part in enumerate(parts, start=1)]
    return result


def _starts_record(line: str, before: str) -> bool:
    if re.match(r"\s*(?:\d{1,3}[.)]|[•·▪*])", line):
        return True
    after_author = _LEAD.match(_NUMBER.sub("", line, count=1)) and _YEAR.search(before)
    return bool(after_author or (line[:1].isupper() and _COMPLETE.search(before)))


_ADDITION = re.compile(r"(?:ISBN|URL|Серия|Режим|Доступ|Текст|Электрон|Тираж|Библиогр|Допущен|Рекоменд|Под )")


def split_records(text: str) -> list[str]:
    """Несколько записей в одной ячейке: по номерам, а без номеров — по автору после года или странице в конце."""
    parts = split_numbered(text)
    if len(parts) > 1:
        return parts
    result = [""]
    for piece in re.split(rf"(?<=[.\d])\s+(?=[{UP}])", text):
        before = result[-1]
        ended = _YEAR.search(before) and _LEAD.match(piece) or re.search(r"\d\s*(?:с|б|p|стр|бет)\.?$", before)
        if ended and not _ADDITION.match(piece):
            result.append(piece)
        else:
            result[-1] = f"{before} {piece}".strip()
    return result


def split_numbered(text: str) -> list[str]:
    """«1. Первая книга… 2. Вторая книга…» → две записи."""
    first = re.match(r"\s*(\d{1,3})[.)]", text)
    if not first:
        return [text]
    starts, number, position = [], int(first[1]), 0
    while m := re.compile(rf"(?:^|(?<=[\s;.])){number}[.)]\s*(?=[{UP}\"«\d]|http|www)").search(text, position):
        if not re.search(r"(?:^|[\s.])(?:ч|т|кн|вып|часть|том|№|vol)\.?\s*$", text[:m.start()], re.I):
            starts.append(m.start())
            number += 1
        position = m.end()
    if len(starts) < 2:
        return [text]
    return [text[a:b].strip(" ;") for a, b in zip([0, *starts[1:]], [*starts[1:], len(text)])]
