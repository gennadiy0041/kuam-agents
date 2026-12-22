"""Расчёт запаса по лицензионным требованиям: доли, пороги, потребность, сценарий и сроки курсов.

Функции без файлов и сети. Доли хранятся дробями, поэтому сравнение с порогом идёт без округления.
"""

from __future__ import annotations

import calendar
import datetime as dt
import math
import re
from dataclasses import dataclass, replace
from decimal import Decimal
from fractions import Fraction

from kuam_core.contract import InputError
from kuam_core.norms import Norms
from kuam_core.privacy import PATTERNS
from kuam_core.tables import ROW, norm, to_date, to_decimal, to_text

LEVELS = {"bachelor": "бакалавриат", "master": "магистратура", "doctor": "докторантура"}
LEVEL_WORDS = {"бакалавр": "bachelor", "магистр": "master", "доктор": "doctor", "phd": "doctor"}
LEVEL_BY_DIGIT = {"6": "bachelor", "7": "master", "8": "doctor"}
LEVEL_PREFIX = {"bachelor": "6B", "master": "7M", "doctor": "8D"}
EMPLOYMENT = {**dict.fromkeys(("штатный", "штатная", "штат", "штатный преподаватель", "штатный сотрудник", "основной",
                               "основное место работы", "основная работа", "штаттық", "штаттық оқытушы",
                               "негізгі жұмыс орны"), True),
              **dict.fromkeys(("совместитель", "внешний совместитель", "совместительство", "по совместительству",
                               "внешнее совместительство", "қоса атқарушы", "сыртқы қоса атқарушы"), False)}
YES, NO = ("есть", "да", "имеется", "бар", "иә"), ("нет", "не имеет", "не имеется", "отсутствует", "без степени",
                                                   "без ученой степени", "не имеет степени",
                                                   "не имеет ученой степени", "жоқ")
WORDS = r"([а-яәғқңөұүһі]+ )*"
# После norm «к.п.н., доцент» выглядит как «к п н доцент», «п.ғ.к.» — как «п ғ к»
SCIENCE_DEGREE = re.compile(
    rf"((кандидат|канд|доктор|докт|д р) {WORDS}наук|[кд]( [а-я]{{1,6}})+ н|(доктор )?(философии )?phd( докторы?)?|"
    rf"доктор философии|доктор по профилю|{WORDS}(кандидаты|докторы)( phd)?|[а-яә]{{1,4}} ғ [кд])"
    r"( и| асс| ассоциированный| қауымдастырылған| доцент| профессор)*")
# «Магистр, докторант» и «магистр, доцент» сюда не входят: по таким записям решают кадры
NO_DEGREE = re.compile(rf"(магистр|бакалавр)(?!.*(доктор|phd|канд|соиск|доцент|профессор)).*|"
                       rf"{WORDS}(магистрі|бакалавры)")
TITLE = re.compile(r"((ассоциированный|қауымдастырылған) )?(доцент|профессор)( доцент)?")
OPEN_ENDED = re.compile(r"бессроч|неопредел|мерзімсіз|белгісіз")
ACTIONS = {"прием": "hire", "принять": "hire", "қабылдау": "hire", "уход": "leave", "увольнение": "leave",
           "кету": "leave", "защита": "promote", "получение степени": "promote", "қорғау": "promote"}
KINDS = {"доля со степенью": "degree", "со степенью": "degree", "доля штатных": "staff", "штатные": "staff"}
# Буквы в кодах «6В011» бывают и русскими: так они набраны в самом классификаторе
CODE = re.compile(r"\b([678])\s?[BВMМDД]\s?(\d{2,5})", re.I)
TOTALS = ("итого", "всего", "барлығы", "жиыны", "қорытынды")
PRIVATE_HEAD = re.compile(
    r"\b(иин|и и н|жсн|iin|индивидуальный идентификационный|рожд\w*|туған|туылған|возраст|жасы|фио|ф и о|т а ә|фамилия|"
    r"отчество|аты жөні|тегі|телефон\w*|зарплат\w*|заработн\w*|оклад\w*|жалақы\w*|рейтинг\w*|оценк\w*)\b")
