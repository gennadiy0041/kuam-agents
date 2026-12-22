"""Тексты, таблицы и файлы: журнал ответов, черновики писем и вопросы к правилам."""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from kuam_core.contract import Dialog, Draft, Table, Turn
from kuam_core.export import save_docx, save_xlsx
from kuam_core.tables import plural

from .rules import CHECK, CONFLICT, FOUND, NONE, Answer, Group, Hit, Index, Limits
from .words import is_kazakh, verbs

OWNER = "Офис регистратора"
RULES_OWNER = "Подразделение, которое ведёт документ"
QUOTE = 600                                     # длиннее — показываем нужную часть пункта
# метка вместо ФИО, ИИН или телефона вместе со словом перед ней: «ИИН [ИИН]». Ни в поиске, ни в письме она не нужна
LABEL = re.compile(r"(?i:\b(?:ИИН|ЖСН|тел\w*|почта)\W*)?\[[А-ЯЁ]+\]")
LISTED = 10                                     # столько тем без ответа помещается в письмо, остальные в файле


@dataclass(frozen=True)
class Document:
    name: str
    day: dt.date | None
    clauses: int


@dataclass
class Picture:
    source: str
    documents: list[Document]
    answers: list[Answer]
    groups: list[Group]
    index: Index
    limits: Limits
    repeat: int
    today: dt.date
    sign: str
    sign_kk: str
    broken: list[tuple[str, str]] = field(default_factory=list)
    empty: list[int] = field(default_factory=list)
    undated: list[int] = field(default_factory=list)

    @property
    def count(self) -> Counter:
        return Counter(a.outcome for a in self.answers)

    @property
    def missing(self) -> list[Group]:
        return [g for g in self.groups if g.first.outcome == NONE]

    @property
    def conflicts(self) -> list[tuple[tuple, list[Answer]]]:
        """Пары пунктов, которые расходятся, и вопросы, которых это касается."""
        pairs: dict[frozenset, tuple[tuple, list[Answer]]] = {}
        for a in self.answers:
            if a.outcome == CONFLICT:
                pairs.setdefault(frozenset(h.clause for h in a.conflict[:2]), (a.conflict, []))[1].append(a)
        return sorted(pairs.values(), key=lambda x: -len(x[1]))

    def rows(self, items: list[Answer]) -> str:
        numbers = [str(a.row) for a in items]
        return f"«{self.source}», {'строка' if len(numbers) == 1 else 'строки'} {', '.join(numbers)}"

    def newer(self, first: str, second: str) -> str:
        days = {d.name: d.day for d in self.documents}
        a, b = days.get(first), days.get(second)
        if not a or not b or a == b:
            return ""
        return f"Новее «{first if a > b else second}» ({max(a, b):%d.%m.%Y}), второй документ от {min(a, b):%d.%m.%Y}."

    def unknown(self, a: Answer) -> list[str]:
        """Слова вопроса, которых нет в документах, в том виде, в каком их написал студент."""
        action = verbs(a.question)
        return self.index.spelled(a.question, [t for t in a.unknown if t not in action] or a.unknown)


def short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0].rstrip(",.;:") + "…"


def percent(value: float) -> str:
    return f"{value * 100:.0f}\u00a0%"


def theme(hit: Hit, a: Answer) -> str:
    """О чём расхождение: название раздела или начало вопроса."""
    number = r"^(?:(?:глава|раздел|параграф)\s+)?[\dIVX]+(?:\s*-\s*(?:тарау|бөлім))?[.\s]+"
    return re.sub(number, "", hit.clause.section, flags=re.I) or f"Вопрос «{short(a.question, 60)}»"


