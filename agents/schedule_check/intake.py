"""Чтение расписания, аудиторий, групп и плана: разные записи одного и того же приводятся к одному виду."""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from fractions import Fraction
from functools import cached_property, lru_cache
from pathlib import Path

from kuam_core.contract import Column
from kuam_core.tables import ROW, norm, read_table, to_decimal, to_text

DAYS = ("", "понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
SHORT = ("", "Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
_DAY_STARTS = (("понед", 1), ("пн", 1), ("дүйс", 1), ("дс", 1), ("вт", 2), ("сейс", 2), ("сс", 2), ("ср", 3),
               ("сәрс", 3), ("четв", 4), ("чт", 4), ("бейс", 4), ("бс", 4), ("пят", 5), ("пт", 5), ("жұма", 5),
               ("жм", 5), ("суб", 6), ("сб", 6), ("сенбі", 6), ("воск", 7), ("вс", 7), ("жекс", 7), ("жс", 7))
ROOM = Column("room", "Аудитория", ("ауд", "кабинет", "номер аудитории", "№ аудитории", "№ ауд", "название аудитории",
                                    "наименование аудитории", "место проведения", "дәрісхана", "дәрісхана №"))
BUILDING = Column("building", "Корпус", ("здание", "учебный корпус", "ғимарат", "оқу корпусы"), required=False)
GROUP = Column("group", "Группа", ("группы", "академическая группа", "учебная группа", "название группы",
                                   "наименование группы", "номер группы", "шифр группы", "поток", "топ", "топтар",
                                   "академиялық топ"))
SUBJECT = Column("subject", "Дисциплина", ("предмет", "наименование дисциплины", "название дисциплины", "учебная дисциплина",
                                           "наименование предмета", "название предмета", "пән",
                                           "пән атауы", "пәннің атауы"))
SCHEDULE = (
    Column("day", "День", ("день недели", "дни", "күн", "күні", "апта күні")),
    Column("pair", "Пара", ("№ пары", "номер пары", "пара №", "занятие №", "жұп", "сабақ №", "сабақ нөмірі"),
           required=False),
    Column("time", "Время", ("время занятия", "часы", "начало", "время начала", "уақыты", "уақыт", "басталуы"),
           required=False),
    Column("end", "Окончание", ("конец", "время окончания", "аяқталуы"), required=False),
    Column("week", "Неделя", ("недели", "числитель знаменатель", "тип недели", "четность", "чередование", "апта",
                              "апталар"), required=False),
    GROUP, Column("sub", "Подгруппа", ("пг", "п г", "кіші топ", "топша"), required=False), SUBJECT,
    Column("kind", "Вид занятия", ("вид", "тип занятия", "тип", "вид занятий", "вид учебных занятий",
                                    "форма занятия", "сабақ түрі"), required=False),
    Column("teacher", "Преподаватель", ("фио преподавателя", "преподаватель фио", "преподаватели", "лектор", "ппс",
                                        "фио ппс", "фио", "оқытушы", "оқытушының аты жөні",
                                        "оқытушы аты жөні")),
    ROOM, BUILDING)
ROOMS = (ROOM, Column("seats", "Вместимость", ("мест", "количество мест", "число мест", "посадочных мест",
                                               "количество посадочных мест", "число посадочных мест",
                                               "кол во посадочных мест", "кол во мест", "сыйымдылығы", "орын саны")),
         Column("type", "Тип", ("тип аудитории", "назначение", "вид аудитории", "түрі", "дәрісхана түрі"),
                required=False), BUILDING)
GROUPS = (GROUP, Column("size", "Численность", ("количество студентов", "студентов", "число студентов",
                                                "численность студентов", "количество обучающихся", "кол во человек",
                                                "количество человек", "кол во студентов", "контингент", "студент саны", "студенттер саны",
                                                "білім алушылар саны")))
PLAN = (GROUP, SUBJECT, Column("count", "Занятий в неделю", ("пар в неделю", "количество занятий", "занятий",
                                                             "количество занятий в неделю", "кол во занятий в неделю",
                                                             "количество пар в неделю", "кол во пар в неделю",
                                                             "аптасына сабақ саны", "аптадағы сабақ саны")))


@dataclass(frozen=True)
class Room:
    name: str
    seats: int | None
    type: str
    building: str


@dataclass(frozen=True)
class Lesson:
    """Одна группа на одном занятии. start и end — минуты от полуночи, а без времени — условная шкала пар."""
    row: int
    day: int
    start: int
    end: int
    weeks: frozenset[int]
    group: str
    sub: str
    subject: str
    kind: str
    teachers: tuple[str, ...]
    room: str


@dataclass(frozen=True)
class Doubt:
    file: str
    rows: tuple[int, ...]
    what: str
    counted: bool                         # строка всё же участвует в проверках


@dataclass
class Book:
    """Всё, что прочитано из файлов."""
    file: str
    lessons: list[Lesson] = field(default_factory=list)
    doubts: list[Doubt] = field(default_factory=list)
    repeats: list[tuple[int, int]] = field(default_factory=list)      # строка-повтор и строка, которую она повторяет
    rooms: dict[str, Room] = field(default_factory=dict)
    sizes: dict[tuple[str, str], int] = field(default_factory=dict)   # (группа, подгруппа) → студентов
    plan: dict[tuple[str, str], tuple[Fraction, tuple[int, ...]]] = field(default_factory=dict)
    plan_file: str = ""
    skipped: list[tuple[int, str, str]] = field(default_factory=list)  # неразобранная строка: номер, группа, дисциплина
    timed: bool = True
    pairs: dict[tuple[int, int, int], int] = field(default_factory=dict)   # (день, начало, конец) → номер пары
    short_end: list[int] = field(default_factory=list)                # строки, где нет времени окончания
    days_filled: int = 0
    service: list[tuple[str, int]] = field(default_factory=list)      # итоги, подписи, заголовки, пустые пары: файл, строка

    @cached_property
    def grid(self) -> dict[int, list[tuple[int, int]]]:
        """Сетка пар на каждый день: самые частые промежутки, которые не пересекаются между собой."""
        total = Counter((x.start, x.end) for x in self.lessons)
        if not self.timed:
            total.update({(n * 100, n * 100 + 80): 0 for n in range(1, max(s for s, _ in total) // 100 + 1)})
        result = {}
        for day in sorted({x.day for x in self.lessons}):
            here = Counter((x.start, x.end) for x in self.lessons if x.day == day)
            chosen: list[tuple[int, int]] = []
            for start, end in sorted(total, key=lambda s: (-here[s], -total[s], s)):
                if all(end <= a or b <= start for a, b in chosen):
                    chosen.append((start, end))
            result[day] = sorted(chosen)
        return result

    def when(self, day: int, start: int, end: int, with_day: bool = True) -> str:
        """«Пн, 3 пара, 11:50–13:10»."""
        clock = f"{start // 60:02d}:{start % 60:02d}–{end // 60:02d}:{end % 60:02d}"
        number = self.pairs.get((day, start, end)) if self.timed else start // 100
        last = end // 100
        parts = [SHORT[day]] if with_day else []
        parts += [f"{number}–{last} пары" if not self.timed and last > number else f"{number} пара"] if number else []
        return ", ".join(parts + ([clock] if self.timed else []))


# ---------- одинаковая запись ----------
_LATIN = str.maketrans("abcehikmoptxy", "авсенікмортху")            # «A-101» латиницей и «А-101» кириллицей — одно и то же
_ROOM_WORDS = re.compile(r"\b(?:аудитория|ауд|кабинет|каб|корпус|корп|учебный|дәрісхана|ғимарат)\b")
_DEGREE = re.compile(r"\b[кд]\.\s?[а-я]{1,5}\.\s?н\.(?!\w)")            # «к.п.н.» строчными, но не инициалы «К. П. Н.»
_POSTS = {"доц", "доцент", "проф", "профессор", "ст", "старший", "преп", "преподаватель", "асс", "ассистент", "phd",
          "магистр", "аға", "оқытушы", "оқытушысы", "қауымдастырылған", "ассоц", "ассоциированный", "лектор", "тьютор"}


def code(value) -> str:
    """Ключ номера: «ауд. А-101», «A 101» и «а101» совпадают, а «1-101» и «11-01» — нет."""
    text = " ".join(_ROOM_WORDS.sub(" ", norm(to_text(value))).translate(_LATIN).split())
    return re.sub(r"(?<=[^\W\d_]) (?=\d)|(?<=\d) (?=[^\W\d_])", "", text)


@lru_cache(maxsize=None)
def has(text: str, words: str) -> bool:
    """Есть ли в тексте одно из слов через запятую. «лаб…» — любое слово, которое так начинается, «лр» — слово целиком."""
    stems = [(norm(w.strip(" .…")), w.strip().endswith(("…", "..."))) for w in words.split(",")]
    return any(re.search(rf"\b{re.escape(stem)}" + ("" if begins else r"\b"), norm(text)) for stem, begins in stems if stem)


_TOTALS = re.compile(r"(?:итого|всего|барлығы|жиыны)\b")
_SECTION = re.compile(r"(?:\d|[ivx]+) курс|курс \d|(?:факультет|кафедра|корпус|здание|институт|школа|высшая школа)\b")


def is_service(r: dict) -> bool:
    """Итоговая строка, подпись «Диспетчер ______» или заголовок раздела «2 курс» — не данные."""
    texts = [to_text(v) for key, v in r.items() if key != ROW and norm(v)]
    return any(_TOTALS.match(norm(t)) or "___" in t for t in texts) or (len(texts) == 1 and bool(_SECTION.match(norm(texts[0]))))


def people_count(value):
    """«25», «25 чел.», «30 мест» → 25, 25, 30."""
    hit = re.fullmatch(r"(\d+)\s*(?:чел|мест|студ|пос|орын|адам)[\w. ]*", to_text(value), re.I)
    return to_decimal(hit[1] if hit else value)


def parse_sub(value) -> str:
    """«1», «1-я», «1 подгр.» → «1». «Все», «обе», «1, 2» — это вся группа."""
    text = norm(to_text(value))
    if text in ("", "0", "нет") or starts(text, "все", "вся", "обе", "полн", "целая", "барлық"):
        return ""
    found = re.findall(r"\b(?:\d|[абab]|i{1,3})\b", re.sub(r"(?<=\d)\s?(?:я|ші|шы)\b", "", text))
    if len(found) > 1:
        return ""
    return str(_ROMAN.get(found[0], found[0])).translate(_LATIN) if found else code(text)


def starts(text: str, *stems: str) -> bool:
    return any(re.search(rf"\b{stem}", text) for stem in stems)


def _person(text: str) -> tuple[str, str]:
    """«доц. Образцов А. Б.» → («образцов а б», «»); полное имя → («образцов а б», «образцов аскар болатович»)."""
    words = [w for w in norm(_DEGREE.sub(" ", text)).split() if w not in _POSTS]
    head = next((i for i, w in enumerate(words) if len(w) > 1), 0)
    words = words[head:head + 1] + words[:head] + words[head + 1:]
    full = " ".join(words) if len(words) > 1 and len(words[1]) > 1 else ""
    return " ".join(words[:1] + [w[0] for w in words[1:]]), full


class People:
    """Одинаковые преподаватели. Полное имя, инициалы и одну фамилию сводим, только если такой человек в файле один."""

    def __init__(self, texts: list[str]):
        self.full, self.title = defaultdict(set), {}
        for text in texts:
            short, full = _person(text)
            self.full[short] |= {full} if full else set()
        longer = {s: [x for x in self.full if x.startswith(s + " ")] for s in self.full if s}
        self.same = {s: found[0] for s, found in longer.items() if len(found) == 1}      # «Образцов» → «образцов а б»

    def name(self, text: str) -> str:
        short, full = _person(text)
        short = self.same.get(short, short)
        key = full if full and len(self.full[short]) > 1 else short
        clean = _DEGREE.sub(" ", text)
        clean = " ".join(w for w in clean.split() if norm(w) not in _POSTS).strip(" ,.;")
        return self.title.setdefault(key, clean + ("." if re.search(r"\.\s*[^\W\d_]$", clean) else ""))


def split_people(text: str) -> list[str]:
    parts = re.split(r"[;\n/]|,(?=\s*[^\W\d_]{2})", text)
    return [p.strip() for p in parts if norm(p)]


# ---------- день, неделя, время ----------
def parse_day(value) -> int | None:
    text = norm(to_text(value))
    if text in "1234567" and len(text) == 1:
        return int(text)
    return next((n for start, n in _DAY_STARTS if text.startswith(start)), None)


def parse_weeks(value, count: int) -> frozenset[int] | None:
    """Номера недель семестра. Числитель — нечётные, знаменатель — чётные: так они не пересекаются."""
    every = frozenset(range(1, count + 1))
    odd, even = frozenset(range(1, count + 1, 2)), frozenset(range(2, count + 1, 2))
    if isinstance(value, (dt.date, dt.time)):
        return None                                        # Excel превратил «1-8» в дату
    text = norm(to_text(value))
    if not text or starts(text, "все", "кажд", "ежен", "обе", "барлық", "әр", "апта сайын"):
        return every
    bare = re.sub(r"\b(?:нед|апта)\w*", "", text).strip()
    first = bare in ("1", "1 я", "i", "ч", "чз", "ч з", "з ч") or starts(text, "чис", "нечет", "верх", "алым", "тақ")
    second = bare in ("2", "2 я", "ii", "з", "чз", "ч з", "з ч") or starts(text, "знам", "чет", "нижн", "бөлім", "жұп")
    if first or second:
        return every if first and second else odd if first else even
    found = frozenset()
    for a, b in re.findall(r"(\d+)(?:\s*[-–—]\s*(\d+))?", to_text(value)):
        found |= frozenset(range(int(a), int(b or a) + 1))
    return found if found and found <= every and not re.search(r"[^\W\d_]{2}", bare) else None


_CLOCK = re.compile(r"(?<!\d)([01]?\d|2[0-3])[:.]([0-5]\d)(?!\d)")
_CLOCK_DASH = re.compile(r"([01]?\d|2[0-3])[- ]?([0-5]\d)\s*[-–—]\s*([01]?\d|2[0-3])[- ]?([0-5]\d)")   # «8-30 – 9-50», «830-950»
_ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8}


def clocks(value) -> list[int]:
    if isinstance(value, dt.time):
        return [value.hour * 60 + value.minute]
    if isinstance(value, float) and 0 < value < 1:          # у ячейки снят формат времени
        return [round(value * 1440)]
    text = to_text(value)
    if hit := _CLOCK_DASH.fullmatch(text):
        return [int(hit[1]) * 60 + int(hit[2]), int(hit[3]) * 60 + int(hit[4])]
    return [int(h) * 60 + int(m) for h, m in _CLOCK.findall(text)]


def parse_pair(value) -> tuple[int, int] | None:
    """«2», «2 пара», «II», «1-2» → первая и последняя пара."""
    if isinstance(value, (dt.date, dt.time)):
        return None
    text = _CLOCK.sub(" ", to_text(value))
    numbers = [int(n) for n in re.findall(r"\d+", text)] or [n for w in norm(text).split() if (n := _ROMAN.get(w))]
    good = 1 <= len(numbers) <= 2 and 1 <= numbers[0] <= numbers[-1] <= 12
    return (numbers[0], numbers[-1]) if good else None


# ---------- файлы ----------
class Reader:
    """Собирает Book: сначала справочники, потом расписание и план."""

    def __init__(self, schedule: Path, rooms: Path, groups: Path, plan: Path | None, norms):
        self.norms, self.count = norms, int(norms.number("weeks"))
        self.book = Book(schedule.name)
        self.room_keys: dict[str, set[str]] = defaultdict(set)
        self.group_keys: dict[str, tuple[str, str]] = {}
        self.strict = True                 # в списке групп «ИС-24-1» — самостоятельная группа, а «ИС-24/1» — подгруппа
        self.places: dict[tuple, list[Lesson]] = defaultdict(list)
        self.strangers: dict[str, str] = {}                                      # аудитории не из списка
        self.listed: set[str] = set()                                            # группы из списка групп
        self.subjects: dict[str, str] = {}
        self.missing: dict[tuple[str, str], list[int]] = defaultdict(list)       # чего нет в справочнике → строки
        self._rooms(rooms)
        self._groups(groups)
        self.strict = False
        self._schedule(schedule)
        if plan:
            self._plan(plan)

    def doubt(self, file: str, rows, what: str, counted: bool = True) -> None:
        self.book.doubts.append(Doubt(file, tuple(rows), what, counted))

    def _data(self, path: Path, columns: tuple[Column, ...], merged_numbers: bool = False) -> list[dict]:
        """Строки файла без итогов, подписей и заголовков разделов: их номера попадут в примечание."""
        data, building = [], ""
        for r in read_table(path, columns, merged_numbers):
            if is_service(r):
                self.book.service.append((path.name, r[ROW]))
                if starts(norm(r.get("room")), "корпус", "здание"):               # «Корпус 2» над списком его аудиторий
                    building = to_text(r["room"])
                continue
            if building and not to_text(r["building"]):
                r["building"] = building
            data.append(r)
        return data

    def _rooms(self, path: Path) -> None:
        rows = [r for r in self._data(path, ROOMS) if code(r["room"])]
        many = Counter(code(r["room"]) for r in {(code(r["room"]), code(r["building"])): r for r in rows}.values())
        for r in rows:
            name, building = to_text(r["room"]), to_text(r["building"])
            if many[code(name)] > 1 and building:
                name = f"{name} ({building})"
            seats = people_count(r["seats"])
            room = Room(name, int(seats) if seats and seats > 0 else None, to_text(r["type"]), building)
            if name in self.book.rooms:
                same = self.book.rooms[name] == room
                self.doubt(path.name, [r[ROW]], f"аудитория {name} записана ещё раз" +
                           ("" if same else " с другими сведениями, взята первая запись"))
                continue
            if room.seats is None:
                self.doubt(path.name, [r[ROW]], f"у аудитории {name} не указана вместимость: места не проверены")
            self.book.rooms[name] = room
            for key in (code(r["room"]), code(f"{building} {r['room']}"), code(f"{to_text(r['room'])} {building}")):
                self.room_keys[key].add(name)

    def _groups(self, path: Path) -> None:
        for r in self._data(path, GROUPS):
            if not code(r["group"]):
                continue
            size = people_count(r["size"])
            group, sub = self._group(to_text(r["group"]))
            self.listed.add(group)
            if (group, sub) in self.book.sizes:
                self.doubt(path.name, [r[ROW]], f"группа {to_text(r['group'])} записана ещё раз, взята первая запись")
            elif size and size > 0:
                self.book.sizes[group, sub] = int(size)
            else:
                self.doubt(path.name, [r[ROW]], f"у группы {to_text(r['group'])} не указана численность: места "
                                                "не проверены")

    def _group(self, text: str) -> tuple[str, str]:
        """Группа и подгруппа. «ИС-24 (1 подгр.)» и «ИС-24/1» — часть группы ИС-24."""
        if found := self.group_keys.get(code(text)):
            return found
        hit = re.search(r"[\s,(/-]+(\d|[абab])\s*[-–]?\s*(?:я|ші)?\s*(?:подгр\w*|п/г|пг|топша|кіші топ)\.?\)?\s*$", text,
                        re.I) or re.search(r"[\s,(/-]*(?:подгр\w*|п/г|пг|топша)\.?\s*(\d|[абab])\)?\s*$", text, re.I)
        tail = re.search(r"\s*[/(]\s*(\d|[абab])\)?\s*$" if self.strict else r"\s*[/(.-]\s*(\d|[абab])\)?\s*$", text, re.I)
        if not hit and tail and code(text[:tail.start()]) in self.group_keys:
            hit = tail
        if hit and text[:hit.start()].strip():
            whole = self.group_keys.setdefault(code(text[:hit.start()]), (text[:hit.start()].strip(), ""))[0]
            return whole, hit.group(1).lower().translate(_LATIN)
        return self.group_keys.setdefault(code(text), (text.strip(), ""))

    def _group_cell(self, text: str) -> list[tuple[str, str]]:
        """Несколько групп в одной ячейке: «ИС-24, ИС-25», «ИС-24, 25», «ИС-24/ИС-25»."""
        parts = [p.strip() for p in re.split(r"[,;+\n]|\sи\s", text) if norm(p)]
        slashed = [p.strip() for p in text.split("/") if norm(p)]
        spaced = text.split()
        for some in (slashed, spaced):
            if len(some) > 1 and all(code(p) in self.group_keys for p in some):
                parts = some
        result = []
        for part in parts:
            if part.isdigit() and result and code(part) not in self.group_keys:
                part = re.sub(r"\d+\D*$", part, result[-1][0])
            if re.fullmatch(r"\D*\d?\D*(?:подгр\w*|п/г|пг)\.?\D*\d?", part, re.I) and result:
                result[-1] = self._group(f"{result[-1][0]} {part}")                # «ИС-24, 1 подгруппа»
            else:
                result.append(self._group(part))
        return result

    def _room(self, value, building) -> str:
        """Название аудитории из справочника; пусто, если аудитория не указана или её номер есть в двух корпусах."""
        text = to_text(value)
        for key in (code(f"{to_text(building)} {text}"), code(text)) if to_text(building) else (code(text),):
            if len(names := self.room_keys.get(key, ())) == 1:
                return next(iter(names))
        if len(names) > 1:
            self.missing["double", text].append(self.row)
            return ""
        if not code(text):
            self.missing["empty", ""].append(self.row)
            return ""
        if not has(text, self.norms.text("virtual_rooms")):
            text = self.strangers.setdefault(code(text), text)
            self.missing["room", text].append(self.row)
        return text

    def _schedule(self, path: Path) -> None:
        rows = self._data(path, SCHEDULE, merged_numbers=True)       # числа здесь — номера пар и аудиторий, не количества
        rows = self._drop_empty(self._fill_days(rows))
        people = People([p for r in rows for p in split_people(to_text(r["teacher"]))])
        parsed = []
        for r in rows:
            self.row = r[ROW]
            time = [m for key in ("time", "end", "pair") for m in clocks(r[key])][:2]
            pair = parse_pair(r["pair"]) or (None if time or "-" in to_text(r["time"]) else parse_pair(r["time"]))
            day, weeks = parse_day(r["day"]), parse_weeks(r["week"], self.count)
            problems = [text for bad, text in (
                (day is None, f"день «{to_text(r['day'])}» не распознан" if to_text(r["day"]) else "не указан день"),
                (weeks is None, f"неделя «{to_text(r['week'])}» не распознана (в семестре недель: {self.count})"),
                (not norm(r["group"]), "не указана группа"), (not norm(r["subject"]), "не указана дисциплина"),
                (not time and not pair, "не распознаны время и номер пары"),
                (len(time) == 2 and time[0] >= time[1], "время окончания раньше начала")) if bad]
            if problems:
                self._skip(r, "; ".join(problems))
            else:
                parsed.append((r, day, weeks, time, pair))
        self.book.timed = any(time for *_, time, _ in parsed)
        usual = self._usual_times(parsed)
        for r, day, weeks, time, pair in parsed:
            self.row = r[ROW]
            if span := self._span(day, time, pair, usual):
                self._add(r, day, span, weeks, people)
            else:
                self._skip(r, f"для пары {pair[0]} нигде в файле не указано время")
        self._tell_missing()

    def _fill_days(self, rows: list[dict]) -> list[dict]:
        """День часто пишут один раз над группой строк. Одиночный пропуск не заполняем: это может быть ошибка."""
        blank = sum(not to_text(r["day"]) for r in rows)
        alone = any(self._only_day(r) for r in rows)                           # «Понедельник» отдельной строкой
        if blank * 2 <= len(rows) and not alone:
            return rows
        last = None
        for r in rows:
            self.book.days_filled += not to_text(r["day"]) and last is not None
            r["day"] = last = r["day"] if to_text(r["day"]) else last
        return rows

    @staticmethod
    def _only_day(r: dict) -> bool:
        return parse_day(r["day"]) is not None and not any(norm(v) for key, v in r.items() if key not in (ROW, "day"))

    def _drop_empty(self, rows: list[dict]) -> list[dict]:
        """Пара без дисциплины, преподавателя и аудитории — свободная клетка расписания, а не ошибка."""
        empty = [r for r in rows if not any(norm(r[key]) for key in ("subject", "teacher", "room"))]
        self.book.service += [(self.book.file, r[ROW]) for r in empty]
        return [r for r in rows if any(norm(r[key]) for key in ("subject", "teacher", "room"))]

    def _skip(self, r: dict, what: str) -> None:
        self.doubt(self.book.file, [r[ROW]], what + ": строка не проверена", counted=False)
        for group, _ in self._group_cell(to_text(r["group"])):
            self.book.skipped.append((r[ROW], group, self._subject(r["subject"])))

    def _usual_times(self, parsed: list) -> dict:
        """Когда идёт пара: по строкам, где есть и номер, и время. Ключи (день, пара), (0, пара) и начало занятия."""
        votes: dict = defaultdict(Counter)
        for _, day, _, time, pair in parsed:
            if len(time) == 2:
                votes["start", time[0]][tuple(time)] += 1
                if pair and pair[0] == pair[1]:
                    votes[day, pair[0]][tuple(time)] += 1
                    votes[0, pair[0]][tuple(time)] += 1
        self.votes = votes
        usual = {key: max(found, key=lambda t: (found[t], t)) for key, found in votes.items()}
        self.book.pairs = {(day, *usual[day, n]): n for day, n in usual if isinstance(day, int) and day}
        for (day, n), time in usual.items():
            if day == 0:
                for d in range(1, 8):
                    self.book.pairs.setdefault((d, *time), n)
        return usual

    def _span(self, day: int, time: list[int], pair, usual: dict) -> tuple[int, int] | None:
        if not self.book.timed:
            return pair[0] * 100, pair[1] * 100 + 80
        if len(time) == 2:
            normal = usual.get((day, pair[0])) if pair and pair[0] == pair[1] else None
            if normal and normal[0] != time[0] and self.votes[day, pair[0]][normal] > 1:
                self.doubt(self.book.file, [self.row], f"у пары {pair[0]} в этот день другое время "
                           f"({self.book.when(day, *normal, with_day=False)}): проверка идёт по времени из строки")
            return time[0], time[1]
        if time:
            if known := usual.get(("start", time[0])):
                return known
            self.book.short_end.append(self.row)
            return time[0], time[0] + int(self.norms.number("academic_hour"))
        first, last = (usual.get((day, n)) or usual.get((0, n)) for n in pair)
        return (first[0], last[1]) if first and last else None

    def _subject(self, value) -> str:
        text = " ".join(to_text(value).split())
        return self.subjects.setdefault(norm(text), text)

    def _add(self, r: dict, day: int, span: tuple[int, int], weeks: frozenset[int], people: People) -> None:
        names = split_people(to_text(r["teacher"]))
        known = [people.name(n) for n in names if not has(n, self.norms.text("no_teacher"))]
        if not known:
            self.missing["teacher", ""].append(r[ROW])
        room, sub = self._room(r["room"], r["building"]), parse_sub(r["sub"])
        for group, own in self._group_cell(to_text(r["group"])):
            if group not in self.listed:
                self.missing["group", group].append(r[ROW])
            lesson = Lesson(r[ROW], day, *span, weeks, group, own or sub, self._subject(r["subject"]),
                            to_text(r["kind"]), tuple(sorted(set(known))), room)
            seen = self.places[lesson.group, lesson.sub, lesson.subject, lesson.teachers, room, day, span]
            if same := next((x for x in seen if weeks <= x.weeks), None):
                self.book.repeats.append((r[ROW], same.row))
            else:
                seen.append(lesson)
                self.book.lessons.append(lesson)

    def _tell_missing(self) -> None:
        texts = {"double": "номер «{}» есть в нескольких корпусах, укажите корпус: аудитория не проверена",
                 "empty": "не указана аудитория", "teacher": "не указан преподаватель",
                 "room": "аудитории «{}» нет в списке: места и тип не проверены",
                 "group": "группы «{}» нет в списке: места не проверены"}
        for (what, name), rows in self.missing.items():
            self.doubt(self.book.file, dict.fromkeys(rows), texts[what].format(name))

    def _plan(self, path: Path) -> None:
        self.book.plan_file = path.name
        for r in self._data(path, PLAN):
            count = to_decimal(r["count"])
            if count is None or not norm(r["group"]) or not norm(r["subject"]):
                self.doubt(path.name, [r[ROW]], "в строке плана нет группы, дисциплины или числа занятий", counted=False)
                continue
            for group, _ in self._group_cell(to_text(r["group"])):
                key = (group, self._subject(r["subject"]))
                before, rows = self.book.plan.get(key, (Fraction(0), ()))
                self.book.plan[key] = before + Fraction(count), (*rows, r[ROW])