IIN = [pattern for kind, pattern in PATTERNS if kind == "ИИН"]
NAMES = [pattern for kind, pattern in PATTERNS if kind == "ФИО"]


@dataclass(frozen=True)
class Direction:
    code: str                # три цифры классификатора; пусто, если направление не найдено в справочнике
    name: str
    name_kk: str
    area: str


SEVERAL = Direction("", "несколько направлений", "", "")         # в одной ячейке записано больше одного


@dataclass(frozen=True)
class Teacher:
    row: int
    code: str
    direction: Direction
    level: str
    staff: bool
    degree: bool
    contract: dt.date | None


@dataclass(frozen=True)
class Doubt:
    """Строка, которую нельзя понять однозначно. Код преподавателя попадает только в файл для кадров."""
    file: str
    row: int
    place: str
    what: str
    code: str = ""
    counted: bool = False
    unit: tuple[Direction, str] | None = None      # к какому направлению и уровню относилась бы строка


@dataclass(frozen=True)
class Unit:
    """Одно направление на одном уровне: по нему и считают долю."""
    direction: Direction
    level: str
    total: int
    staff: int
    degree: int
    guests: int = 0          # совместители со степенью: в долю не входят, но их можно перевести в штат
    ending: int = 0          # штатные со степенью, у которых скоро заканчивается договор
    rows: tuple[int, ...] = ()

    @property
    def label(self) -> str:
        return f"{self.direction.name}, {LEVELS[self.level]}"


@dataclass(frozen=True)
class Threshold:
    percent: Decimal
    source: str
    transition: bool = False      # у вуза с действующей лицензией есть срок, чтобы привести долю в соответствие

    @property
    def share(self) -> Fraction:
        return Fraction(self.percent) / 100


@dataclass(frozen=True)
class OwnThreshold:
    row: int
    direction: Direction | None
    level: str
    kind: str
    percent: Decimal
    since: dt.date
    until: dt.date
    source: str


# ---------- доли и потребность ----------
def share(part: int, whole: int) -> Fraction | None:
    return Fraction(part, whole) if whole else None


def hires_needed(part: int, whole: int, limit: Fraction) -> int | None:
    """Сколько людей добавить, чтобы (part + x) / (whole + x) стало не меньше порога. None — приёмом не достичь."""
    if part >= limit * whole:
        return 0
    return math.ceil((limit * whole - part) / (1 - limit)) if limit < 1 else None


def promotions_needed(part: int, whole: int, limit: Fraction) -> int:
    """Сколько уже работающих должны получить степень: общее число преподавателей при этом не растёт."""
    return max(0, math.ceil(limit * whole - part))


def can_leave(part: int, whole: int, limit: Fraction) -> int:
    """Сколько людей из part может уйти, чтобы доля осталась не ниже порога."""
    if part < limit * whole:
        return 0
    most = part if whole > part else max(part - 1, 0)       # после ухода последнего доли нет
    return min(most, math.floor((part - limit * whole) / (1 - limit))) if limit < 1 else most


@dataclass(frozen=True)
class Check:
    """Доля одного направления против порога сейчас и порога, который начнёт действовать."""
    unit: Unit
    kind: str                     # degree | staff
    now: Threshold | None
    new: Threshold | None

    @property
    def part(self) -> int:
        return self.unit.degree if self.kind == "degree" else self.unit.staff

    @property
    def goal(self) -> Threshold | None:
        return max((t for t in (self.now, self.new) if t), key=lambda t: t.percent, default=None)

    @property
    def share(self) -> Fraction | None:
        return share(self.part, self.unit.total)

    @property
    def need(self) -> int | None:
        return hires_needed(self.part, self.unit.total, self.goal.share)

    @property
    def spare(self) -> int:
        return can_leave(self.part, self.unit.total, self.goal.share)

    @property
    def state(self) -> str:
        if self.share is None:
            return "empty"
        if self.goal is None:
            return "unset"
        if self.now and self.share < self.now.share:
            return "short_now"
        if self.share < self.goal.share:
            return "short_new"
        return "ok" if self.spare else "edge"

    @property
    def overdue(self) -> bool:
        """Порог уже действует, доля ниже, и переходного срока нет."""
        return self.state == "short_now" and not self.now.transition