def quote(hit: Hit, answer: Answer, index: Index) -> str:
    """Пункт дословно. Из длинного берём подряд идущие предложения вокруг самого близкого к вопросу."""
    text = hit.clause.text
    if len(text) <= QUOTE:
        return text
    parts = [m[0] for m in re.finditer(r".+?(?:(?<=[^\W\d]{2}[.!?;])\s+|\n|$)", text)]
    wanted = set(answer.terms)
    score = [sum(index.weight(t) for t in wanted & set(index.book.terms(part, True, is_kazakh(text)))) for part in parts]
    first = last = score.index(max(score))
    while True:
        if last < len(parts) - 1 and len("".join(parts[first:last + 2])) <= QUOTE:
            last += 1
        elif first > 0 and len("".join(parts[first - 1:last + 1])) <= QUOTE:
            first -= 1
        else:
            break
    return ("… " if first else "") + "".join(parts[first:last + 1]).strip() + (" …" if last < len(parts) - 1 else "")


def _name(document: str) -> str:
    return Path(document).stem


def _place_kk(place: str) -> str:
    for pattern, text in ((r"п\. ([\d.]+)", r"\1-тармақ"), (r"пп\. (\w+)", r"\1) тармақша"),
                          (r"таблица (\d+)", r"\1-кесте"), (r"строка (\d+)", r"\1-жол"),
                          (r"абзац (\d+)", r"\1-абзац"), (r"\bс\. (\d+)", r"\1-бет")):
        place = re.sub(pattern, text, place)
    return place


def letter(a: Answer, p: Picture) -> str:
    """Черновик ответа на языке вопроса. Цитата остаётся на языке документа."""
    clause, text, kazakh = a.best.clause, quote(a.best, a, p.index), is_kazakh(a.best.clause.text)
    question = re.sub(rf"[\s-]?{LABEL.pattern},?", "", a.question).lstrip(" .,:;–—-")          # «Я [ФИО], потерял…» → «Я потерял…»
    question = question[:1].upper() + question[1:]
    if a.kazakh:
        foreign = "" if kazakh else "Құжат орыс тілінде, сондықтан үзінді түпнұсқада берілді.\n\n"
        return (f"Сәлеметсіз бе!\n\nСұрағыңыз: «{question}»\n\nЖауап «{_name(clause.document)}» құжатында, "
                f"{_place_kk(clause.place)}:\n«{text}»\n\n{foreign}Жағдайыңыз басқаша болса, бізге жазыңыз, "
                f"көмектесеміз.\n\n{p.sign_kk}")
    foreign = "Документ на казахском языке, поэтому цитата приведена на нём.\n\n" if kazakh else ""
    return (f"Здравствуйте!\n\nВаш вопрос: «{question}»\n\nОтвет есть в документе «{_name(clause.document)}», "
            f"{clause.place}:\n«{text}»\n\n{foreign}Если ваш случай отличается, напишите нам, поможем разобраться."
            f"\n\n{p.sign}")


# ---------- таблицы ----------
def answer_table(p: Picture) -> Table:
    action = {FOUND: "Прочитать цитату, отправить ответ", CHECK: "Выбрать вариант",
              CONFLICT: "Сначала решить, какой документ верный", NONE: "Ответить самостоятельно"}
    rows = []
    for a in p.answers:
        shown = [] if a.outcome == NONE else a.hits
        number = "{}) " if len(shown) > 1 else ""
        advice = action[a.outcome]
        if a.outcome == CHECK:
            advice = f"{advice if len(shown) > 1 else 'Проверить цитату'} или ответить самостоятельно. Причина: {a.reason}"
        rows.append([a.row, a.question, a.outcome,
                     "\n".join(number.format(i) + h.clause.ref for i, h in enumerate(shown, 1)) or "—",
                     "\n".join(number.format(i) + quote(h, a, p.index) for i, h in enumerate(shown, 1)) or "—",
                     percent(a.best.share) if a.best else percent(0), advice])
    return Table("Вопросы и ответы", ["Строка", "Вопрос", "Итог", "Документ и пункт", "Цитата", "Совпадение", "Что сделать"],
                 rows, "Совпадение — какая доля важных слов вопроса есть в пункте. Это не вероятность верного ответа")


def gap_table(p: Picture) -> Table:
    rows = [[g.first.question, g.size, _row_list(g.answers), g.first.best.clause.ref if g.first.best else "—",
             ", ".join(p.unknown(g.first)) or "—"] for g in p.missing]
    return Table("Вопросы без ответа", ["О чём спрашивают", "Сколько раз", "Строки", "Ближайший пункт, но не ответ",
                                                "Нет в документах"], rows)


