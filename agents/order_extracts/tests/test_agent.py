"""Тесты выписок из приказов. Эталоны показа посчитаны отдельно: 60 строк, 20 отложено, 40 выписок."""

import datetime as dt
import re
import tempfile
import unittest
from pathlib import Path

import docx
import openpyxl
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn

from agents.order_extracts import agent as module
from agents.order_extracts import demo, parse, rules
from kuam_core.ai import AI
from kuam_core.contract import Context, InputError
from kuam_core.docs import read_text
from kuam_core.norms import Norms
from kuam_core.runner import check_params, temp_runner

FOLDER = Path(module.__file__).parent
TODAY = dt.date(2027, 1, 20)
SIGN = "Ректор ____________ И. И. Подлинников"
HEAD = ("УСЛОВНЫЙ УНИВЕРСИТЕТ", "ПРИКАЗ", "№ 7-с от 11.01.2027", "О зачислении студентов")
START = "На основании решения комиссии ПРИКАЗЫВАЮ:"
COLUMNS = ("№", "ФИО", "Группа")
OLEG, MARIA, ARMAN = "Образцов Олег Олегович", "Примерова Мария Максимовна", "Тестбаев Арман Ерланұлы"
UNITS = "Группа;Подразделение\nПО-24-1;Факультет А\nЭК-24-1;Факультет Б\n6B04101;Факультет Б\n"
PEOPLE = [COLUMNS, ("1", OLEG, "ПО-24-1"), ("2", MARIA, "ЭК-24-1")]


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.norms = Norms.load(FOLDER)

    def order(self, *parts, name="приказ.docx", head=HEAD, start=START, sign=SIGN) -> Path:
        """Приказ: строка — абзац, список строк — таблица."""
        document = docx.Document()
        for part in (*head, *([start] if start else []), *parts, *([sign] if sign else [])):
            if isinstance(part, str):
                document.add_paragraph(part)
                continue
            table = document.add_table(rows=len(part), cols=max(map(len, part)))
            for row, values in zip(table.rows, part):
                for cell, value in zip(row.cells, values):
                    cell.text = value
        document.save(self.dir / name)
        return self.dir / name

    def text(self, name: str, text: str) -> Path:
        (self.dir / name).write_text(text, encoding="utf-8")
        return self.dir / name

    def run_agent(self, *orders: Path, units: str = "", template: Path | None = None, today=TODAY, **params):
        inputs = {"orders": list(orders)}
        if units:
            inputs["units"] = [self.text("группы.csv", units)]
        if template:
            inputs["template"] = [template]
        self.out = Path(tempfile.mkdtemp(dir=self.dir))
        ctx = Context(self.out, today, AI(mode="off"), norms=self.norms)
        result = module.AGENT.run(inputs, check_params(module.AGENT.manifest.params, params), ctx)
        result.check()
        return result

    def titles(self, result, *severities) -> list[str]:
        return [f.title.partition(":")[0] for f in result.findings if not severities or f.severity in severities]

    def ready(self, result) -> int:
        return int(result.metrics[2].value)

    def pages(self, name="Выписки из приказов.docx") -> list[str]:
        """Текст каждой выписки: новая начинается абзацем с разрывом страницы."""
        pages: list[list[str]] = [[]]
        for element in docx.Document(self.out / name).element.body:
            if element.tag == qn("w:p") and element.find(f".//{qn('w:pageBreakBefore')}") is not None:
                pages.append([])
            pages[-1].append(" ".join(t.text or "" for t in element.iter(qn("w:t"))))
        return ["\n".join(page) for page in pages]


class DemoTest(Base):
    @classmethod
    def setUpClass(cls):
        cls.runner = temp_runner()
        cls.addClassCleanup(cls.runner.close)
        cls.id = cls.runner.demo("order_extracts", "тест")
        cls.run_row, cls.result = cls.runner.store.run(cls.id), cls.runner.result(cls.id)
        cls.files = cls.runner.run_dir(cls.id) / "out"

    def test_numbers_match_the_separate_count(self):
        self.assertEqual(self.run_row["status"], "done", self.run_row["error"])
        self.assertEqual([m["value"] for m in self.result["metrics"]], ["6", "60", "40", "20"])
        self.assertEqual([row[3:] for row in self.result["tables"][0]["rows"]],
                         [[18, 15, 3], [13, 6, 7], [5, 4, 1], [8, 5, 3], [6, 0, 6], [10, 10, 0]])
        self.assertEqual(self.result["tables"][1]["rows"], [["Педагогический факультет", 13], ["Факультет цифровых технологий", 14],
                                                            ["Факультет экономики и права", 13]])

    def test_every_planted_error_is_found_once_and_nothing_else(self):
        found = [(f["title"].partition(":")[0], f["severity"]) for f in self.result["findings"]]
        self.assertEqual(found, [(rules.KINDS[k][0], "high") for k in
                                 ("number", "date", "count", "conflict", "repeat", "late", "group", "blank")]
                         + [(rules.KINDS["privacy"][0], "low")])

    def test_each_extract_has_one_person_with_the_right_number_and_date(self):
        self.out = self.files
        pages = self.pages()
        self.assertEqual(len(pages), 40)
        everyone = [demo.person(n) for n in range(120)]
        dates = {"12-с": "11 января 2027 года", "15-с": "13 января 2027 года", "17-с": "15 января 2027 года",
                 "18-с": "2027 жылғы 18 қаңтар", "21-к": "14 января 2027 года"}
        rows = list(openpyxl.load_workbook(self.files / "Реестр выписок.xlsx")["Реестр выписок"].iter_rows(min_row=5, values_only=True))
        self.assertEqual(len(rows), 40)
        for page, row in zip(pages, rows):
            self.assertIn(f"№ {row[1]}", page)
            self.assertIn(dates[row[1]], page)
            self.assertIn(row[5], page)
            self.assertLessEqual(sum(name in page for name in everyone), 1, page)
        self.assertFalse([p for p in pages if "Макетова М" in p and "Бланкова П" in p], "чужие заявления в основании")

    def test_full_names_are_only_in_restricted_files(self):
        self.assertEqual(self.result["restricted"], ["Выписки из приказов.docx", "Реестр выписок.xlsx"])
        screen = str({k: v for k, v in self.result.items() if k != "files"})
        self.assertEqual([n for n in (demo.person(i) for i in range(120)) if n in screen], [])
        self.assertNotIn("Сынақова Айгерім", screen)
        summary = read_text(self.files / "Сводка по приказам.docx")
        self.assertEqual(parse.names_in(summary), [])
        self.assertFalse([s for s in demo.SURNAMES if s in summary])