# ---------- пороги ----------
class Thresholds:
    """Порог на дату: сначала таблица вуза, если её загрузили, затем нормы. Ищет от частного к общему."""

    def __init__(self, norms: Norms, own: list[OwnThreshold] | None = None):
        self.norms, self.own, self._used = norms, own or [], set()
        self.new_from = to_date(norms.text("new_from"))
        if self.new_from is None:
            raise InputError("Норма «new_from»: нужна дата вида 16.02.2027.")
        self.deadline = add_months(self.new_from, int(norms.number("transition_months")))

    def at(self, kind: str, direction: Direction, level: str, day: dt.date) -> Threshold | None:
        fits = [o for o in self.own if (o.kind, o.level) == (kind, level) and o.since <= day <= o.until]
        fits = [o for o in fits if o.direction == direction] or [o for o in fits if o.direction is None]
        if len({o.percent for o in fits}) > 1:
            raise InputError(f"Файл порогов: на {day:%d.%m.%Y} для «{direction.name}» заданы разные пороги, "
                             f"{rows_text(o.row for o in fits)}. Оставьте один или уточните срок действия.")
        if fits:
            self._used.update(o.row for o in fits)
            return Threshold(fits[0].percent, fits[0].source)
        return self._from_norms(kind, direction, level, day) if direction.code else None

    def unused(self, day: dt.date) -> list[str]:
        """Строки таблицы вуза, которые не повлияли на расчёт: молча их не пропускаем."""
        return [f"строка {o.row} — " + (f"порог действует только с {o.since:%d.%m.%Y}" if o.since > day else
                                        "в списке нет такого направления и уровня или срок порога прошёл")
                for o in self.own if o.row not in self._used]

    def _from_norms(self, kind, direction, level, day) -> Threshold | None:
        for tail in (f".{direction.code}", f".{direction.area}", ""):
            for suffix in (".new", "") if day >= self.new_from else ("",):
                key = f"{kind}.{level}{tail}{suffix}"
                try:
                    self.norms.get(key)
                except InputError:                    # такой строки нет: берём более общее правило
                    continue
                # Переходный срок п. 4 приказа № 552 дан только для доли со степенью в бакалавриате
                delayed = bool(suffix) and (kind, level) == ("degree", "bachelor") and day < self.deadline
                text = self.norms.text(key)
                value = parse_percent(text)
                if value is None:
                    raise InputError(f"Норма «{key}»: порог «{text}» — нужно число до 100, например 60.")
                return Threshold(value, self.norms.ref(key), delayed)
        return None

    def check(self, unit: Unit, kind: str, day: dt.date) -> Check:
        now, new = (self.at(kind, unit.direction, unit.level, d) for d in (day, max(day, self.new_from)))
        return Check(unit, kind, now, new)


def parse_percent(value) -> Decimal | None:
    """«60», «60 %» и 0,6 → 60: в ячейке с форматом процентов Excel хранит долю."""
    number = to_decimal(value)
    if number is not None and 0 < number < 1:
        number *= 100
    return number if number is not None and 1 < number <= 100 else None