def conflict_table(p: Picture) -> Table:
    rows = [[theme(a, items[0]), a.clause.ref, a.clause.text, left, b.clause.ref, b.clause.text, right, len(items),
             p.newer(a.clause.document, b.clause.document) or "Даты одинаковы или не указаны"]
            for (a, b, left, right), items in p.conflicts]
    return Table("Где документы расходятся", ["Тема", "Пункт 1", "Цитата 1", "Значения 1", "Пункт 2", "Цитата 2",
                                              "Значения 2", "Вопросов", "Какой новее"], rows)


def document_table(p: Picture) -> Table:
    used = Counter(a.best.clause.document for a in p.answers if a.outcome == FOUND)
    return Table("Какие документы прочитаны", ["Документ", "Дата в документе", "Пунктов", "Найдено ответов"],
                 [[d.name, d.day or "не найдена", d.clauses, used[d.name]] for d in p.documents])


def _often_table(p: Picture) -> Table:
    rows = [[g.first.question, g.size, g.first.outcome, _row_list(g.answers),
             g.first.best.clause.ref if g.first.outcome in (FOUND, CONFLICT) else "—"] for g in p.groups]
    return Table("Что спрашивают чаще", ["Вопрос", "Сколько раз", "Итог", "Строки", "Пункт"], rows)


def _row_list(items: list[Answer]) -> str:
    return ", ".join(str(a.row) for a in items)


# ---------- файлы ----------
def journal(path: Path, p: Picture) -> Path:
    tables = (answer_table(p), gap_table(p), conflict_table(p), _often_table(p), document_table(p))
    return save_xlsx(path, [t for t in tables if t.rows], f"Ответы по правилам вуза, {p.today:%d.%m.%Y}")


def letters(path: Path, p: Picture) -> Path:
    sections = []
    for n, g in enumerate((g for g in p.groups if g.first.outcome == FOUND), start=1):
        for a in _by_language(g):
            sections.append((f"{n}. {short(a.question, 120)}", [
                f"Спросили {plural(g.size, 'раз', 'раза', 'раз')}, {p.rows(g.answers)}. Источник: {a.best.clause.ref}.",
                *letter(a, p).split("\n\n")]))
    return save_docx(path, "Черновики ответов студентам", sections or [("", ["Готовых ответов нет: см. журнал."])],
                     "Черновики собраны из цитат. Перед отправкой их читает сотрудник.")


def gaps(path: Path, p: Picture) -> Path:
    sections = []
    if p.missing:
        rows = [[r[0], r[1], r[4]] for r in gap_table(p).rows]
        sections.append(("Вопросы без ответа", [
            "На эти вопросы ответ в загруженных документах не нашёлся. Просим проверить, есть ли правило в других "
            "документах, и если нет, решить, нужно ли его дописать.", Table("", ["О чём спрашивают", "Сколько раз", "Нет в документах"], rows)]))
    if p.conflicts:
        items: list = ["По одному вопросу в двух документах указаны разные сроки или суммы. Просим решить, какой пункт "
                       "действует."]
        for (a, b, left, right), questions in p.conflicts:
            items += [f"{theme(a, questions[0])}: спросили {plural(len(questions), 'раз', 'раза', 'раз')}. "
                      f"{p.newer(a.clause.document, b.clause.document)}".strip(),
                      Table("", ["Документ и пункт", "Цитата", "Значения"],
                            [[a.clause.ref, a.clause.text, left], [b.clause.ref, b.clause.text, right]])]
        sections.append(("Где документы расходятся", items))
    return save_docx(path, f"Вопросы к правилам вуза, {p.today:%d.%m.%Y}",
                     [(f"{n}. {title}", items) for n, (title, items) in enumerate(sections, start=1)]
                     or [("", ["Ответ нашёлся на все вопросы, расхождений между документами нет."])],
                     f"Собрано по файлу «{p.source}»: {plural(len(p.answers), 'вопрос', 'вопроса', 'вопросов')}.")