class OpenPlacesTest(Base):
    """Страница, сводка и письма: из ФИО только «Фамилия И. О.» в замечаниях, отложенных строках и письме исполнителю."""

    def open_text(self, result, *allowed: str) -> str:
        data = {k: v for k, v in result.to_dict().items() if k != "files"}
        text = str(data) + read_text(self.out / "Сводка по приказам.docx")
        for name in allowed:
            text = text.replace(name, "")
        return text

    def test_heading_and_file_name_without_patronymic_and_in_any_case(self):
        cases = ((("Образцов Нурлан Ерланович", "Образцов Н. Е."), r"образцов|нурлан|040512500123",
                  ("О переводе Образцова Нурлана", "О переводе студента Образцова", "Образцов Нурланды ауыстыру туралы"),
                  ("Приказ об отчислении Образцова Нурлана Ерлановича, ИИН 040512500123", "приказ образцов нурлан", "Приказ_Образцов")),
                 (("Шаблон Ольга Олеговна", "Шаблон О. О."), r"шаблон|ольг",                             # по виду — не фамилия
                  ("О переводе Шаблон Ольги", "О переводе Ольги Шаблон", "О ПЕРЕВОДЕ ШАБЛОН ОЛЬГИ"),
                  ("Приказ Шаблон", "приказ ольга шаблон", "Перевод_Шаблон_Ольги")),
                 (("Той Павел Павлович", "Той П. П."), r"\bто[йяю]\b|пав[ел]",
                  ("О переводе Тоя Павла", "О предоставлении отпуска Тою", "О переводе Павла Тоя"), ("Перевод Тоя", "приказ той павел")),
                 (("Үлгібай Айгерім Сынаққызы", "Үлгібай А. С."), r"[үу]лг[іи]бай|айгер",
                  ("Үлгібайдың ауысуы туралы", "Айгерім Үлгібайды ауыстыру туралы"), ("Улгибай перевод", "Үлгібай Айгерім")))
        for (name, short), secret, headings, files in cases:
            table = [COLUMNS, ("1", name, "ПО-24-1"), ("2", MARIA, "ПО-24-9")]
            for heading in headings:
                with self.subTest(heading):
                    result = self.run_agent(self.order("1. Перевести студентов:", table, head=(*HEAD[:3], heading)), units=UNITS)
                    self.assertEqual(self.ready(result), 1)
                    self.assertIsNone(re.search(secret, self.open_text(result, short), re.I))
                    self.assertIn("[ФИО]", result.tables[0].rows[0][1])
            for file in files:                                          # без номера приказ на странице назван по имени файла
                with self.subTest(file):
                    result = self.run_agent(self.order("1. Перевести студентов:", table, head=HEAD[:2], name=f"{file}.docx"))
                    self.assertIn("[ФИО]", result.charts[0].bars[0].label)
                    self.assertIsNone(re.search(secret, self.open_text(result, short), re.I))

    def test_file_names_in_evidence_and_place(self):
        """Два файла с одним номером и противоположные приказы: замечание называет файл, а в его имени фамилия."""
        first = self.order("1. Зачислить:", PEOPLE, name="шаблон ольга.docx")
        second = self.order("1. Зачислить:", [COLUMNS, ("1", "Шаблон Ольга Олеговна", "ПО-24-1")], name="приказ шаблон.docx")
        third = self.order("1. Отчислить:", [COLUMNS, ("1", "Шаблон Ольга Олеговна", "ПО-24-1")], name="Отчисление Шаблон Ольги.docx",
                           head=("ПРИКАЗ", "№ 9-с от 12.01.2027", "Об отчислении"))
        result = self.run_agent(first, second, third)
        self.assertEqual(self.titles(result, "high"), ["Два разных приказа с одним номером и датой", "Один человек, противоположные действия"])
        self.assertIn("«[ФИО].docx»: 2, «приказ [ФИО].docx»: 1", result.findings[0].evidence)
        self.assertIsNone(re.search("шаблон|ольг", self.open_text(result, "Шаблон О. О."), re.I))

    def test_name_in_group_and_unit_cells(self):
        rows = [("ФИО", "Группа"), (OLEG, "ПО-24-1"), (MARIA, "куратор Эскизова Элина")]
        result = self.run_agent(self.order("1. Зачислить:", rows), units=UNITS)
        self.assertEqual(self.titles(result), ["Группы нет в справочнике"])
        self.assertNotIn("Эскизова", self.open_text(result))
        for by in ("человек", "подразделение"):
            units = "Группа;Подразделение\nПО-24-1;Деканат ФЭП, Эскизова Элина\nЭК-24-1;Кафедра Математики\n"
            result = self.run_agent(self.order("1. Зачислить:", PEOPLE), units=units, by=by)
            self.assertEqual([row[:2] for row in result.tables[1].rows], [["Деканат ФЭП, [ФИО]", 1], ["Кафедра Математики", 1]])
            self.assertEqual([d.addressee for d in result.drafts], ["Деканат ФЭП, [ФИО]", "Кафедра Математики"])
            self.assertNotIn("Эскизова", self.open_text(result))

    def test_incomplete_name_from_an_unread_row(self):
        rows = [*PEOPLE, ("3", "Шаблон", "ПО-24-1")]
        for parts in (("1. Зачислить 3 студентов:", rows), ("1. Зачислить:", OLEG, "2) Шаблон, гр. ПО-24-1;")):
            result = self.run_agent(self.order(*parts, head=(*HEAD[:3], "О зачислении Шаблон")))
            self.assertEqual(self.titles(result), ["Часть приказа не разобрана"])
            self.assertEqual(result.tables[0].rows[0][1], "О зачислении [ФИО]")

    def test_ordinary_text_stays(self):
        rows = [COLUMNS, ("1", "Тест Дана Олеговна", "ТЕСТ-24-1"), ("2", OLEG, "")]
        result = self.run_agent(self.order("1. Перевести:", rows, head=(*HEAD[:3], "О переводе студентов на вакантные гранты")), units=UNITS)
        self.assertEqual(result.tables[0].rows[0][:2], ["№ 7-с от 11.01.2027", "О переводе студентов на вакантные гранты"])
        self.assertTrue(result.findings[0].evidence.startswith("группа «ТЕСТ-24-1» — нет строки в файле «группы.csv»"))
        for a, b, same in (("Дана", "Дата", False), ("Марат", "Маратов", False), ("Подлинский", "Подлинским", True), ("Лев", "Льва", True)):
            self.assertEqual(parse.alike(a, b), same, (a, b))

    def test_short_surname_in_the_heading_is_not_shown_to_others(self):
        rows = [COLUMNS, ("1", "Той Павел Павлович", "ПО-24-1"), ("2", OLEG, "ПО-24-1")]
        self.run_agent(self.order("1. Перевести:", rows, head=(*HEAD[:3], "О переводе Той и других студентов")))
        self.assertEqual(["Той" in page for page in self.pages()], [True, False])