def parse_thresholds(rows: list[dict], book: dict[str, Direction], file: str) -> list[OwnThreshold]:
    result = []
    for r in rows:
        where, text = f"«{file}», строка {r[ROW]}", to_text(r["direction"])
        found, level = (None, None) if norm(text) in ("", "все", "все остальные") else find_direction(text, book)
        if found is SEVERAL:
            raise InputError(f"{where}: несколько направлений в одной ячейке. Запишите каждое отдельной строкой.")
        level = parse_level(r["level"]) or level
        kind, percent = KINDS.get(norm(r["kind"])), parse_percent(r["percent"])
        if not level or not kind:
            raise InputError(f"{where}: нужен уровень (бакалавриат, магистратура, докторантура) "
                             "и показатель («доля со степенью» или «доля штатных»).")
        if percent is None:
            raise InputError(f"{where}: порог «{to_text(r['percent'])}» — нужно число до 100, например 60.")
        dates = [to_date(r[k]) for k in ("since", "until")]
        if any(to_text(r[k]) and not d for k, d in zip(("since", "until"), dates)):
            raise InputError(f"{where}: дату запишите в виде 16.02.2027.")
        # Фамилию проверившего не показываем: справка уходит руководству, а файл с порогами остаётся у вуза
        checked = "проверено " + to_text(r["checked_on"]) if to_date(r["checked_on"]) else (
            "проверено" if to_text(r["checked_by"]) else "не проверено")
        result.append(OwnThreshold(r[ROW], found, level, kind, percent, dates[0] or dt.date.min,
                                   dates[1] or dt.date.max,
                                   f"{where}: {to_text(r['basis']) or 'документ не указан'}, {checked}"))
    return result


# ---------- чтение строк ----------
def parse_directions(rows: list[dict], file: str) -> dict[str, Direction]:
    """Справочник, в котором направление находится и по коду, и по любому из названий."""
    book: dict[str, Direction] = {}
    for r in rows:
        code = to_text(r["code"])
        if isinstance(r["code"], (int, float)):              # Excel теряет ноль в начале: 11 → «011»
            code = code.zfill(3 if r["code"] > 9 else 2)
        if not re.fullmatch(r"\d{2,3}", code) or not to_text(r["name"]):
            raise InputError(f"«{file}», строка {r[ROW]}: нужны код из трёх цифр, например 011, и название.")
        item = Direction(code, to_text(r["name"]), to_text(r["name_kk"]) or to_text(r["name"]),
                         to_text(r["area"]).zfill(2) if to_text(r["area"]) else code[:2])
        for key in (code, *(norm(n) for n in (item.name, item.name_kk, *to_text(r["other"]).split("|")) if n.strip())):
            book.setdefault(key, item)
    return book


def find_direction(text: str, book: dict[str, Direction]) -> tuple[Direction, str | None]:
    """«6B01101 Педагогика» → направление 011 и уровень «бакалавриат». Неизвестное остаётся без кода."""
    codes = {(digit, digits[:3]) for digit, digits in CODE.findall(text)}
    if len(codes) > 1:
        return SEVERAL, None
    digit, code = next(iter(codes), (None, None))
    found = book.get(code or norm(text))
    return found or Direction("", " ".join(text.split()), "", ""), LEVEL_BY_DIGIT.get(digit)


def parse_level(value) -> str | None:
    """Уровень по слову. Если названы два уровня, строку нужно разделить, поэтому ответа нет."""
    found = {level for word, level in LEVEL_WORDS.items() if word in norm(value)}
    return found.pop() if len(found) == 1 else None


def parse_degree(value, title=None) -> bool | None:
    """Есть ли степень или звание. Звание в списках кадров часто стоит в отдельной колонке title."""
    text, extra = norm(value), norm(title)
    if text in YES or extra in YES or SCIENCE_DEGREE.fullmatch(text) or TITLE.fullmatch(extra):
        return True
    return False if (text in NO or NO_DEGREE.fullmatch(text)) and (not extra or extra in NO) else None


def split_service(rows: list[dict]) -> tuple[list[dict], list[int]]:
    """Отделить строки, где нет людей: итоги и номера колонок «1, 2, 3…» из типовых форм."""
    people, service = [], []
    for r in rows:
        values = [text for key, value in r.items() if key != ROW and (text := to_text(value))]
        total = any(norm(r.get(key)).startswith(TOTALS) for key in ("code", "direction"))
        if total or (len(values) > 3 and all(v.isdigit() for v in values)):
            service.append(r[ROW])
        else:
            people.append(r)
    return people, service


