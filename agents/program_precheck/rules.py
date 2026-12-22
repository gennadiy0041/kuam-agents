"""Проверки программы, плана и силлабусов. Чистые функции: без файлов, сети и языковой модели."""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, replace
from decimal import Decimal
from difflib import SequenceMatcher
from functools import lru_cache
from itertools import combinations

from kuam_core.docs import Block
from kuam_core.tables import norm, number, plural

from .documents import (Discipline, Document, Plan, Words, code_key, numbers, outcome_codes, semesters, split_code,
                        topics)

MONTHS = {"январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма": 5, "июн": 6, "июл": 7, "август": 8, "сентябр": 9,
          "октябр": 10, "ноябр": 11, "декабр": 12, "қаңтар": 1, "ақпан": 2, "наурыз": 3, "сәуір": 4, "мамыр": 5,
          "маусым": 6, "шілде": 7, "тамыз": 8, "қыркүйек": 9, "қазан": 10, "қараша": 11, "желтоқсан": 12}
_MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
STOP = {"и", "в", "на", "для", "с", "по", "к", "их", "о", "мен", "және"}
NO_PREREQUISITE = {"", "нет", "не требуется", "не требуются", "отсутствует", "отсутствуют", "не предусмотрены",
                   "не предусмотрено", "нет пререквизитов", "без пререквизитов", "жоқ", "қажет емес", "талап етілмейді"}
OTHER_NAME = "код совпал, названия разные"
MAX_PROGRAM = 400             # больше кредитов в программе не бывает: такое число рядом — часы или год
MIN_COMMON_TOPICS = 3
UNSURE = ("Компонент не указан, это практика или место для дисциплины по выбору: "
          "возможно, правило на эти строки не распространяется.")
CHOICE = ("Если в плане перечислены дисциплины на выбор, а изучают из них одну, заполните колонку «Группа выбора»: "
          "сумма станет меньше.")
PDF = "Документ в PDF, границы таблиц в нём теряются: сверьте с оригиналом."
SAME = "Сведения о дисциплинах в паспорте, плане и силлабусах должны совпадать."


@dataclass(frozen=True)
class Issue:
    area: str                 # план | паспорт | силлабус: кому адресовано исправление
    strict: bool              # True — расхождение по правилу, False — проверить человеку
    title: str
    evidence: str | tuple[str, ...]      # одно основание или список мест
    source: str
    action: str
    detail: str = ""
    basis: str = ""           # пункт и редакция нормы
    urgent: bool = False

    def proof(self, limit: int | None = None) -> str:
        """Основание целиком или первые limit мест для экрана: полный список всегда есть в файлах."""
        return self.evidence if isinstance(self.evidence, str) else listing(self.evidence, limit or len(self.evidence))


@dataclass(frozen=True)
class Course:
    """Дисциплина целиком: в плане она может занимать несколько строк, по одной на семестр."""
    rows: tuple[Discipline, ...]

    code = property(lambda self: self.rows[0].code)
    name = property(lambda self: self.rows[0].name)
    credits = property(lambda self: sum(r.credits for r in counted(self.rows)))
    semesters = property(lambda self: tuple(sorted({s for r in self.rows for s in r.semesters})))
    outcomes = property(lambda self: tuple(sorted({o for r in self.rows for o in r.outcomes})))
    place = property(lambda self: places(self.rows))

    @property
    def hours(self) -> Decimal | None:
        return None if any(r.hours is None for r in self.rows) else sum(r.hours for r in counted(self.rows))

    @property
    def in_registry(self) -> bool | None:
        """В заявку в Реестр вносят дисциплины ВК и КВ. None — по плану не понять, человек решит сам."""
        if self.rows[0].component == "ОК" or self.rows[0].cycle == "ИА":
            return False
        unnamed = any(word in norm(self.name) for word in ("по выбору", "элективн", "таңдау"))
        return None if not self.rows[0].component or self.is_practice or unnamed else True

    @property
    def is_practice(self) -> bool:
        return any(word in norm(self.name) for word in ("практика", "тәжірибе", "стажировка"))


@dataclass(frozen=True)
class Limit:
    norm: str                 # ключ в таблице норм
    title: str
    cycles: tuple[str, ...] = ()
    component: str = ""
    exact: bool = False       # норма задаёт точный объём, а не минимум


@dataclass(frozen=True)
class Line:
    """Строка сверки кредитов: сколько в плане и сколько нужно по правилу."""
    title: str
    fact: Decimal
    need: Decimal
    basis: str
    exact: bool = False
    strict: bool = True

    @property
    def gap(self) -> Decimal:
        gap = self.fact - self.need
        return gap if self.exact else min(gap, Decimal(0))

    @property
    def verdict(self) -> str:
        return f"не хватает {num(-self.gap)}" if self.gap < 0 else f"больше на {num(self.gap)}" if self.gap else "верно"

    @property
    def text(self) -> str:
        return f"{num(self.fact)} из {num(self.need)}, {self.verdict}"