class RequisitesTest(Base):
    def read(self, *head, start=START, parts=("1. Зачислить студентов:", PEOPLE), sign=SIGN) -> parse.Order:
        return parse.read_order(self.order(*parts, head=head, start=start, sign=sign))

    def test_number_and_date_forms(self):
        for line, number, date in (("№ 7-с от 11.01.2027", "7-с", 11), ("«12» января 2027 г.\t№ 15-л/с", "15-л/с", 12),
                                   ("2027 жылғы 14 қаңтар № 35-ж/қ", "35-ж/қ", 14), ("№ 214 - с от 5 января 2027 года", "214-с", 5),
                                   ("ПРИКАЗ №8 от 09.01.2027 г.", "8", 9), ("№ 214\u2011с от 11.01.27", "214-с", 11),
                                   ("№ ПК-15 от 11.01.2027", "ПК-15", 11), ("№ 123 л/с от 11.01.2027", "123 л/с", 11),
                                   ("от 11.01.2027 № 45 с", "45 с", 11), ("№ 7 от 11.01.2027 г. Кокшетау", "7", 11),
                                   ("«11» января 2027 г. № 12-06-03/1024 ст", "12-06-03/1024 ст", 11),
                                   ("Дата: 11.01.2027 Номер: 88-с", "88-с", 11)):
            order = self.read("ПРИКАЗ", line, "О зачислении")
            self.assertEqual((order.number, order.date), (number, dt.date(2027, 1, date)), line)

    def test_number_of_another_document_is_not_taken(self):
        order = self.read("ПРИКАЗ", "«___» января 2027 г. № _____", "О внесении изменений в приказ № 5-с от 10.01.2027",
                          start="На основании протокола № 3 от 09.01.2027 ПРИКАЗЫВАЮ:")
        self.assertEqual((order.number, order.date), ("", None))
        self.assertEqual(order.heading, "О внесении изменений в приказ № 5-с от 10.01.2027")

    def test_number_and_date_in_a_table_and_two_numbers(self):
        order = self.read("ПРИКАЗ", [("11.01.2027", "г. Кокшетау", "№ 7-с")], "О зачислении")
        self.assertEqual((order.number, order.date), ("7-с", dt.date(2027, 1, 11)))
        order = self.read("Лицензия № 123 от 01.02.2020", "ПРИКАЗ", "№ 7-с от 11.01.2027", "№ 9-с", "О зачислении")
        self.assertEqual(order.number, "")
        self.assertIn("7-с, 9-с", order.trouble["number"])

    def test_missing_requisites_stop_the_order_and_missing_basis_does_not(self):
        table = ("1. Зачислить студентов:", PEOPLE)
        result = self.run_agent(self.order(*table, sign=""))
        self.assertEqual((self.titles(result, "high"), self.ready(result)), (["Не найдена подпись"], 0))
        self.assertEqual([p.name for p in result.files], ["Реестр выписок.xlsx", "Сводка по приказам.docx"])
        result = self.run_agent(self.order(*table, start="ПРИКАЗЫВАЮ:"))
        self.assertEqual((self.titles(result), self.ready(result)), (["Не найдено основание приказа"], 2))
        result = self.run_agent(self.order(*table), today=dt.date(2027, 1, 10))
        self.assertEqual((self.titles(result), self.ready(result)), (["Дата приказа ещё не наступила"], 0))

    def test_signature_in_a_table_and_on_the_next_line(self):
        for sign in ([("Ректор", "", "И. И. Подлинников")], "И.о. ректора И. Подлинников", "Басқарма төрағасы __________ И. Подлинников"):
            order = self.read(*HEAD, parts=("1. Зачислить:", PEOPLE, sign), sign="")
            self.assertIn("Подлинников", order.signer, sign)
        for post in ("Член Правления – проректор по академической деятельности", "Заместитель председателя правления",
                     "Вице-ректор", "Исполняющий обязанности ректора", "Басқарма мүшесі – проректор"):
            order = self.read(*HEAD, parts=("1. Зачислить 2 студентов:", PEOPLE), sign=f"{post} А. Подлинников")
            self.assertEqual((order.signer, len(order.people)), (f"{post} А. Подлинников", 2))
        order = self.read(*HEAD, parts=("1. Зачислить:", PEOPLE, "Исполняющий обязанности", "Председателя Правления – Ректора"),
                          sign="А. Подлинников")
        self.assertIn("Подлинников", order.signer)
        order = self.read(*HEAD, parts=("1. Зачислить:", PEOPLE, "Ректор"), sign="И. И. Подлинников")
        self.assertEqual(order.signer, "Ректор И. И. Подлинников")


