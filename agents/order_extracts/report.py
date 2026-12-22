"""Результат: пакет выписок, реестр, сводка без персональных данных, замечания и письма."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable
from functools import cache
from pathlib import Path

from kuam_core import privacy
from kuam_core.contract import Bar, Chart, Draft, Finding, Metric, Result, Table
from kuam_core.export import save_docx, save_xlsx
from kuam_core.norms import Norms
from kuam_core.tables import plural

from .extracts import Template, save
from .parse import Order, Person, alike, name_words, plain
from .rules import BY_GROUP, BY_UNIT, KINDS, PERSON, Extract, Issue

OWNER = "Канцелярия и офис регистратора"
MAX_LETTERS = MAX_NAMES = 3
EACH = {PERSON: "по одной на каждую строку приказа", BY_GROUP: "по одной на группу из каждого приказа",
        BY_UNIT: "по одной на подразделение из каждого приказа"}
LOST = ("nobody", "unread")                              # часть приказа, где могли остаться люди
LANGS = {"ru": "русский", "kk": "казахский"}
WORDS = re.compile(r"\[[А-ЯЁ]+\]|[^\W\d_]+(?:-[^\W\d_]+)*")
GROUP_TAIL = re.compile(r"[\s-]?\d{2}-\d{1,2}(?![\d-])")                                 # «КИМ-24-1» — группа, а не Ким
ORG = re.compile(r"(?:(?:деканат|кафедр|центр|офис|департамент|управлени|служб|библиотек|высш|школ|колледж|бөлім|жоғары)"
                 r"\w*\s+)+", re.I)
# «О ДВИЖЕНИИ КОНТИНГЕНТА»: в строке прописными имя от обычных слов отличает только словарь
CAPS = re.compile(r"\b(?:движени|контингент|отчисл|зачисл|перев|восстановл|предоставл|академ|отпуск|назнач|стипенд|допу[сщ]|итогов"
                  r"|аттестац|студент|магистр|доктор|обуча|курс|групп|факультет|институт|кафедр|образоват|программ|выпуск|присвоен"
                  r"|присужд|квалиф|степен|бакалавр|практик|направл|команд|состав|грант|вакантн|мест|выход|измен|фамили|внесен"
                  r"|приказ|семестр|учебн|год|основ|платн|бюджет|форм|заявлен|туралы|оқу|шығар|қабылда|ауыстыр|демалыс|шәкіртақы"
                  r"|тағайында|беру|көшір|жібер|қорытынды|білім|мамандық|топ)\w*", re.I)
Hide = Callable[[str], str]


def hider(orders: list[Order]) -> Hide:
    """Чем закрывать текст для страницы, сводки и писем.

    Людей из приказов узнаём в любом падеже, без отчества и по одной фамилии, остальных закрывает ядро по виду записи.
    Лишнее закрытое слово безопаснее пропущенного имени.
    """
    known: dict[tuple[str, bool], set[str]] = defaultdict(set)              # первая буква и фамилия ли это → слова
    for name in {n for o in orders for n in (*(p.name for p in o.people), *o.partial) if re.search(r"[^\W\d_]", n)}:
        for i, word in enumerate(name_words(name)[:3]):
            for part in word.split("-"):
                if len(part) > 1:
                    known[plain(part)[0], i == 0].add(part)

    @cache
    def named(word: str, surname: bool) -> bool:
        return any(alike(part, k) for part in word.split("-") if len(part) > 1 for k in known.get((plain(part)[0], surname), ()))

    @cache
    def hide(text: str) -> str:
        source = unicodedata.normalize("NFC", text).replace("_", " ")                       # имена файлов из macOS
        if source.isupper():
            source = CAPS.sub(lambda m: m[0].lower(), source)
        closed = privacy.hide(source, lone=True, pairs=True)
        words = [m for m in WORDS.finditer(closed)
                 if m[0][0] != "[" and not (m[0].isupper() and GROUP_TAIL.match(closed, m.end()))]
        beside = [bool(i) and closed[words[i - 1].end():m.start()].isspace() for i, m in enumerate(words)]
        found, tail = [], 0                            # tail — сколько слов после фамилии ещё могут быть именем и отчеством
        for m, near in zip(words, beside):
            big = m[0][0].isupper()
            surname = (big or len(m[0]) > 2) and named(m[0], True)          # файлы называют и с маленькой буквы
            tail = 2 if surname else tail - 1 if near else -1
            found.append(surname or named(m[0], False) and (big or tail >= 0) or big and tail >= 0)
            tail = tail if found[-1] else -1
        for i in range(len(words) - 2, -1, -1):                                                      # «ольга ким»
            found[i] = found[i] or found[i + 1] and beside[i + 1] and named(words[i][0], False)
        for m in (m for m, hit in zip(reversed(words), reversed(found)) if hit):
            closed = f"{closed[:m.start()]}[ФИО]{closed[m.end():]}"
        return text if closed == source else re.sub(r"\[ФИО\](?:[\s-]+\[ФИО\])+", "[ФИО]", closed)

    return hide


def unit_name(unit: str, hide: Hide) -> str:
    """Подразделение без фамилий. «Деканат ФЭП» похоже на имя и фамилию, поэтому первое слово проверяем отдельно."""
    lead = ORG.match(unit)
    return lead.group() + hide(unit[lead.end():]) if lead else hide(unit)


def build(orders: list[Order], issues: list[Issue], extracts: list[Extract], held: set[int], norms: Norms,
          template: Template | None, by: str, out: Path) -> Result:
    hide = hider(orders)
    issues.sort(key=lambda i: (not i.stop, list(KINDS).index(i.kind), orders.index(i.order) if i.order in orders else 0))
    lines, waiting = sum(len(o.people) for o in orders), len(held)
    stops = [i for i in issues if i.stop]
    summary = (f"Проверено приказов: {len(orders)}, строк с людьми в них: {lines}. Готово выписок: {len(extracts)}, "
               "в каждой номер и дата своего приказа." if extracts else
               f"Проверено приказов: {len(orders)}, строк с людьми в них: {lines}. Готовых выписок пока нет.")
    summary += (f" Отложено строк: {waiting}. Сначала нужно уточнить {plural(len(stops), 'место', 'места', 'мест')} "
                f"в {'приказе' if len(orders) == 1 else 'приказах'}." if waiting else "")
    clean = sum(not any(i.order is o for i in stops) and not _held(o, held) for o in orders)
    result = Result(summary, metrics=[
        Metric("Приказов проверено", str(len(orders)), f"без вопросов: {clean}"),
        Metric("Строк с людьми", str(lines), "столько записей в списках приказов"),
        Metric("Готово выписок", str(len(extracts)), EACH[by], "good" if extracts else "neutral"),
        Metric("Отложено строк", str(waiting), "до уточнения приказа", "warn") if waiting else
        Metric("Отложено строк", "0", "все строки сошлись", "good")])
    result.findings = [finding(i, hide) for i in issues]
    result.charts = [Chart("Какая часть строк каждого приказа готова к выписке", [_bar(o, held, hide) for o in orders], 100,
                           "Остальные строки ждут уточнения приказа")]
    sends = _recipients(extracts)
    overview = Table("Приказы", ["Приказ", "О чём", "Язык", "Строк", "Готово", "Отложено"],
                     [[hide(o.label), hide(o.heading) or "—", LANGS[o.lang], len(o.people),
                       len(o.people) - _held(o, held), _held(o, held)] for o in orders])
    check = Table("Что уточнить", ["Приказ", "Что не сходится", "Основание", "Где", "Что сделать"],
                  [[hide(i.order.label), i.title, hide(i.evidence), hide(i.place), i.action] for i in issues])
    wide = by != PERSON
    routes = Table("Кому направить", ["Получатель", "Выписок", *(["Человек в них"] if wide else [])],
                   [[unit_name(unit, hide), *counts[:1 + wide]] for unit, *counts in sends])
    waits: dict[int, tuple[Person, list[Issue]]] = {}
    for issue in stops:
        for person in issue.people:
            waits.setdefault(id(person), (person, []))[1].append(issue)
    result.tables = [overview, *([routes] if sends else []),
                     *([Table("Отложенные строки", ["Приказ", "Кто", "Группа", "Причина", "Где"],
                              [[hide(p.order.label), p.short, hide(", ".join(p.groups)) or "—", _titles(found), p.place]
                               for p, found in waits.values()],
                              "Полные ФИО — только в закрытом реестре")] if waits else [])]
    result.drafts = _to_authors(orders, issues, hide) + _to_units(sends, extracts, waits, hide)
    if extracts:
        package = save(out / "Выписки из приказов.docx", extracts, norms, template)
        result.files.append(package)
        result.restricted.append(package)
    registry = save_xlsx(out / "Реестр выписок.xlsx", _registry(extracts, waits, check))
    result.files.append(registry)
    result.restricted.append(registry)
    result.files.append(save_docx(out / "Сводка по приказам.docx", "СВОДКА ПО ПРИКАЗАМ И ВЫПИСКАМ", [
        ("", [summary]), ("Приказы", [overview]), *([("Что уточнить до выдачи выписок", [check])] if issues else []),
        *([("Кому направить готовые выписки", [routes])] if sends else [])],
        "ФИО в сводке закрыты автоматически: просмотрите её перед отправкой. Готовые выписки и реестр с ФИО лежат в "
        "отдельных закрытых файлах."))
    for key in ("requisites", "date_words", "one_language", "certify", "certify.ru"):
        norms.get(key)
    result.notes = ["Выписка становится документом после сверки с подлинником, подписи и печати. Агент видит файл приказа, "
                    "а не живую подпись или ЭЦП.",
                    "Действующие Правила документирования не дают формы выписки из приказа: вид выписки утверждает университет."]
    return result


def finding(issue: Issue, hide: Hide) -> Finding:
    detail = f"{hide(issue.detail)}. {_who(issue)}".strip()
    if len(issue.people) > MAX_NAMES:
        detail += f" Отложено: {plural(len(issue.people), 'строка', 'строки', 'строк')}."
    severity = "high" if issue.stop else "medium" if KINDS[issue.kind][1] or issue.kind in LOST else "low"
    evidence = hide(issue.evidence) + (f". {issue.norm}" if issue.norm else "")
    return Finding(severity, f"{issue.title}: {hide(issue.order.label)}", detail, evidence, hide(f"{issue.order.path.name}, {issue.place}"),
                   f"Проверить человеку. {issue.action}" if issue.doubt else issue.action, OWNER)


def _who(issue: Issue) -> str:
    """Фамилии с инициалами. Человек из списка и из таблицы — один: показываем именительный падеж из таблицы."""
    people = {(p.stems[0], *(s[0] for s in p.stems[1:])): p.short for p in sorted(issue.people, key=lambda p: bool(p.head))}
    return f"Кого касается: {', '.join(people.values())}" if 0 < len(people) <= MAX_NAMES else ""


def _held(order: Order, held: set[int]) -> int:
    return sum(id(p) in held for p in order.people)


def _bar(order: Order, held: set[int], hide: Hide) -> Bar:
    whole = len(order.people)
    ready = whole - _held(order, held)
    share = round(100 * ready / whole, 1) if whole else 0
    return Bar(hide(order.label), share, f"{ready} из {whole}", "good" if whole and ready == whole else "warn" if ready else "bad")


def _recipients(extracts: list[Extract]) -> list[list]:
    """Получатель → сколько выписок и людей. При переводе между факультетами выписка нужна обоим."""
    found: dict[str, list[int]] = {}
    for extract in extracts:
        for unit in filter(None, extract.unit.split("; ")):
            row = found.setdefault(unit, [0, 0])
            row[0], row[1] = row[0] + 1, row[1] + len(extract.people)
    return [[unit, *counts] for unit, counts in sorted(found.items())]


def _registry(extracts: list[Extract], waits: dict, check: Table) -> list[Table]:
    ready = [[n, e.order.number, e.order.date, p.order.heading, p.point.number, p.name, ", ".join(p.groups), e.unit or "—",
              e.order.action(p.point), LANGS[e.order.lang], f"{e.order.path.name}, {p.place}", ""]
             for n, e in enumerate(extracts, start=1) for p in e.people]
    late = [[p.order.number or "—", p.order.date or "—", p.name, ", ".join(p.groups), _titles(found),
             "; ".join(i.evidence for i in found), f"{p.order.path.name}, {p.place}", "; ".join(i.action for i in found)]
            for p, found in waits.values()]
    return [Table("Реестр выписок", ["№ в пакете", "Приказ №", "Дата приказа", "О чём", "Пункт", "ФИО", "Группа",
                                     "Кому направить", "Действие", "Язык", "Строка приказа", "Выдано: дата, подпись"], ready,
                  "Номер в пакете — порядковый номер выписки в файле «Выписки из приказов.docx»"),
            Table("Отложено", ["Приказ №", "Дата приказа", "ФИО", "Группа", "Что не сходится", "Основание", "Строка приказа",
                               "Что сделать"], late, "Выписки по этим строкам не готовились"),
            check]


def _titles(issues: list[Issue]) -> str:
    return "; ".join(dict.fromkeys(i.title for i in issues))


def _to_authors(orders: list[Order], issues: list[Issue], hide: Hide) -> list[Draft]:
    """Письмо исполнителю приказа. Если приказов с вопросами больше трёх — одно общее."""
    asked = [(o, [i for i in issues if i.order is o and (KINDS[i.kind][1] or i.kind in LOST)]) for o in orders]
    asked = [(hide(o.label), found) for o, found in asked if found]
    if len(asked) > MAX_LETTERS:
        body = "\n\n".join(f"Приказ {label}\n{_questions(found, hide)}" for label, found in asked)
        return [Draft("message", "Уточнить приказы до выдачи выписок", _letter(body), "Исполнителям приказов",
                      f"Несовпадения в {plural(len(asked), 'приказе', 'приказах', 'приказах')}")]
    return [Draft("message", f"Уточнить приказ {label}", _letter(f"Приказ {label}\n{_questions(found, hide)}"),
                  "Исполнителю приказа", _titles(found)) for label, found in asked]


def _questions(issues: list[Issue], hide: Hide) -> str:
    lines = []
    for n, i in enumerate(issues, start=1):
        lines.append(f"{n}. {i.title}: {hide(i.evidence)}. Место: {hide(i.place)}. {_who(i)}".rstrip())
        lines.append(f"Просим {_lower(i.action)}.")
    return "\n".join(lines)


def _letter(body: str) -> str:
    return (f"Здравствуйте!\n\nПри подготовке выписок нашли места, которые нужно уточнить.\n\n{body}\n\n"
            "После уточнения загрузим приказ ещё раз и подготовим недостающие выписки.\n\n"
            "Спасибо!\nКанцелярия")


def _to_units(sends: list[list], extracts: list[Extract], waits: dict, hide: Hide) -> list[Draft]:
    def orders_of(unit: str) -> str:
        found: dict[str, int] = {}
        for e in extracts:
            if unit in e.unit.split("; "):
                name = hide(e.order.label) + (f" «{hide(e.order.heading)}»" if e.order.heading else "")
                found[name] = found.get(name, 0) + len(e.people)
        return "\n".join(f"— приказ {name}: {plural(n, 'человек', 'человека', 'человек')}" for name, n in found.items())

    def letter(count: str, body: str) -> str:
        later = " Часть строк отложена до уточнения приказов, их пришлём отдельно." if waits else ""
        return (f"Здравствуйте!\n\nНаправляем {count} из приказов.\n\n{body}\n\nПросим передать выписки адресатам и сообщить, "
                f"если какой-то строки не хватает.{later}\n\nСпасибо!\nКанцелярия")

    basis = "Получатель определён по справочнику групп или по графе приказа"
    if len(sends) > MAX_LETTERS:
        body = "\n\n".join(f"{unit_name(unit, hide)}: {plural(n, 'выписка', 'выписки', 'выписок')}\n{orders_of(unit)}" for unit, n, _ in sends)
        return [Draft("message", "Выписки для подразделений", letter("выписки", body), "Подразделениям по списку", basis)]
    return [Draft("message", f"Выписки: {unit_name(unit, hide)}", letter(plural(n, "выписку", "выписки", "выписок"), orders_of(unit)),
                  unit_name(unit, hide), f"{basis}, выписок: {n}") for unit, n, _ in sends]


def _lower(text: str) -> str:
    return text[:1].lower() + text[1:]
