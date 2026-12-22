"""Таблицы, протокол комиссии и черновики писем по результатам сопоставления."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from kuam_core.contract import Draft, Table
from kuam_core.export import cell_text, save_docx, save_xlsx
from kuam_core.norms import Norms
from kuam_core.tables import ROW, plural, to_decimal

from .rules import (BOARD, COLLEGE, CREDIT, DONE, LOW, OUT, REFUSED, REPEAT, RESTORE, TRANSFER, ZERO, Case, Course,
                    Doubt, Mark, Plan, Slot, name_key)

OWNER = "Офис регистратора"
BASES = {TRANSFER: "перевод", RESTORE: "восстановление", COLLEGE: "поступление после колледжа"}


@dataclass
class Picture:
    today: dt.date
    norms: Norms
    plan_file: str
    plan: Plan
    plan_doubts: list[Doubt]
    split: list[int]
    memory: int = 0
    memory_doubts: list[Doubt] = field(default_factory=list)
    unread: list[Doubt] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    ects: list[str] = field(default_factory=list)        # файлы, где кредиты и ECTS различаются
    cases_filled: int = 0
    cases: list[Case] = field(default_factory=list)

    def note_skipped(self, file: str, rows: list[int]) -> None:
        if rows:
            self.skipped.append(f"«{file}», {rows_text(rows)}")

    def note_ects(self, file: str, rows: list[dict]) -> None:
        differ = [r[ROW] for r in rows if None not in (a := to_decimal(r["credits"]), b := to_decimal(r["ects"])) and a != b]
        if differ:
            self.ects.append(f"«{file}», {rows_text(differ)}")

    def sum(self, name: str, past: bool | None = None) -> Decimal:
        return sum((c.total(name, past) for c in self.cases), ZERO)

    def owed(self) -> Decimal:
        return self.sum("owed", True)

    def lost(self, *states: str) -> Decimal:
        return sum((m.course.credits or ZERO for c in self.cases for m in c.of(*states)), ZERO)

    def surplus(self) -> Decimal:
        """Кредиты сверх плана у дисциплин, которые засчитаны или ждут решения."""
        return sum((max((m.course.credits or ZERO) - m.credited - m.pending, ZERO)
                    for c in self.cases for m in c.of(CREDIT, BOARD)), ZERO)

    def questions(self) -> list[tuple[Case, Mark]]:
        return [(c, m) for c in self.cases for m in c.of(BOARD)]


# ---------- слова ----------
def num(value) -> str:
    return cell_text(value)


def cr(value: Decimal | None) -> str:
    if value is None:
        return "кредиты не указаны"
    if value != int(value):
        return f"{num(value)}\u00a0кредита"
    return plural(int(value), "кредит", "кредита", "кредитов").replace(str(int(value)), num(value))      # 2 695, а не 2695


def genitive(value: Decimal) -> str:
    """«до 21 кредита», «до 22 кредитов», «до 2,5 кредита»."""
    if value != int(value):
        return cr(value)
    return f"{num(value)}\u00a0{'кредита' if value % 10 == 1 and value % 100 != 11 else 'кредитов'}"


def disciplines(n: int) -> str:
    return plural(n, "дисциплина", "дисциплины", "дисциплин")


def pair(m: Mark, link: str) -> str:
    """Одно название, если они совпали, иначе оба."""
    names = dict.fromkeys(s.row.name for s in m.slots if name_key(s.row.name) != m.course.key)
    return f"«{m.course.name}»" + (link + ", ".join(f"«{n}»" for n in names) if names else "")


def listed(items, limit: int) -> str:
    items = list(items)
    return "; ".join(items[:limit]) + (f"; ещё {len(items) - limit}" if len(items) > limit else "")


def rows_text(numbers) -> str:
    """[2, 3, 4, 9] → «строки 2–4, 9», [7] → «строка 7»."""
    spans: list[list[int]] = []
    for n in sorted(set(numbers)):
        if spans and n == spans[-1][1] + 1:
            spans[-1][1] = n
        else:
            spans.append([n, n])
    text = ", ".join(str(a) if a == b else f"{a}–{b}" for a, b in spans)
    return ("строка " if len(spans) == 1 and spans[0][0] == spans[0][1] else "строки ") + text


def where(courses: list[Course]) -> str:
    files = dict.fromkeys(c.file for c in courses)
    return "; ".join(f"«{f}», {rows_text(c.row for c in courses if c.file == f)}" for f in files)


def label(c: Case) -> str:
    return f"{c.app.title}, {BASES.get(c.app.base, 'заявление')} → {c.app.target} семестр"


def lack(s: Slot) -> str:
    part = f" из {num(s.row.credits)}" if s.owed < s.row.credits else ""
    return f"«{s.row.name}», {num(s.owed)}{part} кр., семестр {s.row.semester}"


def _origin(courses) -> str:
    return "; ".join(f"{c.name} ({num(n)})" for c, n in courses)


# ---------- таблицы ----------
def totals_table(p: Picture) -> Table:
    rows = [[c.app.number, BASES.get(c.app.base, "не указано"), c.app.target, c.plan_past, c.total("credited", True),
             c.total("pending", True), c.total("owed", True), c.total("credited", False), c.total("pending", False)]
            for c in p.cases]
    return Table("Итог по заявлениям", ["Заявление", "Основание", "На семестр", "План прошлых семестров", "Засчитать",
                                        "Решает комиссия", "Досдать", "Засчитать за будущие семестры",
                                        "Комиссия, будущие семестры"], rows,
                 "Кредиты. План прошлых семестров = засчитать + решает комиссия + досдать")


def owed_table(p: Picture) -> Table:
    rows = [[c.app.number, s.row.semester, s.row.code, s.row.name, s.row.credits, s.credited, s.pending, s.owed,
             _reason(c, s)] for c in p.cases for s in c.owed]
    return Table("Академическая разница", ["Заявление", "Семестр плана", "Код", "Дисциплина плана", "Кредиты",
                                           "Засчитать", "Комиссия", "Досдать", "Почему"], rows,
                 "Дисциплины плана прошлых семестров, которые не закрыты")


def _reason(c: Case, s: Slot) -> str:
    if s.got:
        return "кредитов меньше, чем в плане"
    if s.maybe:
        return "остаток после спорной пары"
    names = {name_key(n) for n in Plan.variants(s.row)}
    return "оценка ниже проходной" if any(m.course.key in names for m in c.of(LOW)) else "в транскрипте нет"


def question_table(p: Picture) -> Table:
    return Table("Вопросы комиссии", ["Заявление", "Дисциплина в транскрипте", "Кредиты", "Оценка", "Дисциплина плана",
                                      "Кредиты плана", "Почему вопрос"],
                 [[c.app.number, m.course.name, _credits(m.course), m.course.grade, _planned(m),
                   sum(s.row.credits for s in m.slots), m.why] for c, m in p.questions()],
                 "Пары не засчитаны, пока комиссия их не утвердит")


def _credits(c: Course):
    return "не указаны" if c.credits is None else c.credits


def card(path: Path, p: Picture) -> Path:
    courses = [[c.app.number, m.course.semester, m.course.code, m.course.name, _credits(m.course), m.course.grade,
                m.state, m.credited, m.pending, "; ".join(dict.fromkeys(s.row.name for s in m.slots)), _basis(m),
                f"{m.course.file}, строка {m.course.row}"] for c in p.cases for m in c.marks]
    plan = [[c.app.number, s.row.semester or "не указан", s.row.code, s.row.name, s.row.cycle, s.row.component,
             s.row.credits, _origin(s.got), s.credited, _origin(s.maybe), s.pending, s.owed, _state(s)]
            for c in p.cases for s in c.slots]
    tables = [
        totals_table(p),
        Table("Транскрипт", ["Заявление", "Семестр", "Код", "Дисциплина в транскрипте", "Кредиты", "Оценка", "Итог",
                             "Засчитать", "Решает комиссия", "Дисциплина плана", "Основание", "Где в файле"], courses,
              "Каждая строка транскрипта и что с ней предлагается сделать"),
        Table("План", ["Заявление", "Семестр", "Код", "Дисциплина плана", "Цикл", "Компонент", "Кредиты",
                       "Чем закрыта", "Засчитать", "Что решает комиссия", "Кредиты комиссии", "Не закрыто", "Состояние"],
              plan, "Каждая строка учебного плана. Академическая разница — строки «досдать»"),
        owed_table(p)]
    if doubts := p.unread + p.plan_doubts + p.memory_doubts:
        tables.append(Table("Проверить строки", ["Файл", "Строка", "Что проверить"],
                            [[d.file, d.row, d.what] for d in doubts]))
    return save_xlsx(path, tables, "Карта соответствий. Проект, решение принимает комиссия")


def _state(s: Slot) -> str:
    if s.owed <= 0:
        return "ждёт решения комиссии" if s.maybe else "закрыта"
    return "досдать" if s.past else "изучается по плану" if s.row.semester else "семестр не указан"


def questions(path: Path, p: Picture) -> Path:
    """Файл с графами таблицы соответствий: после решения комиссии его загружают в агента как память."""
    rows = {}
    for c, m in p.questions():
        for row in {s.row.name: s.row for s in reversed(m.slots)}.values():
            rows.setdefault((m.course.key, m.course.place, row.name), [
                m.course.name, m.course.place, row.name, row.code, "", "", _credits(m.course), row.credits, m.why, []
            ])[-1].append(c.app.number)
    return save_xlsx(path, [Table("Соответствия", [
        "Дисциплина в транскрипте", "Откуда", "Дисциплина плана", "Код плана", "Решение", "Протокол",
        "Кредиты в транскрипте", "Кредиты плана", "Почему вопрос", "Заявления"],
        [[*r[:-1], ", ".join(dict.fromkeys(r[-1]))] for r in rows.values()],
        "Впишите в графу «Решение» слово «засчитывать» или «не засчитывать» и номер протокола. Затем загрузите файл "
        "как «Утверждённые соответствия»")])


# ---------- протокол ----------
def protocol(path: Path, p: Picture) -> Path:
    n = p.norms
    sections = [
        ("", [f"Проект подготовлен {p.today:%d.%m.%Y}. Вступает в силу после решения комиссии и подписей.",
              "Протокол № ______ от «____» ______________ 20____ г.",
              "Председатель комиссии: ______________________________",
              "Члены комиссии: ______________________________",
              "Секретарь: ______________________________"]),
        ("Повестка дня", [f"О перезачёте кредитов и академической разнице. Заявлений: {len(p.cases)}. "
                          f"Учебный план: «{p.plan_file}»."]),
        ("Основание", [f"{n.ref('board')}; {n.ref('carry')}."]),
        ("Итог по заявлениям", [_short_totals(p)])]
    for i, c in enumerate(p.cases, start=1):
        sections.append((f"{i}. Заявление {c.app.title}: {BASES.get(c.app.base, 'основание не указано')}, "
                         f"зачисление на {c.app.target}-й семестр", _case_items(c)))
    sections.append(("Подписи", ["Председатель комиссии  ____________________  /____________________/",
                                 "Члены комиссии  ____________________  /____________________/",
                                 "Секретарь  ____________________  /____________________/"]))
    return save_docx(path, "ПРОЕКТ ПРОТОКОЛА\nзаседания комиссии по перезачёту кредитов", sections,
                     "Черновик подготовлен программой по транскриптам и учебному плану. Спорные пары не засчитаны.")


def _short_totals(p: Picture) -> Table:
    full = totals_table(p)
    return Table(full.title, full.columns[:7], [row[:7] for row in full.rows])


def _planned(m: Mark) -> str:
    """«Физическая культура, семестр 1, 2»: одно название встречается в плане несколько раз."""
    names = dict.fromkeys(s.row.name for s in m.slots)
    return "; ".join(f"{name}, семестр " + ", ".join(str(s.row.semester or "не указан") for s in m.slots
                                                     if s.row.name == name) for name in names)


def _basis(m: Mark) -> str:
    short = next((s for s in m.slots if m.state == CREDIT and s.owed > 0), None)
    return m.why + (f"; в плане {num(short.row.credits)}, не хватает {num(short.owed)}" if short else "")


def _case_items(c: Case) -> list:
    items: list = [f"В транскрипте дисциплин: {len(c.marks)}. В учебном плане до {c.app.target}-го семестра: "
                   f"{cr(c.plan_past)}."]
    if marks := c.of(CREDIT):
        items += ["Предлагается засчитать:", Table("", ["Дисциплина в транскрипте", "Кредиты", "Оценка",
                                                        "Дисциплина плана", "Засчитать", "Основание"],
                  [[m.course.name, m.course.credits, m.course.grade, _planned(m), m.credited, _basis(m)] for m in marks])]
    if marks := c.of(BOARD):
        items += ["Решает комиссия:", Table("", ["Дисциплина в транскрипте", "Кредиты", "Оценка", "Дисциплина плана",
                                                 "Можно засчитать", "Почему вопрос", "Решение комиссии"],
                  [[m.course.name, _credits(m.course), m.course.grade, _planned(m), m.pending, m.why, ""]
                   for m in marks])]
    if marks := c.of(LOW, REPEAT, DONE, REFUSED, OUT):
        items += ["Не предлагается засчитать:", Table("", ["Дисциплина в транскрипте", "Кредиты", "Оценка", "Причина"],
                  [[m.course.name, _credits(m.course), m.course.grade,
                    m.why if m.state in (REPEAT, DONE) else m.state] for m in marks])]
    if c.owed:
        items += ["Академическая разница:", Table("", ["Семестр плана", "Код", "Дисциплина плана", "Досдать, кредитов",
                                                       "Почему"],
                  [[s.row.semester, s.row.code, s.row.name, s.owed, _reason(c, s)] for s in c.owed])]
    text = f"Проект решения: засчитать {cr(c.total('credited'))}"
    owed, pending = c.total("owed", True), c.total("pending", True)
    text += f"; по спорным парам ({cr(c.total('pending'))}) принять решение" if c.of(BOARD) else ""
    text += (f"; установить академическую разницу {cr(owed)}, срок до «____» ______________ 20____ г."
             if owed else "; академической разницы нет.")
    if pending:
        text += f" Если комиссия не засчитает спорные пары, разница составит до {genitive(owed + pending)}."
    return items + [text]


# ---------- черновики ----------
def drafts(p: Picture) -> list[Draft]:
    result = []
    if p.questions():
        lines = [f"{c.app.title}: {pair(m, ' → ')}, {cr(m.course.credits)}: {m.why}" for c, m in p.questions()]
        result.append(Draft(
            "task", "Вынести спорные пары на комиссию",
            "Прошу включить в повестку комиссии по перезачёту кредитов:\n" + "\n".join(f"- {x}" for x in lines) +
            "\n\nРешения внести в файл «Вопросы комиссии.xlsx», графы «Решение» и «Протокол». В следующий раз эти пары "
            "будут учтены без повторного вопроса.\nПосле приказа о переводе или восстановлении внести сведения "
            f"в цифровую систему в течение {p.norms.text('system_days')} рабочих дней.", "Секретарь комиссии",
            f"Пар, которые нельзя засчитать без решения: {len(lines)}"))
    return result + [_letter(c, p) for c in p.cases]


def _letter(c: Case, p: Picture) -> Draft:
    pairs, owed = c.of(BOARD), c.total("owed", True)
    text = ["Здравствуйте!", "", f"Мы сравнили ваш транскрипт с учебным планом. Заявление {c.app.title}, зачисление "
            f"на {c.app.target}-й семестр. Это предварительный расчёт, решение примет комиссия.", "",
            f"Предлагаем засчитать: {cr(c.total('credited'))}."]
    if pairs:
        text += [f"Решает комиссия: {cr(c.total('pending'))}."]
        text += [f"- {pair(m, ' → ')}" for m in pairs]
        if past := c.total("pending", True):
            text += [f"Если комиссия не согласится, академическая разница вырастет: не больше чем на {cr(past)}."]
    if owed:
        p.norms.ref("summer")                          # норма попадёт в таблицу правил, по которым готовили письмо
        text += [f"Академическая разница: {cr(owed)}."] + [f"- {lack(s)}" for s in c.owed]
        text += ["Срок и порядок сдачи согласует с вами офис регистратора. Часть дисциплин можно освоить "
                 "в летнем семестре, если вуз его проводит."]
    else:
        text += ["Академической разницы нет." if not c.total("pending", True) else
                 "Академической разницы нет, если комиссия согласится со всеми парами."]
    if pairs:
        text += ["", "Чтобы комиссия сравнила содержание, пришлите, пожалуйста, программы (силлабусы) этих дисциплин."]
    return Draft("message", f"Предварительный расчёт по заявлению {c.app.title}",
                 "\n".join([*text, "", "С уважением,", "офис регистратора"]), f"Заявитель, заявление {c.app.title}",
                 f"Засчитать {num(c.total('credited'))}, комиссия {num(c.total('pending'))}, досдать {num(owed)} "
                 f"(кредиты); {p.norms.ref('carry')}")