class PeopleTest(Base):
    def people(self, *parts, **kwargs) -> list[tuple[str, str, str]]:
        self.last = parse.read_order(self.order(*parts, **kwargs))
        return [(p.name, "/".join(p.groups), p.point.number) for p in self.last.people]

    def test_messy_table(self):
        """Название группы на всю ширину, номера граф, шапка на новой странице, итог, фамилия и имя в разных графах."""
        rows = [("№", "Фамилия", "Имя", "Отчество"), ("1", "2", "3", "4"), ("Группа ПО-24-1", "", "", ""),
                ("1", "Образцов", "Олег", "Олегович"), ("№", "Фамилия", "Имя", "Отчество"), ("Группа ЭК-24-1", "", "", ""),
                ("2", "Примерова", "Мария", "Максимовна"), ("Итого: 2", "", "", "")]
        self.assertEqual(self.people("1. Зачислить 2 студента:", rows), [(OLEG, "ПО-24-1", "1"), (MARIA, "ЭК-24-1", "1")])
        self.assertEqual(self.last.unread, [])

    def test_two_storey_header_and_merged_cells(self):
        path = self.order("1. Перевести студентов:", [("№", "Аты-жөні", "Тобы", ""), ("№", "Аты-жөні", "из", "в"),
                                                      ("1", ARMAN, "ПО-24-1", "ЭК-24-1"), ("2", OLEG, "", "ПО-24-1")])
        document = docx.Document(path)
        table = document.tables[0]
        for column in (0, 1):
            table.cell(1, column).text = ""
            table.cell(0, column).merge(table.cell(1, column))
        table.cell(0, 2).merge(table.cell(0, 3))
        table.cell(3, 2).text = ""
        table.cell(2, 2).merge(table.cell(3, 2))
        document.save(path)
        order = parse.read_order(path)
        self.assertEqual([(p.name, p.groups) for p in order.people], [(ARMAN, ["ПО-24-1", "ЭК-24-1"]), (OLEG, ["ПО-24-1"])])
        self.assertEqual(order.people[0].head, ["Аты-жөні", "Тобы: из", "Тобы: в"])

    def test_job_title_is_not_a_header_and_approval_sheet_is_not_a_list(self):
        rows = [("№", "Ф.И.О.", "Должность", "Кафедра"), ("1", OLEG, "преподаватель", "Кафедра А"), ("2", MARIA, "сотрудник", "Кафедра Б")]
        approval = [("ФИО", "Должность", "Подпись"), ("Визиров В. В.", "Юрист", "")]
        self.assertEqual(len(self.people("1. Направить работников:", rows, SIGN, "СОГЛАСОВАНО:", approval, sign="")), 2)
        self.assertEqual([p.unit for p in self.last.people], ["Кафедра А", "Кафедра Б"])

    def test_list_in_the_appendix_belongs_to_the_point_that_mentions_it(self):
        found = self.people("1. Зачислить студентов согласно приложению.", "2. Контроль возложить на проректора Эскизова Э. Э.", SIGN,
                            "Приложение 1 к приказу", PEOPLE, sign="")
        self.assertEqual(found, [(OLEG, "ПО-24-1", "1"), (MARIA, "ЭК-24-1", "1")])

    def test_list_lines_and_text(self):
        found = self.people("1. Отчислить:", "1) Образцова Олега Олеговича, группа ПО-24-1;", "2) Тестбаева Армана (гр. ЭК-24-1)",
                            "2. Отчислить Примерову Марию Максимовну, студентку группы ПО-24-1, с 12.01.2027.",
                            "3. Деканам довести приказ до студентов.")
        self.assertEqual(found, [("Образцова Олега Олеговича", "ПО-24-1", "1"), ("Тестбаева Армана", "ЭК-24-1", "1"),
                                 ("Примерову Марию Максимовну", "ПО-24-1", "2")])
        found = self.people("1. Образцова О. О. зачислить в группу ПО-24-1.", "2. Примерову М. М. зачислить в группу ЭК-24-1.")
        self.assertEqual([(n, g) for n, g, _ in found], [("Образцова О. О.", "ПО-24-1"), ("Примерову М. М.", "ЭК-24-1")])

    def test_two_appendices_belong_to_their_own_points(self):
        second = [COLUMNS, ("1", ARMAN, "ПО-24-1")]
        for first_ref, second_ref in (("приложению № 1", "приложению № 2"), ("приложению 1", "приложению 2")):
            found = self.people(f"1. Зачислить студентов согласно {first_ref}.", f"2. Отчислить студентов согласно {second_ref}.",
                                "3. Контроль возложить на проректора.", SIGN, "Приложение 1 к приказу № 7-с", PEOPLE,
                                "Приложение 2 к приказу № 7-с", second, sign="")
            self.assertEqual([(n, p) for n, _, p in found], [(OLEG, "1"), (MARIA, "1"), (ARMAN, "2")])
        found = self.people("1. Зачислить студентов согласно приложениям № 1 и № 2.", SIGN, "Приложение 1", PEOPLE, "Приложение 2",
                            second, sign="")
        self.assertEqual({p for *_, p in found}, {"1"})
        found = self.people("1. 1-қосымшаға сәйкес студенттер қабылдансын.", "2. 2-қосымшаға сәйкес студенттер оқудан шығарылсын.",
                            SIGN, "7-с бұйрыққа 1-қосымша", PEOPLE, "7-с бұйрыққа 2-қосымша", second, sign="")
        self.assertEqual([p for *_, p in found], ["1", "1", "2"])
        self.assertEqual(self.last.points[0].text, "1-қосымшаға сәйкес студенттер қабылдансын.")

    def test_appendix_without_a_clear_point_gives_no_extracts(self):
        """«Зачислить» и «отчислить» ссылаются на приложение без номера: действие не угадываем, даже если вуз сменил остановки."""
        own = self.dir / "own"
        own.mkdir()
        (own / "order_extracts.csv").write_text("Ключ;Правило;Значение;Источник\nstop;Что останавливает;номер, дата;Правило вуза\n",
                                                encoding="utf-8")
        for norms in (self.norms, Norms.load(FOLDER, own)):
            self.norms = norms
            result = self.run_agent(self.order("1. Зачислить студентов согласно приложению.", "2. Отчислить студентов согласно приложению.",
                                               SIGN, "Приложение к приказу", PEOPLE, sign=""))
            self.assertEqual((self.titles(result, "high"), self.ready(result)), (["Неясно, к какому пункту относится приложение"], 0))

    def test_name_before_the_action_is_a_separate_point(self):
        """«1. Образцова О. О. отчислить» — пункт со своим действием и основанием, а не строка общего списка."""
        self.run_agent(self.order("1. Образцова Олега Олеговича, студента группы ПО-24-1, отчислить с 12.01.2027.",
                                  "Основание: заявление Образцова О. О. от 10.01.2027.",
                                  "2. Примерову Марию Максимовну, студентку группы ПО-24-1, перевести в группу ЭК-24-1.",
                                  "Основание: заявление Примеровой М. М. от 09.01.2027."))
        first, second = self.pages()
        self.assertTrue("от 10.01.2027" in first and "Примеров" not in first)
        self.assertTrue("от 09.01.2027" in second and "Образцов" not in second)
        order = parse.read_order(self.dir / "приказ.docx")
        self.assertEqual([order.action(p) for p in order.points], ["отчисление", "перевод"])
        found = self.people("1. Зачислить студентов:", "1) Образцова О. О., группа ПО-24-1;", "2) Примерову М. М., группа ЭК-24-1.",
                            "2. Тестбаева Армана, студента группы ПО-24-1, отчислить.")
        self.assertEqual([p for *_, p in found], ["1", "1", "2"], "после списка начался новый пункт")
        found = self.people("1. В связи с переводом:", "1) студента Образцова О. О. перевести в группу ПО-24-1;",
                            "2) студентку Примерову М. М. перевести в группу ЭК-24-1.")
        self.assertEqual([(n, p) for n, _, p in found], [("Образцова О. О.", "1"), ("Примерову М. М.", "1")])

    def test_opposite_actions_when_the_name_goes_first(self):
        first = self.order("1. Зачислить студентов:", PEOPLE)
        second = self.order("1. Образцова Олега Олеговича, студента группы ПО-24-1, отчислить.", name="второй.docx",
                            head=("ПРИКАЗ", "№ 9-с от 12.01.2027", "О движении контингента"))
        self.assertEqual(self.titles(self.run_agent(first, second), "high"), ["Один человек, противоположные действия"])

    def test_basis_above_other_points_is_not_shared(self):
        self.run_agent(self.order("1. Отчислить Образцова Олега Олеговича, группа ПО-24-1.", "Основание: заявление от 09.01.2027.",
                                  "2. Отчислить Примерову Марию Максимовну, группа ЭК-24-1.", start="ПРИКАЗЫВАЮ:"))
        first, second = self.pages()
        self.assertIn("заявление от 09.01.2027", first)
        self.assertNotIn("заявление", second)

    def test_foreign_and_short_names_in_a_list(self):
        found = self.people("1. Зачислить следующих студентов:", "1. Образцов Олег ПО-24-1", "2. Smith John Edward, группа ЭК-24-1",
                            "3. Мысалов Расул Тофик оглы, гр. ПО-24-1", "2. Обеспечить студентам доступ к системам:", "1) Microsoft Teams;")
        self.assertEqual(found, [("Образцов Олег", "ПО-24-1", "1"), ("Smith John Edward", "ЭК-24-1", "1"),
                                 ("Мысалов Расул Тофик оглы", "ПО-24-1", "1")])

    def test_unreadable_list_line_does_not_leak_into_other_extracts(self):
        result = self.run_agent(self.order("1. Зачислить 3 студентов:", "1) Образцова Олега Олеговича, группа ПО-24-1;",
                                           "2) Учебнов, гр. ЭК-24-1;", "3) Примерову Марию Максимовну, группа ЭК-24-1."))
        self.assertEqual((self.titles(result), self.ready(result)), (["Часть приказа не разобрана"], 2))
        self.assertEqual([p for p in self.pages() if "Учебнов" in p], [])

    def test_group_row_above_an_empty_group_column(self):
        rows = [COLUMNS, ("Группа ПО-24-1", "", ""), ("1", OLEG, ""), ("Группа ЭК-24-1", "", ""), ("1", MARIA, "")]
        self.assertEqual(self.people("1. Зачислить студентов:", rows), [(OLEG, "ПО-24-1", "1"), (MARIA, "ЭК-24-1", "1")])

    def test_table_without_numbers_has_no_empty_column(self):
        self.run_agent(self.order("1. Зачислить:", [("ФИО", "Группа"), (OLEG, "ПО-24-1")]))
        table = docx.Document(self.out / "Выписки из приказов.docx").tables[0]
        self.assertEqual([c.text for c in table.rows[0].cells], ["ФИО", "Группа"])

    def test_long_order_keeps_every_extract_in_place(self):
        rows = [COLUMNS, *((str(n), f"Образцов {chr(1040 + n // 26)}{chr(1072 + n % 26)}й Олегович", "ПО-24-1") for n in range(1, 301))]
        result = self.run_agent(self.order("1. Зачислить 300 студентов:", rows))
        pages = self.pages()
        self.assertEqual((self.ready(result), len(pages)), (300, 300))
        self.assertTrue(all(row[1] in page for row, page in zip(rows[1:], pages)))

    def test_group_written_above_the_list_stays_in_the_extract(self):
        self.run_agent(self.order("1. Зачислить студентов:", "По группе ПО-24-1:", OLEG, "По группе ЭК-24-1:", ARMAN,
                                  head=("ПРИКАЗ № 7-с от 11.01.2027 О зачислении студентов",)))
        first, second = self.pages()
        self.assertTrue("По группе ПО-24-1" in first and "ЭК-24-1" not in first and "О зачислении студентов" in first)
        self.assertTrue("По группе ЭК-24-1" in second and ARMAN in second and OLEG not in second)

    def test_points_without_typed_numbers(self):
        """Word нумерует пункты сам, в тексте номеров нет."""
        found = self.people("Зачислить в группу ПО-24-1:", [("ФИО",  "Курс"), (OLEG, "1")], "Перевести:", [("ФИО", "Группа"), (MARIA, "ЭК-24-1")])
        self.assertEqual(found, [(OLEG, "ПО-24-1", "1"), (MARIA, "ЭК-24-1", "2")])

    def test_unreadable_rows_are_shown(self):
        result = self.run_agent(self.order("1. Зачислить 3 студентов:", [*PEOPLE, ("3", "", "ПО-24-1")], "Просто строка без номера"))
        self.assertEqual(self.titles(result), ["Часть приказа не разобрана"] * 2)
        self.assertEqual(self.ready(result), 2, "три строки в тексте и три в таблице: число сходится")
        result = self.run_agent(self.order("1. Зачислить студентов:", PEOPLE, "2. Отчислить следующих студентов:"))
        self.assertEqual(self.titles(result, "medium"), ["В пункте не найден список людей"])