@dataclass(frozen=True)
class Act:
    number: str
    date: dt.date
    title: str
    cancelled_by: str
    source: str


@dataclass(frozen=True)
class Match:
    """Что из документа чему соответствует в плане. Пары с doubt не сверяются: их сначала подтверждает человек."""
    file: str
    place: str
    name: str
    course: Course | None
    doubt: str = ""


LIMITS = {
    "бакалавриат": (
        Limit("credits_bachelor", "Вся программа"), Limit("ood_credits", "Цикл ООД", ("ООД",), exact=True),
        Limit("ok_credits", "Обязательный компонент ООД", ("ООД",), "ОК", True),
        Limit("bd_pd_credits", "Циклы БД и ПД с практиками", ("БД", "ПД")),
        Limit("final_credits", "Итоговая аттестация", ("ИА",))),
    "научно-педагогическая магистратура": (
        Limit("credits_master_research", "Вся программа"), Limit("master_research_bd", "Цикл БД", ("БД",), exact=True),
        Limit("master_research_pd", "Цикл ПД", ("ПД",), exact=True)),
    "профильная магистратура": (
        Limit("credits_master_professional", "Вся программа"), Limit("master_professional_bd", "Цикл БД", ("БД",)),
        Limit("master_professional_pd", "Цикл ПД", ("ПД",))),
    "докторантура": (Limit("credits_phd", "Вся программа"),),
}


# ---------- оформление чисел и списков ----------
def num(value) -> str:
    """5.00 → «5», 2.5 → «2,50»."""
    value = Decimal(value)
    return number(value, 0 if value == value.to_integral_value() else 2)


def credits_text(value: Decimal) -> str:
    return plural(int(value), "кредит", "кредита", "кредитов") if value == int(value) else f"{num(value)} кредита"


def places(rows, limit: int = 20) -> str:
    found = [r.place.split()[-1] for r in rows]
    more = f" и ещё {len(found) - limit}" if len(found) > limit else ""
    return ("строка " if len(found) == 1 else "строки ") + ", ".join(found[:limit]) + more


def listing(items, limit: int = 6) -> str:
    items = list(items)
    return "; ".join(items[:limit]) + (f"; и ещё {len(items) - limit}" if len(items) > limit else "")


def collapse(issues: list[Issue], limit: int = 3) -> list[Issue]:
    """Больше трёх однотипных замечаний свернуть в одно: иначе они вытеснят остальные с экрана."""
    groups: dict[tuple, list[Issue]] = {}
    for issue in issues:
        groups.setdefault((issue.area, issue.strict, issue.title.split(": «")[0]), []).append(issue)
    result = []
    for (_, _, head), group in groups.items():
        if len(group) <= limit:
            result += group
            continue
        first = group[0]
        result.append(replace(
            first, title=f"{head}: {len(group)}", source=listing([i.source for i in group], limit),
            evidence=tuple(f"{i.title[len(head) + 2:]} {i.proof()} ({i.source})".strip() for i in group),
            detail=first.detail if all(i.detail == first.detail for i in group) else "",
            basis=first.basis if all(i.basis == first.basis for i in group) else ""))
    return result


def outcomes_text(codes) -> str:
    return ", ".join(f"РО{c}" for c in codes) or "не указаны"


# ---------- сходство и сопоставление ----------
def similarity(a: str, b: str) -> float:
    """0–100. Порядок слов и окончания не важны; «Математика 1» и «Математика 2» — разные дисциплины."""
    return next((score for score, _ in similar(a, [b], 0)), 0.0)


def similar(text: str, others: list[str], threshold: float) -> Iterator[tuple[float, int]]:
    """Сходство и номер тех others, которые похожи на text не меньше чем на threshold.

    Точное сравнение дорогое, поэтому сначала идут быстрые оценки сверху: иначе сто силлабусов сверяются минутами.
    """
    own, stems, numerals = _stems(text)
    matcher = SequenceMatcher(None, "", own, autojunk=False)
    for i, other in enumerate(others):
        line, other_stems, other_numerals = _stems(other)
        if stems.isdisjoint(other_stems) or numerals != other_numerals:
            continue
        matcher.set_seq1(line)
        if all(100 * ratio() >= threshold for ratio in (matcher.real_quick_ratio, matcher.quick_ratio, matcher.ratio)):
            yield 100 * matcher.ratio(), i


@lru_cache(maxsize=20_000)
def _stems(text: str) -> tuple[str, frozenset[str], frozenset[str]]:
    stems = sorted(w[:6] for w in norm(text).split() if w not in STOP)
    return " ".join(stems), frozenset(stems), frozenset(s for s in stems if s.isdigit() or re.fullmatch(r"[ivx]+", s))


