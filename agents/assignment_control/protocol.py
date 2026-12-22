"""Разбор протокола на русском и казахском: номер и дата, пункты решения, ответственные, срок, текст поручения."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

from kuam_core.docs import Block
from kuam_core.privacy import PATTERNS
from kuam_core.tables import norm

from .dates import CONSTANT, NO_DATE, WorkCalendar, find_deadline, read_date
from .rules import BAD_DUE, INFINITIVE, NO_DUE, NO_MAIN, NO_OWNER, NO_RESULT, Record, has_action, is_vague

UP, LOW = "А-ЯЁӘҒҚҢӨҰҮҺІ", "а-яёәғқңөұүһі"
KAZAKH = re.compile("[әғқңөұүһі]", re.I)
WORD = rf"[{UP}][{LOW}]+(?:-[{UP}][{LOW}]+)?"
HIDDEN, SURNAME_ONLY = "[ФИО]", "названа фамилия, а нужна должность"
PATRONYMIC = (rf"(?!(?:Осн|Дух|Верх|Церк)овн)[{UP}][{LOW}]*"
              rf"(?:(?:ович|евич|ьич)(?:а|у|ем|е)?|(?:овн|евн|ичн)(?:ой|[аыеу])|(?:ұлы|улы|қызы|кызы)[{LOW}]{{0,3}})")
NAMES = tuple(re.compile(p) for p in (
    rf"\b(?P<name>{WORD})\s+(?:{WORD}\s+)?{PATRONYMIC}\b",
    rf"\b(?P<name>{WORD})\s+[{UP}]\.\s?(?:[{UP}]\.)?",
    rf"\b[{UP}]\.\s?(?:[{UP}]\.\s?)?(?P<name>{WORD})\b"))
# В графе «Ответственный» фамилия бывает без инициалов: «Образцов», «Образцова Анна», «Ким Елена»
IN_FIELD = tuple(re.compile(p) for p in (
    rf"\b(?P<name>[{UP}][{LOW}]+(?:[оеё]в|[иы]н|[сц]к(?:ий|ая|ого|ому|ой)|енко)(?:а|у|ым|ой|ом)?)\b",
    rf"\[ФИО\]\s+(?P<name>{WORD})\b", rf"\b(?P<name>{WORD})\s+\[ФИО\]", rf"^\s*(?P<name>{WORD})\s+{WORD}[\s.]*$"))
TITLE_WORD = re.compile(r"(?:проректор|ректор|декан|директор|начальник|заведующ|руководител|главн|ответственн"
                        r"|исполнител|и$)", re.I)

ENDING = re.compile(
    r"(?:иями|ями|ами|иях|ях|ах|иям|ям|ам|ием|ого|его|ому|ему|ыми|ими|ый|ий|ой|ей|ая|яя|ое|ее|ые|ие|ых|их|ым|им|ую|юю"
    r"|ию|ия|ии|ов|ев|ом|ем|ью|ь|ы|и|а|я|у|ю|е|о|й"
    r"|(?:лар|лер|дар|дер|тар|тер)?(?:ының|інің|сының|сінің|ның|нің|дың|дің|тың|тің|сына|сіне|ына|іне|ға|ге|қа|ке"
    r"|сы|сі|ы|і)"
    r"|лар|лер|дар|дер|тар|тер)$")
DATIVE = re.compile(r"(?:у|ю|ам|ям|ым|им|ой|ей|е|ии|ға|ге|қа|ке|ына|іне)$")
TAIL_STOP = re.compile(rf"(?:совместно|при|для|в|во|на|до|к|не|{HIDDEN[1:-1]}|\d.*"
                       r"|(?!аудит|кредит)\w+(?:ит|ят|ют|[аяуе]ет)(?:ся)?)$", re.I)        # «готовит», «представляют»
KK_STOP = re.compile(r"(?:дейін|ішінде|бойынша|туралы|үшін|және|мен|бен|пен|\d.*)$", re.I)
KK_ABOUT = re.compile(r"(?:туралы|жайлы|бойынша|үшін)$", re.I)
KK_GENITIVE = re.compile(r"(?:[нд][ыі]ң|т[ыі]ң)$", re.I)                        # «проректордың ақпараты» — не адресат
KK_JOINED = re.compile(r"\s*(?:\([^()]*\)\s*)?,?\s*(?:және|мен|бен|пен)?\s*", re.I)
TOGETHER = re.compile(r"\b(?:совместно\s+с|при\s+участии|с\s+участием|во\s+взаимодействии\s+с|бірлесіп)", re.I)
MAIN = re.compile(r"\s*(?:\[ФИО\]\s*)?\(?\s*(?:свод|созыв|основной|главный|жинақтау|шақыру)\b\)?", re.I)

NUMBERED = re.compile(r"^(?:п(?:ункт)?\.?\s*)?(?P<n>[1-9]\d?(?:\.[1-9]\d?){1,2}|[1-9]\d?(?=[.)]))"
                      r"(?:[.)]?\s*(?=[^\d\s.)])|[.)]\s+(?=\d))(?P<text>.+)$", re.I)
LETTERED = re.compile(r"^(?P<n>[а-яәғқңөұүһі])\)\s*(?P<text>\S.+)$", re.I)
INLINE = re.compile(rf"(?<=[.;:])(?<!\bп\.)\s+(?P<n>[1-9]\d?(?:\.[1-9]\d?)*)"
                    rf"(?:\)\s*|\.\s*(?=[{UP}«\"]|\d{{4}}\s*ж)|(?:(?<=\.\d)|(?<=\.\d\d))\.?\s+(?=\D))")
SPACED = re.compile(rf"\b(?:[{UP}] ){{3,}}[{UP}]\b")
START = re.compile(r"^(?:\d+[.)]\s*)?(?:"
                   r"(?:(?:\S+\s+){0,6}?(?:решили?|постановили?|принят\w+\s+(?:следующ\w+\s+)?решени[ея]"
                   r"|шешті|шешім(?:дер)?\s+қабылда\w+|қаулы\s+(?:етті|қабылдады))"
                   r"|(?:по\s+.{3,40}\s)?(?:решени[ея]|поручения|шешім(?:дер)?|тапсырмалар))"
                   r"(?:(?:(?:\s+[^\s:.]+){0,5}?\s*:\s*|\s+(?=\d+[.)]))(?P<rest>.+)?|\s*\.?)"
                   r"|(?P<list>лист\s+решений|шешімдер\s+парағы)[^:]*:?)$", re.I)
STOP = re.compile(r"^(?:\d+[.)]\s*)?(?:слушали|выступили|повестка|присутствовали|голосовали|протокол\s+вел"
                  r"|согласовано|подпис(?:[ьи]|али)|тыңдалды|сөйледі|сөз\s+сөйлегендер|күн\s+тәртібі|қатысқандар"
                  r"|дауыс\s+берді|(?:приложени[ея]|қосымша)(?=\s*(?:№|\d|:|на\s+\d|$)))(?!\w)", re.I)
# С этих слов начинается и подпись, и поручение: «Председатель ____», но «Председателю профкома подготовить…»
SIGNATURE = re.compile(rf"(?i:председатель|секретарь|(?:и\.\s?о\.\s*)?ректора?|төраға(?:сы)?|хатшы(?:сы)?)\s*(?:$|[_:/\[–—-]"
                       rf"|(?i:заседания|ректората|отырыс)|[{UP}]\.|{WORD}\s+[{UP}]\.|{WORD}(?:\s+{WORD}){{0,2}}\s*$)"
                       r"|(?i:по\s+\w+\s+вопросу)\b")
LIST_HEAD = re.compile(r"^(?:к\s+)?(?:протокол|хаттама)\w*\b.*(?:№|\d{4})|^(?:заседани|совещани|ректорат\w*\s+отырыс)"
                       r"|^от\s+\W?\d|^г\.\s*\w+", re.I)
TITLE = re.compile(r"\b(?:протокол|хаттама|лист\s+решений|шешімдер\s+парағы)", re.I)
TITLE_NUMBER = re.compile(r"№\s*(?P<n>\d[\w/-]*)|\b(?P<n2>\d+)\s*-?\s*(?:ші\s+|шы\s+)?хаттама", re.I)
HEADS = {"point": r"^№?$|^п п$|^р с$|^(?:номер )?(?:пункта?|тармақ\w*)(?: протокола)?$", "due": r"срок|мерзім|дата исполн",
         "owner": r"ответствен|исполнител|жауапты|орындаушы",
         "task": r"поручени|решени|мероприяти|задач|содержани|тапсырма|шешім|іс шара"}

FIELD = re.compile(r"(?:^|(?<=[\s.;,(]))(?:"
                   r"(?P<owner>отв(?:етственн\w+(?:\s+(?:исполнител\w+|лиц\w+))?|\.)?|исполнител\w+"
                   r"|жауапты(?:лар)?(?:\s+орындаушы\w*)?|орындаушы(?:лар)?)|(?P<helpers>соисполнител\w+)"
                   r"|(?P<due>срок\w*(?:\s+(?:исполн|выполн|сдач)\w+)?|(?:орындау\s+)?мерзімі))"
                   r"\s*(?:[:–—-]|(?<=отв\.))\s*"
                   r"|(?P<assign>\bответственност\w+\s+(?:за\s+[^.;]*?\s)?возложить\s+на\s+)", re.I)
SENTENCE_END = re.compile(rf"(?<!\bг)(?<!\bж)[.;]\s+(?=[{UP}])")
VALUE_END = re.compile(rf"{SENTENCE_END.pattern}|\)")
CONTROL = re.compile(r"(?:^|(?<=[.;(]\s)|(?<=[.;(])|(?<=,\s)(?=контроль\s*[:–—]))"
                     r"(?:возложить\s+контроль|контроль(?:\s+за)?\s*[^.;]*?(?:возложить|возлагается|оставляю|оставить|[:–—])"
                     rf"|(?:орындалуын\s+)?бақылау[^.;]*?(?:жүктелсін|[:–—]))[^;)]*?(?:\.\s+(?=[{UP}])|[;)]|$)", re.I)
ACTING = re.compile(r"\b(?:и\.\s?о\.|врио\b|исполняющ\w+\s+обязанности)\s*", re.I)
ALL = ("всем", "все", "всех", "барлық")
AFTER_OWNER = re.compile(r"\s*(?:\[[^\]]*\]|\([^()]*\[ФИО\][^()]*\))")
MOVED = re.compile(r"\bсрок\w*\b.*\b(?:продлить|перенести)|\b(?:продлить|перенести)\b.*\bсрок|мерзімін\s.*ұзарт", re.I)
ORDER = re.compile(r"\b(?:поручить|обязать|рекомендовать)\s+", re.I)
TRAILING = re.compile(r"[–—(]\s*(?P<v>[^–—()]{4,160}?)\)?\s*[.;]?\s*$")


def stem(word: str) -> str:
    """Основа слова без падежных окончаний, русских и казахских: «проректорға», «проректору» → «проректор»."""
    word = word.lower().replace("ё", "е")
    while (m := ENDING.search(word, 4)) and m.start() >= 4:
        word = word[:m.start()]
    return re.sub("ғ$", "қ", word)


@dataclass(frozen=True)
class Token:
    text: str
    stem: str
    start: int
    end: int


def tokens(text: str) -> list[Token]:
    return [Token(m.group(), stem(m.group()), m.start(), m.end()) for m in re.finditer(r"\w+", text)]


@dataclass(frozen=True)
class Hit:
    name: str
    start: int
    end: int


class Directory:
    """Справочник должностей: находит должность в любом падеже и заменяет ею фамилию, если та есть в вариантах."""

    def __init__(self, rows: list[tuple[str, str]]):
        self.variants: list[tuple[tuple[str, ...], tuple[str, ...], str]] = []
        self.people: dict[str, str] = {}
        for name, others in rows:
            for variant in (name, *re.split(r"[|;,\n]", others)):
                named = (m["name"] for p in NAMES if (m := p.search(variant)))
                if person := next((name for name in named if not self._title(name)), None):
                    self.people[stem(person)] = name
                elif words := tokens(variant):
                    self.variants.append((tuple(w.stem for w in words), tuple(w.text.lower() for w in words), name))
        self.words = {s for stems, _, _ in self.variants for s in stems}

    @staticmethod
    def _title(word: str) -> bool:
        return bool(TITLE_WORD.match(word))

    def hide_names(self, text: str, field: bool = False) -> tuple[str, list[str]]:
        """Заменить фамилию должностью из справочника или меткой. field — графа «Ответственный»: инициалы не нужны."""
        found: list[str] = []

        def replace(m: re.Match) -> str:
            name = m["name"]
            if self._title(name) or stem(name) in self.words:
                return m.group()
            found.append(m.group().strip())
            return f"[{self.people[stem(name)]}]" if stem(name) in self.people else HIDDEN

        for pattern in (*NAMES, *(IN_FIELD if field else ())):
            text = pattern.sub(replace, text)
        for kind, pattern in PATTERNS:
            if kind != "ФИО":
                text = pattern.sub(f"[{kind}]", text)
        return text, found

    def _match(self, words: list[Token], i: int) -> tuple[int, str] | None:
        best = None
        for stems, exact, name in self.variants:
            part = words[i:i + len(stems)]
            if tuple(w.stem for w in part) == stems:
                score = (len(stems), tuple(w.text.lower() for w in part) == exact)
                if best is None or score > best[0]:
                    best = (score, name)
        return (best[0][0], best[1]) if best else None

    def find(self, text: str, anywhere: bool) -> list[Hit]:
        """Должности по порядку. anywhere=False — только те, к кому обращено поручение (дательный падеж или начало)."""
        words, hits, i, free = tokens(text), [], 0, 0
        lead = int(bool(words) and words[0].text.lower() in ALL)
        while i < len(words):
            match = self._match(words, i)
            if not match:
                i += 1
                continue
            size, name = match
            kazakh = bool(KAZAKH.search(text))
            addressed = words[i + size - 1] if kazakh else words[i]
            last = self._tail(text, words, i + size) if not kazakh else i + size
            first = self._kazakh_head(text, words, max(i, lead), max(free, lead)) if kazakh and size <= 2 else i
            starts = first <= lead and not (kazakh and last < len(words) and KK_ABOUT.match(words[last].text))
            called = starts or bool(DATIVE.search(addressed.text.lower()))
            if kazakh and hits:                      # второй адресат стоит рядом с первым, дальше — уже получатели
                called = bool(KK_JOINED.fullmatch(text[hits[-1].end:words[first].start]))
            if anywhere or called and not (kazakh and KK_GENITIVE.search(addressed.text)):
                if first < i:
                    name = _nominative(text[words[first].start:words[i + size - 1].end])
                elif last > i + size:
                    name += " " + text[words[i + size].start:words[last - 1].end]
                hits.append(Hit(name, words[0 if first == lead else first].start, words[last - 1].end))
            i = free = last
        return hits

    def _tail(self, text: str, words: list[Token], i: int) -> int:
        """Уточнение после должности: «начальнику отдела» + «закупок»."""
        while i < len(words):
            gap, word = text[words[i - 1].end:words[i].start], words[i].text
            if gap.strip(" -«\"") or any(p.match(word) for p in (TAIL_STOP, CONSTANT, NO_DATE, INFINITIVE)):
                break
            if word.lower() == "и" and (i + 1 == len(words) or self._match(words, i + 1)):
                break
            i += 1
        return i

    @staticmethod
    def _kazakh_head(text: str, words: list[Token], i: int, free: int) -> int:
        """В казахском уточнение стоит перед должностью: «Сатып алу» + «бөлімінің басшысы»."""
        first = i
        while first > max(free, i - 4) and not text[words[first - 1].end:words[first].start].strip(" -") \
                and not KK_STOP.match(words[first - 1].text):
            first -= 1
        return first


def _nominative(text: str) -> str:
    text = re.sub(r"([ыі])(?:на|не)$", r"\1", re.sub(r"(ы|і)н[ае]$", r"\1", text))
    return _capital(re.sub(r"(?<=[рнт])(?:ға|ге|қа|ке)$", "", text))


def _capital(text: str) -> str:
    return text if text[1:2] == ")" else text[:1].upper() + text[1:]


# ---------- документ ----------
@dataclass
class Point:
    """Пункт решения. Графы owner и due заполнены, если решения оформлены таблицей."""
    number: str
    text: str
    place: str
    section: int = 0
    owner: str = ""
    due: str = ""
    parent: "Point | None" = None
    counted: bool = False                            # номера в тексте нет, его поставил агент


def unspaced(blocks: list[Block]) -> list[Block]:
    """Заголовки вразрядку: «Р Е Ш И Л И» → «РЕШИЛИ»."""
    return [Block(SPACED.sub(lambda m: m.group().replace(" ", ""), b.text), b.place) for b in blocks]


def read_header(blocks: list[Block]) -> tuple[str, dt.date | None]:
    """Номер и дата протокола из шапки."""
    end = next((i for i, b in enumerate(blocks) if NUMBERED.match(b.text) or _table_heads(b.text.split(" | "))
                or START.match(b.text) and not TITLE.search(b.text)), len(blocks))
    head = blocks[:end]
    first = next((i for i, b in enumerate(head) if TITLE.search(b.text)), 0)
    number = next((m["n"] or m["n2"] for b in head[first:first + 4] if (m := TITLE_NUMBER.search(b.text))), "")
    dates = (read_date(part) for b in head[first:] + head[:first] for part in b.text.split(" | "))
    return number, next((d for d in dates if d), None)


def split_points(blocks: list[Block]) -> tuple[list[Point], list[Block]]:
    """Пункты решения и строки раздела, которые не удалось отнести ни к одному пункту."""
    points, lost, lines, section, active, listed = [], [], [], 0, False, False
    columns, table, width = None, "", 0
    for block in blocks:
        name = block.place.partition(",")[0]
        if name.startswith("таблица"):
            cells = [c.strip() for c in block.text.split(" | ")]
            if heads := _table_heads(cells):
                columns, table, width = heads, name, len(cells)
            elif columns and (name == table or len(cells) == width and cells[0][:1].isdigit()):    # таблица продолжена
                table, point = name, _table_point(cells, columns, block.place, len(points) + 1)
                points.append(point) if point else lost.append(block)
            elif active:
                lost.append(block)
        elif m := START.match(block.text):
            section, active, listed = section + 1, True, bool(m["list"])
            if m["rest"]:
                lines.append((section, Block(m["rest"], block.place)))
        elif _section_ends(block.text):
            active = False
        elif active and not (listed and LIST_HEAD.match(block.text)):       # номер и дата под словами «Лист решений»
            listed = False
            lines.append((section, block))
    numbered = {s for s, b in lines if NUMBERED.match(b.text)}
    for section, block in lines:
        if not _add_line(points, section, block, section in numbered) and not block.text.endswith(":"):
            lost.append(block)
    return _link([part for p in points for part in _unfold(p)]), lost


def _section_ends(text: str) -> bool:
    if STOP.match(text):
        return not text[0].islower()                 # «…студентов, которые / выступили на конференции» — перенос строки
    return bool(SIGNATURE.match(text)) and ("__" in text or not (has_action(text) or re.search(r"\d", text)))


def _unfold(point: Point) -> list[Point]:
    """«1. … 2. … 3. …» одним абзацем: делим, пока номера идут подряд."""
    if point.counted or not point.section:
        return [point]
    parts, number, start = [], point.number, 0
    for m in INLINE.finditer(point.text):
        if _next(number, m["n"]):
            parts.append(Point(number, point.text[start:m.start()], point.place, point.section))
            number, start = m["n"], m.end()
    return [*parts, Point(number, point.text[start:], point.place, point.section)]


def _next(previous: str, number: str) -> bool:
    """После 1.2 идёт 1.3, 1.2.1 или 2."""
    old, new = re.sub(r"\.\D$", "", previous).split("."), number.split(".")
    if new[:-1] != old[:len(new) - 1]:
        return False
    return new[-1] == "1" if len(new) > len(old) else int(new[-1]) == int(old[len(new) - 1]) + 1


def _table_heads(cells: list[str]) -> dict[str, int] | None:
    names = [norm(c) for c in cells]
    found: dict[str, int] = {}
    for key, pattern in HEADS.items():
        hit = next((i for i, n in enumerate(names)
                    if i not in found.values() and len(n) < 60 and re.search(pattern, n)), None)
        if hit is not None:
            found[key] = hit
    return found if "task" in found and ("owner" in found or "due" in found) else None


def _table_point(cells: list[str], columns: dict[str, int], place: str, following: int) -> Point | None:
    row = {key: cells[i] if i < len(cells) else "" for key, i in columns.items()}
    if not row["task"] or len(cells) < 2:
        return None
    if not row.get("point") and (m := NUMBERED.match(row["task"])):              # номер стоит в той же графе, что и текст
        row["point"], row["task"] = m["n"], m["text"]
    return Point(row.get("point", "").rstrip(".) ") or str(following), row["task"], place, 0,
                 row.get("owner", ""), row.get("due", ""))


def _add_line(points: list[Point], section: int, block: Block, numbered: bool) -> bool:
    """Новый пункт или продолжение прошлого. False — строке не нашлось места."""
    last = points[-1] if points and points[-1].section == section else None
    m = NUMBERED.match(block.text)
    letter = LETTERED.match(block.text) if last else None
    if m and _follows(last.number if last else "", m["n"], m["text"]):
        points.append(Point(m["n"], m["text"], block.place, section))
    elif letter:
        points.append(Point(re.sub(r"\.\D$", "", last.number) + f".{letter['n']}", letter["text"], block.place, section))
    elif last and (numbered or FIELD.match(block.text) or CONTROL.match(block.text) or not block.text[0].isupper()):
        last.text += " " + block.text
    elif numbered:
        return False
    else:                                            # номера расставил сам Word: в тексте файла их нет
        points.append(Point(str(sum(p.section == section for p in points) + 1), block.text, block.place, section,
                            counted=True))
    return True


def _follows(previous: str, number: str, text: str) -> bool:
    """«15.12 представить» и «20. 01.2027» в начале строки — это перенос даты, а не новый пункт."""
    if previous and text[0].isdigit():
        return _next(previous, number)
    top, *below = number.split(".")
    return not below or not previous or int(top) - int(previous.split(".")[0]) in (0, 1)


def _link(points: list[Point]) -> list[Point]:
    """Связать подпункты с пунктом-заголовком и развести одинаковые номера из разных вопросов повестки."""
    heads, seen, result = set(), set(), []
    for i, p in enumerate(points):
        above = p.number.rpartition(".")[0]
        p.parent = next((q for q in reversed(points[:i]) if q.section == p.section and q.number == above), None)
        if p.parent and (p.parent.text.rstrip().endswith(":") or not has_action(p.parent.text + p.parent.owner)
                         and not re.search(r"\d", p.parent.text)):
            heads.add(id(p.parent))
    for p in points:
        if id(p) in heads:
            seen.add(p.number)
            continue
        number, n = p.number, 2
        while p.number in seen:
            p.number = f"{number} (вопрос {p.section})" if n == 2 and p.section > 1 else f"{number} ({n})"
            n += 1
        seen.add(p.number)
        result.append(p)
    return result


# ---------- пункт ----------
def read_point(point: Point, directory: Directory, calendar: WorkCalendar, base: dt.date | None,
               vague: list[str]) -> Record:
    """Ответственный, срок и текст поручения. Всё неясное попадает в doubts, а не угадывается."""
    text = directory.hide_names(" ".join(point.text.split()))[0]
    for kind, _, value, end in reversed(_fields(text)):
        if kind == "owner":                          # в графе ответственного фамилию узнаём и без инициалов
            text = text[:value] + directory.hide_names(text[value:end], True)[0] + text[end:]
    cells = [directory.hide_names(point.owner, True)[0], point.due]
    rec = Record(task="", quote=" | ".join(c for c in (text, *cells) if c), source=point.place, point=point.number)
    body = ACTING.sub("", CONTROL.sub(" ", text)).strip() or text
    fields = _fields(body)
    due_text = cells[1] or next((body[v:b] for kind, _, v, b in fields if kind == "due"), "")
    due = find_deadline(due_text or body, base, calendar, field=bool(due_text))
    rec.due, rec.how = due.date, due.how
    undated = body if due_text else _cut(body, list(due.spans), "|")          # «До 20 января деканам…»: адресат стоит первым
    owner_place, helpers = _set_owner(rec, undated, fields, cells[0], directory)
    if not due.date:
        rec.doubts[BAD_DUE if due.problem else NO_DUE] = due.problem
    due_place = [(a, b) for kind, a, _, b in fields if kind == "due"] + ([] if due_text else list(due.spans))
    options = (_tidy(_cut(body, spans)) for spans in (due_place + owner_place, due_place, []))
    rec.task = next((t for t in options if len(tokens(t)) > 1), _tidy(body)) + helpers
    if point.parent and (NO_OWNER in rec.doubts or NO_DUE in rec.doubts):
        _inherit(rec, point.parent, read_point(point.parent, directory, calendar, base, vague))
    if is_vague(rec.task, vague):
        rec.doubts[NO_RESULT] = ""
    return rec


def position_only(text: str) -> str:
    """Графа «Ответственный» без меток вместо фамилий; должность, найденная по фамилии, остаётся."""
    return _tidy(re.sub(r"\[([^\]]+)\]", r"\1", text.replace(HIDDEN, " ")))


def is_decision(rec: Record, phrases: list[str]) -> bool:
    """«Принять к сведению», «Контроль возложить на…», «Продлить срок…»: решение есть, нового поручения нет."""
    text = rec.quote.lower().replace("ё", "е")
    if not CONTROL.sub(" ", rec.quote).strip(" ."):
        return True
    if NO_OWNER not in rec.doubts or NO_DUE not in rec.doubts:
        return NO_OWNER in rec.doubts and bool(MOVED.search(text))
    return any(p in text and not has_action(text[:text.index(p)]) for p in phrases)       # не «разработать и утвердить»


def _inherit(rec: Record, parent: Point, above: Record) -> None:
    if NO_OWNER in rec.doubts and above.owner:
        rec.owner = above.owner
        del rec.doubts[NO_OWNER]
    if NO_DUE in rec.doubts and above.due:
        rec.due, rec.how = above.due, f"{above.how}; срок {above.due:%d.%m.%Y} общий, из п. {parent.number}"
        del rec.doubts[NO_DUE]


def _fields(body: str) -> list[tuple[str, int, int, int]]:
    """Части «Ответственный: …», «Срок: …»: вид, начало, начало значения, конец."""
    found = list(FIELD.finditer(body))
    result = []
    for i, m in enumerate(found):
        stop = next((s for s in VALUE_END.finditer(body, m.end()) if s.group() != ")"        # не «(свод)» внутри графы
                     or body.count("(", m.end(), s.start()) == body.count(")", m.end(), s.start())), None)
        end = min(found[i + 1].start() if i + 1 < len(found) else len(body), stop.start() if stop else len(body))
        kind = "owner" if m["owner"] or m["assign"] else "due" if m["due"] else "helpers"
        result.append((kind, m.start(), m.end(), end))
    return result


def _set_owner(rec: Record, body: str, fields, cell: str, directory: Directory) -> tuple[list[tuple[int, int]], str]:
    """Записать ответственного. Вернуть место в тексте, которое его называет, и строку о соисполнителях."""
    value = cell or " ; ".join(body[v:b] for kind, _, v, b in fields if kind == "owner")
    cuts = [(a, b) for kind, a, _, b in fields if kind == "owner"]
    region = TOGETHER.split(value)[0]
    hits = directory.find(region, anywhere=True)
    if not hits and not position_only(value):        # графы нет или в ней только фамилия
        region, hits, place = _addressee(body, directory)
        cuts += place
    names = list(dict.fromkeys(h.name for h in hits))
    main = next((h.name for h in hits if MAIN.match(region[h.end:])), "")
    helpers = "; ".join(n for n in names if n != main) if main else ""
    if main:
        rec.owner = main
    elif names:
        rec.owner = "; ".join(names)
        if len(names) > 1:
            rec.doubts[NO_MAIN] = ""
    elif value and (own := position_only(value)):
        rec.owner = own                              # должности нет в справочнике: берём как написано
    else:
        rec.doubts[NO_OWNER] = SURNAME_ONLY if HIDDEN in (value or body) else ""
    return cuts, f". Соисполнители: {helpers}" if helpers else ""


def _addressee(body: str, directory: Directory) -> tuple[str, list[Hit], list[tuple[int, int]]]:
    """К кому обращено поручение: «Проректору по науке подготовить…», «Поручить декану…», «… — декан факультета»."""
    order = ORDER.search(body)
    start = order.end() if order else 0
    stop, verb = SENTENCE_END.search(body, start), INFINITIVE.search(body, start)
    sentence = body[start:stop.start() if stop else len(body)]
    region = sentence[:verb.start() - start] if verb and verb.start() - start < len(sentence) else sentence
    accusative = bool(order and order.group().lower().startswith("обязать"))
    for part in (region, sentence) if order else (region,):
        part = TOGETHER.split(part)[0]
        if hits := directory.find(part, anywhere=accusative):
            end = start + hits[-1].end
            name = AFTER_OWNER.match(body, end)
            return part, hits, [(order.start() if order else start + hits[0].start, name.end() if name else end)]
    if m := TRAILING.search(body):
        hits = directory.find(m["v"], anywhere=True)
        if hits and not m["v"][:hits[0].start].strip():
            return m["v"], hits, [(m.start("v") + hits[0].start, m.start("v") + hits[-1].end)]
    return region, [], []


def _cut(text: str, spans: list[tuple[int, int]], filler: str = " ") -> str:
    return "".join(filler if any(a <= i < b for a, b in spans) else c for i, c in enumerate(text))


def _tidy(text: str) -> str:
    text = re.sub(r"\(\s*[,;]*\s*\)|^\W*(?:\[[^\]]*\]\W*)+", " ", text)
    text = re.sub(r"(?:[.,;:]\s+)+(?=[.,;:])", "", " ".join(text.split()))
    text = re.sub(r"\s+([.,;:)])", r"\1", text).strip(" .,;:–—-(")
    return _capital(re.sub(r"(\d\s?г)$", r"\1.", text))