def parse_staff(rows: list[dict], book: dict[str, Direction], day: dt.date,
                file: str) -> tuple[list[Teacher], list[Doubt]]:
    """Разобрать список на понятные и спорные строки."""
    good, doubts = [], []
    for r in rows:
        code, place, level_text = to_text(r["code"]), to_text(r["direction"]), to_text(r["level"])
        direction, by_code = find_direction(place, book)
        by_word = parse_level(level_text)
        staff, degree = EMPLOYMENT.get(norm(r["employment"])), parse_degree(r["degree"], r["title"])
        degree_text = ", ".join(text for key in ("degree", "title") if (text := to_text(r[key])))
        contract, open_ended = to_date(r["contract"]), OPEN_ENDED.search(norm(r["contract"]))
        problems = [text for failed, text in (
            (not code, "нет кода преподавателя"),
            (not place, "не указано направление (если ячейки объединены, заполните каждую строку)"),
            (direction is SEVERAL, "несколько направлений в одной ячейке: нужна строка на каждое"),
            (level_text and not by_word,
             f"уровень «{level_text}»: нужен один — бакалавриат, магистратура или докторантура"),
            (place and direction is not SEVERAL and not by_code and not level_text, "не указан уровень"),
            (by_word and by_code and by_word != by_code, "уровень не совпадает с кодом направления"),
            (staff is None, _unclear("форма занятости", to_text(r["employment"]), "«штатный» или «совместитель»")),
            (degree is None, _unclear("степень или звание", degree_text, "«есть» или «нет»")),
        ) if failed]
        if problems:
            level = by_word or by_code
            unit = (direction, level) if place and level and direction is not SEVERAL else None
            doubts.append(Doubt(file, r[ROW], place, "; ".join(problems), code, unit=unit))
            continue
        if to_text(r["contract"]) and not open_ended and (not contract or contract < day):
            what = "срок договора уже прошёл" if contract else "дата окончания договора не распознана"
            doubts.append(Doubt(file, r[ROW], place, what, code, True))
        good.append(Teacher(r[ROW], code, direction, by_word or by_code, staff, degree, contract))
    good, doubts = _drop_conflicts(good, doubts, file)
    counted = {(t.code.casefold(), t.direction, t.level) for t in good}
    return good, [replace(d, unit=None) if d.unit and (d.code.casefold(), *d.unit) in counted else d for d in doubts]


def _unclear(field: str, text: str, choice: str) -> str:
    return f"{field}: «{text}», а нужно {choice}" if text else f"{field}: пусто, нужно {choice}"


def _drop_conflicts(teachers: list[Teacher], doubts: list[Doubt], file: str) -> tuple[list[Teacher], list[Doubt]]:
    """Один код с разными сведениями: какая строка верна, решают кадры, поэтому в расчёт не идёт ни одна."""
    by_code: dict[str, list[Teacher]] = {}
    for t in teachers:
        by_code.setdefault(t.code.casefold(), []).append(t)
    good, doubts = [], list(doubts)
    for group in by_code.values():
        lines = f"({rows_text(t.row for t in group)})"
        if len({(t.staff, t.degree) for t in group}) > 1:
            what = f"у одного кода разные занятость или степень {lines}"
            doubts += [Doubt(file, t.row, t.direction.name, what, t.code, unit=(t.direction, t.level)) for t in group]
            continue
        dates = {t.contract for t in group if t.contract}
        if len(dates) > 1:
            group = [replace(t, contract=min(dates)) for t in group]
            doubts.append(Doubt(file, group[0].row, group[0].direction.name,
                                f"у одного кода разные сроки договора {lines}, взят ближайший", group[0].code, True))
        good += group
    return sorted(good, key=lambda t: t.row), sorted(doubts, key=lambda d: d.row)


def drop_repeats(teachers: list[Teacher]) -> tuple[list[Teacher], list[list[Teacher]]]:
    """Преподаватель в одном направлении и уровне считается один раз, даже если ведёт несколько программ."""
    groups: dict[tuple, list[Teacher]] = {}
    for t in teachers:
        groups.setdefault((t.code.casefold(), t.direction, t.level), []).append(t)
    return [g[0] for g in groups.values()], [g for g in groups.values() if len(g) > 1]