def group_courses(rows: list[Discipline], threshold: float) -> list[Course]:
    """Строки одной дисциплины: общий код и похожее название. Общий код вроде «КВ» дисциплины не объединяет."""
    groups: dict[str, list[list[Discipline]]] = {}
    for row in rows:
        same_code = groups.setdefault(row.key, [])
        group = next((g for g in same_code if norm(g[0].name) == norm(row.name)
                      or similarity(g[0].name, row.name) >= threshold), None)
        if group is None:
            same_code.append([row])
        else:
            group.append(row)
    return [Course(tuple(g)) for same_code in groups.values() for g in same_code]


def is_kazakh(text: str) -> bool:
    """Доля особых букв, а не их наличие: в русском тексте бывают казахские имена."""
    return len(re.findall("[әғқңөұүһі]", text.lower())) > 0.03 * len(text)


def find_course(code: str, name: str, courses: list[Course], threshold: float) -> tuple[Course | None, str]:
    """Сначала код, затем точное название, затем похожее. Второе значение — почему пара неуверенная."""
    if not code:
        code, name = split_code(name)
    by_code = [c for c in courses if code and code_key(c.code) == code_key(code)]
    for course in by_code:
        if not name or any(similarity(name, n) >= threshold for n in _names(course)):
            return course, ""
    by_name = next((c for c in courses if name and norm(name) in map(norm, _names(c))), None)
    if by_code:
        return by_name if by_name in by_code else by_code[0], OTHER_NAME
    if by_name:
        own = sum(code_key(c.code) == code_key(by_name.code) for c in courses) == 1      # не общий код вроде «КВ»
        return by_name, "названия совпали, коды разные" if code and by_name.code and own else ""
    best = max(similar(name, [c.name for c in courses], threshold), default=None)
    return (courses[best[1]], "названия похожи, но не одинаковы") if best else (None, "")


def _names(course: Course) -> list[str]:
    """Дисциплины на выбор пишут в одной ячейке через косую черту или с новой строки: подходит и одно из названий."""
    return [name for row in course.rows for name in (row.name, *re.split(r"\s*[/\n]\s*", row.name)) if name]


# ---------- учебный план ----------
def drop_repeats(plan: Plan) -> tuple[Plan, list[Issue]]:
    """Повтор строки завысил бы кредиты, поэтому в расчёт она входит один раз, и об этом сказано.

    Без семестра повтор не доказан: дисциплина может идти два семестра. Без кода и у дисциплин по выбору — тоже:
    строк «Дисциплина по выбору» в семестре бывает несколько. Такие строки остаются в расчёте.
    """
    seen: dict[tuple, Discipline] = {}
    rows, issues = [], []
    for row in plan.rows:
        mark = (row.key, norm(row.name), row.semesters)
        exact = bool(row.semesters and row.code and row.component != "КВ")
        if mark in seen:
            first = seen[mark]
            differ = f", кредиты {num(first.credits)} и {num(row.credits)}" if first.credits != row.credits else ""
            issues.append(Issue("план", exact, f"Строка повторяется: «{row.name}»",
                                f"{first.place} и {row.place}: "
                                + ("одна дисциплина в одном семестре" if row.semesters else "семестр не указан")
                                + differ, f"{plan.file}, {row.place}", "Удалите лишнюю строку или исправьте семестр.",
                                "В расчёт кредитов вошла первая из этих строк." if exact
                                else "В расчёт кредитов вошли обе строки."))
        if mark not in seen or not exact:
            rows.append(row)
        seen.setdefault(mark, row)
    return replace(plan, rows=rows), issues


def counted(rows: list[Discipline]) -> list[Discipline]:
    """Из группы выбора студент изучает одну дисциплину: в сумму входит первая из группы."""
    result, groups = [], set()
    for row in rows:
        if row.choice and norm(row.choice) in groups:
            continue
        groups.add(norm(row.choice))
        result.append(row)
    return result


def check_rows(plan: Plan, courses: list[Course], hours_in_credit: Decimal, hours_basis: str) -> list[Issue]:
    known = [row for row in plan.rows if row.hours is not None]
    wrong = [row for row in known if row.hours != row.credits * hours_in_credit]
    strict = 2 * len(wrong) <= len(known)
    issues = _unread_issues(plan) + [
        Issue("план", strict, f"Часы не соответствуют кредитам: «{row.name}»",
              f"{num(row.credits)} × {num(hours_in_credit)} = {num(row.credits * hours_in_credit)} часов, "
              f"в плане {num(row.hours)}", f"{plan.file}, {row.place}", "Исправьте часы или уточните кредиты.",
              "" if strict else "Так у большинства строк: возможно, в этой колонке не все часы, а только аудиторные.",
              hours_basis) for row in wrong]
    codes: dict[str, list[Course]] = {}
    for course in courses:
        if course.code:
            codes.setdefault(code_key(course.code), []).append(course)
    issues += [Issue("план", False, f"Один код у разных дисциплин: «{same[0].code}»",
                     listing((f"«{c.name}»" for c in same), 4),
                     f"{plan.file}, {places([r for c in same for r in c.rows])}", "Дайте дисциплинам разные коды.")
               for same in codes.values() if len(same) > 1]
    return issues + _choice_issues(plan) + _total_row_issue(plan)


