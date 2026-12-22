"""Проверки расписания и поиск свободных вариантов. Чистые функции: файлов и сети здесь нет."""

from __future__ import annotations

import difflib
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from fractions import Fraction
from functools import cached_property

from kuam_core.tables import norm, number, plural

from .intake import Book, Doubt, Lesson, Room, has

ROOM, TEACHER, GROUP = "аудитория", "преподаватель", "группа"
CLASH, SEATS, TYPE, PLAN, GAP, MOVE = "Накладка", "Мест меньше, чем студентов", "Лабораторная в обычной аудитории", \
    "Расхождение с планом", "Окно в расписании группы", "Мало времени на переход"
ORDER = (CLASH, SEATS, TYPE, PLAN, GAP, MOVE)


@dataclass(frozen=True, eq=False)
class Session:
    """Одно занятие в аудитории: поток из нескольких групп — это одно занятие, а не накладка."""
    lessons: tuple[Lesson, ...]

    day = property(lambda s: s.lessons[0].day)
    start = property(lambda s: s.lessons[0].start)
    end = property(lambda s: s.lessons[0].end)
    room = property(lambda s: s.lessons[0].room)
    teachers = property(lambda s: s.lessons[0].teachers)
    subject = property(lambda s: s.lessons[0].subject)
    kind = property(lambda s: s.lessons[0].kind)
    rows = property(lambda s: sorted({x.row for x in s.lessons}))

    @cached_property
    def weeks(self) -> frozenset[int]:
        return frozenset().union(*(x.weeks for x in self.lessons))

    @cached_property
    def groups(self) -> list[str]:
        return list(dict.fromkeys(x.group + (f" ({x.sub} подгр.)" if x.sub else "") for x in self.lessons))

    def moved(self, day: int, start: int, end: int, room: str) -> "Session":
        return Session(tuple(replace(x, day=day, start=start, end=end, room=room) for x in self.lessons))


@dataclass(frozen=True)
class Option:
    """Свободный вариант: какое занятие перенести и куда."""
    old: Session
    new: Session
    warnings: int                         # сколько новых окон и переходов появится


@dataclass
class Issue:
    kind: str
    title: str
    detail: str
    evidence: str
    sessions: list[Session]
    rows: list[int]
    sure: bool = True                     # False — возможно, это не ошибка: решает человек
    weeks: frozenset[int] = frozenset()
    options: list[Option] = field(default_factory=list)
    closed_by: int = 0                    # номер строки листа правок, после которой замечание исчезнет


def rows_text(rows) -> str:
    rows = [str(n) for n in rows]
    return f"{'строка' if len(rows) == 1 else 'строки'} {', '.join(rows[:12])}{' и другие' if len(rows) > 12 else ''}"


def weeks_label(weeks: frozenset[int], count: int) -> str:
    if len(weeks) == count:
        return "каждую неделю"
    for first, name in ((1, "числитель"), (2, "знаменатель")):
        if weeks == frozenset(range(first, count + 1, 2)):
            return name
    items, parts = sorted(weeks), []
    while items:
        n = next((i for i in range(1, len(items)) if items[i] != items[0] + i), len(items))
        parts.append(str(items[0]) if n == 1 else f"{items[0]}–{items[n - 1]}")
        items = items[n:]
    return f"недели {', '.join(parts)}"


def share_of_weeks(weeks: frozenset[int], count: int) -> Fraction:
    """Сколько занятий в неделю даёт строка: числитель и знаменатель — по половине, хотя нечётных недель 8 из 15."""
    label = weeks_label(weeks, count)
    return Fraction(1) if label == "каждую неделю" else Fraction(1, 2) if label in ("числитель", "знаменатель") \
        else Fraction(len(weeks), count)