def build_units(teachers: list[Teacher], day: dt.date, warn_until: dt.date) -> list[Unit]:
    groups: dict[tuple, list[Teacher]] = {}
    for t in teachers:
        groups.setdefault((t.direction, t.level), []).append(t)
    return [Unit(direction, level, len(g), sum(t.staff for t in g), sum(t.staff and t.degree for t in g),
                 sum(t.degree and not t.staff for t in g),
                 sum(bool(t.staff and t.degree and t.contract and day <= t.contract <= warn_until) for t in g),
                 tuple(t.row for t in g)) for (direction, level), g in groups.items()]


# ---------- сценарий «что если» ----------
@dataclass(frozen=True)
class Step:
    row: int
    direction: Direction
    level: str
    action: str                   # hire | leave | promote
    count: int
    staff: bool
    degree: bool
    day: dt.date

    @property
    def text(self) -> str:
        if self.action == "promote":
            return f"степень получат свои штатные: {self.count}"
        who = ("штатные" if self.staff else "совместители") + (" со степенью" if self.degree else " без степени")
        return f"{'приём' if self.action == 'hire' else 'уход'}, {who}: {self.count}"


def parse_steps(rows: list[dict], book: dict[str, Direction], day: dt.date,
                file: str) -> tuple[list[Step], list[Doubt]]:
    steps, doubts = [], []
    for r in rows:
        place = to_text(r["direction"])
        direction, by_code = find_direction(place, book)
        level = parse_level(r["level"]) or by_code
        action, count = ACTIONS.get(norm(r["action"])), to_decimal(r["count"])
        promote = action == "promote"
        staff = EMPLOYMENT.get(norm(r["employment"]), None if to_text(r["employment"]) else True)
        degree = True if promote else parse_degree(r["degree"])
        date = to_date(r["date"]) if to_text(r["date"]) else day
        problems = [text for failed, text in (
            (not place or direction is SEVERAL or not level, "нужны одно направление и один уровень"),
            (not action, "действие: «приём», «уход» или «защита»"),
            (count is None or count < 1 or count != int(count), "число человек: целое от 1"),
            (staff is None, "форма занятости: «штатный» или «совместитель»"),
            (degree is None, "степень: «есть» или «нет»"),
            (date is None, "дату запишите в виде 01.09.2027"),
            (date and date < day, "дата раньше даты расчёта, это изменение уже должно быть в списке преподавателей"),
        ) if failed]
        if problems:
            doubts.append(Doubt(file, r[ROW], place, "шаг сценария не применён: " + "; ".join(problems)))
        else:
            steps.append(Step(r[ROW], direction, level, action, int(count), staff, degree, date))
    return sorted(steps, key=lambda s: s.day), doubts


def move(unit: Unit, step: Step) -> Unit | None:
    """Состояние направления после шага. None — шаг невозможен: уходит больше людей, чем есть."""
    if step.action == "promote":
        total, staff, degree = unit.total, unit.staff, unit.degree + step.count
    else:
        n = step.count if step.action == "hire" else -step.count
        total, staff = unit.total + n, unit.staff + n * step.staff
        degree = unit.degree + n * (step.staff and step.degree)
    return Unit(unit.direction, unit.level, total, staff, degree) if 0 <= degree <= staff <= total else None


# ---------- повышение квалификации ----------
COURSES = {"profile": "по профилю дисциплин", "ai": "по искусственному интеллекту",
           "inclusion": "по инклюзивному образованию"}
ACTIVE, SOON, EXPIRED, MISSING = "действует", "скоро закончится", "срок прошёл", "нет данных"


@dataclass(frozen=True)
class Training:
    teacher: Teacher
    kind: str
    hours: Decimal | None
    end: dt.date | None
    until: dt.date | None
    state: str


