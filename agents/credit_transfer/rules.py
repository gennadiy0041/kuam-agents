"""Перезачёт кредитов: разбор строк, сопоставление с планом, академическая разница. Без файлов и сети."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from difflib import SequenceMatcher
from functools import lru_cache
from os.path import commonprefix

from kuam_core.contract import InputError
from kuam_core.tables import ROW, norm, to_decimal, to_text

from .personal import is_number

PASS, FAIL, UNCLEAR = "положительная", "ниже проходной", "непонятна"
CREDIT, BOARD, LOW = "засчитать", "решает комиссия", "оценка ниже проходной"
REPEAT, DONE, REFUSED, OUT = "повтор", "дисциплина уже закрыта", "комиссия ранее отказала", "нет в плане"
TRANSFER, RESTORE, COLLEGE = "перевод", "восстановление", "после колледжа"
ZERO = Decimal(0)

_LATIN = str.maketrans("acekmhoptxybi", "асекмнортхуві")          # «Cоциология» с латинской C
_CYRILLIC = str.maketrans("АВСЕХКМНОРТУ−–", "ABCEXKMHOPTY--")     # оценка «В+» и код «ИК 1101» русскими буквами
_ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8"}
_STOP = set("и в во на по для с к о об из the and of in to for мен және бен пен".split())
_WEAK = ("основ", "введен", "теори", "общая", "общий", "современ", "высш", "курс", "негіз", "кіріспе", "жалпы", "жоғары")
_LETTER = re.compile(r"(?<![^\W\d_])(FX|[A-DF])(?![^\W\d_])\s?([+-]?)")
_BAD_WORDS = re.compile(r"\bне ?(?:уд|зач|аттест|яв)|\bfail|\bқанағаттанарлықсыз|\bесептелмеді")
_GOOD_WORDS = re.compile(r"\b(?:отл|хор|удовл|зачет|зачт|засчит|pass|үздік|өте жақсы|жақсы|қанағаттанарлық\b|сынақ|есептелді)")
# «Итоговая аттестация» — дисциплина плана, а не строка «Итого»
_TOTALS = re.compile(r"(?:итого|всего|барлығы|жиыны|средний балл|орташа балл|gpa|общее количество)\b")
_HEADS = ("цикл", "модуль", "компонент", "общеобразоват", "базовы", "профилирующ", "обязательн", "вузовск",
          "дополнительн")
# заголовок раздела с суммой кредитов: «Цикл базовых дисциплин — 112». «Компонент по выбору, 5 кр., 4 семестр» — это
# место в плане, поэтому такая строка считается заголовком, только если семестра в ней нет
_SECTION = re.compile(r"цикл |(?:общеобразоват|базовы|профилирующ|обязательн|вузовск)\w* (?:\w+ )?(?:дисциплин|компонент|цикл)|"
                      r"(?:жалпы білім беретін|базалық|бейіндеуші) пәндер|міндетті компонент")
_SEMESTER = re.compile(r"(?:(\d{1,2}|[iv]+)(?: ?(?:й|ый|ой|ий|ші|шы))? семестр\w*|семестр\w* (\d{1,2}|[iv]+))"
                       r"(?: (?:осен|весен|күзгі|көктемгі)\w*)?")
_COURSE = re.compile(r"\b(\d|[iv]+)(?:\s*-?\s*(?:й|ый|ой|ий|ші|шы))?\s*курс[ыае]?\b|\bкурс\s*(\d|[iv]+)\b")
_YEAR = re.compile(r"\b(20\d\d)(?:\s*[-–—/]\s*(?:20)?\d\d|\s20\d\d)?\b(?:\s*(?:уч|акад|оқу)\w*\.?)?"
                   r"(?:\s*(?:год|жыл)\w*|\s*гг?\b)?\.?")
_UNITS = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:кр|cr|ects|акад|кредит)[\w. ]*", re.I)


# ---------- названия, коды, семестры ----------
@lru_cache(maxsize=None)
def words_of(name: str) -> tuple[str, ...]:
    """Слова названия в одном виде: «Математика II» и «математика-2» дают одно и то же."""
    words = []
    for w in norm(name.replace("#", " sharp ")).split():
        roman = _ROMAN.get(w.replace("і", "i"))
        words.append(roman or (w.translate(_LATIN) if re.search("[а-яәғқңөұүһі]", w) else w))
    return tuple(words)


def name_key(name: str) -> str:
    return " ".join(words_of(name))


def code_key(code: str) -> str:
    return re.sub(r"[\W_]", "", code.upper().translate(_CYRILLIC))


@lru_cache(maxsize=None)
def same_word(a: str, b: str) -> bool:
    """«Программирование» и «программирования» — одно слово, «микроэкономика» и «макроэкономика» — разные."""
    if a == b:
        return True
    if a[:2] != b[:2] or min(len(a), len(b)) < 4:
        return False
    ending = abs(len(a) - len(b)) <= 3 and len(commonprefix((a, b))) >= min(len(a), len(b)) - 1
    return ending or SequenceMatcher(None, a, b).ratio() > 0.81


@lru_cache(maxsize=None)
def similarity(a: str, b: str) -> tuple[float, tuple[str, ...]]:
    """Доля общих слов в двух названиях и сами слова. Разные номера («Математика 1» и «2») — разные дисциплины."""
    left, right = ([w for w in words_of(x) if w not in _STOP] for x in (a, b))
    numbers = [{w for w in x if w.isdigit()} for x in (left, right)]
    if all(numbers) and numbers[0] != numbers[1]:
        return 0.0, ()
    left, right = ([w for w in x if not w.isdigit()] for x in (left, right))
    total, common, rest = sum(map(_weight, left + right)), [], list(right)
    score = 0.0
    for w in left:
        if twin := next((r for r in rest if same_word(w, r)), None):
            rest.remove(twin)
            common.append(twin)
            score += _weight(w) + _weight(twin)
    if not any(_weight(w) == 1 for w in common):
        return 0.0, ()
    return score / total, tuple(common)


def _weight(word: str) -> float:
    return 0.3 if word.startswith(_WEAK) else 1.0


def semesters(value) -> list[int]:
    """«3», «III», «1-2», «1, 2» → номера семестров. Excel превращает «1,2» в число 1.2, это тоже читается."""
    text = _COURSE.sub(" ", _YEAR.sub(" ", to_text(value).lower().replace("і", "i"))).strip(" ,;.()")
    text = re.sub(r"\b[iv]+\b", lambda m: _ROMAN.get(m.group(), m.group()), text)
    if span := re.fullmatch(r"\s*(\d{1,2})\s*[-–—]\s*(\d{1,2})\s*(?:сем\w*\.?)?\s*", text):
        first, last = int(span[1]), int(span[2])
        return list(range(first, last + 1)) if 0 < first <= last <= 12 else []
    return [n for n in dict.fromkeys(int(x) for x in re.findall(r"\d+", text)) if 0 < n <= 12]


def course_of(value) -> int | None:
    """«2 курс», «II курс», 2 → 2."""
    text = to_text(value).lower().replace("і", "i")
    hit = _COURSE.search(text)
    text = (hit[1] or hit[2]) if hit else text
    text = _ROMAN.get(text, text)
    return int(text) if re.fullmatch(r"[1-7]", text) else None


def target_of(value) -> int:
    """На какой семестр зачисляют. «2 курс» — это 3-й семестр."""
    course = course_of(value) if "курс" in norm(value) else None
    term = (semesters(value) or [0])[0]
    return term if not course or term > 2 else course * 2 - 2 + max(term, 1)


def number_terms(rows: list[dict]) -> bool:
    """Сквозной номер семестра. В файле бывает «2 курс, 1 семестр» или «2026-2027, 1 семестр»: это 3-й семестр.

    Пересчитываем, только если нумерация точно начинается заново каждый год: номер мал для своего курса.
    """
    years = [int(y[1]) if (y := _YEAR.search(f"{to_text(r.get('school_year'))} {to_text(r['semester'])}")) else None
             for r in rows]
    first = min((y for y in years if y), default=0)
    found = []
    for r, year in zip(rows, years):
        inside = course_of(r["semester"]) if "курс" in norm(r["semester"]) else None
        course = course_of(r.get("study_year")) or inside or (year - first + 1 if year else None)
        found.append((r, course, semesters(r["semester"])))
    known = [(course, n) for _, course, terms in found if course for n in terms]
    again = all(n <= 3 for _, n in known) and any((n + 1) // 2 < course for course, n in known)
    for r, course, terms in found:
        if again and course and terms:                                    # третий семестр года — летний
            r["semester"] = ", ".join(str(course * 2 - 2 + min(n, 2)) for n in terms)
    return again


def credits_of(r: dict) -> Decimal | None:
    """Кредиты строки. Рядом с казахстанскими кредитами старого образца бывает графа ECTS: план считают в ней."""
    for value in (r.get("ects"), r["credits"]):
        number = to_decimal(value)
        if number is None and (hit := _UNITS.fullmatch(to_text(value))):
            number = to_decimal(hit[1])
        if number is not None:
            return number
    return None


# ---------- оценки ----------
def read_grade(texts: list[str], small: bool, low: Decimal, letters: set[str]) -> str:
    """Положительная оценка или нет. Буква, балл и слово должны говорить одно и то же, иначе решает человек.

    small — все числа заявления не больше 5, то есть это пятибалльная шкала или GPA: там 3 и выше положительны всегда.
    """
    verdicts = set()
    for text in texts:
        plain = norm(text)
        if _BAD_WORDS.search(plain) or plain == "np":
            verdicts.add(FAIL)
        elif _GOOD_WORDS.search(plain) or plain == "p":
            verdicts.add(PASS)
        for letter, sign in _LETTER.findall(text.upper().translate(_CYRILLIC)):
            verdicts.add(PASS if letter + sign in letters else FAIL if letter in ("F", "FX") else UNCLEAR)
        verdicts |= {v for n in _numbers(text) if (v := _by_number(n, small, low))}
    return verdicts.pop() if len(verdicts) == 1 else UNCLEAR


def _numbers(text: str) -> list[Decimal]:
    text = re.sub(r"(?:/|\bиз)\s*(?:100|5|4)(?:[.,]0+)?(?![\d.,])", " ", text)            # «85/100», «4 из 5»
    return [Decimal(n.replace(",", ".")) for n in re.findall(r"\d+(?:[.,]\d+)?", text)]


def _by_number(n: Decimal, small: bool, low: Decimal) -> str | None:
    if n == 0:
        return FAIL
    if n > 5:
        return UNCLEAR if n > 100 else PASS if n >= low else FAIL
    return PASS if small and n >= 3 else None                         # «2» — это «неуд» или GPA 2,0: не угадываем


def letters_of(text: str) -> set[str]:
    return {a + b for a, b in _LETTER.findall(text.upper().translate(_CYRILLIC))}


# ---------- строки файлов ----------
@dataclass
class Course:
    name: str
    code: str
    credits: Decimal | None
    grade: str                    # как записано в файле
    state: str                    # PASS | FAIL | UNCLEAR
    semester: str
    term: int | None
    place: str                    # откуда транскрипт
    file: str
    row: int

    @property
    def key(self) -> str:
        return name_key(self.name)


@dataclass
class Application:
    number: str
    base: str = ""                # перевод, восстановление, после колледжа или пусто
    target: int = 0               # на какой семестр зачисляют
    courses: list[Course] = field(default_factory=list)
    assumed: bool = False         # семестра зачисления в файле нет, взят параметр запуска

    @property
    def title(self) -> str:
        return self.number if self.number.startswith("без номера") else f"№ {self.number}"


@dataclass(frozen=True)
class PlanRow:
    code: str
    name: str
    name_kk: str
    credits: Decimal
    cycle: str
    component: str
    semester: int | None
    row: int


@dataclass(frozen=True)
class Memo:
    """Прежнее решение комиссии: дисциплина из транскрипта соответствует дисциплине плана или нет."""
    name: str
    target: str
    code: str
    allowed: bool
    protocol: str
    place: str
    row: int


@dataclass(frozen=True)
class Doubt:
    file: str
    row: int
    what: str


def base_of(value) -> str:
    text = norm(value)
    for words, base in ((("коллед", "типо", "техническ"), COLLEGE), (("восстан", "қайта қабыл"), RESTORE),
                        (("перев", "ауыс"), TRANSFER)):
        if any(w in text for w in words):
            return base
    return ""


def _period(text: str) -> dict[str, str]:
    """«1 семестр», «2 курс», «2026-2027 уч. год, 1 семестр» над дисциплинами. Пусто — это не заголовок периода."""
    year, course = _YEAR.search(text), _COURSE.search(text)
    rest = " ".join(_COURSE.sub(" ", _YEAR.sub(" ", text)).split())
    term = _SEMESTER.fullmatch(rest)
    if rest and not term:
        return {}
    found = {"school_year": year and year[1], "study_year": course and (course[1] or course[2]),
             "semester": term and (term[1] or term[2])}
    return {key: value for key, value in found.items() if value}


def _heading(r: dict, keys: tuple[str, ...]) -> dict[str, str] | None:
    """None — обычная строка. Словарь — служебная: итог, номера колонок, название цикла или период («1 семестр»)."""
    texts = {k: norm(r.get(k)) for k in keys if norm(r.get(k))}
    if not texts or any(_TOTALS.match(t) for t in (*texts.values(), norm(r.get("case")))) or \
            (len(texts) > 3 and all(t.isdigit() for t in texts.values())):
        return {}
    words = [t for k, t in texts.items() if to_decimal(r[k]) is None]           # рядом с заголовком пишут сумму кредитов
    if len(words) == 1 and (len(texts) == 1 or norm(r.get("semester")) != words[0]) and (found := _period(words[0])):
        return found
    name, credits = texts.get("name", ""), to_decimal(r.get("credits"))
    if len(texts) == 1 and words and words[0].startswith(_HEADS):
        return {}
    if _SECTION.match(name) and not re.search(r"\d", texts.get("code", "")) and not texts.get("grade"):
        return {}
    return {} if name.startswith("компонент") and set(texts) == {"name", "credits"} and credits and credits > 12 else None


def _split(rows: list[dict], keys: tuple[str, ...]) -> tuple[list[dict], list[int]]:
    """Отделить служебные строки. Семестр и курс из заголовка получают строки под ним, до следующего студента."""
    last = max((i for i, r in enumerate(rows) if norm(r["credits"]) or norm(r.get("grade"))), default=len(rows))
    data, service, period, student, fresh = [], [], {}, "", False
    for i, r in enumerate(rows):
        found = _heading(r, keys)
        if found is None and i > last and not any(norm(r.get(k)) for k in ("case", "semester", "points")):
            found = {}                                                          # подпись под таблицей
        if found is not None:
            service.append(r[ROW])
            if found:                                                           # новый курс начинает счёт семестров заново
                period = {**period, **found} if set(found) == {"semester"} else found
            fresh = fresh or bool(found)
            continue
        case = norm(r.get("case")) or student
        period = period if fresh or case == student else {}
        student, fresh = case, False
        for key, value in period.items():
            r[key] = r[key] if to_text(r.get(key)) else value
        data.append(r)
    return data, service


def fill_cases(rows: list[dict]) -> int:
    """Номер заявления часто пишут один раз над группой строк. Одиночный пропуск не заполняем: это может быть ошибка."""
    blank = [r for r in rows if not norm(r["case"])]
    if len(blank) * 2 <= len(rows) or len({norm(r["case"]) for r in rows}) < 3:
        return 0
    last, count = None, 0
    for r in rows:
        if norm(r["case"]):
            last = r
        elif last and norm(r["name"]):
            r.update({key: r[key] if to_text(r[key]) else last[key] for key in ("case", "base", "place", "target")})
            count += 1
    return count


def parse_transcript(rows: list[dict], file: str, target: int, low: Decimal, letters: set[str],
                     apps: dict[str, Application]) -> tuple[list[Doubt], list[int]]:
    """Дополнить заявления строками файла. Вернуть строки, которые не разобраны, и служебные строки."""
    rows, skipped = _split(rows, ("code", "name", "credits", "grade", "points", "semester"))
    numbers = {norm(r["case"]): to_text(r["case"]) for r in rows if norm(r["case"])}
    nameless = f"без номера («{file}»)"
    only = next(iter(numbers.values())) if len(numbers) == 1 else "" if numbers else nameless
    found, doubts, students = [], [], {}
    for r in rows:
        case = (to_text(r["case"]) or only).removeprefix("№").strip()
        students.setdefault(norm(case), []).append(r)
        name, credits = to_text(r["name"]), credits_of(r)
        texts = [t for t in (to_text(r["grade"]), to_text(r["points"])) if t.strip(" -–—")]
        if problem := ("не указан номер заявления" if not case else "нет названия дисциплины" if not name else
                       "нет ни кредитов, ни оценки" if credits is None and not texts else ""):
            doubts.append(Doubt(file, r[ROW], problem))
            continue
        if case != nameless and not is_number(case):
            raise InputError(f"Файл «{file}» не принят. Строка {r[ROW]}: в графе с номером заявления стоит не номер. "
                             "Подойдёт «2027-031», «ПО-24-1» или «Заявление № 15»: не больше 10 цифр, без ФИО, ИИН, "
                             "телефона и даты рождения.")
        found.append((case, r, name, credits if credits and credits > 0 else None, texts))
    for group in students.values():
        number_terms(group)
    large = {norm(case) for case, *_, texts in found for t in texts for n in _numbers(t) if n > 5}
    for case, r, name, credits, texts in found:
        app = apps.setdefault(norm(case), Application(case))
        app.base = app.base or base_of(r["base"])
        app.target = app.target or target_of(r["target"])
        label = to_text(r["semester"]) or to_text(r.get("school_year")) or to_text(r.get("study_year"))
        state = read_grade(texts, norm(case) not in large, low, letters)
        app.courses.append(Course(name, to_text(r["code"]), credits, ", ".join(texts) or "не указана", state, label,
                                  (semesters(r["semester"]) or [None])[0], to_text(r["place"]), file, r[ROW]))
    for app in apps.values():
        app.assumed = app.assumed or not app.target
        app.target = app.target or target
    return doubts, skipped


def is_elective(component: str) -> bool:
    return norm(component).startswith(("кв", "компонент по выбору", "по выбору", "электив", "тк", "таңдау"))


class Plan:
    """Учебный план. Строки с одним названием — части одной дисциплины, поэтому они собраны в группы."""

    def __init__(self, rows: list[PlanRow]):
        self.rows = rows
        self.groups: dict[str, list[PlanRow]] = {}
        self.names: dict[str, list[str]] = {}         # любое название → группы плана
        self.codes: dict[str, str] = {}
        for r in rows:
            key = name_key(r.name)
            self.groups.setdefault(key, []).append(r)
            self.codes.setdefault(code_key(r.code), key)
            for name in self.variants(r):
                groups = self.names.setdefault(name_key(name), [])
                if key not in groups:
                    groups.append(key)
        self.codes.pop("", None)

    @staticmethod
    def variants(r: PlanRow) -> list[str]:
        """Название, казахское название и дисциплины на выбор: «Веб-технологии / Компьютерная графика»."""
        names = [n for n in (r.name, r.name_kk) if n]
        if is_elective(r.component) or (not r.component and " / " in r.name):
            names += [part.strip() for n in list(names) for part in re.split(r"/|;|\n", n) if len(part.strip()) > 3]
        return list(dict.fromkeys(names))

    def find(self, name: str, code: str) -> list[str]:
        return self.names.get(name_key(name)) or [g for g in (self.codes.get(code_key(code)),) if g]

    def single_electives(self, target: int) -> list[int]:
        """Строки КВ прошлых семестров, похожие на варианты одного выбора: тот же семестр и те же кредиты."""
        same: dict[tuple, list[int]] = {}
        for r in self.rows:
            if is_elective(r.component) and r.semester and r.semester < target and "/" not in r.name:
                same.setdefault((r.semester, r.credits), []).append(r.row)
        return [row for rows in same.values() if len(rows) > 1 for row in rows]


def parse_plan(rows: list[dict], file: str) -> tuple[list[PlanRow], list[Doubt], list[int], list[int]]:
    """Строки плана, сомнительные строки, служебные строки и строки, разделённые по семестрам."""
    rows, skipped = _split(rows, ("code", "name", "credits", "semester"))
    number_terms(rows)
    plan, doubts, split, seen = [], [], [], set()
    for r in rows:
        name, credits = to_text(r["name"]), credits_of(r)
        if not name or credits is None or credits <= 0:
            doubts.append(Doubt(file, r[ROW], "нет названия дисциплины" if not name else
                                f"«{name}»: не указаны кредиты"))
            continue
        code, terms = to_text(r["code"]), semesters(r["semester"])
        repeat = (code_key(code), name_key(name), credits, tuple(terms))
        if repeat in seen:
            doubts.append(Doubt(file, r[ROW], f"«{name}»: строка повторяется, учтена один раз"))
            continue
        seen.add(repeat)
        if not terms:
            doubts.append(Doubt(file, r[ROW], f"«{name}»: не указан семестр, в разницу не вошла"))
        share = credits / max(len(terms), 1)
        if len(terms) > 1 and share % Decimal("0.5"):          # поровну не делится: считаем по последнему семестру
            terms, share = terms[-1:], credits
        if len(terms) > 1:
            split.append(r[ROW])
        plan += [PlanRow(code, name, to_text(r["name_kk"]), share, to_text(r["cycle"]), to_text(r["component"]), term,
                         r[ROW]) for term in terms or [None]]
    return plan, doubts, skipped, split


def parse_memory(rows: list[dict], file: str, plan: Plan) -> tuple[list[Memo], list[Doubt]]:
    memory, doubts = [], []
    for r in rows:
        name, target, code, verdict = (to_text(r[k]) for k in ("name", "target", "code", "decision"))
        if not name and not target:
            continue
        word = norm(verdict)
        refused = word.startswith(("не ", "нет", "отказ", "отклон", "жоқ"))
        allowed = word.startswith(("да", "засч", "зач", "утв", "одобр", "соглас", "иә", "перезач"))
        if not name or not (target or code) or not plan.find(target, code):
            doubts.append(Doubt(file, r[ROW], f"«{name or target}»: пары нет в этом плане" if name else "нет названия"))
        elif not (refused or allowed):
            doubts.append(Doubt(file, r[ROW], f"«{name}»: решение не понято или не внесено, строка не применена"))
        else:
            memory.append(Memo(name, target, code, allowed, to_text(r["protocol"]), to_text(r["place"]), r[ROW]))
    return memory, doubts


# ---------- сопоставление ----------
@dataclass
class Slot:
    """Строка плана в одном заявлении: чем закрыта и сколько осталось."""
    row: PlanRow
    past: bool
    got: list[tuple[Course, Decimal]] = field(default_factory=list)
    maybe: list[tuple[Course, Decimal]] = field(default_factory=list)

    @property
    def credited(self) -> Decimal:
        return sum((n for _, n in self.got), ZERO)

    @property
    def pending(self) -> Decimal:
        return sum((n for _, n in self.maybe), ZERO)

    @property
    def owed(self) -> Decimal:
        return self.row.credits - self.credited - self.pending


@dataclass
class Mark:
    """Что предлагается по одной строке транскрипта."""
    course: Course
    state: str = ""
    why: str = ""
    groups: list[str] = field(default_factory=list)
    kind: str = ""                # exact | code | similar | other: по какому признаку нашлась пара
    score: float = 1.0
    twin: bool = False            # то же название без семестра: повтор это или вторая часть, по файлу не понять
    credited: Decimal = ZERO
    pending: Decimal = ZERO
    slots: list[Slot] = field(default_factory=list)


@dataclass
class Case:
    app: Application
    slots: list[Slot]
    marks: list[Mark]

    def total(self, name: str, past: bool | None = None) -> Decimal:
        return sum((getattr(s, name) for s in self.slots if past is None or s.past == past), ZERO)

    @property
    def plan_past(self) -> Decimal:
        return sum((s.row.credits for s in self.slots if s.past), ZERO)

    @property
    def owed(self) -> list[Slot]:
        return [s for s in self.slots if s.past and s.owed > 0]

    def of(self, *states: str) -> list[Mark]:
        return [m for m in self.marks if m.state in states]


def assess(app: Application, plan: Plan, memory: list[Memo], level: float, college_auto: bool = False) -> Case:
    """Сначала бесспорные совпадения, затем на оставшиеся места — предложения комиссии."""
    slots = [Slot(r, bool(r.semester and r.semester < app.target)) for r in plan.rows]
    places: dict[str, list[Slot]] = {}
    for s in sorted(slots, key=lambda s: s.row.semester or 99):
        places.setdefault(name_key(s.row.name), []).append(s)
    marks = [Mark(c) for c in app.courses]
    _repeats(marks)
    banned: dict[int, set[str]] = {}
    for m in marks:
        if not m.state:
            banned[id(m)] = _locate(m, app.base, plan, memory, college_auto)
    by_time = sorted(marks, key=lambda m: (m.course.term or 99, m.course.row))
    for m in by_time:
        if m.state == CREDIT:
            _pour(m, places, "got")
    for m in by_time:
        if not m.state:
            _propose(m, places, plan, level, banned[id(m)])
    order = {"exact": 0, "other": 0, "code": 1, "similar": 2}
    for m in sorted((m for m in by_time if m.state == BOARD), key=lambda m: (order[m.kind], -m.score)):
        _pour(m, places, "maybe")
    return Case(app, slots, marks)


def _repeats(marks: list[Mark]) -> None:
    """Ниже проходной — не засчитывать. Одно название в одном семестре — одна дисциплина."""
    seen: dict[tuple[str, str], Mark] = {}
    for m in sorted(marks, key=lambda m: (m.course.state != PASS, -(m.course.credits or 0), m.course.row)):
        c = m.course
        if c.state == FAIL:
            passed = any(o.course.key == c.key and o.course.state == PASS for o in marks)
            m.state, m.why = LOW, "есть положительная оценка в другой строке" if passed else f"оценка {c.grade}"
        elif first := seen.get((c.key, norm(c.semester))):
            if c.semester:
                m.state, m.why = REPEAT, f"та же дисциплина и семестр в строке {first.course.row}"
            m.twin = not c.semester
        else:
            seen[(c.key, norm(c.semester))] = m


def _locate(m: Mark, base: str, plan: Plan, memory: list[Memo], college_auto: bool) -> set[str]:
    """Найти пару по решениям комиссии, названию и коду. Вернуть группы плана, в которых комиссия отказала."""
    c, known = m.course, [x for x in memory if name_key(x.name) == m.course.key]
    yes, no = ([x for x in known if x.allowed == flag] for flag in (True, False))
    banned = {g for x in no for g in plan.find(x.target, x.code)}
    foreign = [x for x in yes if x.place and c.place and norm(x.place) != norm(c.place)]
    pair = [x for x in yes if x not in foreign] or foreign
    named = [g for g in plan.names.get(c.key, []) if g not in banned]
    coded = plan.codes.get(code_key(c.code)) if c.code else None
    sure = False
    if pair:
        m.groups = list(dict.fromkeys(g for x in pair for g in plan.find(x.target, x.code)))
        m.kind, protocol = "other", f", {pair[0].protocol}" if pair[0].protocol else ""
        if banned & set(m.groups):
            m.why = "в таблице соответствий есть и согласие, и отказ"
        elif pair == foreign:
            m.why = f"соответствие утверждено для другой организации: {pair[0].place}{protocol}"
        else:
            sure, m.why = True, f"утверждённое соответствие{protocol}"
    elif named:
        m.groups, m.kind, m.why = named, "exact", "название совпало" + (", код тоже" if coded in named else "")
        sure = base != COLLEGE or college_auto
        m.why += "" if sure else ", уровень образования другой"
    elif coded and coded not in banned:
        m.groups, m.kind, m.why = [coded], "code", "код совпал, название другое"
    if m.groups:
        gaps = ["оценка " + (c.grade if c.grade == "не указана" else f"непонятна: {c.grade}")] * (c.state != PASS)
        gaps += ["кредиты не указаны"] * (c.credits is None)
        gaps += ["название повторяется, а семестр не указан"] * m.twin
        m.kind = "other" if gaps else m.kind
        m.why = "; ".join([m.why, *gaps])
        m.state = CREDIT if sure and not gaps else BOARD
    return banned


def _propose(m: Mark, places: dict[str, list[Slot]], plan: Plan, level: float, banned: set[str]) -> None:
    """Похожее название никогда не засчитывается само: пару видит комиссия."""
    found = []
    for key, rows in plan.groups.items():
        score, common = max(similarity(m.course.name, name) for r in rows for name in plan.variants(r))
        if score >= level and key not in banned:
            found.append((any(s.credited < s.row.credits for s in places[key]), score, common, key))
    if not found:
        m.state, m.why = OUT, "похожего названия не нашлось"
        if banned:
            m.state, m.why = REFUSED, "в таблице соответствий есть отказ"
        return
    is_open, m.score, common, _ = max(found, key=lambda x: x[:2])
    m.groups = [key for *rank, _, key in found if rank == [is_open, m.score]]       # «Математика» → «Математика 1» и «2»
    m.kind, m.state = "similar", BOARD if is_open else DONE
    m.why = f"похожее название, общие слова: {', '.join(common)}"
    if m.course.state != PASS:
        m.why += f"; оценка {m.course.grade}"
    if m.course.credits is None:
        m.why += "; кредиты не указаны"


def _pour(m: Mark, places: dict[str, list[Slot]], where: str) -> None:
    """Разложить кредиты дисциплины по строкам плана. Каждый кредит используется один раз."""
    slots = [s for g in m.groups for s in places[g]]
    m.slots = slots[:1]
    left, used = m.course.credits, []
    for s in slots:
        free = s.row.credits - s.credited - (s.pending if where == "maybe" else 0)
        take = free if left is None else min(free, left)
        if take > 0:
            getattr(s, where).append((m.course, take))
            used.append((s, take))
            left = ZERO if left is None else left - take
    total = sum((n for _, n in used), ZERO)
    if used:
        m.slots = [s for s, _ in used]
    if where == "got":
        m.credited = total
    else:
        m.pending = total
    if not total:
        if where == "got" or all(s.credited >= s.row.credits for s in slots):
            m.state, m.why = DONE, "эту дисциплину плана уже закрыла другая строка"
        else:
            m.why += "; на это место есть и другая дисциплина"


def shaky_start(case: Case) -> list[Course]:
    """Непройденные дисциплины первого периода. Правила требуют завершить его полностью."""
    if case.app.base == COLLEGE:
        return []
    passed = {c.key for c in case.app.courses if c.state == PASS}
    return [c for c in case.app.courses if c.term == 1 and c.state == FAIL and c.key not in passed]
