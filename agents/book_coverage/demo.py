"""Вымышленные данные для показа: 10 силлабусов, фонд на 300 строк, ЭБС, контингент и одно решение библиотекаря.

demo_data/control.csv — контрольный набор: 60 записей и верный ответ для каждой.
Номера ISBN взяты из группы 978-68, она не выдана ни одной стране.
"""

from __future__ import annotations

import datetime as dt
import itertools
from pathlib import Path

from kuam_core.contract import Column, Table
from kuam_core.export import save_docx, save_xlsx
from kuam_core.tables import read_table

from .intake import DECISIONS, FUND
from .rules import Entry

DATE = dt.date(2026, 12, 1)
DATA = Path(__file__).parent / "demo_data"
FUND_ROWS = 300
CONTROL = tuple(Column(key, title) for key, title in (
    ("code", "Код"), ("name", "Дисциплина"), ("program", "ОП"), ("language", "Язык"), ("kind", "Вид"),
    ("record", "Запись"), ("truth", "Верно"), ("point", "Что проверяем")))
STUDENTS = [("DB 2201", 60, 40), ("PR 1202", 45, 50), ("ME 1101", 70, 30), ("BU 2205", 50, 35), ("PS 1301", 40, 60)]
EBS = [
    ("Эскизов Л.М.", "Нереляционные базы данных", 2023, "русский", "31.12.2027", "https://ebs.example/1"),
    ("Сынақов С.Т.", "Үлкен деректер", 2022, "казахский", "31.08.2026", "https://ebs.example/2"),
    ("Условный Д.Е.", "Налоговый учёт", 2023, "русский", "30.06.2027", "https://ebs.example/3"),
    ("Мысалбай Н.О., Кестебаев Х.Ц.", "Қаржылық есеп", 2023, "казахский", "31.12.2027", "https://ebs.example/4"),
    ("Үлгібаева П.Р.", "Еңбек психологиясы", 2024, "казахский", "бессрочно", "https://ebs.example/5"),
    ("Sampleton B.", "Statistics for Everyone", 2022, "английский", "31.12.2027", "https://ebs.example/6"),
]
TOPICS = {"русский": ("Почвоведение", "Агрохимия", "Ботаника", "Зоология", "Гидрология", "Картография", "Логистика",
                      "Маркетинг", "Социология", "Этнография", "Риторика", "Логика", "Дидактика"),
          "казахский": ("Топырақтану", "Өсімдіктану", "Жануартану", "Елтану", "Тілтану", "Әдебиеттану", "Өлкетану",
                        "Құқықтану", "Шешендік өнер", "Мәдениеттану", "Дінтану", "Қоғамтану", "Жертану")}
ASPECTS = {"русский": ("курс лекций", "задачи и решения", "теория и методы", "лабораторные работы", "краткий курс",
                       "вопросы и ответы", "схемы и таблицы", "сборник статей", "словарь терминов", "история науки"),
           "казахский": ("дәрістер курсы", "есептер мен шешімдер", "теориясы мен әдістері", "зертханалық жұмыстар",
                         "қысқаша курс", "сұрақтар мен жауаптар", "сызбалар мен кестелер", "мақалалар жинағы",
                         "терминдер сөздігі", "ғылым тарихы")}
AUTHORS = ("Чертежников Ю.Я.", "Образчикова Н.П.", "Черновиков Р.С.", "Набросков В.Д.", "Бланков О.Е.", "Демонова Г.А.")


def control_rows() -> list[dict]:
    return read_table(DATA / "control.csv", CONTROL)


def build(folder: Path) -> dict[str, list[Path]]:
    return {"syllabi": _syllabi(folder), "fund": [_fund(folder)], "ebs": [_ebs(folder)],
            "students": [_students(folder)], "confirmed": [_confirmed(folder)]}


def _syllabi(folder: Path) -> list[Path]:
    paths = []
    for (code, language), group in itertools.groupby(control_rows(), key=lambda r: (r["code"], r["language"])):
        rows = list(group)
        about = [code, rows[0]["name"], rows[0]["program"], language]
        main, extra = ([r["record"] for r in rows if r["kind"] == kind] for kind in ("основная", "дополнительная"))
        layout = _in_paragraphs if language == "русский" else _in_table
        paths.append(save_docx(folder / f"Силлабус {code} {language}.docx", *layout(about, main, extra)))
    return paths


