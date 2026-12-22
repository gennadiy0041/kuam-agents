"""Тексты, таблицы, файлы и черновики. Коды преподавателей есть только в файле для кадров."""

from __future__ import annotations

import datetime as dt
import json
import re
import textwrap
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from kuam_core.ai import AI
from kuam_core.contract import Draft, Table
from kuam_core.export import save_docx, save_xlsx
from kuam_core.tables import number

from .rules import (ACTIVE, COURSES, EXPIRED, LEVEL_PREFIX, LEVELS, MISSING, SOON, Check, Doubt, Step, Teacher,
                    Thresholds, Training, Unit, promotions_needed, share)

ORDER = {"short_now": 0, "short_new": 1, "edge": 2, "ok": 3, "unset": 4}
WHO = {"degree": "штатных со степенью", "staff": "штатных"}
OWNER = "Департамент по академическим вопросам"
HR = "Отдел кадров"
PLAN = "План мер по направлениям"
MAX_LABEL = 45
SIGN = "   Ответственный: ____________  Срок: ____________"


@dataclass
class Picture:
    """Всё, что посчитано за один запуск."""
    day: dt.date
    warn_until: dt.date
    source: str
    thresholds: Thresholds
    degree: list[Check]
    staff: list[Check]
    steps: list[tuple[Step, Check, Check]] = field(default_factory=list)      # шаг, до, после
    course_file: str = ""
    trainings: list[Training] | None = None
    doubts: list[Doubt] = field(default_factory=list)
    outside: list[Doubt] = field(default_factory=list)        # из doubts: строки списка, которые не вошли в расчёт
    repeats: list[list[Teacher]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)          # строки с итогами и номерами колонок

    @property
    def new_from(self) -> str:
        return f"{self.thresholds.new_from:%d.%m.%Y}"

    @property
    def deadline(self) -> str:
        return f"{self.thresholds.deadline:%d.%m.%Y}"

    def short(self) -> list[Check]:
        return [c for c in self.degree if c.state.startswith("short")]


# ---------- числа словами ----------
def pct(value: Fraction | Decimal | None) -> str:
    """Доля 14/23 → «60,87 %», целые без нулей: «55 %»."""
    if value is None:
        return "нет данных"
    percent = value if isinstance(value, Decimal) else Decimal(value.numerator * 100) / value.denominator
    return re.sub(r",?0+$", "", number(percent, 2)) + "\u00a0%" if percent % 1 else f"{number(percent)}\u00a0%"


def limit(threshold) -> str:
    return pct(threshold.percent) if threshold else "порог не задан"


def verdict(check: Check) -> str:
    state = check.state
    if state in ("unset", "empty"):
        return "порог не задан" if state == "unset" else "нет данных"
    if state.startswith("short"):
        return f"не хватает {check.need}" if check.need else "приёмом не достичь"
    if check.kind == "staff":
        return "порог выполнен" if check.spare else "порог выполнен, запаса нет"
    return f"запас {check.spare}"


def short_label(unit: Unit) -> str:
    """Подпись для слайда и узкой колонки. Сокращённые названия похожи, поэтому к ним добавлен код направления."""
    if len(unit.label) <= MAX_LABEL:
        return unit.label
    code = f"{LEVEL_PREFIX[unit.level]}{unit.direction.code} " if unit.direction.code else ""
    level = "" if code else f", {LEVELS[unit.level]}"
    return code + textwrap.shorten(unit.direction.name, MAX_LABEL - len(code + level), placeholder="…") + level


def after_hiring(check: Check, extra: int) -> str:
    part, whole = check.part + extra, check.unit.total + extra
    return f"({check.part} + {extra}) / ({check.unit.total} + {extra}) = {pct(share(part, whole))}"


def options(check: Check) -> list[str]:
    """Чем закрыть нехватку. Свои преподаватели выгоднее: общее число при этом не растёт."""
    unit, goal = check.unit, check.goal.share
    hired = share(check.part + (check.need or 0), unit.total + (check.need or 0))
    result = [f"принять {WHO[check.kind]}: {check.need} — доля станет {pct(hired)}"] if check.need else []
    own = promotions_needed(check.part, unit.total, goal)
    grown = pct(share(check.part + own, unit.total))
    if check.kind == "staff":
        return result + [f"перевести в штат совместителей: {own} из {unit.total - unit.staff} — доля станет {grown}"]
    if own <= unit.staff - unit.degree:
        result.append(f"поддержать получение степени своими штатными: {own} — доля станет {grown}")
    if unit.guests:
        result.append("перевести в штат совместителей со степенью: "
                      + (f"сейчас их {unit.guests}, достаточно {own}" if unit.guests >= own else
                         f"{unit.guests} из {own} нужных"))
    return result


