"""Как результат видит человек: строки листа правок, расписание групп, загрузка, черновики."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from kuam_core.contract import Bar, Chart, Draft, Table
from kuam_core.export import save_xlsx
from kuam_core.tables import number, plural

from .intake import DAYS, SHORT, Book
from .rules import CLASH, GAP, MOVE, PLAN, SEATS, TYPE, Checker, Issue, Option, rows_text

OWNER = "Офис регистратора"
MARK = "▲ № "
SOLVED = (CLASH, SEATS, TYPE)                                  # для них агент ищет свободный вариант


def option_text(o: Option, c: Checker) -> str:
    room = c.book.rooms.get(o.new.room)
    seats = f", мест {room.seats}" if room and room.seats and o.new.room != o.old.room else ""
    where = f"аудитория {o.new.room}{seats}" if o.new.room else "аудитория не указана"
    if (o.new.day, o.new.start) == (o.old.day, o.old.start):
        text = f"{c.what(o.old)} → {where}, время прежнее"
    else:
        text = f"{c.what(o.old)} → {c.when(o.new)}, {where}" + (", прежняя" if o.new.room and not seats else "")
    return text + ("; добавит окно или переход между корпусами" if o.warnings else "")


def advice(i: Issue, c: Checker) -> str:
    """Что делать с замечанием, одной строкой."""
    if i.closed_by:
        return f"Исчезнет после правки № {i.closed_by}."
    if i.options:
        return "Вариант 1: " + "; вариант ".join(f"{n}: {option_text(o, c)}" if n > 1 else option_text(o, c)
                                                  for n, o in enumerate(i.options, start=1)) + "."
    if not i.sure:
        return "Посмотреть строки и решить, нужна ли правка."
    return {CLASH: "Свободного варианта на парах этого расписания нет: перенести другое занятие или добавить пару.",
            SEATS: "Свободной аудитории на столько мест нет: разделить поток или перенести другое занятие.",
            TYPE: "Свободной лаборатории нет: перенести другое занятие или согласовать с кафедрой.",
            PLAN: "Сверить с учебным планом, добавить или снять занятие.",
            GAP: "Если можно, сдвинуть одно из занятий.",
            MOVE: "Если можно, поставить оба занятия в один корпус или развести их по времени."}[i.kind]


def fix_table(issues: list[Issue], c: Checker) -> Table:
    rows = []
    for n, i in enumerate(issues, start=1):
        variants = [option_text(o, c) for o in i.options[:3]]
        rows.append([n, i.kind, i.title, i.detail, c.label(i.weeks) if i.weeks else "", rows_text(i.rows) if i.rows else "",
                     *(variants or [advice(i, c)]), *[""] * (3 - max(len(variants), 1)), ""])
    return Table("Лист правок", ["№", "Что не сходится", "Где и когда", "Занятия", "Неделя", "Строки файла", "Вариант 1",
                                 "Вариант 2", "Вариант 3", "Решение"], rows,
                 "Первые варианты проверены вместе: их можно принять все сразу. Варианты в каждой строке учитывают "
                 "первые варианты строк выше. Если берёте вариант 2 или 3, запустите проверку ещё раз")


def screen_table(issues: list[Issue], c: Checker) -> Table:
    full = fix_table(issues, c)
    return Table(full.title, [full.columns[k] for k in (0, 1, 2, 6, 7, 8)],
                 [[row[k] or "—" for k in (0, 1, 2, 6, 7, 8)] for row in full.rows], full.note)


def doubt_table(book: Book) -> Table:
    rows = [[d.file, rows_text(d.rows), d.what, "да" if d.counted else "нет"] for d in book.doubts]
    rows += [[book.file, rows_text([row]), f"повторяет строку {first}: посчитана один раз", "да"]
             for row, first in book.repeats]
    return Table("Строки для уточнения", ["Файл", "Где", "Что уточнить", "Участвует в проверке"], rows)


# ---------- загрузка аудиторий ----------
def _percent(share) -> str:
    return f"{number(float(share * 100))}\u00a0%"


def _slot_names(book: Book) -> list[str]:
    day = max(book.grid, key=lambda d: (len(book.grid[d]), -d))
    return [book.when(day, *slot, with_day=False) for slot in book.grid[day]]


def load_table(c: Checker, load: dict) -> Table:
    days, names = list(c.book.grid), _slot_names(c.book)
    rows = [[name, *(_percent(load[d, n]) if (d, n) in load else "—" for d in days)]
            for n, name in enumerate(names)]
    return Table("Загрузка аудиторий", ["Пара", *(DAYS[d].capitalize() for d in days)], rows,
                 f"Доля занятых аудиторий из списка, всего {len(c.book.rooms)}. Числитель и знаменатель — в среднем")


def load_charts(c: Checker, load: dict) -> list[Chart]:
    names = _slot_names(c.book)
    by_day = {DAYS[d].capitalize(): [v for (day, _), v in load.items() if day == d] for d in c.book.grid}
    by_pair = {name: [v for (_, n), v in load.items() if n == k] for k, name in enumerate(names)}
    note = "Доля занятых аудиторий из списка в среднем за неделю"
    return [Chart(title, [Bar(label, round(float(sum(v) / len(v) * 100), 1), _percent(sum(v) / len(v)))
                          for label, v in groups.items() if v], 100, note)
            for title, groups in (("Загрузка аудиторий по дням", by_day), ("Загрузка аудиторий по парам", by_pair))]


# ---------- расписание групп ----------
def group_tables(issues: list[Issue], c: Checker) -> list[Table]:
    book, marks, plans = c.book, defaultdict(list), defaultdict(list)
    for n, i in enumerate(issues, start=1):
        for row in i.rows if i.kind != PLAN else ():
            marks[row].append(n)
        if i.kind == PLAN:
            plans[i.title].append(n)
    groups = sorted({x.group for x in book.lessons})
    days, names = list(book.grid), _slot_names(book)
    result, overview = [], []
    for group in groups:
        mine = sorted((x for x in book.lessons if x.group == group), key=lambda x: (x.day, x.start, sorted(x.weeks)))
        cells = defaultdict(list)
        for x in mine:
            slot = next(n for n, (a, b) in enumerate(book.grid[x.day]) if x.start < b and a < x.end)
            time = book.when(x.day, x.start, x.end, with_day=False)
            lines = [MARK + ", ".join(map(str, marks[x.row]))] if marks[x.row] else []
            week = c.label(x.weeks)
            lines += [x.subject + (f" ({x.kind})" if x.kind else ""), ", ".join(x.teachers) or "преподаватель не указан",
                      x.room or "аудитория не указана"]
            lines += [", ".join(filter(None, (f"{x.sub} подгруппа" if x.sub else "", "" if len(x.weeks) == c.count else week,
                                              "" if time == names[slot] else time)))]
            cells[slot, x.day].append("\n".join(filter(None, lines)))
        to_plan = [n for title, numbers in plans.items() if group in title.replace("Проверить: ", "").split(",")[0]
                   for n in numbers]
        flagged = sorted({n for x in mine for n in marks[x.row]} | set(to_plan))
        size = book.sizes.get((group, ""))
        overview.append([group, size if size else "не указано", len({(x.day, x.start) for x in mine}),
                         ", ".join(map(str, flagged)) or "нет"])
        note = f"Студентов: {size or 'не указано'}. " + (
            f"Пункты листа правок: {', '.join(map(str, flagged))}" if flagged else "Замечаний нет")
        result.append(Table(group, ["Пара", *(DAYS[d].capitalize() for d in days)],
                            [[name, *("\n\n".join(cells[n, d]) for d in days)] for n, name in enumerate(names)], note))
    head = Table("Все группы", ["Группа", "Студентов", "Пар на неделе", "Пункты листа правок"], overview,
                 f"{MARK.strip()} в расписании группы — номер пункта в листе правок")
    return [head, *result]


def save_book(path: Path, tables: list[Table], widths: dict[str, list[int]]) -> Path:
    """Книга с заданной шириной колонок: лист печатается целиком, занятия с отметками выделены цветом."""
    import openpyxl
    from openpyxl.styles import PatternFill
    from openpyxl.utils import get_column_letter
    save_xlsx(path, tables)
    book, light = openpyxl.load_workbook(path), PatternFill("solid", fgColor="FCE8C8")
    for sheet, table in zip(book.worksheets, tables):
        for n, width in enumerate(widths.get(table.title, []), start=1):
            sheet.column_dimensions[get_column_letter(n)].width = width
        for row in sheet.iter_rows(min_row=5) if table.title in widths else ():
            for cell in row:
                if isinstance(cell.value, str) and MARK in cell.value:
                    cell.fill = light
    book.save(path)
    book.close()
    return path


# ---------- черновики ----------
def drafts(issues: list[Issue], left: int, c: Checker) -> list[Draft]:
    book, numbered = c.book, list(enumerate(issues, start=1))
    first = [(n, i.options[0]) for n, i in numbered if i.options]
    moves = [(n, o) for n, o in first if (o.old.day, o.old.start) != (o.new.day, o.new.start)]
    result = []
    if first:
        lines = [f"{n}. {issue.title}.\n   Предлагается: {option_text(issue.options[0], c)}."
                 for n, issue in numbered if issue.options]
        tail = "После этих правок накладок не останется." if not left else \
            f"После этих правок останется {plural(left, 'накладка', 'накладки', 'накладок')}, для них нужно отдельное решение."
        result.append(Draft("task", "Внести правки в расписание до публикации",
                            f"Просим внести правки в расписание. Номера — из листа правок.\n\n{chr(10).join(lines)}\n\n{tail}",
                            "Диспетчер расписания", f"лист правок: {plural(len(first), 'пункт', 'пункта', 'пунктов')} "
                            f"со свободным вариантом, файл «{book.file}»"))
    if moves:
        lines = [f"— {c.what(o.old)}, {', '.join(o.old.teachers) or 'преподаватель не указан'}: сейчас {c.when(o.old)}, "
                 f"предлагается {c.when(o.new)}, {o.new.room or 'аудитория не указана'}." for _, o in moves]
        result.append(Draft("message", "Согласовать новое время занятий",
                            "Уважаемые коллеги!\n\nПри проверке расписания нашлись занятия, которые стоят одновременно. "
                            f"Предлагаем перенести:\n\n{chr(10).join(lines)}\n\nВ это время преподаватели, группы "
                            "и аудитории по расписанию свободны. Пожалуйста, подтвердите, что время подходит, или "
                            "предложите другое.\n\nС уважением,\nофис регистратора", "Заведующие кафедрами",
                            f"лист правок, {_points(n for n, _ in moves)}"))
    if plan := [(n, i) for n, i in numbered if i.kind == PLAN]:
        lines = [f"— {i.title.replace('Проверить: ', '')}." for _, i in plan]
        result.append(Draft("message", "Уточнить число занятий по учебному плану",
                            "Уважаемые коллеги!\n\nРасписание и учебный план расходятся:\n\n" + "\n".join(lines) +
                            "\n\nПожалуйста, подтвердите, какое число занятий верное.\n\nС уважением,\nофис регистратора",
                            "Кафедры и деканаты", f"файл «{book.plan_file}», лист правок, {_points(n for n, _ in plan)}"))
    if doubtful := doubt_table(book).rows:
        lines = [f"— «{file}», {where}: {what}." for file, where, what, _ in doubtful[:30]]
        lines += ["— остальные строки перечислены в листе правок."] if len(doubtful) > 30 else []
        result.append(Draft("message", "Уточнить строки в файлах",
                            "Уважаемые коллеги!\n\nПожалуйста, уточните строки:\n\n" + "\n".join(lines) +
                            "\n\nПосле исправления проверка запускается ещё раз.\n\nС уважением,\nофис регистратора",
                            "Составители расписания", f"не разобрано или записано неполно: {len(doubtful)}"))
    if not issues:
        result.append(Draft("record", "Отметка о проверке расписания",
                            f"Расписание «{book.file}» проверено: {plural(len(c.sessions), 'занятие', 'занятия', 'занятий')}. "
                            "Накладок, нехватки мест и расхождений не найдено.", OWNER, "все проверки пройдены без замечаний"))
    return result


def _points(numbers) -> str:
    numbers = [str(n) for n in numbers]
    return f"{'пункт' if len(numbers) == 1 else 'пункты'} {', '.join(numbers)}"