class ChecksTest(Base):
    def test_count_in_text(self):
        for text, ready in (("1. Зачислить 2 (двух) студентов:", 2), ("1. Зачислить студентов в количестве 3 человек:", 0),
                            ("1. Зачислить в группу ПО-24-1 студентов 1 курса:", 2), ("1. Зачислить 1 студента на грант и 1 студента платно:", 2),
                            ("1. Келесі 3 студент қабылдансын:", 0), ("1. Зачислить студентов, которым исполнилось 17 лет:", 2)):
            self.assertEqual(self.ready(self.run_agent(self.order(text, PEOPLE))), ready, text)

    def test_count_over_subpoints(self):
        def points(total):
            return self.order(f"1. Зачислить {total} студентов:", "1.1. Зачислить на грант:", PEOPLE[:2], "1.2. Зачислить платно:",
                              [COLUMNS, ("1", MARIA, "ЭК-24-1")])
        self.assertEqual(self.ready(self.run_agent(points(2))), 2)
        self.assertEqual(self.ready(self.run_agent(points(3))), 0)

    def test_repeat_and_namesakes(self):
        rows = [*PEOPLE, ("3", "Образцов О. О.", "ПО-24-1"), ("4", ARMAN, "ПО-24-1")]
        result = self.run_agent(self.order("1. Зачислить студентов:", rows))
        self.assertEqual((self.titles(result), self.ready(result)), (["Человек указан в списке дважды"], 2))
        self.assertEqual(result.findings[0].evidence, "п. 1: таблица 1, строки 2 и 4; группы: ПО-24-1")
        result = self.run_agent(self.order("1. Зачислить студентов:", [*PEOPLE, ("3", OLEG, "ЭК-24-1")]))
        self.assertIn("тёзки", result.findings[0].detail)
        self.assertIn("Проверить человеку", result.findings[0].action)
        other = [COLUMNS, ("1", "Образцова Ольга Олеговна", "ПО-24-1"), ("2", OLEG, "ПО-24-1")]
        self.assertEqual(self.ready(self.run_agent(self.order("1. Зачислить:", other))), 2, "Ольга и Олег — разные люди")
        result = self.run_agent(self.order("1. Зачислить:", PEOPLE, "2. Назначить стипендию:", PEOPLE))
        self.assertEqual((self.titles(result), self.ready(result)), ([], 4), "разные пункты об одном человеке — не повтор")

    def test_opposite_actions_only_within_the_window(self):
        def expel(date):
            return self.order("1. Отчислить:", "1) Образцова Олега Олеговича, группа ПО-24-1", name="второй.docx",
                              head=("ПРИКАЗ", f"№ 9-с от {date}", "Об отчислении"))
        first = self.order("1. Зачислить студентов:", PEOPLE)
        result = self.run_agent(first, expel("10.02.2027"), today=dt.date(2027, 3, 1))
        self.assertEqual((self.titles(result), self.ready(result)), (["Один человек, противоположные действия"], 1), "ровно 30 дней")
        self.assertIn("Образцов О. О.", result.findings[0].detail)
        self.assertEqual(self.titles(self.run_agent(first, expel("11.02.2027"), today=dt.date(2027, 3, 1))), [], "31 день")

    def test_basis_later_than_the_order(self):
        rows = [("ФИО", "Группа", "Договор"), (OLEG, "ПО-24-1", "№ 5 от 12.01.2027"), (MARIA, "ПО-24-1", "от 11.01.2027 до 30.06.2030"),
                (ARMAN, "ПО-24-1", "10.01.2027")]
        result = self.run_agent(self.order("1. Зачислить с 01.09.2027:", rows))
        self.assertEqual((self.titles(result), self.ready(result)), (["Основание датировано позже приказа"], 2))
        result = self.run_agent(self.order("1. Зачислить:", PEOPLE, "Основание: протокол № 3 от 15.01.2027."))
        self.assertEqual((self.titles(result), self.ready(result)), (["Основание датировано позже приказа"], 0))

    def test_empty_cells(self):
        rows = [("ФИО", "Группа", "Срок", "Примечание", "Телефон"), (OLEG, "ПО-24-1", "", "", ""), (MARIA, "ПО-24-1", "—", "сирота", ""),
                (ARMAN, "ПО-24-1", "с 01.02.2027", "льгота", "есть")]
        result = self.run_agent(self.order("1. Перевести:", rows))
        self.assertEqual((self.titles(result), self.ready(result)), (["Пустая графа в строке"], 2))
        self.assertEqual(result.findings[0].evidence, "п. 1: пустая графа «Срок»")

    def test_names_in_the_text_of_a_point(self):
        text = "1. Зачислить Образцова О. О., Примерову М. М. в группу ПО-24-1."
        result = self.run_agent(self.order(text))
        self.assertEqual((self.titles(result), self.ready(result)), (["В тексте пункта названы другие люди"], 0))
        result = self.run_agent(self.order("1. Зачислить к куратору Эскизову Э. Э. студентов:", PEOPLE))
        self.assertEqual((self.titles(result), self.ready(result)), (["В тексте пункта названы другие люди"], 0))
        self.run_agent(self.order("1. Зачислить:", PEOPLE, "Основание: заявления Образцова, Примеровой."))
        self.assertFalse([p for p in self.pages() if "Образцов" in p and "Примеров" in p])

    def test_two_language_versions_copy_and_wrong_number(self):
        russian = self.order("1. Зачислить 2 студентов:", PEOPLE)
        head = ("БҰЙРЫҚ", "2027 жылғы 11 қаңтар № 7-с", "Студенттерді қабылдау туралы")
        kazakh = self.order("1. Келесі 2 студент қабылдансын:", PEOPLE, name="бұйрық.docx", head=head,
                            start="Комиссия шешімі негізінде БҰЙЫРАМЫН:")
        result = self.run_agent(russian, kazakh)
        self.assertEqual((self.titles(result), self.ready(result)), ([], 4))
        self.assertEqual(sum("БҰЙРЫҚТАН ҮЗІНДІ КӨШІРМЕ" in p and "2027 жылғы 11 қаңтар" in p for p in self.pages()), 2)
        result = self.run_agent(russian, self.order("1. Зачислить 2 студентов:", PEOPLE, name="копия.docx"))
        self.assertEqual((self.titles(result), self.ready(result)), (["Приказ загружен дважды"], 2))
        result = self.run_agent(russian, self.order("1. Зачислить:", PEOPLE[:2], name="другой.docx"))
        self.assertEqual((self.titles(result), self.ready(result)), (["Два разных приказа с одним номером и датой"], 0))

    def test_university_changes_what_stops(self):
        own = self.dir / "own"
        own.mkdir()
        head = "Ключ;Правило;Значение;Источник\n"
        (own / "order_extracts.csv").write_text(head + "stop;Что останавливает;номер, дата;Правило вуза\n", encoding="utf-8")
        self.norms = Norms.load(FOLDER, own)
        result = self.run_agent(self.order("1. Зачислить 5 студентов:", PEOPLE))
        self.assertEqual((self.titles(result, "medium"), self.ready(result)), (["Число людей в тексте не сходится со списком"], 2))
        (own / "order_extracts.csv").write_text(head + "stop;Что останавливает;номер, погода;Правило вуза\n", encoding="utf-8")
        self.norms = Norms.load(FOLDER, own)
        with self.assertRaisesRegex(InputError, "погода"):
            self.run_agent(self.order("1. Зачислить:", PEOPLE))


