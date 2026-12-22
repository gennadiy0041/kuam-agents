"""Условный университет: 4 направления, коды вместо людей. Все сведения вымышлены."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from kuam_core.contract import Table
from kuam_core.export import save_xlsx

TODAY = dt.date(2026, 12, 21)
STAFF, PART = "штатный", "совместитель"
PEDAGOGY, IT = "6B011 Педагогика и психология", "6B061 Информационно-коммуникационные технологии"
LAW, BUSINESS = "6B042 Право", "7M041 Бизнес и управление"
# направление, уровень, занятость, степень, сколько человек
GROUPS = [
    (PEDAGOGY, "бакалавриат", STAFF, "есть", 11), (PEDAGOGY, "бакалавриат", STAFF, "нет", 9),
    (IT, "бакалавриат", STAFF, "есть", 4), (IT, "бакалавриат", STAFF, "нет", 8),
    (LAW, "бакалавриат", STAFF, "есть", 9), (LAW, "бакалавриат", STAFF, "нет", 3),
    (LAW, "бакалавриат", PART, "есть", 6),
    (BUSINESS, "магистратура", STAFF, "есть", 9), (BUSINESS, "магистратура", STAFF, "нет", 1),
    (BUSINESS, "магистратура", PART, "нет", 1),
]
CONTRACTS = {21: dt.date(2027, 5, 31)}            # порядковый номер преподавателя → окончание договора
STEPS = [
    [PEDAGOGY, "бакалавриат", "приём", 2, STAFF, "есть", dt.date(2027, 9, 1)],
    [PEDAGOGY, "бакалавриат", "приём", 1, STAFF, "есть", dt.date(2028, 1, 10)],
    [IT, "бакалавриат", "уход", 1, STAFF, "есть", dt.date(2027, 6, 1)],
    [IT, "бакалавриат", "защита", 1, "", "", dt.date(2027, 12, 1)],
]


def staff_rows() -> list[list]:
    people = [(place, level, work, degree) for place, level, work, degree, n in GROUPS for _ in range(n)]
    rows = [[f"П-{n:03d}", place, level, work, degree, CONTRACTS.get(n, dt.date(2028, 8, 31) if work == STAFF else "")]
            for n, (place, level, work, degree) in enumerate(people, start=1)]
    rows.append(rows[4][:])                                                            # повтор: вторая программа
    rows.append(["П-090", BUSINESS, "магистратура", STAFF, "", dt.date(2028, 8, 31)])   # степень не указана
    rows.append(["П-091", LAW, "бакалавриат", "внутренний совместитель", "есть", ""])   # решают кадры
    return rows


def course_rows() -> list[list]:
    """Три волны курсов: действующая, та, что скоро закончится, и прошедшая."""
    ends = (dt.date(2025, 10, 17), dt.date(2024, 4, 26), dt.date(2025, 3, 14), dt.date(2023, 6, 9))
    rows = []
    for n, (code, *_, work, _degree, _contract) in enumerate(staff_rows()[:61]):
        if work == STAFF and n % 9:
            rows.append([code, "по профилю дисциплин", 72, ends[n % 4]])
        if n % 3:
            rows.append([code, "искусственный интеллект", 18 if n % 13 else 12, dt.date(2026, 2 + n % 4, 20)])
        if n % 15 == 0:
            rows.append([code, "инклюзивное образование", 72, dt.date(2026, 5, 15)])
    return rows


def files(folder: Path) -> dict[str, list[Path]]:
    tables = {
        "staff": ("Преподаватели по направлениям",
                  ["Код преподавателя", "Направление подготовки", "Уровень", "Форма занятости", "Степень или звание",
                   "Договор до"], staff_rows()),
        "courses": ("Повышение квалификации",
                    ["Код преподавателя", "Вид курса", "Часы", "Дата окончания"], course_rows()),
        "scenario": ("Сценарий «что если»", ["Направление подготовки", "Уровень", "Действие", "Сколько человек",
                                             "Форма занятости", "Степень или звание", "Дата"], STEPS),
    }
    return {key: [save_xlsx(folder / f"{title}.xlsx", [Table(title, columns, rows)])]
            for key, (title, columns, rows) in tables.items()}
