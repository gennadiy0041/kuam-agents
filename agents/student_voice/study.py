"""Подсчёты по анкете: темы, динамика, оценки, группы и связь тем с мерами."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from fractions import Fraction

from kuam_core.tables import norm, to_date, to_text

from . import rules
from .rules import CLOSED, STAFF, Guard, Theme
from .survey import CUT, OPEN, SCALE, Part, Question, Survey

# «выполнено частично» и «завершается» — ещё не сделано: на странице нельзя обещать лишнего
DONE = re.compile(r"(?:полностью )?(?:выполнен|исполнен|сделан|завершен|реализован|внедрен|готов|закрыт)[оаы]?"
                  r"(?: \d.*)?|орындалды|аяқталды|жасалды")
DECLINED = re.compile(r"(?:отклон|отказ|отмен|снят|не приня|не будет|бас тарт|қабылданба).*")
YES, NO = ("да", "иә"), ("нет", "жоқ", "")


@dataclass(frozen=True)
class Measure:
    theme: str
    text: str
    text_kk: str
    due: str
    status: str
    done: bool
    publish: bool


@dataclass(frozen=True)
class Line:
    """Одна тема. None вместо доли — сравнить не с чем."""
    theme: Theme
    now: int
    share: Fraction
    before: Fraction | None
    change: Fraction | None
    measures: tuple[Measure, ...]
    quotes: tuple[Part, ...]

    @property
    def open(self) -> bool:
        return self.theme.needs_action and not self.measures


@dataclass(frozen=True)
class Score:
    question: Question
    count: int
    mean: Fraction | None
    count_before: int
    mean_before: Fraction | None

    @property
    def change(self) -> Fraction | None:
        return None if self.mean is None or self.mean_before is None else self.mean - self.mean_before


@dataclass(frozen=True)
class Groups:
    """Один разрез: размеры групп, средние и темы. Скрытое уже заменено пометкой."""
    title: str
    sizes: dict[str, int | str]
    means: dict[str, dict[str, Fraction | str]]         # вопрос → группа → средняя
    themes: dict[str, dict[str, int | str]]             # тема → группа → студентов

    @property
    def hidden(self) -> int:
        return sum(v == CLOSED for v in self.sizes.values())


def lines(survey: Survey, previous: Survey | None, measures: list[Measure], themes: list[Theme],
          minimum: int) -> tuple[list[Line], int]:
    """Темы по убыванию числа студентов и число редких тем: их не называем.

    Редкую тему нельзя показать даже без числа: оно вычисляется, если из распознанных ответов вычесть остальные темы.
    Динамика — только по открытым вопросам, которые есть в обеих анкетах.
    """
    asked = {q.key for q in survey.of(OPEN)}
    common = asked & {q.key for q in previous.of(OPEN)} if previous else set()
    everyone, now = _mentions(survey, asked), _mentions(survey, common)
    then = _mentions(previous, common) if previous else []
    total, total_now, total_then = (rules.tally(x) for x in (everyone, now, then))
    result, rare = [], 0
    for theme in themes:
        n, new, old = total[theme.name], total_now[theme.name], total_then[theme.name]
        if 0 < n < minimum:
            rare += 1
        if 0 < n < minimum or not everyone or not (n or old):
            continue
        comparable = min(len(now), len(then)) >= minimum and not any(0 < x < minimum for x in (new, old))
        before = Fraction(old * 100, len(then)) if comparable else None
        result.append(Line(theme, n, Fraction(n * 100, len(everyone)), before,
                           Fraction(new * 100, len(now)) - before if comparable else None,
                           tuple(m for m in measures if m.theme == theme.name), _quotes(survey, theme)))
    return sorted(result, key=lambda x: (not x.theme.needs_action, -x.now, x.theme.name)), rare


def _mentions(survey: Survey, keys: set[str]) -> list[frozenset[str]]:
    """Темы каждого студента, который ответил хотя бы на один из этих вопросов."""
    answered = [[p.themes for p in f.parts if p.question in keys] for f in survey.forms]
    return [frozenset().union(*found) for found in answered if found]


def _quotes(survey: Survey, theme: Theme, limit: int = 3) -> tuple[Part, ...]:
    """Короткие ответы об этой теме: сначала по одному на каждом языке, без повторов."""
    unique: dict[str, Part] = {}
    for part in survey.parts():
        if part.quotable and theme.name in part.themes and 20 <= len(part.clean.text) <= 200:
            unique.setdefault(rules.fold(part.clean.text), part)
    first = {p.language: p for p in reversed(unique.values())}
    ordered = sorted(unique.values(), key=lambda p: (len(p.themes) > 1, first[p.language] is not p, p.row))
    return tuple(ordered[:limit])


def scores(survey: Survey, previous: Survey | None, minimum: int) -> list[Score]:
    """Средние оценки. С прошлым опросом сравниваются только вопросы с тем же заголовком."""
    result = []
    for q in survey.of(SCALE):
        now, then = ([f.scores[q.key] for f in s.forms if q.key in f.scores] if s else [] for s in (survey, previous))
        result.append(Score(q, len(now), rules.average(now) if len(now) >= minimum else None,
                            len(then), rules.average(then) if len(then) >= minimum else None))
    return result


def groups(survey: Survey, found: list[Line], minimum: int) -> list[Groups]:
    cuts: rules.Cuts = {}
    for cut in (q.title for q in survey.of(CUT)):
        members: dict[str, set[int]] = {}
        for form in survey.forms:
            members.setdefault(form.groups[cut], set()).add(form.row)
        cuts[cut] = dict(sorted(members.items()))
    equal = rules.sums(cuts)
    hidden = rules.protect_all(cuts, equal, {f.row for f in survey.forms}, minimum)

    def closed(counted: set[int]) -> frozenset:
        return rules.protect_all(cuts, equal, counted, minimum, hidden)

    marks = {q.title: {f.row: f.scores[q.key] for f in survey.forms if q.key in f.scores} for q in survey.of(SCALE)}
    wrote = {x.theme.name: {p.row for p in survey.parts() if x.theme.name in p.themes} for x in found if x.now}
    no_mean = {title: closed(set(given)) for title, given in marks.items()}
    no_count = {name: closed(rows) for name, rows in wrote.items()}
    return [Groups(cut,
                   {g: CLOSED if (cut, g) in hidden else len(rows) for g, rows in members.items()},
                   {title: {g: CLOSED if (cut, g) in no_mean[title] else
                            rules.average([given[r] for r in rows if r in given]) or "—" for g, rows in members.items()}
                    for title, given in marks.items()},
                   {name: {g: CLOSED if (cut, g) in no_count[name] else len(rows & who) for g, rows in members.items()}
                    for name, who in wrote.items()})
            for cut, members in cuts.items()]


def measures(rows: list[dict], themes: list[Theme], guard: Guard, today: dt.date) -> tuple[list[Measure], list]:
    """Принятые меры и список того, что в таблице мер нужно поправить: [строка, что не так]."""
    known = {norm(name): t.name for t in themes for name in (t.name, t.name_kk)}
    result, problems = [], []
    for r in rows:
        near = rules.find_themes(to_text(r["theme"]), themes)              # «Интернет» вместо «Интернет и Wi-Fi»
        theme = known.get(norm(r["theme"])) or (next(iter(near)) if len(near) == 1 else "")
        text, text_kk, state, term = cells = [rules.clean(to_text(r[k]), guard)
                                              for k in ("text", "text_kk", "status", "due")]
        day = to_date(r["due"])
        if not theme or not text.text:
            problems.append([r["_row"], "не заполнено, что решено" if theme else
                             "такой темы нет в словаре тем: возьмите название из таблицы «Темы и меры»"])
            continue
        status = state.text.lower() or "статус не указан"
        done, declined = (bool(p.fullmatch(norm(status))) for p in (DONE, DECLINED))
        allowed = norm(r["publish"])
        trouble = ""
        if {reason for c in (cells[:3] if day else cells) for reason in c.reasons} - {STAFF}:
            trouble = "в мере есть контакт или слово, похожее на имя: оно скрыто. Уберите его. Если это не имя, " \
                      "добавьте слово в строку «не имя» списка признаков"
        elif day and day < today and not done and not declined:
            trouble = f"срок {day:%d.%m.%Y} прошёл, а мера не выполнена. Обновите срок или статус"
        elif allowed not in YES + NO:
            trouble = "в колонке «Можно публиковать» нужно «да» или «нет»"
        if trouble:
            problems.append([r["_row"], f"{trouble}. На страницу мера не попала"])
        result.append(Measure(theme, text.text, text_kk.text, to_text(day) if day else term.text, status, done,
                              allowed in YES and not trouble and not declined))
    return result, problems