class RecipientsTest(Base):
    def test_group_is_found_in_any_spelling_and_unknown_one_waits(self):
        rows = [COLUMNS, ("1", OLEG, "ПО 24-1"), ("2", MARIA, "по-24-1"), ("3", ARMAN, "ПO-24-1"), ("4", "Условнов Павел Павлович", "ПО-24-9")]
        result = self.run_agent(self.order("1. Зачислить:", rows), units=UNITS)
        self.assertEqual((self.titles(result), self.ready(result)), (["Группы нет в справочнике"], 3))
        self.assertEqual(result.tables[1].rows, [["Факультет А", 3]])

    def test_program_and_two_recipients_for_one_group(self):
        rows = [("ФИО", "Группа", "Образовательная программа"), (OLEG, "Н-1", "6B04101 Экономика"), (MARIA, "ЭК-24-1", "")]
        result = self.run_agent(self.order("1. Зачислить:", rows), units=UNITS + "ЭК-24-1;Факультет В\n")
        self.assertEqual((self.titles(result), self.ready(result)), (["Группы нет в справочнике"], 1))
        self.assertIn("два разных получателя", result.findings[0].evidence)

    def test_transfer_goes_to_both_units(self):
        rows = [("ФИО", "Из группы", "В группу"), (OLEG, "ПО-24-1", "ЭК-24-1"), (MARIA, "ПО-24-1", "ПО-24-1")]
        result = self.run_agent(self.order("1. Перевести:", rows), units=UNITS, by="Подразделение")
        self.assertEqual(result.tables[1].rows, [["Факультет А", 1, 2], ["Факультет Б", 1, 1]])
        first, second = self.pages()
        self.assertTrue(OLEG in first and MARIA in first and OLEG in second and MARIA not in second)

    def test_group_mode_and_no_recipient(self):
        result = self.run_agent(self.order("1. Зачислить:", [*PEOPLE, ("3", ARMAN, "ПО-24-1")]), by="на группу")
        self.assertEqual(self.ready(result), 2)
        self.assertEqual([OLEG in p and ARMAN in p for p in self.pages()], [True, False])
        result = self.run_agent(self.order("1. Зачислить:", PEOPLE), by="подразделение")
        self.assertEqual((set(self.titles(result)), self.ready(result)), ({"Не определён получатель выписки"}, 0))

    def test_unit_column_of_the_order_and_kazakh_directory(self):
        path = self.dir / "анықтама.xlsx"
        book = openpyxl.Workbook()
        for row in (["Анықтамалық"], [], ["Құрылымдық бөлімше", "Топ"], ["Факультет А", "ПО-24-1"], [None, "ПО-24-2"]):
            book.active.append(row)
        book.active.merge_cells("A4:A5")
        book.save(path)
        units = module.read_units(path)
        self.assertEqual((units.get("ПО-24-1"), units.get("ПО24-2")), ("Факультет А", "Факультет А"))
        rows = [("ФИО", "Подразделение"), (OLEG, "Библиотека"), (MARIA, "Архив")]
        result = self.run_agent(self.order("1. Направить работников:", rows), units=UNITS, by="подразделение")
        self.assertEqual((self.titles(result), result.tables[1].rows), ([], [["Архив", 1, 1], ["Библиотека", 1, 1]]))