def split_by_weeks(lessons: list[Lesson]) -> list[list[Lesson]]:
    """Группы, которые ходят в одну аудиторию в разные недели, — это не поток, а два занятия."""
    parts: list[list[Lesson]] = []
    for x in lessons:
        together = [p for p in parts if any(x.weeks & y.weeks for y in p)]
        parts = [p for p in parts if p not in together] + [[*(y for p in together for y in p), x]]
    return parts


class Checker:
    """Расписание в памяти: проверки и поиск мест. После replace() все ответы — уже для нового расписания."""

    def __init__(self, book: Book, norms):
        self.book, self.count = book, int(norms.number("weeks"))
        self.words = {k: norms.text(k) for k in ("lab_kinds", "lab_rooms", "shared_rooms", "virtual_rooms", "electives")}
        self.gap, self.transfer = int(norms.number("gap_pairs")), int(norms.number("transfer_minutes"))
        flows: dict[tuple, list[Lesson]] = defaultdict(list)
        for x in book.lessons:
            flows[norm(x.subject), x.teachers, x.room, x.day, x.start, x.end].append(x)
        self.sessions = [Session(tuple(part)) for flow in flows.values() for part in split_by_weeks(flow)]
        self.index: dict[tuple, list[Session]] = defaultdict(list)
        for s in self.sessions:
            self._put(s)
        self.subgroups = defaultdict(set)
        for x in book.lessons:
            self.subgroups[x.group].add(x.sub)
        self.halves: dict[tuple[int, str], int] = {}        # (строка, группа) → на сколько частей поделена группа
        self.split: set[frozenset] = set()                  # пары занятий, где группа поделена, а подгруппы не указаны
        self._find_split()

    def _find_split(self) -> None:
        """Язык и лабораторные часто ведут двое сразу, а подгруппу в файле не пишут. Это не накладка, а неполная запись."""
        found: dict[tuple, list[Session]] = defaultdict(list)
        for s in self.sessions:
            for group in {x.group for x in s.lessons if not x.sub}:
                found[group, norm(s.subject), s.day, s.start, s.end].append(s)
        for (group, *_), some in found.items():
            parts = [s for s in some if s.teachers and s.room]
            if len(parts) < 2 or len({t for s in parts for t in s.teachers}) < sum(len(s.teachers) for s in parts) or \
                    len({s.room for s in parts}) < len(parts) or not frozenset.intersection(*(s.weeks for s in parts)):
                continue
            self.split |= {frozenset((tuple(a.rows), tuple(b.rows))) for a in parts for b in parts if a is not b}
            self.halves.update({(x.row, group): len(parts) for s in parts for x in s.lessons if x.group == group})
            self.book.doubts.append(Doubt(self.book.file, tuple(sorted(n for s in parts for n in s.rows)), f"{group}, "
                                          f"«{parts[0].subject}»: в одно время разные преподаватели и аудитории. Посчитано "
                                          "как подгруппы, укажите их в графе «Подгруппа»", True))

    def _put(self, s: Session) -> None:
        for key in self._resources(s):
            self.index[(s.day, *key)].append(s)

    def replace(self, old: Session, new: Session) -> None:
        for key in self._resources(old):
            self.index[(old.day, *key)].remove(old)
        self._put(new)
        self.sessions[self.sessions.index(old)] = new

    def _resources(self, s: Session):
        yield from ((TEACHER, t) for t in s.teachers)
        yield from ((GROUP, g) for g in dict.fromkeys(x.group for x in s.lessons))
        if s.room:
            yield ROOM, s.room

    # ---------- накладки ----------
    def clashes(self, s: Session, ignore: Session | None = None) -> list[tuple[Session, list[tuple[str, str]], bool]]:
        """С какими занятиями пересекается это: занятие, общие ресурсы, уверенность."""
        near = dict.fromkeys(o for key in self._resources(s) for o in self.index.get((s.day, *key), ())
                             if o.start < s.end and s.start < o.end)
        return [(o, *found) for o in near if o not in (s, ignore) and (found := self._common(s, o))]

    def _common(self, a: Session, b: Session) -> tuple[list[tuple[str, str]], bool] | None:
        if not a.weeks & b.weeks:
            return None
        common = [(TEACHER, t) for t in a.teachers if t in b.teachers]
        same_place = a.room == b.room and bool(a.room) and not self.virtual(a.room)
        if same_place and not self.shared(a.room):
            common.append((ROOM, a.room))
        elective = has(f"{a.subject} {a.kind}", self.words["electives"]) and \
            has(f"{b.subject} {b.kind}", self.words["electives"])
        halves = (a.day, a.start) == (b.day, b.start) and frozenset((tuple(a.rows), tuple(b.rows))) in self.split
        if not elective and not halves:
            common += [(GROUP, g) for g in dict.fromkeys(
                x.group for x in a.lessons for y in b.lessons
                if x.group == y.group and x.weeks & y.weeks and (x.sub == y.sub or not x.sub or not y.sub))]
        if not common:
            return None
        together = same_place and (a.start, a.end) == (b.start, b.end)
        same_subject = norm(a.subject) == norm(b.subject)
        if together and same_subject and not (a.teachers and b.teachers):
            return None                                     # преподаватель вписан не в каждую строку одного занятия
        return common, not (together and (same_subject or set(a.teachers) & set(b.teachers)))

    def all_clashes(self) -> list[tuple[Session, Session, list[tuple[str, str]], bool]]:
        found, seen = [], set()
        for s in self.sessions:
            for other, common, sure in self.clashes(s):
                if (pair := frozenset((s, other))) not in seen:
                    seen.add(pair)
                    found.append((s, other, common, sure))
        return found

    # ---------- аудитории ----------
    def virtual(self, room: str) -> bool:
        return has(room, self.words["virtual_rooms"])

    def shared(self, room: str) -> bool:
        info = self.book.rooms.get(room)
        return has(f"{room} {info.type if info else ''}", self.words["shared_rooms"])

    def lab_room(self, room: Room) -> bool:
        return has(f"{room.type} {room.name}", self.words["lab_rooms"])

    def lab_lesson(self, s: Session) -> bool:
        return has(s.kind, self.words["lab_kinds"])

    def students(self, s: Session) -> tuple[int | None, bool, str]:
        """Сколько человек придёт: по самой большой неделе потока. Второе значение — известно ли число точно."""
        parts = {(x.group, x.sub): self._size(x.group, x.sub, self.halves.get((x.row, x.group), 0)) for x in s.lessons}
        known = {key: n for key, (n, _) in parts.items() if n is not None}
        if len(known) < len(parts):
            return None, False, ""
        exact = all(sure for _, sure in parts.values()) and not has(f"{s.subject} {s.kind}", self.words["electives"])
        total, most = 0, []
        for week in s.weeks:
            here = {(x.group, x.sub) for x in s.lessons if week in x.weeks}
            here = {(g, sub) for g, sub in here if not sub or (g, "") not in here}
            if (n := sum(known[key] for key in here)) > total:
                total, most = n, [key for key in known if key in here]
        text = " + ".join(f"{g}{f' ({sub} подгр.)' if sub else ''}: {known[g, sub]}" for g, sub in most)
        return total, exact, text

    def _size(self, group: str, sub: str, halves: int) -> tuple[int | None, bool]:
        if (group, sub) in self.book.sizes:
            size = self.book.sizes[group, sub]
            return (math.ceil(size / halves), False) if halves else (size, True)
        whole = self.book.sizes.get((group, ""))
        parts = max(len(self.subgroups[group] - {""}), 2)
        return (math.ceil(whole / parts), False) if whole and sub else (None, False)

    # ---------- замечания ----------
    def issues(self) -> list[Issue]:
        found = [self._clash(*c) for c in self.all_clashes()]
        for s in self.sessions:
            found += [i for i in (self._seats(s), self._type(s)) if i]
        found += self._plan() + self._walks()
        return sorted(found, key=lambda i: (ORDER.index(i.kind), not i.sure, *self._time_key(i)))

    @staticmethod
    def _time_key(i: Issue) -> tuple:
        return (i.sessions[0].day, i.sessions[0].start, i.rows) if i.sessions else (9, 0, i.rows)

    def when(self, s: Session, with_day: bool = True) -> str:
        return self.book.when(s.day, s.start, s.end, with_day)

    def label(self, weeks: frozenset[int]) -> str:
        return weeks_label(weeks, self.count)

    @staticmethod
    def what(s: Session) -> str:
        kind = f" ({s.kind})" if s.kind else ""
        return f"«{s.subject}»{kind}, {', '.join(s.groups)}"

    def _clash(self, a: Session, b: Session, common: list[tuple[str, str]], sure: bool) -> Issue:
        names = defaultdict(list)
        for kind, name in common:
            names[kind].append(name)
        who = {ROOM: "аудитория {}", TEACHER: "преподаватель {}", GROUP: "группа {}"}
        busy = ", ".join(who[k].format(", ".join(v)) for k, v in names.items())
        a, b = sorted((a, b), key=lambda s: s.rows)
        title = f"{self.when(a)}: {busy} — два занятия одновременно"
        if not sure:
            title = f"Проверить: {self.when(a)}, {busy} — одно общее занятие или два разных"
        return Issue(CLASH, title, " и ".join(f"{self.what(s)}, {s.room or 'без аудитории'}" for s in (a, b)),
                     "; ".join(f"{rows_text(s.rows)}: {self.when(s, False)}, {self.label(s.weeks)}"
                               for s in (a, b)), [a, b], a.rows + b.rows, sure, a.weeks & b.weeks)

    def _seats(self, s: Session) -> Issue | None:
        room, (count, exact, text) = self.book.rooms.get(s.room), self.students(s)
        if not room or room.seats is None or count is None or count <= room.seats or self.virtual(s.room):
            return None
        about = "" if exact else "примерно "
        return Issue(SEATS, f"{'' if exact else 'Проверить: '}{self.when(s)}: в аудитории {room.name} мест {room.seats}, "
                     f"студентов {about}{count}", self.what(s) + (
                         "" if exact else ". Точное число студентов в подгруппе или на дисциплине по выбору неизвестно"),
                     f"{text}{f' = {count}' if ' + ' in text else ''}; мест {room.seats}, не хватает {count - room.seats}",
                     [s], s.rows, exact, s.weeks)

    def _type(self, s: Session) -> Issue | None:
        room = self.book.rooms.get(s.room)
        if not room or not self.lab_lesson(s) or self.lab_room(room) or self.virtual(s.room) or self.shared(s.room):
            return None
        return Issue(TYPE, f"{self.when(s)}: лабораторная назначена в аудиторию {room.name}"
                     + ("" if room.type else ", её тип не указан"), self.what(s),
                     f"вид занятия «{s.kind}», тип аудитории «{room.type or 'не указан'}»", [s], s.rows,
                     bool(room.type), s.weeks)

    # ---------- план ----------
    def _plan(self) -> list[Issue]:
        plan = self.book.plan
        if not plan:
            return []
        fact: dict[tuple, dict[str, Fraction]] = defaultdict(lambda: defaultdict(Fraction))
        rows: dict[tuple, list[int]] = defaultdict(list)
        once = set()                                        # занятие с двумя преподавателями в плане одно
        for x in self.book.lessons:
            if (key := (x.group, x.subject, x.sub, x.day, x.start, x.weeks)) not in once:
                once.add(key)
                fact[x.group, x.subject][x.sub] += share_of_weeks(x.weeks, self.count)
            rows[x.group, x.subject].append(x.row)
        planned = {g for g, _ in plan}
        extra = [key for key in fact if key not in plan and key[0] in planned]
        found = []
        for (group, subject), (need, plan_rows) in plan.items():
            subs = fact.get((group, subject), {})
            whole = subs.get("", Fraction(0))
            totals = {sub: whole + n for sub, n in subs.items() if sub} or {"": whole}
            wrong = {sub: n for sub, n in totals.items() if abs(n - need) >= Fraction(1, 4)}
            if not wrong:
                continue
            sub, got = max(wrong.items(), key=lambda kv: abs(kv[1] - need))
            who = f"{group}{f' ({sub} подгр.)' if sub else ''}, «{subject}»"
            notes = []
            if skipped := [str(n) for n, g, name in self.book.skipped if g == group and name == subject]:
                notes.append(f"Не разобраны строки {', '.join(skipped)}: занятие может быть там.")
            if not whole and not subs and (alike := difflib.get_close_matches(
                    subject, [name for g, name in extra if g == group], 1, 0.8)):
                notes.append(f"В расписании есть похожее название: «{alike[0]}».")
                extra.remove((group, alike[0]))
            place = rows_text(rows[group, subject]) if rows[group, subject] else "строк нет"
            found.append(Issue(
                PLAN, f"{'Проверить: ' if notes else ''}{who}: в расписании {_count(got)} в неделю, по плану {_count(need)}",
                " ".join(notes) or ("Занятий меньше плана." if got < need else "Занятий больше плана."),
                f"расписание: {place}; план «{self.book.plan_file}»: {rows_text(plan_rows)}", [],
                rows[group, subject], not notes))
        for group, subject in extra:
            found.append(Issue(PLAN, f"Проверить: {group}, «{subject}» есть в расписании, но нет в плане",
                               "Дисциплина могла быть названа в плане иначе.",
                               f"в плане для группы {group} такой строки нет", [], rows[group, subject], False))
        return found

    # ---------- окна и переходы ----------
    def _days_of(self, kind: str, name: str, day: int):
        """Занятия человека или группы за день, отдельно для каждой подгруппы и набора недель."""
        sessions = sorted(self.index.get((day, kind, name), ()), key=lambda s: (s.start, s.end))
        subs = sorted({x.sub for s in sessions for x in s.lessons if x.group == name} - {""}) if kind == GROUP else []
        for sub in subs or [""]:
            lines: dict[tuple, set[int]] = defaultdict(set)
            for week in range(1, self.count + 1):
                mine = [s for s in sessions if any(week in x.weeks and (kind == TEACHER or (
                    x.group == name and (not sub or x.sub in ("", sub)))) for x in s.lessons)]
                lines[tuple(mine)].add(week)
            for mine, weeks in lines.items():
                yield sub, mine, weeks

    def _steps(self, kind: str, name: str, day: int) -> dict[tuple, set[int]]:
        """Соседние занятия, между которыми длинное окно или мало времени на переход: (вид, занятие, занятие) → недели."""
        found: dict[tuple, set[int]] = defaultdict(set)
        for _, mine, weeks in self._days_of(kind, name, day):
            for a, b in zip(mine, mine[1:]):
                if a.end > b.start:
                    continue
                if kind == GROUP and self.free_pairs(a, b) > self.gap:
                    found[GAP, a, b] |= weeks
                if self._far(a, b):
                    found[MOVE, a, b] |= weeks
        return found

    def free_pairs(self, a: Session, b: Session) -> int:
        return sum(a.end <= start and end <= b.start for start, end in self.book.grid.get(a.day, ()))

    def _far(self, a: Session, b: Session) -> bool:
        homes = [self.book.rooms[s.room].building for s in (a, b) if s.room in self.book.rooms]
        if len(homes) < 2 or not all(homes) or norm(homes[0]) == norm(homes[1]):
            return False
        return b.start - a.end < self.transfer if self.book.timed else self.free_pairs(a, b) == 0

    def _walks(self) -> list[Issue]:
        found: dict[tuple, tuple[list[str], set[int]]] = {}
        for day, kind, name in list(self.index):
            if kind != ROOM:
                for key, weeks in self._steps(kind, name, day).items():
                    who, all_weeks = found.setdefault(key, ([], set()))
                    who.append(name)
                    all_weeks |= weeks
        result = []
        for (kind, a, b), (who, weeks) in found.items():
            names, span = ", ".join(who), f"{self.when(a)} → {self.when(b, False)}"
            if kind == GAP:
                pairs = plural(self.free_pairs(a, b), "свободная пара", "свободные пары", "свободных пар")
                title, text = f"{names}: {pairs} подряд, {span}", f"Между {self.what(a)} и {self.what(b)}."
                proof = f"{pairs} подряд при допустимом числе {self.gap}"
            else:
                homes = [self.book.rooms[s.room].building for s in (a, b)]
                title = f"{names}: соседние занятия в разных корпусах, {span}"
                text = f"{a.room} ({homes[0]}) → {b.room} ({homes[1]}): {self.what(a)} и {self.what(b)}."
                proof = f"перерыв {b.start - a.end} мин, на переход нужно {self.transfer}" if self.book.timed else \
                    "пары идут подряд, время перерыва в файле не указано"
            result.append(Issue(kind, title, text, f"{proof}; {self.label(frozenset(weeks))}", [a, b],
                                sorted({*a.rows, *b.rows}), self.book.timed or kind == GAP, frozenset(weeks)))
        return result

    # ---------- свободные варианты ----------
    def solve(self, issues: list[Issue], limit: int = 3) -> int:
        """Подобрать варианты по порядку. Первый вариант сразу ставится в расписание, поэтому следующие с ним не спорят.

        Возвращает, сколько накладок останется, если принять первый вариант в каждой строке.
        """
        now: dict[Session, Session] = {}
        moved_by: dict[Session, int] = {}
        for n, issue in enumerate(issues, start=1):
            if issue.kind not in (CLASH, SEATS, TYPE):
                continue
            current = [now.get(s, s) for s in issue.sessions]
            if not self._still(issue, current):
                issue.closed_by = max(moved_by.get(s, 0) for s in issue.sessions)
                continue
            if not issue.sure:
                continue                                    # сначала человек решает, ошибка ли это
            issue.options = self._options(issue, current)[:limit]
            if issue.options:
                best = issue.options[0]
                source = issue.sessions[current.index(best.old)]
                self.replace(best.old, best.new)
                now[source], moved_by[source] = best.new, n
        return sum(sure for *_, sure in self.all_clashes())

    def _still(self, issue: Issue, current: list[Session]) -> bool:
        if issue.kind == CLASH:
            return any(o == current[1] for o, *_ in self.clashes(current[0]))
        return bool((self._seats if issue.kind == SEATS else self._type)(current[0]))

    def _options(self, issue: Issue, current: list[Session]) -> list[Option]:
        room_only = issue.kind != CLASH or all(kind == ROOM for other, common, _ in self.clashes(current[0])
                                               if other == current[-1] for kind, _ in common)
        found = []
        for s in current:
            rooms = self._rooms_for(s)
            if room_only:
                found += self._try(s, s.day, s.start, s.end, [r for r in rooms if r != s.room], every=True)
            for day, slots in self.book.grid.items():
                for start, end in slots:
                    if (day, start) != (s.day, s.start) and end - start >= s.end - s.start:
                        found += self._try(s, day, start, start + s.end - s.start, rooms)
        return [option for _, option in sorted(found, key=lambda pair: pair[0])]

    def _try(self, s: Session, day: int, start: int, end: int, rooms: list[str], every: bool = False) -> list:
        """Свободные аудитории на это время. Для переноса на другую пару хватает первой подходящей."""
        found = []
        if self.clashes(s.moved(day, start, end, ""), ignore=s):
            return found                                    # заняты преподаватель или группа: аудитории не перебираем
        for place, room in enumerate(rooms):
            new = s.moved(day, start, end, room)
            if self.clashes(new, ignore=s):
                continue
            more = self._new_warnings(s, new) if (day, start) != (s.day, s.start) or room != s.room else 0
            key = (more, self._stretches(s, new), day != s.day, (day, start) != (s.day, s.start), len(s.lessons),
                   abs(start - s.start), abs(day - s.day), place, s.rows)
            found.append((key, Option(s, new, more)))
            if not every:
                break
        return found

    def _rooms_for(self, s: Session) -> list[str]:
        """Подходящие аудитории: по местам и типу, сначала нынешняя, затем самые близкие к нужному размеру."""
        here = self.book.rooms.get(s.room)
        if not s.room or self.virtual(s.room) or self.shared(s.room):
            return [s.room]
        count, *_ = self.students(s)
        need = count if count is not None else here.seats if here else None
        labs = self.lab_lesson(s) or bool(here and self.lab_room(here))
        types = {norm(here.type)} if here and self.lab_room(here) else {
            norm(r.type) for o in self.sessions if norm(o.subject) == norm(s.subject)
            and (r := self.book.rooms.get(o.room)) and self.lab_room(r)} if labs else set()
        typed = any(r.type for r in self.book.rooms.values())
        fits = [r for r in self.book.rooms.values() if need is not None and r.seats is not None and r.seats >= need
                and (r.type or not typed) and self.lab_room(r) == labs and not (types and norm(r.type) not in types)
                and not self.shared(r.name) and not self.virtual(r.name)]
        fits.sort(key=lambda r: (r.name != s.room, not here or norm(r.building) != norm(here.building),
                                 not here or norm(r.type) != norm(here.type), r.seats, r.name))
        names = [r.name for r in fits]
        keep = not here or here.seats is None or count is None      # проверить нечем: аудиторию оставляем прежней
        return names if s.room in names or not keep else [s.room, *names]

    def _new_warnings(self, old: Session, new: Session) -> int:
        """Сколько окон и переходов добавит перенос."""
        who = [key for key in self._resources(old) if key[0] != ROOM]
        days = {old.day, new.day}
        before = sum(len(self._steps(*key, day)) for key in who for day in days)
        self.replace(old, new)
        after = sum(len(self._steps(*key, day)) for key in who for day in days)
        self.replace(new, old)
        return max(after - before, 0)

    def _stretches(self, old: Session, new: Session) -> bool:
        """Перенос неудобен группе: лишний учебный день, день длиннее самого длинного или непривычные часы."""
        if (new.day, new.start) == (old.day, old.start):
            return False
        for group in {x.group for x in old.lessons}:
            days = {d: self.index[d, GROUP, group] for d in self.book.grid if self.index.get((d, GROUP, group))}
            starts = [s.start for items in days.values() for s in items]
            load = Counter({d: len({s.start for s in items}) for d, items in days.items()})
            if not min(starts) <= new.start <= max(starts) or \
                    (new.day != old.day and (not load[new.day] or load[new.day] + 1 > max(load.values()))):
                return True
        return False

    # ---------- загрузка ----------
    def occupancy(self) -> dict[tuple[int, int], Fraction]:
        """(день, номер строки сетки) → доля занятых аудиторий из списка, в среднем за неделю."""
        rooms = [name for name in self.book.rooms if not self.virtual(name)]
        result = {}
        for day, slots in self.book.grid.items():
            for n, (start, end) in enumerate(slots):
                busy = Fraction(0)
                for room in rooms:
                    weeks = [s.weeks for s in self.index.get((day, ROOM, room), ()) if s.start < end and start < s.end]
                    busy += share_of_weeks(frozenset().union(*weeks), self.count) if weeks else 0
                result[day, n] = busy / len(rooms) if rooms else Fraction(0)
        return result


def _count(n: Fraction) -> str:
    digits = 0 if n.denominator == 1 else 1 if n.denominator == 2 else 2
    return number(float(n), digits)