def _in_paragraphs(about, main, extra):
    names = ("Код дисциплины", "Дисциплина", "Образовательная программа", "Язык обучения")
    return "Силлабус", [("", [f"{n}: {v}" for n, v in zip(names, about)]),
                        ("7. Основная литература", _numbered(main)),
                        ("8. Дополнительная литература:", _numbered(extra)),
                        ("9. Политика дисциплины", ["Студент посещает занятия и сдаёт работы в срок."])]


def _in_table(about, main, extra):
    names = ("Пән коды", "Пән атауы", "Білім беру бағдарламасы", "Оқыту тілі", "Негізгі әдебиет", "Қосымша әдебиет")
    cells = [*about, " ".join(_numbered(main)), " ".join(_numbered(extra))]
    rows = [[n, v] for n, v in zip(names, cells)]
    return "Силлабус (қазақ бөлімі)", [("", [Table("", rows[0], rows[1:])])]


def _numbered(records: list[str]) -> list[str]:
    return [f"{n}. {text}" for n, text in enumerate(records, start=1)]


def _fund(folder: Path) -> Path:
    numbers = ("year", "copies")                         # в настоящей выгрузке это числа, а не текст
    rows = [[int(row[c.key]) if c.key in numbers else row[c.key] for c in FUND]
            for row in read_table(DATA / "fund.csv", FUND)]
    others = itertools.product(range(10), TOPICS, range(13))
    for n, (aspect, language, topic) in enumerate(itertools.islice(others, FUND_ROWS - len(rows))):
        year = 2009 + n % 18
        title = f"{TOPICS[language][topic]}: {ASPECTS[language][aspect]}"
        received = "" if n % 20 == 7 else f"{1 + n % 28:02d}.10.{year}"
        program = ("6B06199", "6B04199", "6B01799")[n % 3]
        rows.append([f"F{101 + n}", AUTHORS[n % len(AUTHORS)], title, year, language, 5 + n % 9, "", received, program])
    return save_xlsx(folder / "Фонд.xlsx", [Table("Фонд", [c.title for c in FUND], rows)])


def _ebs(folder: Path) -> Path:
    columns = ["Автор", "Название", "Год издания", "Язык", "Доступ до", "Ссылка"]
    return save_xlsx(folder / "ЭБС.xlsx", [Table("ЭБС", columns, [list(row) for row in EBS])])


def _students(folder: Path) -> Path:
    rows = [[code, language, n] for code, *counts in STUDENTS for language, n in zip(("русский", "казахский"), counts)]
    return save_xlsx(folder / "Контингент.xlsx",
                     [Table("Контингент", ["Код дисциплины", "Язык обучения", "Студентов"], rows)])


def _confirmed(folder: Path) -> Path:
    record = next(r["record"] for r in control_rows() if r["truth"] == "F033")
    row = [record, "F033", "да", "Условный Д.Е. Бухгалтерский учёт в малом бизнесе. 2020, русский", "01.10.2026"]
    return save_xlsx(folder / "Подтверждённые пары.xlsx", [Table("Пары", [c.title for c in DECISIONS], [row])])


def check(entries: list[Entry]) -> dict[str, int]:
    """Сверить подбор с верными ответами контрольного набора."""
    truth = {" ".join(r["record"].split()): set(r["truth"].split()) for r in control_rows()}
    count = dict.fromkeys(("total", "sure", "wrong", "by_hand", "doubt", "lost", "absent"), 0)
    for e in entries:
        right, found = truth[e.text], {i for x in e.found for i in x.ids}
        offered = {i for x, _ in e.doubts for i in x.ids}
        count["total"] += 1
        if e.confirmed:
            count["by_hand"] += 1
        elif e.found:
            count["sure"] += 1
            count["wrong"] += not all(right & set(x.ids) for x in e.found)
        elif right:
            count["doubt" if right & offered else "lost"] += 1
        else:
            count["absent"] += 1
    return count


def report(entries: list[Entry]) -> str:
    c = check(entries)
    return (f"Контрольный набор, {c['total']} записей с известным ответом: точно найдено {c['sure']}, "
            f"из них ошибочно {c['wrong']}; решением библиотекаря {c['by_hand']}; "
            f"верная книга ждёт проверки {c['doubt']}; пропущено {c['lost']}; книги в фонде и ЭБС нет {c['absent']}.")
