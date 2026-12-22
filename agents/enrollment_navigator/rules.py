"""Правила навигатора: какой шаг не закрыт, кому помочь сегодня и какой текст подставить.

Чистые функции без файлов и сети. Людей не сравнивают: порядок списка зависит только от срока и дней ожидания.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from dataclasses import dataclass, field

from kuam_core.contract import InputError
from kuam_core.tables import norm, plural

DayMonth = tuple[int, int]

# Уровень → строка norms.csv с последним днём зачисления
LEVELS = {"бакалавриат": "enroll_end_bachelor", "магистратура": "enroll_end_master",
          "докторантура": "enroll_end_doctor"}

# Почему заявка не входит в воронку
ENROLLED, REFUSED, SILENT = "Зачислены", "Отказ", "Просили не писать"
PAST, DOUBT = "Прошлый набор", "Данные под вопросом"
EXCLUDED = (ENROLLED, REFUSED, SILENT, PAST, DOUBT)
FINISHED = {"зачислен": ENROLLED, "отказ": REFUSED}

# Состояние незавершённой заявки
TODAY, RECENT, EARLY, READY = "в списке", "недавно связывались", "рано напоминать", "все шаги закрыты"

# Что сделать сотруднику
WRITE = "Проверить текст и отправить"
CALL = "Решить, звонить ли"
LATE = "Решить, можно ли принять позже"
CHECK = "Проверить отметку о шаге"
NO_TEXT = "Написать самостоятельно: нет текста"

DEADLINE = "{срок}"
_FIXED = re.compile(r"\{[^}]*\}|\[[^\]]*\]|https?://\S+|\S+@\S+|\d+(?:\D?\d+)*")
_KAZAKH = set("әғқңөұүһі")


@dataclass(frozen=True)
class Application:
    id: str
    row: int
    program: str
    level: str                          # пусто — уровень не распознан
    language: str
    applied: dt.date | None             # None — дата не читается или стоит в будущем
    stage: str
    moved: dt.date | None
    status: str                         # пусто — статус не распознан
    conflict: bool = False              # тот же ID встретился с другими данными


@dataclass(frozen=True)
class Step:
    name: str
    row: int
    order: int
    levels: tuple[str, ...]
    required: bool
    deadline: DayMonth | None           # None — последний день зачисления
    remind_after: int
    texts: dict[str, str] = field(hash=False)


@dataclass(frozen=True)
class Mark:
    step: str
    row: int
    done: bool | None                   # None — отметка непонятна
    date: dt.date | None


@dataclass(frozen=True)
class Touch:
    row: int
    date: dt.date
    step: str                           # пусто — в журнале шаг не указан
    stop: str                           # слова, которыми человек просит ему не писать


@dataclass(frozen=True)
class Limits:
    gap: int                            # минимум дней между касаниями
    reminders: int                      # напоминаний об одном шаге
    soon: int
    stale: int
    ends: dict[str, tuple[DayMonth, ...]]


@dataclass
class Case:
    """Одна заявка после проверки: где она и что с ней делать сегодня."""
    app: Application
    group: str = ""                     # из EXCLUDED; пусто — заявка в воронке
    state: str = ""
    step: Step | None = None
    open_steps: int = 0
    waited: int = 0
    deadline: dt.date | None = None
    left: int = 0
    why: str = ""
    action: str = ""
    text: str = ""


def days(count: int) -> str:
    return plural(count, "день", "дня", "дней")


def day_month(text: str) -> DayMonth:
    """«25.08» → (25, 8). Год отбрасывается: Excel любит дописывать его сам."""
    match = re.fullmatch(r"(\d{1,2})\.(\d{2})(?:\.\d{4})?", text.strip())
    try:
        day, month = int(match[1]), int(match[2])
        dt.date(2001, month, day)
    except (TypeError, ValueError) as exc:
        raise InputError(f"Срок «{text}» не читается: нужен вид ДД.ММ, например 25.08.") from exc
    return day, month


def next_on(start: dt.date, day: DayMonth) -> dt.date:
    """Ближайшая такая дата не раньше start."""
    found = dt.date(start.year, day[1], day[0])
    return found if found >= start else dt.date(start.year + 1, day[1], day[0])


def campaign_end(applied: dt.date, ends: tuple[DayMonth, ...]) -> dt.date:
    """Последний день того набора, в который подана заявка."""
    return min(next_on(applied, day) for day in ends)


def step_deadline(step: Step, applied: dt.date, end: dt.date) -> dt.date:
    """Срок вуза, но не позже конца зачисления. Кто подал заявку после срока вуза, успевает до конца зачисления."""
    return min(next_on(applied, step.deadline), end) if step.deadline else end


def last_marks(marks: list[Mark]) -> dict[str, Mark]:
    """Решает последняя отметка о шаге; «да» без даты сильнее всех: о сделанном писать нельзя."""
    last: dict[str, tuple[tuple, Mark]] = {}
    for mark in marks:
        rank = (mark.date or (dt.date.max if mark.done else dt.date.min), mark.row)
        if mark.step not in last or rank > last[mark.step][0]:
            last[mark.step] = (rank, mark)
    return {step: mark for step, (_, mark) in last.items()}


def examine(app: Application, steps: list[Step], marks: list[Mark], touches: list[Touch], limits: Limits,
            today: dt.date) -> Case:
    """Определить место заявки: вне воронки, ждёт, готова к зачислению или нужна помощь сегодня."""
    if app.conflict or not app.status:
        return Case(app, DOUBT)
    if app.status in FINISHED:
        return Case(app, FINISHED[app.status])
    if stop := next((t for t in touches if t.stop), None):
        return Case(app, SILENT, why=f"«{stop.stop}», строка {stop.row} журнала касаний")
    if app.applied is None or app.level not in limits.ends:
        return Case(app, DOUBT)
    end = campaign_end(app.applied, limits.ends[app.level])
    if end < today:
        return Case(app, PAST, deadline=end)

    last = last_marks(marks)
    closed = {step: mark.date for step, mark in last.items() if mark.done}
    moved = max(d for d in (app.applied, app.moved, *closed.values()) if d)
    waited = (today - moved).days
    waiting = [s for s in steps if s.required and app.level in s.levels and s.name not in closed]
    if not waiting:
        return Case(app, state=READY, waited=waited, deadline=end, left=(end - today).days)
    step = min(waiting, key=lambda s: (s.order, s.row))
    deadline = step_deadline(step, app.applied, end)
    case = Case(app, state=EARLY, step=step, open_steps=len(waiting), waited=waited, deadline=deadline,
                left=(deadline - today).days)
    if any((today - t.date).days < limits.gap for t in touches):
        case.state = RECENT
        return case
    case.why = _why(case, limits)
    if case.why:
        case.state = TODAY
        # касание без шага после последнего движения могло быть только о текущем шаге
        reminders = sum(t.step == step.name or (not t.step and t.date > moved) for t in touches)
        _advise(case, reminders, step.name in last and last[step.name].done is None, limits)
    return case


def _why(case: Case, limits: Limits) -> str:
    parts = []
    if case.left < 0:
        parts.append(f"срок прошёл {days(-case.left)} назад")
    elif case.left <= limits.soon:
        parts.append(f"до срока {days(case.left)}" if case.left else "срок сегодня")
    if case.waited > limits.stale:
        parts.append(f"нет движения {days(case.waited)}")
    elif case.waited >= case.step.remind_after:
        parts.append(f"ждёт {days(case.waited)}")
    return ", ".join(parts)


def _advise(case: Case, reminders: int, unclear: bool, limits: Limits) -> None:
    """Сообщение готовится, только если его можно отправить без решения человека по существу."""
    template = case.step.texts.get(case.app.language)
    if unclear:
        case.action = CHECK
        case.why += ", отметка о шаге непонятна"
    elif reminders >= limits.reminders:
        case.action = CALL
        case.why += f", напоминали {plural(reminders, 'раз', 'раза', 'раз')}"
    elif case.left < 0:
        case.action = LATE
    elif not template:
        case.action = NO_TEXT
    else:
        case.action = WRITE
        case.text = template.replace(DEADLINE, f"{case.deadline:%d.%m.%Y}")


def day_list(cases: list[Case]) -> list[Case]:
    """Сначала ближайший срок, затем самое долгое ожидание. Программа, источник и сумма на порядок не влияют."""
    return sorted((c for c in cases if c.state == TODAY), key=lambda c: (c.deadline, -c.waited, c.app.id))


def messages(cases: list[Case]) -> dict[tuple[str, str, dt.date], list[Case]]:
    """Одинаковые сообщения вместе: сотрудник проверяет текст один раз."""
    groups: dict[tuple[str, str, dt.date], list[Case]] = {}
    for case in cases:
        if case.text:
            groups.setdefault((case.step.name, case.app.language, case.deadline), []).append(case)
    return groups


def funnel(cases: list[Case], stages: list[str]) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    """Незавершённые заявки по этапам и исключённые по причинам. Вместе — все уникальные заявки файла."""
    active = Counter(c.app.stage for c in cases if not c.group)
    out = Counter(c.group for c in cases if c.group)
    order = [*stages, *(s for s in active if s not in stages)]
    return [(s, active[s]) for s in order], [(g, out[g]) for g in EXCLUDED if out[g]]


def safe_rewrite(step: str, old: str, new: str, language: str) -> bool:
    """Принять короткий текст ИИ, только если целы поля, числа, ссылки, язык и название шага."""
    stems = {word[:5] for word in norm(step).split() if len(word) > 3}
    return (0 < len(new.strip()) < len(old)
            and Counter(_FIXED.findall(old)) == Counter(_FIXED.findall(new))
            and bool(_KAZAKH & set(new.lower())) == (language == "казахский")
            and all(stem in new.lower() for stem in stems if stem in old.lower()))
