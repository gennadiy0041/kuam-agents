"""300 вымышленных заявок условного университета для показа. Номера, даты и программы придуманы."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from random import Random

from kuam_core.contract import Table
from kuam_core.export import save_xlsx
from kuam_core.tables import read_table

from . import reading

TODAY = dt.date(2027, 8, 10)
COUNT = 300
# Сроки, которые назначил бы сам вуз; у остальных шагов срок — последний день зачисления
DEADLINES = {"Заявление": "07.08", "Аттестат или диплом": "15.08", "Диплом о высшем образовании": "15.08",
             "Диплом магистра": "15.08", "Сертификат ЕНТ": "15.08", "Медицинская справка 075/у": "18.08",
             "Фотографии 3×4": "18.08", "Договор": "20.08"}
PROGRAMS = {
    "бакалавриат": ["Информатика", "Учитель начальных классов", "Финансы", "Туризм", "Право", "Агрономия"],
    "магистратура": ["Менеджмент", "Педагогика и психология"],
    "докторантура": ["Экономика"],
}
STEPS = {
    "бакалавриат": ["Заявление", "Аттестат или диплом", "Сертификат ЕНТ", "Медицинская справка 075/у", "Фотографии 3×4",
                    "Договор", "Оплата"],
    "магистратура": ["Заявление", "Диплом о высшем образовании", "Медицинская справка 075/у", "Фотографии 3×4",
                     "Договор", "Оплата"],
    "докторантура": ["Заявление", "Диплом магистра", "Сертификат об иностранном языке", "Медицинская справка 075/у",
                     "Фотографии 3×4", "Договор", "Оплата"],
}
APPLICATION_HEAD = ["ID заявки", "Программа", "Уровень", "Форма", "Язык общения", "Дата заявки", "Текущий этап",
                    "Дата этапа", "Статус", "Источник"]
# Заявки для рассказа: язык, дней с подачи, последний закрытый и первый незакрытый шаг, дни касаний
EXAMPLES = (
    ("каз", 9, "Заявление", "Аттестат или диплом", ()),
    ("рус", 5, None, "Заявление", ()),
    ("каз", 16, "Аттестат или диплом", "Сертификат ЕНТ", (13, 9, 4)),
)
RESULTS = ("ответил, обещал донести", "не ответил", "прочитал", "просил перезвонить")


def files(folder: Path, checklist: Path) -> dict[str, list[Path]]:
    applications, marks, contacts = _generate(Random(2027))
    _add_examples(applications, marks, contacts)
    _add_mistakes(applications, marks)
    return {
        "applications": [_save(folder / "Заявки.xlsx", "Заявки", APPLICATION_HEAD, applications)],
        "steps": [_save(folder / "Выполненные шаги.xlsx", "Шаги", ["ID заявки", "Шаг", "Выполнен", "Дата"], marks)],
        "contacts": [_save(folder / "Журнал касаний.xlsx", "Касания",
                           ["ID заявки", "Дата", "Канал", "Шаг", "Результат"], contacts)],
        "checklist": [_checklist(folder / "Список шагов вуза.xlsx", checklist)],
    }


def _save(path: Path, title: str, columns: list[str], rows: list[list]) -> Path:
    return save_xlsx(path, [Table(title, columns, rows)])


def _checklist(path: Path, source: Path) -> Path:
    """Встроенный список, в который вуз вписал свои сроки: образец для правки."""
    rows = [[*(row[c.key] for c in reading.CHECKLIST)] for row in read_table(source, reading.CHECKLIST)]
    for row in rows:
        row[4] = DEADLINES.get(row[0], "")
    return _save(path, "Список шагов", [c.title for c in reading.CHECKLIST], rows)


def _generate(random: Random) -> tuple[list[list], list[list], list[list]]:
    applications, marks, contacts = [], [], []
    for number in range(len(EXAMPLES) + 1, COUNT + 1):
        key = f"A-{1000 + number}"
        level = random.choices(list(PROGRAMS), (82, 14, 4))[0]
        language = random.choices(("каз", "рус", "англ"), (62, 37, 1))[0]
        age = random.randint(1, 45)
        applied = TODAY - dt.timedelta(days=age)
        steps = STEPS[level]
        fresh = (0, 1, 1, 2, 2, 3, 4, 5, 5, 6, 6, 6, 7, 7, 7, 7)
        done = min(len(steps), random.choice(fresh if age < 4 else fresh[1:11] + fresh[12:]))
        quiet = min(age, random.choice((0, 1, 2, 2, 3, 3, 4, 5, 5, 6, 7, 8, 10, 13, 19))) if done else age
        for index, step in enumerate(steps[:done], start=1):
            marks.append([key, step, "да", applied + dt.timedelta(days=(age - quiet) * index // done)])
        moved = marks[-1][3] if done else applied
        status = "отказ" if random.random() < 0.06 else "активна"
        if done == len(steps) and random.random() < 0.9:
            status = "зачислен"
        program, form = random.choice(PROGRAMS[level]), random.choice(("очная", "очная", "дистанционная"))
        applications.append([key, program, level, form, language, applied, _stage(done, len(steps)), moved, status,
                             random.choice(("сайт", "школа", "звонок", "выставка"))])
        if status == "активна" and done < len(steps):
            marks.append([key, steps[done], "нет", None])
            contacts += _contacts(random, key, steps[done], moved)
    return applications, marks, contacts


def _stage(done: int, total: int) -> str:
    if done == 0:
        return "Новая заявка"
    return "Оплата" if done >= total - 1 else "Договор" if done == total - 2 else "Документы"


def _contacts(random: Random, key: str, step: str, start: dt.date) -> list[list]:
    """До трёх касаний с промежутком от трёх дней; изредка поступающий просит ему не писать."""
    rows, day = [], start + dt.timedelta(days=random.randint(2, 6))
    for _ in range(random.choice((0, 0, 1, 1, 2, 3))):
        if day > TODAY:
            break
        result = "просил не писать" if random.random() < 0.05 else random.choice(RESULTS)
        rows.append([key, day, random.choice(("WhatsApp", "звонок", "почта")), step, result])
        day += dt.timedelta(days=random.randint(3, 5))
    return rows


def _add_examples(applications: list[list], marks: list[list], contacts: list[list]) -> None:
    """Три причины попасть в список: близкий срок, прошедший срок, исчерпанные напоминания."""
    for index, (language, age, closed, waiting, touched) in enumerate(EXAMPLES):
        key, day, steps = f"A-{1001 + index}", TODAY - dt.timedelta(days=age), STEPS["бакалавриат"]
        done = steps.index(closed) + 1 if closed else 0
        applications.insert(index, [key, "Информатика", "бакалавриат", "очная", language, day,
                                    _stage(done, len(steps)), day, "активна", "сайт"])
        marks += [[key, step, "да", day] for step in steps[:done]] + [[key, waiting, "нет", None]]
        contacts += [[key, TODAY - dt.timedelta(days=ago), "WhatsApp", waiting, "не ответил"] for ago in touched]


def _add_mistakes(applications: list[list], marks: list[list]) -> None:
    """Обычные ошибки выгрузки: повторы, дата в будущем, незнакомый этап, шаг без заявки, строка-итог."""
    by_id = {row[0]: row for row in applications}
    by_id["A-1050"][5] = TODAY + dt.timedelta(days=33)
    by_id["A-1120"][6] = "Перезвонить позже"
    applications.append(list(by_id["A-1200"]))
    applications.append([*by_id["A-1210"][:8], "отказ", by_id["A-1210"][9]])
    applications.append(["Итого", *[""] * 8, COUNT])
    marks.append(["A-9999", "Договор", "да", TODAY])
    marks.append(["A-1130", "Справка с места работы", "да", TODAY])