def _by_language(g: Group) -> list[Answer]:
    """По одному образцу на каждый язык, на котором спрашивали."""
    first: dict[bool, Answer] = {}
    for a in g.answers:
        first.setdefault(a.kazakh, a)
    return [first[k] for k in sorted(first)]


# ---------- экран ----------
def drafts(p: Picture) -> list[Draft]:
    found = [a for g in p.groups if g.first.outcome == FOUND for a in _by_language(g)]
    russian, kazakh = [a for a in found if not a.kazakh], [a for a in found if a.kazakh]
    chosen = russian[:2 if kazakh else 3] + kazakh[:1 if russian else 3]
    result = [Draft("message", f"Ответ: {short(a.question, 70)}", letter(a, p), f"Студент, {p.rows([a])}",
                    f"{a.best.clause.ref}, совпадение {percent(a.best.share)}") for a in chosen]
    if p.conflicts:
        lines = [f"{i}. {theme(a, items[0])}.\n{a.clause.ref}: {left}.\n{b.clause.ref}: {right}.\n"
                 f"{p.newer(a.clause.document, b.clause.document)}".strip()
                 for i, ((a, b, left, right), items) in enumerate(p.conflicts[:LISTED], 1)]
        if rest := p.conflicts[LISTED:]:
            lines.append(f"Ещё расхождений: {len(rest)}, они в файле «Вопросы к правилам.docx».")
        result.append(Draft("task", "Решить, какой документ верный", "В документах вуза разные сроки или суммы по одному "
                            "вопросу. Просим подтвердить верный пункт и поправить второй документ.\n\n"
                            + "\n\n".join(lines), RULES_OWNER,
                            f"Расхождений: {len(p.conflicts)}, вопросов студентов: {p.count[CONFLICT]}"))
    if p.missing:
        lines = [f"{i}. {g.first.question} Спросили {plural(g.size, 'раз', 'раза', 'раз')}."
                 for i, g in enumerate(p.missing[:LISTED], 1)]
        if rest := p.missing[LISTED:]:
            lines.append(f"Ещё {plural(len(rest), 'тема', 'темы', 'тем')} — в файле «Вопросы к правилам.docx».")
        result.append(Draft("task", "Проверить, есть ли такие правила", "На эти вопросы студентов ответ в загруженных "
                            "документах не нашёлся. Просим проверить, есть ли правило в других документах, и если нет, "
                            "решить, нужно ли его дописать.\n\n" + "\n".join(lines), RULES_OWNER,
                            f"Вопросов без ответа: {p.count[NONE]}, разных тем: {len(p.missing)}"))
    return result


def dialogs(p: Picture) -> list[Dialog]:
    """По одному примеру каждого исхода; среди найденных ответов — на русском и на казахском."""
    found = [a for g in p.groups if g.first.outcome == FOUND for a in _by_language(g)]
    russian = next((a for a in found if not a.kazakh), None)
    other = [a for a in found if a.kazakh and not (russian and a.best.clause == russian.best.clause)]
    picks = [russian, next(iter(other), None), next((a for a in p.answers if a.outcome == CONFLICT), None),
             next((g.first for g in p.missing), None)]
    turns = []
    for a in filter(None, picks):
        turns.append(Turn("user", a.question))
        if a.outcome == FOUND:
            turns.append(Turn("agent", f"«{quote(a.best, a, p.index)}»", a.best.clause.ref))
        elif a.outcome == CONFLICT:
            one, two, left, right = a.conflict
            turns.append(Turn("agent", f"Документы расходятся. В первом: {left}. Во втором: {right}. Сначала нужно решить, "
                              "какой пункт верный.", f"{one.clause.ref}; {two.clause.ref}"))
        else:
            turns.append(Turn("agent", "В загруженных документах ответ не нашёлся. Вопрос добавлен в список «Вопросы "
                              "без ответа».", p.rows([a])))
    return [Dialog("Вопрос студента и что отвечает агент", turns)] if turns else []