# ---------- таблицы ----------
def share_table(p: Picture, kind: str) -> Table:
    checks = sorted(p.degree if kind == "degree" else p.staff, key=lambda c: ORDER[c.state])
    title = "Доля штатных со степенью" if kind == "degree" else "Доля штатных преподавателей"
    note = ("Штатные со степенью или званием делятся на всех преподавателей направления, включая совместителей"
            if kind == "degree" else
            "Для магистратуры и докторантуры отдельного порога по доле штатных в приказе нет")
    count = "Со степенью из всех" if kind == "degree" else "Штатных из всех"
    return Table(title, ["Направление", "Уровень", count, "Доля", "Порог сейчас", f"Порог с {p.new_from}",
                         "Запас или потребность"],
                 [[c.unit.direction.name, LEVELS[c.unit.level], f"{c.part} из {c.unit.total}", pct(c.share),
                   limit(c.now), limit(c.new), verdict(c)] for c in checks], note)


def scenario_table(p: Picture) -> Table:
    return Table("Что если: было — стало", ["Направление", "Шаг", "Дата", "Было", "Стало", "Порог на дату", "Итог"],
                 [[b.unit.label, s.text, f"{s.day:%d.%m.%Y}", pct(b.share), pct(a.share), limit(a.now),
                   _outcome(s, a, p)] for s, b, a in p.steps], "Шаги одного направления складываются по порядку дат")


def _outcome(step: Step, after: Check, p: Picture) -> str:
    staff = p.thresholds.check(after.unit, "staff", max(step.day, p.day))
    extra = "; доля штатных ниже порога" if staff.state.startswith("short") else ""
    return verdict(after) + extra


def course_table(p: Picture) -> Table:
    states = (ACTIVE, SOON, EXPIRED, MISSING)
    places = {t.teacher.direction: t.teacher.direction.name for t in p.trainings}
    rows = [[name, title, *(sum(t.state == s for t in group) for s in states)]
            for direction, name in places.items() for kind, title in COURSES.items()
            if (group := [t for t in p.trainings if (t.teacher.direction, t.kind) == (direction, kind)])]
    return Table("Курсы по направлениям",
                 ["Направление", "Курс", "Действует", f"Закончится до {p.warn_until:%d.%m.%Y}", "Срок прошёл",
                  "Нет данных"],
                 rows, "Преподаватель учтён один раз, в первом направлении из списка")


def month_table(p: Picture) -> Table:
    soon = [t for t in p.trainings if t.state == SOON]
    months = sorted({(t.until.year, t.until.month) for t in soon})
    return Table("Календарь сроков курсов", ["Месяц", "По профилю дисциплин", "По искусственному интеллекту"],
                 [[f"{m:02d}.{y}", *(sum(t.kind == k and (t.until.year, t.until.month) == (y, m) for t in soon)
                                     for k in ("profile", "ai"))] for y, m in months],
                 f"Сколько курсов закончат действие до {p.warn_until:%d.%m.%Y}")


def doubt_table(p: Picture) -> Table:
    return Table("Что нужно уточнить", ["Файл", "Строка", "Направление", "Что уточнить", "Вошла в расчёт"],
                 [[d.file, d.row, d.place or "—", d.what, "да" if d.counted else "нет"] for d in p.doubts])


def basis_table(p: Picture) -> Table:
    now, new = f"на {p.day:%d.%m.%Y}", f"с {p.new_from}"
    rows = [[c.unit.label, f"доля {WHO[c.kind]}", when, limit(t), t.source]
            for c in p.degree + p.staff for when, t in ((now, c.now), (new, c.new)) if t]
    return Table("Основания порогов", ["Направление", "Показатель", "Когда", "Порог", "Документ и пункт"], rows)