def course_kind(value) -> str | None:
    text = norm(value)
    if "инклюз" in text:
        return "inclusion"
    if "искусственн" in text or "жасанды интеллект" in text or {"ии", "ai", "жи"} & set(text.split()):
        return "ai"
    return "profile" if "профил" in text or "бейін" in text else None


def parse_courses(rows: list[dict], people: dict[str, Teacher], hours: dict[str, Decimal], day: dt.date,
                  file: str) -> tuple[dict[tuple[str, str], tuple[dt.date, Decimal]], list[Doubt]]:
    """Последний подходящий курс каждого вида у каждого преподавателя."""
    best, doubts = {}, []
    for r in rows:
        code, kind, end, hours_text = to_text(r["code"]), course_kind(r["kind"]), to_date(r["end"]), to_text(r["hours"])
        took = to_decimal(re.sub(r"\s*(ч|час\w*|сағ\w*)\.?$", "", hours_text, flags=re.I))
        known = people.get(code.casefold())
        problems = [text for failed, text in (
            (not known, "кода нет среди строк, вошедших в расчёт"),
            (not kind, f"вид курса «{to_text(r['kind'])}» не распознан"),
            (took is None, f"часы «{hours_text}» не распознаны" if hours_text else "не указаны часы"),
            (end is None, "дата окончания не распознана"),
            (end and end > day, "курс ещё не закончен"),
            (kind and took is not None and took < hours[kind],
             f"часов {to_text(took)}, а нужно не меньше {hours.get(kind)}"),
        ) if failed]
        if problems:
            doubts.append(Doubt(file, r[ROW], known.direction.name if known else "", "курс не учтён: "
                                + "; ".join(problems), code))
        elif (code.casefold(), kind) not in best or end > best[code.casefold(), kind][0]:
            best[code.casefold(), kind] = (end, took)
    return best, doubts


def training_states(people: dict[str, Teacher], best: dict, years: int, day: dt.date,
                    warn_until: dt.date) -> list[Training]:
    """Профильный курс обязателен для штатных, курс по ИИ — для всех, у инклюзивного срока действия нет."""
    result = []
    for code, teacher in people.items():
        for kind in COURSES:
            end, took = best.get((code, kind), (None, None))
            if end is None:
                if kind == "ai" or (kind == "profile" and teacher.staff):
                    result.append(Training(teacher, kind, None, None, None, MISSING))
                continue
            until = None if kind == "inclusion" else add_months(end, 12 * years)
            state = ACTIVE if until is None or until > warn_until else SOON if until >= day else EXPIRED
            result.append(Training(teacher, kind, took, end, until, state))
    return result


# ---------- общее ----------
def private_field(cells: list[tuple[int, list]], first: int) -> str | None:
    """Найти то, что агенту не нужно: ИИН, ФИО, дату рождения. Само значение в сообщение не попадает.

    first — номер первой строки с данными: выше неё стоят названия колонок.
    """
    for number, row in cells:
        texts = [text for value in row if (text := to_text(value))]
        if number >= first:
            if any(pattern.search(text) for text in texts for pattern in IIN):
                return f"строка {number}: число из 12 цифр похоже на ИИН"
            if any(pattern.fullmatch(text) for text in texts for pattern in NAMES):
                return f"строка {number}: запись похожа на ФИО"
        elif len(texts) > 2:                      # одна-две ячейки — это титул вроде «Список без ФИО»
            for text in texts:
                if PRIVATE_HEAD.search(norm(text)) and not norm(text).startswith("код "):
                    return f"колонка «{text}»"
    return None


def add_months(day: dt.date, months: int) -> dt.date:
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return dt.date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def rows_text(numbers) -> str:
    """[2, 3, 4, 9] → «строки 2–4, 9», [7] → «строка 7»."""
    spans: list[list[int]] = []
    for n in sorted(set(numbers)):
        if spans and n == spans[-1][1] + 1:
            spans[-1][1] = n
        else:
            spans.append([n, n])
    word = "строка" if len(spans) == 1 and spans[0][0] == spans[0][1] else "строки"
    return f"{word} " + ", ".join(str(a) if a == b else f"{a}–{b}" for a, b in spans)
