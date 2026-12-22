"""Проверки приказа и отбор строк для выписок. ФИО в замечания не пишем: они идут и в открытую сводку.

Имя файла, графа и группа попадают в них из приказа как есть, фамилии в них закрывает report.hider.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from dataclasses import dataclass, field

from kuam_core.contract import InputError
from kuam_core.tables import norm, plural

from .parse import (NOTE_COLUMN, OTHER, PAPER_COLUMN, REFERENCE, WORD, Order, Person, Point, basis_dates, names_in,
                    plain, same, stated_counts, stem)

# вид замечания → заголовок, слово из правила «что останавливает выписку»
MAX_UNREAD = 100                                         # дальше это уже не приказ, а другой документ
KINDS = {
    "number": ("Не найден номер приказа", "номер"),
    "double": ("Два разных приказа с одним номером и датой", "номер"),
    "two": ("В одном файле два приказа", "номер"),
    "date": ("Не найдена дата приказа", "дата"),
    "future": ("Дата приказа ещё не наступила", "дата"),
    "sign": ("Не найдена подпись", "подпись"),
    "count": ("Число людей в тексте не сходится со списком", "число людей"),
    "conflict": ("Один человек, противоположные действия", "противоречие"),
    "annex": ("Неясно, к какому пункту относится приложение", ""),
    "repeat": ("Человек указан в списке дважды", "повтор"),
    "late": ("Основание датировано позже приказа", "дата основания"),
    "group": ("Группы нет в справочнике", "справочник"),
    "unit": ("Не определён получатель выписки", "справочник"),
    "blank": ("Пустая графа в строке", "пустая графа"),
    "inline": ("В тексте пункта названы другие люди", "список в тексте"),
    "basis": ("Не найдено основание приказа", "основание"),
    "nobody": ("В пункте не найден список людей", ""),
    "unread": ("Часть приказа не разобрана", ""),
    "privacy": ("В основании названы другие люди", ""),
    "copy": ("Приказ загружен дважды", ""),
}
STUDY = ("зачисление", "академический отпуск", "перевод", "стипендия или грант")
LOOKALIKE = str.maketrans("ABCEHKMOPTX", "АВСЕНКМОРТХ")                  # «ПО-24-1» набирают и латиницей
PERSON, BY_GROUP, BY_UNIT = "человек", "группа", "подразделение"


@dataclass
class Issue:
    kind: str
    order: Order
    detail: str
    evidence: str
    place: str
    action: str
    people: list[Person] = field(default_factory=list)          # чьи выписки затронуты
    doubt: bool = False                                         # возможны тёзки: решает человек
    norm: str = ""                                              # пункт нормы или правило, если замечание на нём основано
    stop: bool = False

    @property
    def title(self) -> str:
        return KINDS[self.kind][0]


@dataclass
class Extract:
    order: Order
    people: list[Person]
    group: str
    unit: str


def code(value: str) -> str:
    """«ПО 24-1», «по-24-1» и «ПО24-1» — одна группа."""
    return re.sub(r"[\W_]", "", value).upper().translate(LOOKALIKE)


class Units:
    """Справочник: группа или программа → подразделение-получатель."""

    def __init__(self) -> None:
        self.items: dict[str, set[str]] = defaultdict(set)

    def add(self, value: str, unit: str) -> None:
        for key in {code(value), code(value.split()[0]) if re.search(r"\d", value.split()[0]) else code(value)}:
            self.items[key].add(unit)

    def get(self, value: str) -> str:
        """Пусто, если строки нет или у неё два разных получателя."""
        options = [self.items.get(code(v), set()) for v in (value, value.split()[0])] if value else []
        return next((next(iter(o)) for o in options if len(o) == 1), "")

    def ambiguous(self, value: str) -> bool:
        return len(self.items.get(code(value), ())) > 1

    def of(self, person: Person) -> list[str]:
        found = [self.get(g) for g in person.groups]
        if not any(found):
            found = [self.get(person.program) or person.unit]
        return list(dict.fromkeys(u for u in found if u))


def stop_words(text: str) -> set[str]:
    words = {norm(w) for w in re.split(r"[;,]", text) if norm(w)}
    if unknown := words - {word for _, word in KINDS.values() if word}:
        raise InputError(f"Норма «Что останавливает выписку»: неизвестное слово «{'», «'.join(sorted(unknown))}». "
                         f"Можно указать: {', '.join(dict.fromkeys(w for _, w in KINDS.values() if w))}.")
    return words


def rows(people: list[Person]) -> str:
    """Места строк: «таблица 1, строки 4 и 9»."""
    split = [p.place.rpartition(" ") for p in people]
    if len(split) == 1 or len({head for head, _, _ in split}) > 1:
        return "; ".join(p.place for p in people)
    head = split[0][0].replace("строка", "строки").replace("абзац", "абзацы")
    numbers = [n for *_, n in split]
    return f"{head} {', '.join(numbers[:-1])} и {numbers[-1]}"


def point_name(point: Point) -> str:
    return f"п. {point.number}" if point.number else "приложение" if point.unclear else "приказ без пунктов"


def check_order(order: Order, today: dt.date, required: str) -> list[Issue]:
    """Реквизиты и списки одного приказа. required — ссылка на норму об обязательных реквизитах."""
    issues: list[Issue] = []

    def add(kind: str, detail: str, evidence: str, place: str, action: str, people=None, norm="") -> None:
        issues.append(Issue(kind, order, detail, evidence, place, action, order.people if people is None else people, norm=norm))

    if order.commands > 1:
        add("two", "Слово «ПРИКАЗЫВАЮ» или «БҰЙЫРАМЫН» встречается несколько раз. Агент не может решить, к какому номеру "
            "относится каждая строка", f"повторов: {order.commands}", "весь файл",
            "Сохранить каждый приказ и каждую языковую версию отдельным файлом")
    if not order.number:
        add("number", "В выписке должен стоять номер приказа, поэтому она не готовилась",
            order.trouble.get("number", "в шапке нет «№» с цифрами"), "шапка приказа",
            "Проверить регистрацию приказа и внести номер", norm=required)
    if not order.date:
        add("date", "В выписке должна стоять дата приказа, поэтому она не готовилась",
            order.trouble.get("date", "в шапке нет полной даты"), "шапка приказа", "Внести дату подписания", norm=required)
    elif order.date > today:
        add("future", "Приказ датирован будущим днём, поэтому выписки не готовились",
            f"дата приказа {order.date:%d.%m.%Y}, проверка {today:%d.%m.%Y}", "шапка приказа", "Проверить дату приказа")
    if not order.signer:
        add("sign", "В документе нет строки с должностью и фамилией подписавшего. Возможно, это проект приказа",
            order.trouble.get("sign", "строки с должностью руководителя нет"), order.signer_place or "конец приказа",
            "Загрузить подписанный приказ", norm=required)
    if not order.basis and not any(p.basis for p in order.points) and not REFERENCE.search(order.preamble):
        add("basis", "Нет строки «Основание» и нет ссылки на документ во вводной части. Выписки готовятся без основания",
            "слова «основание», «на основании», «в соответствии» не найдены", "весь приказ",
            "Проверить, издан ли приказ по заявлению, протоколу или другому документу", [])
    for place, reason in order.unread[:MAX_UNREAD]:
        add("unread", "Эта часть приказа не вошла ни в одну выписку", reason, place, "Прочитать это место и дополнить приказ", [])
    if (more := len(order.unread) - MAX_UNREAD) > 0:
        add("unread", "Таких мест в приказе больше", f"ещё мест: {more}", f"после: {order.unread[MAX_UNREAD - 1][0]}",
            "Проверить, приказ ли это, и загрузить файл заново", [])
    late = [d for d in basis_dates(order.basis or order.preamble) if order.date and d > order.date]
    if late:
        add("late", "Документ-основание составлен позже, чем подписан приказ",
            f"приказ {order.date:%d.%m.%Y}, основание {late[0]:%d.%m.%Y}", "основание приказа", "Сверить даты документов")
    for point in order.points:
        issues += check_point(order, point)
    return issues


def check_point(order: Order, point: Point) -> list[Issue]:
    issues, people, where = [], point.people, point_name(point)

    def add(kind: str, detail: str, evidence: str, place: str, action: str, touched: list[Person], doubt=False) -> None:
        issues.append(Issue(kind, order, detail, evidence, place, action, touched, doubt))

    # список бывает и в подпунктах: «1. Зачислить 10 студентов: 1.1 … 1.2 …»
    whole = [p for q in order.points if q is point or q.number.startswith(f"{point.number}.") for p in q.people]
    stated, lost = stated_counts(point.text), point.lost
    if whole and stated and not {len(whole), len(whole) + lost} & {*stated, sum(stated)}:
        add("count", "Неизвестно, кого не хватает или кто лишний, поэтому выписки по этому пункту не готовились",
            f"{where}: в тексте {' и '.join(map(str, stated))}, в списке {plural(len(whole), 'строка', 'строки', 'строк')}",
            point.place, "Сверить список с основанием и исправить число или список", whole)
    if not people and not lost and not whole and order.action(point) != OTHER and _personal(point, order):
        add("nobody", "Выписки по этому пункту не готовились", f"{where}: ни таблицы с ФИО, ни списка", point.place,
            "Проверить, нет ли списка в другом файле", [])
    if point.unclear and people:
        add("annex", "Действие для людей из этого списка неизвестно, поэтому выписки по нему не готовились",
            "ни один пункт не назван для этого приложения однозначно", people[0].place,
            "Указать в пункте номер приложения, а в приложении — тот же номер", people)
        return issues
    if len(people) > 1 and all(p.text == point.text and not p.head for p in people):
        add("inline", "Одну строку для каждого из текста не вырезать, не показав остальных",
            f"{where}: {len(people)} ФИО в одном предложении", point.place, "Оформить людей списком или таблицей", people)
        return issues
    if people and strangers(point.text, people[:1] if len(people) == 1 else [], order.people):
        add("inline", "Текст пункта повторяется в каждой выписке, и её получатель увидел бы чужую фамилию",
            f"{where}: ФИО в тексте пункта", point.place, "Перенести ФИО из текста пункта в список или в отдельный пункт", people)
    done: set[int] = set()
    for i, first in enumerate(people):
        twins = [first, *(p for p in people[i + 1:] if same(first, p))]
        if len(twins) > 1 and id(first) not in done:
            done |= {id(p) for p in twins}
            groups = list(dict.fromkeys(g for p in twins for g in p.groups))
            differ = len({tuple(p.groups) for p in twins}) > 1
            add("repeat", "Группы разные: возможно, это тёзки" if differ else "Непонятно, какая строка верная",
                f"{where}: {rows(twins)}" + (f"; группы: {', '.join(groups)}" if groups else ""), rows(twins),
                "Оставить одну строку или подтвердить, что это разные люди", twins, differ)
    for person in people:
        papers = [(h, d) for h, c in zip(person.head, person.cells) if PAPER_COLUMN.search(norm(h)) for d in basis_dates(c)]
        papers += [("Основание", d) for d in basis_dates(point.basis)]
        if order.date and (late := [(h, d) for h, d in papers if d > order.date]):
            add("late", "Документ-основание составлен позже, чем подписан приказ",
                f"приказ {order.date:%d.%m.%Y}, графа «{late[0][0]}»: {late[0][1]:%d.%m.%Y}", person.place,
                "Сверить даты документов", [person])
        if empty := _blanks(person, people):
            add("blank", f"Не заполнено: {', '.join(empty)}. У остальных в списке графа заполнена",
                f"{where}: пустая графа «{empty[0]}»", person.place, "Дополнить строку приказа", [person])
    return issues


def _personal(point: Point, order: Order) -> bool:
    return bool(stated_counts(point.text) or re.search(r"следующ|список|списк|приложени|келесі|тізім|қосымша", point.text, re.I)
                or len(order.points) == 1)


def _blanks(person: Person, people: list[Person]) -> list[str]:
    """Графа считается пропущенной, если у большинства в той же таблице она заполнена. Прочерк — это ответ, а не пропуск."""
    table = [p for p in people if p.head == person.head]
    return [h for i, h in enumerate(person.head) if not person.cells[i] and h and not NOTE_COLUMN.search(norm(h))
            and 2 * sum(bool(p.cells[i]) for p in table) > len(table)]


def check_units(orders: list[Order], units: Units | None, by: str, name: str) -> list[Issue]:
    """Группа есть в справочнике, а у каждой выписки есть получатель."""
    issues = []
    for person in (p for order in orders for p in order.people):
        missing = [g for g in person.groups if units and not units.get(g)]
        if missing and not units.get(person.program):
            two = units.ambiguous(missing[0])
            issues.append(Issue("group", person.order, "Агент не подбирает похожую группу сам: выписка ушла бы не туда",
                                f"группа «{missing[0]}» — " + ("два разных получателя" if two else "нет строки")
                                + f" в файле «{name}»", person.place, "Исправить группу в приказе или дополнить справочник",
                                [person]))
        elif by == BY_UNIT and not (units or Units()).of(person) or by == BY_GROUP and not (person.groups or person.unit):
            issues.append(Issue("unit", person.order, "В приказе нет группы или подразделения этого человека",
                                "графы «Группа» и «Подразделение» пустые или их нет", person.place,
                                "Дополнить приказ или готовить выписки на человека", [person]))
    return issues


def check_conflicts(orders: list[Order], days: int, rule: str) -> list[Issue]:
    """«Отчислить» и «зачислить», «перевести», «назначить стипендию» одному человеку в близкие даты."""
    by_surname: dict[str, list[Person]] = defaultdict(list)
    for person in (p for order in orders for p in order.people):
        by_surname[person.stems[0]].append(person)
    issues = []
    for namesakes in by_surname.values():
        for out in (p for p in namesakes if p.order.action(p.point) == "отчисление"):
            for other in namesakes:
                action, dates = other.order.action(other.point), (out.order.date, other.order.date)
                if action not in STUDY or not same(out, other) or (all(dates) and abs((dates[0] - dates[1]).days) > days):
                    continue
                differ = bool(out.groups and other.groups and not {code(g) for g in out.groups} & {code(g) for g in other.groups})
                issues.append(Issue(
                    "conflict", out.order, "Группы разные: возможно, это тёзки" if differ else
                    "Какой приказ действует, решает ответственный сотрудник",
                    f"отчисление — приказ {out.order.label}, {point_name(out.point)}; {action} — приказ {other.order.label}, "
                    f"{point_name(other.point)}", f"{out.place}; {other.order.path.name}, {other.place}",
                    "Решить, какое действие верно", [out, other], differ, rule))
    return issues


def check_versions(orders: list[Order]) -> tuple[list[Order], list[Issue]]:
    """Один номер и дата: русская и казахская версии одного приказа, повторно загруженный файл или ошибка номера."""
    kept: list[Order] = []
    issues = []
    for order in orders:
        key = plain(order.number), order.date
        twin = next((o for o in kept if all(key) and (plain(o.number), o.date) == key), None)
        equal = twin and sorted(p.stems[:2] for p in twin.people) == sorted(p.stems[:2] for p in order.people)
        if twin and equal and twin.lang == order.lang:
            issues.append(Issue("copy", twin, "Второй файл пропущен, чтобы выписки не повторились",
                                f"тот же номер, дата и список: «{order.path.name}»", "весь файл", "Ничего делать не нужно, если это один и тот же приказ"))
            continue
        if twin and not equal:
            issues.append(Issue("double", twin, "Списки людей разные, поэтому выписки по обоим файлам не готовились",
                                f"«{twin.path.name}»: {len(twin.people)}, «{order.path.name}»: {len(order.people)} чел.",
                                f"второй файл «{order.path.name}»", "Проверить номер или сверить русскую и казахскую версии",
                                twin.people + order.people))
        kept.append(order)
    return kept, issues


# ---------- отбор ----------
def strangers(text: str, own: list[Person], everyone: list[Person]) -> bool:
    """Есть ли в тексте кто-то, кроме получателя выписки. Фамилию без инициалов узнаём по спискам приказов."""
    for name in names_in(text):
        guest = Person(name, Point("", "", ""), "")
        if not any(same(guest, p) for p in own):
            return True
    mine = {p.stems[0] for p in own}
    others = {p.stems[0] for p in everyone} - mine
    return any(stem(w) in others for w in re.findall(rf"{WORD}|[A-Z][A-Za-z]+", text))


def pack(orders: list[Order], held: set[int], units: Units | None, by: str) -> list[Extract]:
    """Выписки в порядке приказов. На группу или подразделение — одна выписка из каждого приказа."""
    units = units or Units()
    extracts = []
    for order in orders:
        shared: dict[str, Extract] = {}
        for person in (p for p in order.people if id(p) not in held):
            places = units.of(person)
            if by == PERSON:
                extracts.append(Extract(order, [person], " → ".join(person.groups), "; ".join(places)))
                continue
            for key in places if by == BY_UNIT else person.groups or [person.unit]:
                if code(key) not in shared:
                    shared[code(key)] = Extract(order, [], key if by == BY_GROUP and person.groups else "",
                                                key if by == BY_UNIT else units.get(key) or person.unit)
                shared[code(key)].people.append(person)
        extracts += shared.values()
    return extracts