# ---------- файлы ----------
def calculator(path: Path, p: Picture) -> Path:
    """Книга с формулами: меняешь число в жёлтой ячейке — доля и итог пересчитываются сразу."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
    book = Workbook()
    sheet = book.active
    sheet.title = "Что если"
    sheet["A1"], sheet["A2"] = "Калькулятор «что если»", (
        "Меняйте числа в жёлтых ячейках: доля и итог пересчитаются сразу. "
        "Если итог пустой, нажмите «Разрешить редактирование».")
    sheet["A1"].font = Font(bold=True, size=14)
    heads = ["Направление", "Уровень", "Всего сейчас", "Штатных со степенью", "Порог, %", "Принять штатных со степенью",
             "Уйдут штатные со степенью", "Степень получат свои штатные", "Доля станет", "Итог"]
    for column, (head, width) in enumerate(zip(heads, (44, 15, 10, 14, 10, 16, 16, 16, 13, 24)), start=1):
        cell = sheet.cell(4, column, head)
        cell.font, cell.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="0B6E82")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        sheet.column_dimensions[cell.column_letter].width = width
    for r, c in enumerate(sorted(p.degree, key=lambda c: ORDER[c.state]), start=5):
        values = [c.unit.direction.name, LEVELS[c.unit.level], c.unit.total, c.unit.degree,
                  float(c.goal.percent) if c.goal else None, 0, 0, 0]
        for column, value in enumerate(values, start=1):
            cell = sheet.cell(r, column, value)
            if isinstance(value, str):
                cell.data_type = "s"               # название из чужого файла не должно стать формулой
            if column in (5, 6, 7, 8):
                cell.fill = PatternFill("solid", fgColor="FFF2CC")
        degree, total = f"(D{r}+F{r}-G{r}+H{r})", f"(C{r}+F{r}-G{r})"
        wrong = f"OR({total}<=0,{degree}<0,{degree}>{total},G{r}>D{r})"
        sheet.cell(r, 9, f'=IF({wrong},"нет данных",{degree}/{total})').number_format = "0.00%"
        lack = f"ROUND(E{r}*{total}-100*{degree},6)"        # без округления дробный порог добавил бы лишнего человека
        sheet.cell(r, 10, f'=IF({wrong},"проверьте число людей",IF(E{r}="","порог не задан",IF({lack}<=0,'
                          f'"порог выполнен",IF(E{r}>=100,"приёмом не достичь",'
                          f'"не хватает "&ROUNDUP(ROUND({lack}/(100-E{r}),6),0)))))')
    last = 4 + len(p.degree)
    for cells, kind, bounds in ((f"E5:E{last}", "decimal", (1, 100)), (f"F5:H{last}", "whole", (0, 1000))):
        rule = DataValidation(type=kind, operator="between", formula1=str(bounds[0]), formula2=str(bounds[1]),
                              errorTitle="Проверьте число", error=f"Нужно число от {bounds[0]} до {bounds[1]}.")
        rule.add(cells)
        sheet.add_data_validation(rule)
    sheet.freeze_panes = "C5"
    book.save(path)
    return path


def summary_book(path: Path, p: Picture, findings) -> Path:
    tables = [share_table(p, "degree"), share_table(p, "staff")]
    if p.steps:
        tables.append(scenario_table(p))
    if p.trainings is not None:
        tables += [course_table(p), month_table(p)]
    if p.doubts:
        tables.append(doubt_table(p))
    tables += [Table("Замечания", ["Что", "Подробности", "Основание", "Источник", "Предложение"],
                     [[f.title, f.detail, f.evidence, f.source, f.action] for f in findings]), basis_table(p)]
    return save_xlsx(path, tables, f"Запас по лицензионным требованиям на {p.day:%d.%m.%Y}")


def staff_book(path: Path, p: Picture) -> Path:
    """Единственный файл с кодами. Порядок строк — как в исходном списке, без сортировки людей."""
    tables = [Table("Уточнить", ["Файл", "Строка", "Код", "Направление", "Что уточнить"],
                    [[d.file, d.row, d.code, d.place, d.what] for d in p.doubts]),
              Table("Повторы", ["Код", "Направление", "Уровень", "Строки"],
                    [[g[0].code, g[0].direction.name, LEVELS[g[0].level], ", ".join(str(t.row) for t in g)]
                     for g in p.repeats])]
    if p.trainings is not None:
        tables.append(Table(
            "Сроки курсов", ["Код", "Направление", "Курс", "Часы", "Окончен", "Действует до", "Состояние"],
            [[t.teacher.code, t.teacher.direction.name, COURSES[t.kind], t.hours, t.end, t.until, t.state]
             for t in p.trainings]))
    return save_xlsx(path, [t for t in tables if t.rows], "Только для кадров: коды и сроки")


def rector_note(path: Path, p: Picture, summary: str) -> Path:
    """Справка на одну страницу: что не поместилось, названо числом и есть в других файлах."""
    shown = sorted(p.degree, key=lambda c: ORDER[c.state])[:6]
    rest = len(p.degree) - len(shown)
    table = Table("", ["Направление", "Доля", "Порог сейчас", f"Порог с {p.new_from}", "Запас или потребность"],
                  [[short_label(c.unit) if len(shown) > 4 else c.unit.label, pct(c.share), limit(c.now), limit(c.new),
                    verdict(c)] for c in shown])
    short = [c for c in sorted(p.degree, key=lambda c: ORDER[c.state]) + p.staff if c.state.startswith("short")]
    todo = [f"{c.unit.label}: " + (f"доля штатных {pct(c.share)} при пороге {limit(c.goal)}, " if c.kind == "staff" else "")
            + "; или ".join(options(c)) + "." for c in short[:2]]
    if len(short) > 2:
        todo.append(f"Ещё случаев ниже порога: {len(short) - 2}. Варианты по каждому — в черновике «{PLAN}».")
    if edge := [c.unit.label for c in p.degree if c.state == "edge"]:
        todo.append("Запаса нет: " + "; ".join(edge[:3]) + (f" и ещё {len(edge) - 3}" if len(edge) > 3 else "")
                    + ". Уход одного штатного со степенью опустит долю ниже порога.")
    return save_docx(path, "Запас по лицензионным требованиям", [
        ("", [summary]),
        ("Доля штатных преподавателей со степенью",
         [table] + ([f"Ещё направлений в таблице XLSX: {rest}."] if rest else [])),
        ("Что нужно решить", todo or ["Порог выполнен везде, где он задан."]),
        ("Что учесть", ["Доля считается от всех преподавателей направления, включая совместителей. "
                        "Пороги и порядок подсчёта подтверждает юрист. Долю преподавателей, которые ведут исследования "
                        "на базе школ и детских садов (пп. 15.4), агент не проверяет."]),
    ], f"Расчёт на {p.day:%d.%m.%Y} по файлу «{p.source}». Проект: решение принимает руководство.")


# ---------- пояснение на двух языках ----------
def explain(c: Check, p: Picture) -> dict[str, str]:
    """Пояснение по одному направлению без ИИ. На казахском числа стоят после двоеточия, чтобы не склонять их."""
    unit, goal = c.unit, c.goal
    ru = (f"«{unit.direction.name}», {LEVELS[unit.level]}. Всего преподавателей: {unit.total}, из них штатных "
          f"со степенью или званием: {unit.degree}, доля {pct(c.share)}. ")
    kk = (f"«{unit.direction.name_kk or unit.direction.name}», {LEVELS[unit.level]}. Барлық оқытушы: {unit.total}, "
          f"оның ішінде ғылыми дәрежесі немесе атағы бар штаттық оқытушы: {unit.degree}, үлесі {pct(c.share)}. ")
    if goal is None:
        return {"ru": ru + "Порог не задан.", "kk": kk + "Шекті мән берілмеген."}
    ru += f"Порог сейчас: {limit(c.now)}, с {p.new_from}: {limit(c.new)}. "
    kk += f"Қазіргі шекті мән: {limit(c.now)}, {p.new_from} күнінен бастап: {limit(c.new)}. "
    if c.state.startswith("short"):
        return {"ru": ru + f"Не хватает штатных со степенью: {c.need or 'приёмом не достичь'}.",
                "kk": kk + "Ғылыми дәрежесі бар штаттық оқытушы жетіспейді: "
                           f"{c.need or 'тек қабылдаумен толықтыру мүмкін емес'}."}
    if c.state == "edge":
        return {"ru": ru + "Порог выполнен, запаса нет: уход одного такого преподавателя опустит долю ниже порога.",
                "kk": kk + "Талап орындалады, бірақ қор жоқ: осындай бір оқытушы кетсе, үлес шекті мәннен төмен "
                           "түседі."}
    return {"ru": ru + f"Порог выполнен, запас: {c.spare}.", "kk": kk + f"Талап орындалады, қор: {c.spare}."}


ITEM = {"type": "object", "additionalProperties": False, "required": ["id", "ru", "kk"],
        "properties": {"id": {"type": "integer"}, "ru": {"type": "string"}, "kk": {"type": "string"}}}
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["items"],
          "properties": {"items": {"type": "array", "items": ITEM}}}
INSTRUCTIONS = (
    "Для каждого направления напиши пояснение для руководства вуза: одно-два коротких предложения на русском (ru) "
    "и столько же на казахском (kk). Обязательно назови долю, порог и нехватку, если она есть. Числа и даты пиши "
    "цифрами точно как в данных, других чисел не добавляй. Не давай советов о людях.")
SHORTAGE = re.compile(r"не хвата|недостаточно|жетіспе", re.I)
DATE = re.compile(r"\d{2}\.\d{2}\.\d{4}")


def explanations(p: Picture, ai: AI) -> list[dict[str, str]]:
    """Тексты по направлениям: от ИИ, если все его числа совпали с расчётом, иначе собранные правилами."""
    checks = sorted(p.degree, key=lambda c: ORDER[c.state])
    ready = [explain(c, p) for c in checks]
    answer = ai.ask_json("license_margin.explain", INSTRUCTIONS,
                         json.dumps([{"id": i, **t} for i, t in enumerate(ready)], ensure_ascii=False), SCHEMA)
    items = {item["id"]: item for item in (answer or {}).get("items", [])}
    return [items[i] if i in items and all(truthful(items[i][lang], ready[i][lang], c) for lang in ("ru", "kk"))
            else ready[i] for i, c in enumerate(checks)]


def truthful(text: str, ready: str, c: Check) -> bool:
    """Только числа из расчёта, главные названы, нехватка не выдумана и не скрыта."""
    if not set(DATE.findall(text)) <= set(DATE.findall(ready)):
        return False
    said, known = (set(re.findall(r"\d+(?:,\d+)?", DATE.sub(" ", t).replace(".", ","))) for t in (text, ready))
    lacking = c.state.startswith("short")
    must = [pct(c.share), limit(c.goal)] if c.goal else [pct(c.share)]
    must += [str(c.need)] if lacking and c.need else []
    return said <= known and {m.split("\u00a0")[0] for m in must} <= said and bool(SHORTAGE.search(text)) == lacking


# ---------- черновики ----------
def drafts(p: Picture, texts: list[dict[str, str]]) -> list[Draft]:
    base = f"«{p.source}», расчёт на {p.day:%d.%m.%Y}"
    result = [_plan(p, base)] if any(c.state in ("short_now", "short_new", "edge") for c in p.degree + p.staff) else []
    body = "\n".join(("Қазақша", *(t["kk"] for t in texts), "", "На русском", *(t["ru"] for t in texts)))
    result.append(Draft("document", "Пояснение к расчёту на казахском и русском", body, "Учёный совет, деканы", base))
    if p.doubts:
        lines = [f"«{d.file}», строка {d.row}: {d.what}." for d in p.doubts[:20]]
        lines += [f"Ещё строк: {len(p.doubts) - 20}, они в файле."] if len(p.doubts) > 20 else []
        result.append(Draft("task", "Уточнить строки в списках",
                            "Просим уточнить сведения и прислать список повторно.\n" + "\n".join(lines), HR,
                            f"{base}, строк для уточнения: {len(p.doubts)}"))
    late = sum(t.state != ACTIVE for t in p.trainings or [])
    if late:
        lines = "\n".join(f"— {course_line(p, kind)}" for kind in ("profile", "ai"))
        result.append(Draft("task", "Запланировать повышение квалификации", f"Просим включить в план курсы:\n{lines}\n"
                            "Коды и сроки — в файле для кадров.", HR, f"{base}, курсов к планированию: {late}"))
    return result


def course_line(p: Picture, kind: str) -> str:
    counts = {s: sum((t.kind, t.state) == (kind, s) for t in p.trainings) for s in (SOON, EXPIRED, MISSING)}
    return (f"{COURSES[kind]}: закончится до {p.warn_until:%d.%m.%Y} — {counts[SOON]}, срок прошёл — "
            f"{counts[EXPIRED]}, нет данных — {counts[MISSING]}")


def _plan(p: Picture, base: str) -> Draft:
    blocks = []
    for c in sorted(p.degree + p.staff, key=lambda c: ORDER[c.state]):
        if c.state.startswith("short"):
            until = f" Порог {limit(c.now)} не выполнен уже сейчас." if c.overdue else ""
            until += f" Срок для вуза с действующей лицензией — до {p.deadline}." if c.goal.transition else ""
            measures = "\n".join(["   Варианты:", *(f"   — {o}" for o in options(c)), SIGN])
            blocks.append(f"{c.unit.label}. Доля {WHO[c.kind]} {pct(c.share)}, порог {limit(c.goal)}, "
                          f"{verdict(c)}.{until}\n{measures}")
        elif c.state == "edge" and c.kind == "degree":
            blocks.append(f"{c.unit.label}. Доля {pct(c.share)}, порог {limit(c.goal)}, запаса нет.\n"
                          f"   Заранее обсудить продление договоров и подготовить кадровый резерв.\n{SIGN}")
    body = "Проект. Решение о приёме, обучении и сроках принимает руководство.\n\n" + "\n\n".join(
        f"{n}. {block}" for n, block in enumerate(blocks, start=1))
    return Draft("document", PLAN, body, "Ректор", base)