def _unread_issues(plan: Plan) -> list[Issue]:
    """Нечитаемая строка — не нарушение, но без неё сумма неполная, поэтому такие строки стоят первыми."""
    lost = "В расчёт кредитов не вошло."
    issues = [Issue("план", False, f"Кредиты не распознаны: «{row.name}»", f"в ячейке «{row.raw_credits or 'пусто'}»",
                    f"{plan.file}, {row.place}", "Укажите число кредитов.", lost, urgent=True)
              for row in plan.unread if row.name]
    if nameless := [row for row in plan.unread if not row.name]:
        issues.append(Issue("план", False, f"Строки плана без названия дисциплины: {len(nameless)}",
                            tuple(f"{r.place}: кредиты «{r.raw_credits or 'пусто'}»" for r in nameless),
                            f"{plan.file}, {places(nameless)}",
                            "Повторите название в каждой строке. Итог подпишите словом «Итого».", lost, urgent=True))
    return issues


def _choice_issues(plan: Plan) -> list[Issue]:
    groups: dict[str, list[Discipline]] = {}
    for row in plan.rows:
        if row.choice:
            groups.setdefault(row.choice, []).append(row)
    return [Issue("план", False, f"В группе выбора «{name}» разные кредиты",
                  "; ".join(f"«{r.name}» — {num(r.credits)}" for r in rows), f"{plan.file}, {places(rows)}",
                  "Выровняйте кредиты: студент выбирает одну дисциплину из группы.",
                  f"В расчёт взято значение первой строки: {num(rows[0].credits)}.")
            for name, rows in groups.items() if len({r.credits for r in rows}) > 1]


def _total_row_issue(plan: Plan) -> list[Issue]:
    """Сверяется только единственная строка «Итого»: подытоги по циклам и семестрам подписывают по-разному."""
    plain = [t for t in plan.totals if t.credits is not None and len(norm(t.name or t.code).split()) == 1]
    total = sum(r.credits for r in counted(plan.rows))
    if len(plain) != 1 or plain[0].credits == total:
        return []
    choice = total > plain[0].credits and open_choice(plan)
    return [Issue("план", not plan.unread and not choice, "Строка «Итого» не равна сумме строк",
                  f"в строке «Итого» {num(plain[0].credits)}, сумма по дисциплинам {num(total)}",
                  f"{plan.file}, {plain[0].place}", "Пересчитайте итог или найдите лишнюю либо пропущенную строку.",
                  CHOICE if choice else "")]


def open_choice(plan: Plan) -> bool:
    """Есть дисциплины по выбору без группы: возможно, перечислены все варианты, и сумма завышена."""
    return any(r.component == "КВ" and not r.choice for r in plan.rows)


def cycle_sum(rows: list[Discipline], limit: Limit) -> Decimal:
    return sum((r.credits for r in counted(rows) if (not limit.cycles or r.cycle in limit.cycles)
                and (not limit.component or r.component == limit.component)), Decimal(0))