class TemplateTest(Base):
    def template(self, *lines, split: str = "", table: str = "", header: str = "") -> Path:
        document = docx.Document()
        for line in lines:
            document.add_paragraph(line)
        if split:
            p = document.add_paragraph("Кому: ")
            for part in split.split("|"):
                p.add_run(part)
        if table:
            document.add_table(1, 1).cell(0, 0).text = table
        document.sections[0].header.paragraphs[0].text = header
        document.save(self.dir / "шаблон.docx")
        return self.dir / "шаблон.docx"

    def test_fields_are_filled_even_when_word_splits_them(self):
        path = self.template("ВЫПИСКА № {номер} от {Дата}", "{пункт}", split="{ф|и|о} — {группа}", table="{строка}; {основание}")
        self.run_agent(self.order("1. Зачислить:", PEOPLE), template=path)
        pages = self.pages()
        self.assertEqual(len(pages), 2)
        self.assertIn("ВЫПИСКА № 7-с от 11 января 2027 года", pages[0])
        self.assertRegex(re.sub(r"\s+", " ", pages[1]), f"Кому: {MARIA} — ЭК-24-1.*2. ФИО: {MARIA}; Группа: ЭК-24-1; На основании решения комиссии")
        self.assertNotIn("{", "".join(pages))

    def test_bad_templates_are_explained(self):
        order = self.order("1. Зачислить:", PEOPLE)
        for kwargs, words in ((dict(split="{фио}"), "номер"), (dict(split="{номер} {дата} {фио} {оклад}"), "оклад"),
                              (dict(split="{номер} {дата} {фио}", header="№ {номер}"), "колонтитул")):
            with self.assertRaisesRegex(InputError, words):
                self.run_agent(order, template=self.template(**kwargs))

    def test_template_that_reaches_outside_is_rejected(self):
        """Пакет с ФИО не должен при открытии обращаться к чужому адресу."""
        order = self.order("1. Зачислить:", PEOPLE)

        def field(document, *codes, header=False):
            p = (document.sections[0].header if header else document).add_paragraph("")
            for kind in ("begin", *codes, "end"):
                xml = f'<w:fldChar w:fldCharType="{kind}"/>' if kind in ("begin", "end") else f"<w:instrText>{kind}</w:instrText>"
                p._p.append(parse_xml(f"<w:r {nsdecls('w')}>{xml}</w:r>"))

        def simple(document):
            document.add_paragraph()._p.append(parse_xml(f'<w:fldSimple {nsdecls("w")} w:instr=" ddeauto excel база.xlsx "/>'))

        def vml(document):
            document.add_paragraph().add_run()._r.append(parse_xml(
                f'<w:pict {nsdecls("w")}><v:shape xmlns:v="urn:schemas-microsoft-com:vml"><v:imagedata src="\\\\files.test\\a.png"/>'
                "</v:shape></w:pict>"))

        def link(kind, settings=False):
            return lambda d: (d.part.part_related_by(RT.SETTINGS) if settings else d.part).relate_to(
                "https://files.test/a", RT.IMAGE.replace("image", kind), is_external=True)

        cases = ((link("image"), "«Вставка» → «Рисунки»"), (link("attachedTemplate", settings=True), "другой шаблон.*новый пустой"),
                 (link("oleObject"), "Разорвать связь"), (link("mailMergeSource", settings=True), "Рассылки"),
                 (vml, "Картинка"), (simple, "Поле DDEAUTO"),
                 (lambda d: d.part.relate_to(Part(PackURI("/word/a.html"), "text/html", b"<p>", d.part.package), RT.A_F_CHUNK), "вложен другой файл"),
                 (lambda d: field(d, " INCLUDE", 'PICTURE "https://files.test/a.png" '), "Поле INCLUDEPICTURE.*Ctrl"),
                 (lambda d: field(d, " IF 1 = 1 ", "begin", ' INCLUDETEXT "a.docx" ', "end", " "), "Поле INCLUDETEXT"),
                 (lambda d: field(d, " LINK Excel.Sheet.12 a.xlsx ", header=True), "Поле LINK"))
        for n, (spoil, words) in enumerate(cases):
            with self.subTest(n):
                path = self.template("ВЫПИСКА № {номер} от {дата}: {фио}")
                document = docx.Document(path)
                spoil(document)
                document.save(path)
                with self.assertRaisesRegex(InputError, words):
                    self.run_agent(order, template=path)
                self.assertEqual(list(self.out.iterdir()), [])

    def test_link_and_page_number_in_the_template_are_fine(self):
        path = self.template("ВЫПИСКА № {номер} от {дата}: {фио}", "Сайт университета")
        document = docx.Document(path)
        document.part.relate_to("https://link.test/dde", RT.HYPERLINK, is_external=True)
        document.paragraphs[1]._p.append(parse_xml(f'<w:fldSimple {nsdecls("w")} w:instr=" PAGE "/>'))
        document.save(path)
        self.assertEqual(self.ready(self.run_agent(self.order("1. Зачислить:", PEOPLE), template=path)), 2)
        self.assertEqual(len(self.pages()), 2)

    def test_order_in_another_language_keeps_the_built_in_form(self):
        kazakh = self.order("1. Студент қабылдансын:", PEOPLE[:2], head=("БҰЙРЫҚ", "2027 жылғы 11 қаңтар № 7-с"), start="Шешім негізінде БҰЙЫРАМЫН:")
        self.run_agent(kazakh, template=self.template("ВЫПИСКА № {номер} от {дата}: {фио}"))
        self.assertIn("Үзінді көшірме дұрыс", self.pages()[0])


class BadInputTest(Base):
    def test_files_that_do_not_fit_are_explained(self):
        docx.Document().save(self.dir / "пустой.docx")
        self.text("битый.docx", "это не документ")
        self.order("Справка о студентах", start="", name="справка.docx")
        for name, words in (("пустой.docx", "нет текста"), ("битый.docx", "повреждён"), ("справка.docx", "ПРИКАЗЫВАЮ")):
            with self.assertRaisesRegex(InputError, words):
                self.run_agent(self.dir / name)
        with self.assertRaisesRegex(InputError, "ни одного человека"):
            self.run_agent(self.order("1. Утвердить график."))
        with self.assertRaisesRegex(InputError, "На кого делать"):
            self.run_agent(self.order("1. Зачислить:", PEOPLE), by="всем")

    def test_two_orders_in_one_file(self):
        result = self.run_agent(self.order("1. Зачислить:", PEOPLE, "ПРИКАЗЫВАЮ:", "1. Отчислить:", PEOPLE[:2]))
        self.assertIn("В одном файле два приказа", self.titles(result, "high"))
        self.assertEqual(self.ready(result), 0)


if __name__ == "__main__":
    unittest.main()