def years_of(row: Discipline) -> set[int]:
    return {(s + 1) // 2 for s in row.semesters}


def year_lines(rows: list[Discipline], need: Decimal, basis: str) -> list[Line]:
    """Кредиты по учебным годам. Каждая строка должна относиться к одному году."""
    sums: Counter = Counter()
    for row in counted(rows):
        sums[min(years_of(row))] += row.credits
    return [Line(f"{year}-й год обучения", sums[year], need, basis, strict=False) for year in sorted(sums)]


def program_credits(passport: Document) -> Decimal | None:
    """«4 года, 240 кредитов» → 240, «ООД 56, БД 112…, всего 240» → 240."""
    return max((n for n in numbers(passport.text("кредиты") or passport.whole("кредиты")) if n <= MAX_PROGRAM),
               default=None)


def credit_issues(lines: list[Line], plan: Plan, stated: Decimal | None, passport: Document) -> list[Issue]:
    """Одна причина — одно замечание: нехватка в цикле и в году поясняет нехватку по всей программе."""
    bad, choice = [line for line in lines if line.gap], open_choice(plan)
    note = "Часть строк плана без кредитов: сначала исправьте их." if plan.unread else ""
    where = f"{plan.file}, сумма по колонке «Кредиты»"
    issues = []
    if bad and bad[0] is lines[0]:
        total, same = bad[0], [line for line in bad[1:] if line.gap == bad[0].gap]
        bad = [line for line in bad[1:] if line not in same]
        parts = "Где искать: " + "; ".join(f"«{s.title}» — {s.text}" for s in same) + "." if same else ""
        extra = f"; в паспорте указано {num(stated)}" if stated is not None and stated != total.fact else ""
        issues.append(Issue("план", not plan.unread, "Кредитов меньше, чем требует норма", total.text + extra, where,
                            f"Добавьте {credits_text(-total.gap)} или уточните объём дисциплин."
                            + (" Если программа сокращённая, укажите её объём при запуске." if stated == total.fact
                               else ""),
                            f"{parts} {note}".strip(), total.basis, True))
    elif stated is not None and lines and stated != lines[0].fact:
        over = choice and stated < lines[0].fact
        issues.append(Issue("паспорт", not plan.unread and not over and not passport.pdf,
                            "Объём программы в паспорте и плане разный",
                            f"в паспорте {num(stated)}, в плане {num(lines[0].fact)}",
                            f"{passport.file}, {passport.place('кредиты')}; {where}",
                            "Выясните, какое число верное, и исправьте второй документ.",
                            f"{CHOICE if over else ''} {note}".strip()))
    for line in bad:
        over = choice and line.gap > 0
        issues.append(Issue("план", line.strict and not plan.unread and not over,
                            f"{line.title}: другой объём кредитов", line.text, where,
                            "Проверьте кредиты и цикл дисциплин в этой части плана.",
                            f"{CHOICE if over else ''} {note}".strip(), line.basis, line.strict))
    return issues


def prerequisite_issues(plan: Plan, courses: list[Course], threshold: float, basis: str) -> list[Issue]:
    issues, unknown = [], []
    for row in plan.rows:
        for name in _prerequisites(row.prerequisites, courses):
            code, title = split_code(name)
            course, doubt = find_course(code or name, title, courses, threshold)
            if course is None or doubt == "названия похожи, но не одинаковы":
                unknown.append(f"«{name}» у дисциплины «{row.name}» ({row.place})")
                continue
            if not course.semesters or not row.semesters or row in course.rows:
                continue
            start, first, last = min(row.semesters), min(course.semesters), max(course.semesters)
            if last >= start:
                later = first > start
                when = "стоит позже" if later else "не закончен к началу"
                span = str(first) if first == last else f"{first}–{last}"
                issues.append(Issue(
                    "план", later, f"Пререквизит {when} дисциплины: «{row.name}»",
                    f"«{row.name}» — {start} семестр, её пререквизит «{course.name}» — {span} семестр",
                    f"{plan.file}, {row.place} и {course.place}", "Поменяйте семестры или уточните пререквизит.",
                    basis=basis))
    if unknown:
        issues.append(Issue("план", False, f"Пререквизиты не найдены в плане: {len(unknown)}", tuple(unknown),
                            f"{plan.file}, колонка «Пререквизиты»",
                            "Проверьте название. Если это школьный курс, оставьте как есть."))
    return issues


def _prerequisites(text: str, courses: list[Course]) -> list[str]:
    """Запятая бывает и внутри названия, поэтому сначала текст ищут целиком."""
    if norm(text) in NO_PREREQUISITE:
        return []
    known = {norm(c.name) for c in courses}
    result = []
    for part in re.split(r"[;\n]", text):
        result += [part] if norm(part) in known else part.split(",")
    return [name.strip() for name in result if norm(name)]


def similar_names(plan: Plan, courses: list[Course], threshold: float, basis: str) -> list[Issue]:
    courses = [c for c in courses if not c.is_practice]
    names = [c.name for c in courses]
    pairs = [(a, courses[n + i]) for n, a in enumerate(courses, start=1)
             for _, i in similar(a.name, names[n:], threshold)]
    return [Issue("план", False, "Названия двух дисциплин почти одинаковы", f"«{a.name}» и «{b.name}»",
                  f"{plan.file}, {a.place} и {b.place}", "Решите, не дублируют ли они друг друга.", basis=basis)
            for a, b in pairs]


def shared_with(plan: Plan, courses: list[Course], other: Plan, threshold: float, basis: str) -> list[Issue]:
    """Дубли между программами. Цикл ООД общий по стандарту, практики и аттестация есть везде: их не сравнивают."""
    mine = [c for c in courses if c.rows[0].cycle not in ("ООД", "ИА") and not c.is_practice]
    pairs = []
    for theirs in group_courses(other.rows, threshold):
        if best := max(similar(theirs.name, [c.name for c in mine], threshold), default=None):
            course = mine[best[1]]
            pairs.append(f"«{course.name}» ({course.place}) и «{theirs.name}» ({theirs.place})")
    return [Issue("план", False, f"Дисциплины есть и в другой программе: {len(pairs)}", tuple(pairs),
                  f"{plan.file}; {other.file}", "Сравните содержание: на следующем уровне темы должны углубляться.",
                  basis=basis)] if pairs else []


# ---------- результаты обучения ----------
def outcome_issues(plan: Plan, courses: list[Course], known: dict[int, Block], doc: Document,
                   basis: str) -> list[Issue]:
    issues, passport = [], doc.file
    used = {o for c in courses for o in c.outcomes}
    garbled = {id(c) for c in courses if any(r.garbled for r in c.rows)}
    if empty := [o for o in known if o not in used]:
        issues.append(Issue("паспорт", not garbled, f"Нет дисциплин, которые формируют {outcomes_text(empty)}",
                            tuple(f"РО{o} «{known[o].text}»: в плане 0 дисциплин" for o in empty),
                            f"{passport}, {known[empty[0]].place}; {plan.file}, колонка «РО»",
                            "Свяжите результат с дисциплинами или уберите его из программы.", basis=basis, urgent=True))
    if known and (extra := sorted(used - set(known))):
        section = " ".join(b.text for b in doc.sections.get("результаты обучения", []))
        named = set(extra) & set(outcome_codes(section, prefix_required=True))
        rows = [f"{outcomes_text(o for o in r.outcomes if o in extra)}: «{r.name}», {r.place}"
                for r in plan.rows if set(r.outcomes) & set(extra)]
        issues.append(Issue("план", not named, f"В плане есть коды, которых нет в паспорте: {outcomes_text(extra)}",
                            tuple(rows), f"{plan.file}, колонка «РО»",
                            "Исправьте код или добавьте результат в паспорт.",
                            f"Коды {outcomes_text(sorted(named))} в паспорте упомянуты, но формулировка не прочитана."
                            if named else "", basis))
    bare = [c for c in courses if not c.outcomes and id(c) not in garbled]
    for strict, group in _by_registry(bare):
        issues.append(Issue("план", strict, f"Дисциплины без результатов обучения: {len(group)}",
                            tuple(f"«{c.name}», {c.place}" for c in group), f"{plan.file}, колонка «РО»",
                            "Укажите коды результатов обучения.", "" if strict else UNSURE, basis))
    return issues


def _by_registry(courses: list[Course]) -> list[tuple[bool, list[Course]]]:
    """Разделить: дисциплины ВК и КВ, для которых правило точно действует, и те, по которым решает человек."""
    groups = [(True, [c for c in courses if c.in_registry]), (False, [c for c in courses if c.in_registry is None])]
    return [(strict, group) for strict, group in groups if group]


def ai_issue(known: dict[int, Block], courses: list[Course], passport: str, words: Words, basis: str) -> list[Issue]:
    if not known or any(words.about_ai(b.text) for b in known.values()):
        return []
    related = [f"«{c.name}» ({c.place})" for c in courses if words.about_ai(c.name)]
    return [Issue("паспорт", False, "Нет результата обучения по применению ИИ",
                  f"прочитано результатов обучения: {len(known)}, слов об искусственном интеллекте в них нет"
                  + (f"; в плане есть {listing(related)}" if related else ""),
                  f"{passport}, {next(iter(known.values())).place} и далее",
                  "Сформулируйте такой результат или покажите, где он уже отражён.",
                  "Норма говорит о программах вуза в целом. Как отразить её здесь, решает Академический комитет.",
                  basis)]


# ---------- паспорт ----------
def from_document(doc: Document, issues: list[Issue]) -> list[Issue]:
    """Таблицы в PDF читаются ненадёжно, поэтому выводы по такому документу подтверждает человек."""
    return [replace(i, strict=False, detail=f"{i.detail} {PDF}".strip()) for i in issues] if doc.pdf else issues


def missing_fields(doc: Document, names: list[str], area: str, basis: str, where: str) -> list[Issue]:
    """Раздел мог быть назван иначе, а его содержание — оказаться рисунком, поэтому проверяет человек."""
    absent = [n for n in names if n not in doc.sections]
    empty = [n for n in names if n in doc.sections and not doc.sections[n]]
    if not absent and not empty:
        return []
    groups = {"нет в тексте": absent, "без содержания": empty}
    found = [f"{what}: {', '.join(group)}" for what, group in groups.items() if group]
    return [Issue(area, False, f"{'Не найдены' if absent else 'Не заполнены'} разделы в {where}", "; ".join(found),
                  f"{doc.file}, весь документ",
                  "Добавьте или заполните раздел. Если он назван иначе, допишите название в словарь разделов.",
                  "Разделы ищут по названию, рисунки не читают.", basis)]


def approval_issue(doc: Document, today: dt.date) -> list[Issue]:
    text = doc.text("дата утверждения")
    found = find_dates(doc.whole("дата утверждения"))
    if not text or (found and found[0] <= today):
        return []
    return [Issue("паспорт", False, "Дата утверждения программы вызывает вопрос",
                  f"«{text}»: " + ("дата ещё не наступила" if found else "дата не распознана"),
                  f"{doc.file}, {doc.place('дата утверждения')}",
                  "Впишите дату решения коллегиального органа управления: ДД.ММ.ГГГГ.")]


def compare_lists(listed: list[Match], rows: list[Discipline], plan: Plan, courses: list[Course]) -> list[Issue]:
    """Перечень дисциплин паспорта против плана. Из дисциплин по выбору в план попадают только выбранные."""
    issues, file = [], listed[0].file
    lost = [(m, row.component in ("ОК", "ВК")) for m, row in zip(listed, rows) if m.course is None and not m.doubt]
    for strict in (True, False):
        if group := [m for m, sure in lost if sure is strict]:
            issues.append(Issue("паспорт", strict, f"Дисциплины паспорта, которых нет в плане: {len(group)}",
                                tuple(f"«{m.name}», {m.place}" for m in group),
                                f"{file}, {group[0].place}; {plan.file}, все строки",
                                "Добавьте дисциплину в план или уберите её из паспорта.",
                                SAME if strict else "Если это дисциплины по выбору, в плане могут быть не все."))
    found = {id(m.course) for m in listed}
    for strict, absent in _by_registry([c for c in courses if id(c) not in found]):
        issues.append(Issue("паспорт", strict, f"Дисциплины плана, которых нет в паспорте: {len(absent)}",
                            tuple(f"«{c.name}», {c.place}" for c in absent),
                            f"{plan.file}, {absent[0].place}; {file}, перечень",
                            "Допишите дисциплину в перечень паспорта.", SAME if strict else UNSURE))
    for match, row in zip(listed, rows):
        if match.course and not match.doubt and row.credits is not None and row.credits not in (
                match.course.credits, *(r.credits for r in match.course.rows)):
            issues.append(Issue("паспорт", True, f"Кредиты в паспорте и плане разные: «{row.name}»",
                                f"в паспорте {num(row.credits)}, в плане {num(match.course.credits)}",
                                f"{file}, {match.place}; {plan.file}, {match.course.place}",
                                "Приведите кредиты к одному числу.", SAME))
    return issues


# ---------- силлабусы ----------
def compare_syllabus(doc: Document, course: Course, plan: Plan, words: Words) -> tuple[list[Issue], list[str]]:
    """Силлабус против плана. Второе значение — поля, которые сравнить не удалось."""
    issues, unknown = [], []

    def differ(what: str, evidence: str, field_name: str, strict: bool = True, detail: str = SAME) -> None:
        issues.append(Issue("силлабус", strict, f"{what} в силлабусе и плане: «{course.name}»", evidence,
                            f"{doc.file}, {doc.place(field_name)}; {plan.file}, {course.place}",
                            "Исправьте силлабус по утверждённому плану или уточните план.", detail))

    stated = semesters(doc.text("семестр"))
    if not stated or not course.semesters:
        unknown.append("семестр")
    elif not set(stated) & set(course.semesters):
        # «1 (осенний)» бывает номером внутри учебного года: тогда чётность совпадёт
        inner = set(stated) <= {1, 2} and {s % 2 for s in stated} <= {s % 2 for s in course.semesters}
        differ("Разный семестр",
               f"в плане {', '.join(map(str, course.semesters))}, в силлабусе «{doc.text('семестр')}»", "семестр",
               not inner, "Возможно, в силлабусе указан номер семестра внутри учебного года." if inner else SAME)
    # Силлабус бывает на один семестр двухсеместровой дисциплины и на всю дисциплину: подходит любой из объёмов.
    part = Course(tuple(r for r in course.rows if set(r.semesters) & set(stated)) or course.rows)
    allowed = [part, course, *(Course((r,)) for r in course.rows if not stated)]
    wrong = []
    for name, planned in (("кредиты", [c.credits for c in allowed]), ("часы", [c.hours for c in allowed])):
        mine = numbers(doc.text(name))
        if not mine or None in planned:
            unknown.append(name)
        elif not set(mine) & set(planned) and sum(mine) not in planned:
            if name == "часы" and len(mine) > 1:           # «лекции 15, практика 30»: какое число сравнивать, неясно
                unknown.append(name)
            else:
                wrong.append((name, mine[0], planned[0]))
    if wrong:
        part_of = len(wrong) == 1 and wrong[0][0] == "часы"
        differ(f"Разные {' и '.join(w[0] for w in wrong)}", "; ".join(
            f"{name}: в плане {num(planned)}, в силлабусе {num(mine)}" for name, mine, planned in wrong), wrong[0][0],
               not part_of, "Кредиты совпали: возможно, в одном из документов указаны только аудиторные часы."
               if part_of else SAME)
    control = words.find_all("контроль", doc.text("форма контроля"))
    planned_control = {name for r in course.rows for name in words.find_all("контроль", r.control)}
    if not control or not planned_control:
        unknown.append("форма контроля")
    elif not control & planned_control:
        differ("Разная форма контроля",
               f"в плане «{course.rows[0].control}», в силлабусе «{doc.text('форма контроля')}»", "форма контроля")
    codes = outcome_codes(" ".join(b.text for b in doc.sections.get("результаты обучения", [])), prefix_required=True)
    if not codes or not course.outcomes or any(r.garbled for r in course.rows):
        unknown.append("коды РО")
    elif codes != course.outcomes:
        differ("Разные результаты обучения",
               f"в плане {outcomes_text(course.outcomes)}, в силлабусе {outcomes_text(codes)}", "результаты обучения",
               False, "Если в силлабусе пронумерованы собственные результаты дисциплины, расхождения нет.")
    return issues, unknown


def similar_topics(docs: list[tuple[Document, Match]], threshold: float, share: Decimal, basis: str) -> list[Issue]:
    """Пары силлабусов, в которых совпала заметная часть тем. Каждая тема засчитывается один раз."""
    issues = []
    prepared = [(doc, match, [t.text for t in topics(doc)]) for doc, match in docs]
    for (a, first, left), (b, second, right) in combinations(prepared, 2):
        if first.course is not None and first.course is second.course:
            continue                                      # одна дисциплина на двух языках
        rest, pairs = list(right), []
        for topic in left:
            if best := max(similar(topic, rest, threshold), default=None):
                pairs.append(f"«{topic}» — «{rest.pop(best[1])}»")
        smaller = min(len(left), len(right))
        if len(pairs) >= MIN_COMMON_TOPICS and 100 * len(pairs) >= share * smaller:
            issues.append(Issue("силлабус", False, f"Почти одинаковые темы: «{first.name}» и «{second.name}»",
                                (f"близки {len(pairs)} из {smaller} тем", *pairs),
                                f"{a.file} и {b.file}, раздел «Темы»",
                                "Сравните содержание и оставьте каждую тему в одной дисциплине.",
                                f"Пара попадает в список, если близки не менее {num(share)} % тем.", basis))
    return issues


# ---------- нормативные акты ----------
def find_dates(text: str) -> list[dt.date]:
    """31.10.2018, 2018-10-31, «31 октября 2018», «2018 жылғы 31 қазандағы»."""
    low = text.lower()
    parts = [(y, m, d) for d, m, y in re.findall(r"(?<!\d)(\d{1,2})[./](\d{1,2})[./](\d{4})(?!\d)", low)]
    parts += re.findall(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)", low)
    parts += [(y, MONTHS[m], d) for d, m, y in re.findall(rf"(?<!\d)(\d{{1,2}})\s+({_MONTH})\w*\s+(\d{{4}})", low)]
    parts += [(y, MONTHS[m], d) for y, d, m in re.findall(rf"(\d{{4}})\s*ж(?:ыл\w*|\.)\s*(\d\d?)\s+({_MONTH})", low)]
    dates = []
    for part in parts:
        try:
            dates.append(dt.date(*map(int, part)))
        except ValueError:                                # 31.02: в тексте опечатка, датой не считаем
            continue
    return dates


def act_issues(doc: Document, area: str, acts: list[Act]) -> list[Issue]:
    """Номера повторяются у разных приказов, поэтому без даты рядом вывод только «проверить»."""
    issues = []
    for i, block in enumerate(doc.blocks):
        dates = near = find_dates(block.text)
        if block.place.startswith("с. "):                     # в PDF дата и номер попадают на соседние строки
            near = find_dates(" ".join(b.text for b in doc.blocks[max(0, i - 1):i + 2]))
        for act in acts:
            hit = re.search(rf"(?:№|\bN)\s*{re.escape(act.number)}(?![\w-])", block.text)
            exact = act.date in near
            if not hit or (dates and not exact):
                continue
            quote = _around(block.text, hit.start())
            issues.append(Issue(
                area, exact,
                "Ссылка на документ, который утратил силу" if exact else "Возможно, ссылка на отменённый документ",
                quote if "«" in quote else f"«{quote}»", f"{doc.file}, {block.place}",
                "Замените ссылку на действующий документ." if exact else "Уточните дату документа.",
                f"{act.title} от {act.date:%d.%m.%Y} № {act.number}: утратил силу, "
                f"отменяющий документ — {act.cancelled_by}.",
                f"перечень отменённых документов, {act.source}", exact))
    return issues


def _around(text: str, position: int, size: int = 200) -> str:
    start = max(0, position - size)
    end = position + size // 2
    return ("…" if start else "") + text[start:end].strip(" .") + ("…" if end < len(text) else "")


# ---------- ответ модели ----------
def verified_remarks(answer: dict | None, sent: dict[str, list[Block]]) -> list[tuple[dict, Block]]:
    """Оставить замечания ИИ, у которых цитата дословно есть в документе, а числа не придуманы."""
    result = []
    known = set(re.findall(r"\d+", " ".join(b.text for blocks in sent.values() for b in blocks)))
    for item in (answer or {}).get("remarks", []):
        quote, comment = " ".join(item["quote"].split()), item["comment"].strip()
        place = next((b for b in sent.get(item["document"], []) if quote in " ".join(b.text.split())), None)
        if place and len(quote) >= 10 and comment and set(re.findall(r"\d+", comment)) <= known:
            result.append(({**item, "quote": quote, "comment": comment}, place))
    return result
