"""Тесты ядра: чтение файлов, обезличивание, журнал, запуск, вход и веб-панель."""

import dataclasses
import datetime as dt
import importlib
import io
import json
import os
import re
import sqlite3
import threading
import time
import unittest
import zipfile
from contextlib import redirect_stdout
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import docx
import openpyxl
import pypdf.errors
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from fastapi.testclient import TestClient

from kuam_core import __main__ as command_line
from kuam_core import auth as auth_module
from kuam_core import runner as runner_module
from kuam_core.ai import AI, fits
from kuam_core.auth import Auth
from kuam_core.contract import (Agent, Column, Draft, Finding, InputError, InputSpec, Manifest, Metric, Param, Result,
                                Table)
from kuam_core.docs import read_blocks, read_text
from kuam_core.export import save_docx, save_xlsx
from kuam_core.norms import Norms
from kuam_core.privacy import hide, mask, mask_iin
from kuam_core.runner import agent_folders, check_params, discover, safe_name, temp_runner, upload_name
from kuam_core.tables import money, number, other_sheets, plural, read_table, to_date, to_decimal, to_text
from kuam_core.web.app import create_app
from kuam_core.web.view import cell

COLUMNS = (Column("name", "Название", ("наименование",)), Column("sum", "Сумма", ("итого, тг",)),
           Column("note", "Примечание", required=False))
LOCAL = {"origin": "http://testserver"}


class Echo(Agent):
    manifest = Manifest(
        key="echo", order=1, name_ru="Проверочный", name_kk="Тексеру", tagline="Считает строки", problem="—", owner="ИТ",
        trigger="по файлу", steps=("читает",), outputs=("отчёт",), ai_role="нет", human_decision="всё", analog="—",
        analog_url="", inputs=(InputSpec("table", "Таблица", "любая", (".csv", ".xlsx"), columns=COLUMNS),),
        params=(Param("limit", "Порог", "10", kind="number", minimum=1, maximum=100),))

    def demo_inputs(self, folder):
        path = folder / "demo.csv"
        path.write_text("Название;Сумма\nСтол <script>alert(1)</script>;1 200,50\n", encoding="utf-8")
        return {"table": [path]}

    def run(self, inputs, params, ctx):
        rows = read_table(inputs["table"][0], COLUMNS)
        if rows[0]["name"] == "СБОЙ":
            raise RuntimeError("секретная подробность")
        table = Table("Строки", ["Название", "Сумма"], [[r["name"], to_decimal(r["sum"])] for r in rows])
        report = save_xlsx(ctx.out_dir / "Отчёт.xlsx", [table])
        return Result(
            summary=f"Строк: {len(rows)}", metrics=[Metric("Строк", str(len(rows)))], tables=[table],
            findings=[Finding("low", rows[0]["name"], "д", "е", "demo.csv, строка 2", "проверить")],
            drafts=[Draft("message", "Письмо", "Текст письма", "Отдел", "строка 2")],
            files=[report], restricted=[report] if rows[0]["name"] == "ЗАКРЫТО" else [])


class TablesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def write(self, name, text, encoding="utf-8"):
        path = self.dir / name
        path.write_bytes(text.encode(encoding))
        return path

    def test_header_below_title_and_alias(self):
        path = self.write("a.csv", "Отчёт за год;;\n\nНаименование;Итого, тг;Примечание\nСтол;10;\n;;\nСтул;5;да\n")
        rows = read_table(path, COLUMNS)
        self.assertEqual([(r["name"], r["sum"], r["_row"]) for r in rows], [("Стол", "10", 4), ("Стул", "5", 6)])

    def test_cp1251_and_comma(self):
        rows = read_table(self.write("a.csv", "Название,Сумма\nСтол,10\n", "cp1251"), COLUMNS)
        self.assertEqual(rows[0]["name"], "Стол")
        self.assertIsNone(rows[0]["note"])

    def test_missing_column_is_explained(self):
        with self.assertRaisesRegex(InputError, "не найдены колонки: Сумма.*Название"):
            read_table(self.write("a.csv", "Название;Цена\nСтол;10\n"), COLUMNS)

    def test_empty_broken_and_wrong_format(self):
        for name, data in (("a.csv", b""), ("b.xlsx", b"not a zip"), ("c.xls", b"x"), ("d.csv", "Название;Сумма\n".encode())):
            path = self.dir / name
            path.write_bytes(data)
            with self.subTest(name), self.assertRaises(InputError):
                read_table(path, COLUMNS)

    def test_numbers_and_dates(self):
        cases = {"1 234,50 ₸": "1234.50", "1\u00a0000": "1000", "1,234.5": "1234.5", "1.234,5": "1234.5", "12%": "12", "-3": "-3"}
        for text, value in cases.items():
            self.assertEqual(to_decimal(text), Decimal(value), text)
        for bad in ("", "н/д", None, "nan", float("nan"), True):
            self.assertIsNone(to_decimal(bad), bad)
        self.assertEqual(to_date("05.11.2026"), dt.date(2026, 11, 5))
        self.assertEqual(to_date(dt.datetime(2026, 1, 2, 3)), dt.date(2026, 1, 2))
        self.assertIsNone(to_date("31.02.2026"))
        self.assertEqual(money(1234567.5), "1\u00a0234\u00a0568\u00a0₸")

    def test_dates_of_all_shapes(self):
        for text in ("05.11.2026", "5.11.26", "05/11/2026", "05-11-2026", "2026-11-05", "2026-11-05 10:15:00",
                     "2026-11-05T10:15:00", "05.11.2026 10:15", "2026/11/05 2:23:11 PM GMT+5", "05.11.2026 г.",
                     "5 ноября 2026 года", "5 қараша 2026 ж.", 46331, 46331.6, "46331"):
            self.assertEqual(to_date(text), dt.date(2026, 11, 5), text)
        for text in ("31.02.2026", "05.11-2026", "2026", "осенью", "5 чисел 2026", 12345, "123456", "", None):
            self.assertIsNone(to_date(text), text)

    def test_number_sign_header_does_not_match_empty_one(self):
        path = self.dir / "t.csv"
        path.write_text(";№;Название\n;7;Письмо\n", encoding="utf-8")
        rows = read_table(path, (Column("n", "№"), Column("name", "Название")))
        self.assertEqual((rows[0]["n"], rows[0]["name"]), ("7", "Письмо"))

    def test_huge_cell_is_read_and_monster_is_explained(self):
        path = self.dir / "t.csv"
        path.write_text("Название\n" + "а" * 200_000 + "\n", encoding="utf-8")
        self.assertEqual(len(read_table(path, (Column("name", "Название"),))[0]["name"]), 200_000)
        path.write_text("Название\n" + "а" * 1_100_000 + "\n", encoding="utf-8")
        with self.assertRaisesRegex(InputError, "не читается как CSV"):
            read_table(path, (Column("name", "Название"),))

    def workbook(self, rows, merged=(), other=()):
        book = openpyxl.Workbook()
        for row in rows:
            book.active.append(row)
        for area in merged:
            book.active.merge_cells(area)
        for title in other:
            book.create_sheet(title).append(["данные"])
        book.save(self.dir / "t.xlsx")
        return self.dir / "t.xlsx"

    def test_merged_text_belongs_to_every_row_but_number_does_not(self):
        columns = (Column("dept", "Кафедра"), Column("name", "ФИО"), Column("n", "Студентов"))
        rows = [["Список кафедр"], ["Кафедра", "ФИО", "Студентов"], ["Право", "А", 50], [None, "Б", None], [None, "В", None],
                ["Химия", "Г", 7]]
        path = self.workbook(rows, ("A1:C1", "A3:A5", "C3:C5"))
        table = read_table(path, columns)
        self.assertEqual([(r["dept"], r["name"], r["n"]) for r in table],
                         [("Право", "А", 50), ("Право", "Б", None), ("Право", "В", None), ("Химия", "Г", 7)])
        self.assertEqual([r["n"] for r in read_table(path, columns, merged_numbers=True)], [50, 50, 50, 7])

    def change_sheet(self, path, change):
        """Файл, который записала другая программа: те же данные, другой XML листа."""
        with zipfile.ZipFile(path) as z:
            parts = {name: z.read(name) for name in z.namelist()}
        parts["xl/worksheets/sheet1.xml"] = change(parts["xl/worksheets/sheet1.xml"].decode()).encode()
        with zipfile.ZipFile(path, "w") as z:
            for name, data in parts.items():
                z.writestr(name, data)
        return path

    def names(self, path):
        return [r["name"] for r in read_table(path, COLUMNS)]

    def test_wrong_sheet_size_does_not_cut_rows(self):
        path = self.workbook([["Название", "Примечание", "Сумма"], ["Стол", "а", 1], ["Стул", "б", 2]])
        self.change_sheet(path, lambda xml: re.sub(r"<dimension[^>]*>", '<dimension ref="A1:B2"/>', xml))
        self.assertEqual([(r["name"], r["sum"]) for r in read_table(path, COLUMNS)], [("Стол", 1), ("Стул", 2)])

    def test_hidden_empty_and_missing_sheets(self):
        path = self.workbook([["Название", "Сумма"], ["Стол", 1]])
        book = openpyxl.load_workbook(path)
        first = book.create_sheet("Служебный", 0)
        first.append(["Название", "Сумма"])
        first.append(["Служебное", 0])
        first.sheet_state, book.active = "hidden", 1
        book.save(path)
        self.assertEqual((self.names(path), other_sheets(path)), (["Стол"], ["Служебный"]))
        first.delete_rows(1, 2)
        first.sheet_state = "visible"
        book.save(path)
        with self.assertRaisesRegex(InputError, "первый лист пустой. Данные есть на листах № 2"):
            read_table(path, COLUMNS)
        for sheet in book.worksheets:
            book.remove(sheet)
        book.create_chartsheet("Диаграмма")
        book.save(path)
        for read in (lambda: read_table(path, COLUMNS), lambda: other_sheets(path)):
            with self.assertRaisesRegex(InputError, "не открывается как таблица Excel"):
                read()

    def test_cut_sheet_is_explained(self):
        path = self.change_sheet(self.workbook([["Название", "Сумма"], ["Стол", 1]]), lambda xml: xml[:len(xml) // 2])
        with self.assertRaisesRegex(InputError, "не открывается как таблица Excel"):
            read_table(path, COLUMNS)

    def test_space_in_last_row_is_not_a_huge_file(self):
        path = self.change_sheet(self.workbook([["Название", "Сумма"], ["Стол", 1]]), lambda xml: xml.replace(
            "</sheetData>", '<row r="1048576"><c r="A1048576" t="inlineStr"><is><t></t></is></c></row></sheetData>'))
        self.assertEqual(self.names(path), ["Стол"])

    def test_small_file_with_endless_sheet_is_refused(self):
        columns = (Column("name", "Название"),)
        rows = [["Название"], ["Стол"]]
        wide = '<row r="{0}"><c r="XFD{0}" t="n"><v>1</v></c></row>'
        for change in (lambda xml: xml.replace("</sheetData>", '<row r="1000000000000000"><c t="n"><v>1</v></c></row></sheetData>'),
                       lambda xml: xml.replace("</sheetData>", "".join(wide.format(n) for n in range(3, 3000)) + "</sheetData>"),
                       lambda xml: xml.replace("</sheetData>", '</sheetData><mergeCells>' + '<mergeCell ref="A2:A1048576"/>' * 3000
                                               + "</mergeCells>")):
            path = self.workbook(rows)
            self.change_sheet(path, change)
            started = time.monotonic()
            try:
                self.assertEqual(read_table(path, columns)[0]["name"], "Стол")
            except InputError as exc:
                self.assertRegex(str(exc), "слишком|случайная запись")
            self.assertLess(time.monotonic() - started, 20)

    def test_row_merged_both_ways_keeps_its_text(self):
        columns = (Column("dept", "Кафедра"), Column("name", "Название"), Column("kind", "Вид"), Column("n", "Часы"))
        rows = [["Кафедра", "Название", "Вид", "Часы"], ["Право", "Римское", "лекция", None], [None, "Труд", "семинар", 5]]
        path = self.workbook(rows, ("A2:A3", "C2:D2"))
        self.assertEqual([r["dept"] for r in read_table(path, columns)], ["Право", "Право"])
        self.change_sheet(path, lambda xml: re.sub(r'<mergeCell ref="([^"]*)"', r"<mergeCell ref='\1'", xml))
        self.assertEqual([r["dept"] for r in read_table(path, columns)], ["Право", "Право"])

    def test_columns_of_second_storey_are_found(self):
        rows = [["Кафедра", "Часы", None], [None, "Лекции", "Практика"], ["Право", 10, 5]]
        table = read_table(self.workbook(rows, ("A1:A2", "B1:C1")),
                           (Column("dept", "Кафедра"), Column("a", "Лекции"), Column("b", "Практика")))
        self.assertEqual([(r["dept"], r["a"], r["b"]) for r in table], [("Право", 10, 5)])

    def test_excel_line_break_is_not_text(self):
        self.assertEqual(self.names(self.workbook([["Название", "Сумма"], ["Стол_x000D_\nбелый", 1]])), ["Стол\nбелый"])

    def test_row_with_header_word_is_data(self):
        self.assertEqual(self.names(self.write("a.csv", "Название;Сумма;Примечание\nСумма;5;\nСтол;1;Название\n")),
                         ["Сумма", "Стол"])

    def test_one_column_with_punctuation(self):
        for mark in ",;":
            path = self.write("a.csv", f"Название\nСтолы{mark} стулья\nШкаф\nПарты{mark} доски{mark} мел\n")
            self.assertEqual([r["name"] for r in read_table(path, COLUMNS[:1])],
                             [f"Столы{mark} стулья", "Шкаф", f"Парты{mark} доски{mark} мел"])
        self.assertEqual(self.names(self.write("a.csv", "Отчёт, 2026\nНазвание;Сумма\nСтол, белый;1\n")), ["Стол, белый"])

    def test_open_quote_does_not_swallow_rows(self):
        with self.assertRaisesRegex(InputError, "строка 2: кавычка открыта и не закрыта"):
            read_table(self.write("a.csv", 'Название;Сумма\nСтол;"1\nСтул;2\nШкаф;3\n'), COLUMNS)

    def test_unknown_encoding_is_explained(self):
        with self.assertRaisesRegex(InputError, "не удалось определить кодировку"):
            read_table(self.write("a.csv", "Name;Sum\n", "utf-16-le"), COLUMNS)

    def test_minus_groups_codes_and_formula_tails(self):
        for given, expected in (("−5", "-5"), ("1,234,567", "1234567"), ("1.234.567", "1234567"), (0.1 * 3, "0.3")):
            self.assertEqual(to_decimal(given), Decimal(expected), given)
        for code in ("12E3", "1_000"):
            self.assertIsNone(to_decimal(code), code)
        self.assertEqual(to_text(0.1 * 3), "0.3")
        self.assertEqual(number(Decimal("-0.001"), 2), "0,00")

    def test_two_storey_header_is_not_data(self):
        rows = [["Дисциплина", "Язык", None, "Кафедра"], [None, "Рус", "Каз", None], ["Право", 10, 5, "Юр"]]
        path = self.workbook(rows, ("A1:A2", "B1:C1", "D1:D2"))
        table = read_table(path, (Column("name", "Дисциплина"), Column("dept", "Кафедра")))
        self.assertEqual([(r["name"], r["dept"]) for r in table], [("Право", "Юр")])

    def test_repeated_header_is_skipped(self):
        path = self.dir / "t.csv"
        path.write_text("Название;Сумма\nСтол;1\nНазвание;Сумма\nСтул;2\n", encoding="utf-8")
        self.assertEqual([r["name"] for r in read_table(path, COLUMNS)], ["Стол", "Стул"])

    def test_other_sheets_are_named(self):
        path = self.workbook([["Название"], ["Стол"]], other=("Архив",))
        self.assertEqual(other_sheets(path), ["Архив"])
        self.assertEqual(other_sheets(self.workbook([["Название"], ["Стол"]])), [])

    def test_delimiter_ignores_title_with_commas(self):
        path = self.dir / "t.csv"
        path.write_text("Отчёт, осень, 2026, КазНУ, все\nНазвание;Сумма\nСтол, белый, новый;1,5\nСтул;2,5\n", encoding="utf-8")
        rows = read_table(path, COLUMNS)
        self.assertEqual([(r["name"], r["sum"]) for r in rows], [("Стол, белый, новый", "1,5"), ("Стул", "2,5")])

    def test_kazakh_letters_in_old_encoding(self):
        path = self.dir / "t.csv"
        path.write_bytes("Название;Сумма\nҚұқық, әдебиет, өнер № 5;1\n".encode("kz1048"))
        self.assertEqual(read_table(path, COLUMNS)[0]["name"], "Құқық, әдебиет, өнер № 5")

    def test_columns_of_word_table_fit_content(self):
        rows = [["1", "Разработать и утвердить график повышения квалификации преподавателей", Decimal("3.7")],
                ["2", "Кабинет", Decimal("3.15")]]
        path = save_docx(self.dir / "w.docx", "Т", [("", [Table("", ["№", "Поручение", "Балл"], rows)])])
        table = docx.Document(str(path)).tables[0]
        widths = [c.width for c in table.rows[0].cells]
        self.assertGreater(widths[1], widths[0] * 5)
        self.assertEqual([r.cells[2].text for r in table.rows], ["Балл", "3,70", "3,15"])

    def test_word_cell_keeps_paragraphs_and_places(self):
        d = docx.Document()
        t = d.add_table(rows=2, cols=3)
        t.cell(0, 0).merge(t.cell(0, 1)).text = "Литература"
        t.cell(0, 2).text = "Срок"
        t.cell(1, 1).text = "Первая книга\nВторая книга"
        d.save(self.dir / "c.docx")
        blocks = read_blocks(self.dir / "c.docx")
        self.assertEqual(blocks[0].cells, ("Литература", "", "Срок"))
        self.assertEqual(blocks[1].cells, ("", "Первая книга\nВторая книга", ""))
        self.assertEqual(blocks[0].text, "Литература | Срок")

    def word(self, *body):
        d = docx.Document()
        for xml in body:
            d.element.body.insert(len(d.element.body) - 1, parse_xml(xml.replace(">", f" {nsdecls('w')}>", 1)))
        d.save(self.dir / "w.docx")
        return read_blocks(self.dir / "w.docx")

    def test_word_text_inside_fields_and_edits_is_read(self):
        run = "<w:r><w:t>{}</w:t></w:r>"
        blocks = self.word(
            f'<w:p>{run.format("Срок: ")}<w:ins w:id="1" w:author="а">{run.format("15.01.2027")}</w:ins>'
            '<w:del w:id="2" w:author="а"><w:r><w:delText>01.01.2027</w:delText></w:r></w:del></w:p>',
            f'<w:sdt><w:sdtContent><w:p>{run.format("Поле целиком")}</w:p></w:sdtContent></w:sdt>',
            f'<w:p><w:fldSimple w:instr="DATE">{run.format("05.11.2026")}</w:fldSimple></w:p>')
        self.assertEqual([b.text for b in blocks], ["Срок: 15.01.2027", "Поле целиком", "05.11.2026"])

    def test_word_table_inside_table_and_shifted_row(self):
        def cell(text, extra=""):
            return f"<w:tc><w:tcPr>{extra}</w:tcPr><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:tc>"
        grid = "<w:tblPr/><w:tblGrid><w:gridCol/><w:gridCol/></w:tblGrid>"
        inner = f"<w:tbl>{grid}<w:tr>{cell('Книга')}{cell('2020')}</w:tr></w:tbl>"
        rows = self.word(f"<w:tbl>{grid}<w:tr>{cell('Литература')}{cell('Срок')}</w:tr>"
                         f"<w:tr><w:tc>{inner}<w:p/></w:tc>{cell('осень')}</w:tr>"
                         f'<w:tr><w:trPr><w:gridBefore w:val="1"/></w:trPr>{cell("зима")}</w:tr></w:tbl>')
        self.assertEqual([r.cells for r in rows], [("Литература", "Срок"), ("Книга 2020", "осень"), ("", "зима")])

    def test_word_table_with_impossible_span_is_quick(self):
        import docx
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        document = docx.Document()
        cell = document.add_table(rows=1, cols=1).cell(0, 0)
        cell.text = "Срок"
        span = OxmlElement("w:gridSpan")
        span.set(qn("w:val"), "200000000")
        cell._tc.get_or_add_tcPr().append(span)
        document.save(self.dir / "wide.docx")
        self.assertLess(len(read_blocks(self.dir / "wide.docx")[0].cells), 100)

    def test_word_cell_merged_over_many_rows(self):
        def row(state, text):
            return (f'<w:tr><w:tc><w:tcPr><w:vMerge{state}/></w:tcPr><w:p>{text}</w:p></w:tc>'
                    "<w:tc><w:p><w:r><w:t>1</w:t></w:r></w:p></w:tc></w:tr>")
        blocks = self.word("<w:tbl><w:tblPr/><w:tblGrid><w:gridCol/><w:gridCol/></w:tblGrid>"
                           + row(' w:val="restart"', "<w:r><w:t>Право</w:t></w:r>") + row("", "") * 1200 + "</w:tbl>")
        self.assertEqual((len(blocks), blocks[-1].cells), (1201, ("Право", "1")))

    def test_text_file_in_utf16(self):
        self.assertEqual(read_text(self.write("a.txt", "Приказ № 5", "utf-16")), "Приказ № 5")

    def test_file_that_is_not_word_document_is_released(self):
        path = self.workbook([["Название"]]).rename(self.dir / "t.docx")
        try:
            read_blocks(path)
        except InputError:
            path.unlink()                          # отклонённую копию сервер удаляет сразу
        self.assertFalse(path.exists())

    def test_protected_pdf_is_explained(self):
        with mock.patch("pypdf.PdfReader", side_effect=pypdf.errors.DependencyError("cryptography")):
            with self.assertRaisesRegex(InputError, "защищён от изменений"):
                read_blocks(self.write("a.pdf", "%PDF"))

    def saved_word(self, columns, rows):
        path = save_docx(self.dir / "s.docx", "Т", [("", [Table("", columns, rows)])])
        return docx.Document(str(path))

    def test_words_and_numbers_are_not_broken_in_narrow_columns(self):
        long = "установить новые точки доступа в учебных корпусах и общежитиях до начала семестра " * 3
        table = self.saved_word(["№", "Доля", "Мера", "Решение"], [[10, Decimal("17.05"), long, ""]] * 3).tables[0]
        widths = [c.width.mm for c in table.rows[0].cells]
        for width, least in zip(widths, (7, 11, 60, 17)):
            self.assertGreaterEqual(width, least, widths)
        self.assertAlmostEqual(sum(widths), 170, delta=1)
        self.assertTrue(table.rows[0]._tr.xpath("./w:trPr/w:tblHeader"), "шапка повторяется на каждой странице")

    def test_wide_word_table_turns_the_page(self):
        names = ["№", "Дисциплина", "Кафедра", "Язык обучения", "Контингент", "Экземпляров", "Обеспеченность", "Потребность",
                 "Стоимость", "Примечание"]
        page = self.saved_word(names, [["Дифференциальные уравнения"] * 10]).sections[0]
        self.assertGreater(page.page_width, page.page_height)
        page = self.saved_word(names[:3], [["Дифференциальные уравнения"] * 3]).sections[0]
        self.assertLess(page.page_width, page.page_height)

    def test_long_fraction_is_rounded_the_same_everywhere(self):
        table = self.saved_word(["Доля"], [[Decimal(1) / 3], [Decimal("0.125")]]).tables[0]
        self.assertEqual([r.cells[0].text for r in table.rows], ["Доля", "0,33", "0,13"])
        self.assertEqual((cell(1 / 3), cell(0.125), cell(12345), cell(True)), ("0,33", "0,13", "12\u00a0345", "да"))

    def test_strange_values_do_not_break_export(self):
        moment = dt.datetime(2026, 11, 5, 10, tzinfo=dt.timezone.utc)
        table = Table("Т", ["а"], [["до\uffffпосле"], ["поло\ud835вина"], [moment], [None]])
        sheet = openpyxl.load_workbook(save_xlsx(self.dir / "s.xlsx", [table])).active
        self.assertEqual([c.value for c in sheet["A"][-4:]][:2], ["допосле", "половина"])
        self.assertIn("05.11.2026", read_text(save_docx(self.dir / "s.docx", "Т", [("", [table])])))

    def test_docx_numbers_use_comma(self):
        path = save_docx(self.dir / "n.docx", "Числа", [("", [Table("", ["а", "б", "в"], [[Decimal("15.40"), 100.0, True]])])])
        self.assertIn("15,4 | 100 | да", read_text(path))

    def test_plural(self):
        words = ("договор", "договора", "договоров")
        got = [plural(n, *words).split("\u00a0")[1] for n in (1, 2, 5, 11, 21, 112, 0)]
        self.assertEqual(got, ["договор", "договора", "договоров", "договоров", "договор", "договоров", "договоров"])

    def test_formula_from_file_stays_text(self):
        path = save_xlsx(self.dir / "o.xlsx", [Table("Т", ["a"], [["=1+1"], ["@x"], [Decimal("2.5")]])])
        sheet = openpyxl.load_workbook(path).active
        values = {c.value: c.data_type for row in sheet.iter_rows() for c in row if c.value is not None}
        self.assertEqual(values["=1+1"], "s")
        self.assertEqual(values[2.5], "n")

    def test_docx_round_trip(self):
        path = save_docx(self.dir / "o.docx", "Заголовок", [("Раздел", ["Абзац", Table("", ["А", "Б"], [["1", "1"]])])])
        blocks = [(b.text, b.place) for b in read_blocks(path)]
        self.assertIn(("Абзац", "абзац 3"), blocks)
        self.assertIn(("1 | 1", "таблица 1, строка 2"), blocks)


class PrivacyTest(unittest.TestCase):
    def test_personal_data_never_leaves(self):
        text = ("Иванов Иван Иванович, ИИН 040512500123, +7 (701) 234-56-78, 87012345678, ivan@mail.example, "
                "KZ86125KZT5004100100, 4400 1234 5678 9010, Серікбай Айгерім Нұрланқызы, Петрова А. С., "
                "А. Б. Сейткали, @ivan_ivanov, преподаватель Кенес")
        masked = mask(text, ["Кенес"])
        for secret in ("Иван", "040512500123", "234-56", "87012345678", "mail.ru", "KZ86", "4400", "Серікбай", "Айгерім",
                       "Петрова", "Сейткали", "ivan_ivanov", "Кенес"):
            self.assertNotIn(secret, masked.text)
        self.assertEqual(masked.restore(masked.text), text)
        self.assertEqual(masked.restore({"a": ["[ИИН-1]"]}), {"a": ["040512500123"]})

    def test_position_before_initials_does_not_hide_surname(self):
        for text in ("Поручить проректору А. Б. Иванову", "Проректору А. Б. Иванову", "Проректору Иванову А.Б.",
                     "Иванов А. Б. Проректор"):
            self.assertNotIn("Иванов", mask(text).text, text)

    def test_other_forms_of_name_phone_and_nick(self):
        masked = mask("Сказать Анне Петровне, позвонить (701) 123-45-67, 701 123 45 67, telegram: vasya_2005").text
        for part in ("Петровне", "123-45-67", "123 45 67", "vasya"):
            self.assertNotIn(part, masked)

    def test_ordinary_text_is_untouched(self):
        text = "Приказ № 595 от 30.10.2018, сумма 1 250 000 тенге, аудитория 214, 2026/2027 учебный год"
        self.assertEqual(mask(text).text, text)

    def test_names_of_places_are_not_people(self):
        for text in ("Университет имени Ш. Уалиханова", "им. Л. Н. Гумилева", "Ш. Уәлиханов атындағы университет",
                     "Қ. Сәтбаев көшесі", "Абай Құнанбайұлы көшесі", "по улице М. Ауэзова", "Үкімет Қаулысы № 5",
                     "Қазақстан Республикасы Денсаулық сақтау министрлігі", "Очной Дневной формы",
                     "Совет Первичной Профсоюзной организации"):
            self.assertEqual(mask(text).text, text)
        self.assertNotIn("Петров", mask("студент по имени И. Петров").text)

    def test_numbers_of_documents_are_not_people(self):
        for text in ("ORCID 0000-0002-1825-0097", "заявка 202600001234", "инвентарные номера 123456-123470"):
            self.assertEqual(mask(text).text, text)

    def test_other_orders_of_names(self):
        for text, secret in (("Нұрланқызы Айгерім", "Айгерім"), ("ИВАНОВ ИВАН ИВАНОВИЧ", "ИВАН"), ("ЕРЛАНҰЛЫ АСХАТ", "АСХАТ"),
                             ("АХМЕТОВА АЙГУЛЬ СЕРІКҚЫЗЫ", "АХМЕТОВА"), ("Мамедов Али Гасан оглы", "Мамедов"),
                             ("приёмная 8 (7000) 00-00-00", "00-00"), ("+7 7000 00 00 00", "00 00")):
            self.assertNotIn(secret, mask(text).text, text)

    def test_strict_mode_hides_unusual_records(self):
        for text, secret in (("О переводе Образцова Нурлана", "Нурлан"), ("Нурлан Образцов, группа ПО-24-1: как получить?", "Образцов"),
                             ("Мен Үлгібай Айгеріммін, қалай аламын?", "Айгерім"), ("Kim Olga, where is my card?", "Olga"),
                             ("ИИН 040512 500 123", "123"), ("ИИН40512500123", "40512"), ("телефон +7 700 000 00 00", "000")):
            self.assertNotIn(secret, hide(text), text)
        for text in ("Как получить Болашак?", "Можно ли пересдать экзамен с FX?", "О зачислении студентов на вакантные гранты",
                     "заявление 2027-031", "О назначении стипендии студентам Факультета Экономики", "Отдел Кадров"):
            self.assertEqual(hide(text), text)

    def test_long_word_is_fast(self):
        started = time.monotonic()
        for text in ("А" * 50_000, "Абв" * 20_000, "a." * 30_000):
            hide(text)
        self.assertLess(time.monotonic() - started, 3)

    def test_name_of_uploaded_file_has_no_person(self):
        self.assertEqual(upload_name("Отчисление_Образцова_Нурлана, ИИН 040512500123.docx"), "Отчисление [ФИО], ИИН [ИИН].docx")
        self.assertEqual(upload_name("Үлгібаев.xlsx"), "[ФИО].xlsx")
        for name in ("Реестр приказов.docx", "report_2026.xlsx", "Приказ № 12-с.docx", "Медицина.docx", "Учебный План.xlsx"):
            self.assertEqual(upload_name(name), name)

    def test_long_list_of_names_is_fast(self):
        names = [f"Фамилия{i} Имя{i}" for i in range(3000)]
        started = time.monotonic()
        masked = mask("Отчёт кафедры права за осень. " * 10_000 + names[7], names)
        self.assertLess(time.monotonic() - started, 5)
        self.assertNotIn("Фамилия7", masked.text)

    def test_iin_on_screen(self):
        self.assertEqual(mask_iin("040512 500123"), "********0123")
        self.assertEqual(mask_iin(""), "")

    def test_ai_is_off_by_default_and_masks_when_on(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("KUAM_AI", None)
            self.assertIsNone(AI().ask_json("т", "и", "данные", {}))
        log = []
        ai = AI(log=lambda e, d: log.append((e, d)), mode="claude")
        with mock.patch.dict(os.environ, {"KUAM_AI": "claude"}), mock.patch.object(AI, "_claude") as call:
            closed = AI(external=False)
            self.assertIsNone(closed.ask_json("т", "и", "внутренний документ", {}))
            call.assert_not_called()
            self.assertIn("запрещена", closed.status())
        with mock.patch.object(AI, "_claude", return_value='{"кто": "[ФИО-1]"}') as call:
            answer = ai.ask_json("т", "и", "Иванов Иван Иванович написал", {"type": "object"})
        self.assertNotIn("Иванов", call.call_args.args[1])
        self.assertEqual(answer, {"кто": "Иванов Иван Иванович"})
        self.assertEqual(log[0][1]["masked"], {"ФИО": 1})
        self.assertNotIn("Иванов", str(log))

    def test_bad_answer_becomes_none(self):
        ai = AI(mode="claude")
        with mock.patch.object(AI, "_claude", return_value="не json"):
            self.assertIsNone(ai.ask_json("т", "и", "д", {}))
        self.assertIn("недоступен", ai.status())

    def test_answer_against_schema(self):
        schema = {"type": "object", "additionalProperties": False, "required": ["items"], "properties": {"items": {
            "type": "array", "items": {"type": "object", "required": ["n"],
                                       "properties": {"n": {"type": "integer"}, "kind": {"enum": ["a", "b"]}}}}}}
        for good in ({"items": []}, {"items": [{"n": 1}, {"n": 2, "kind": "b"}]}):
            self.assertTrue(fits(good, schema), good)
        for bad in ([], {}, {"items": {}}, {"items": [1]}, {"items": [{"n": "1"}]}, {"items": [{"n": True}]},
                    {"items": [{"n": 1, "kind": "c"}]}, {"items": [], "extra": 1}):
            self.assertFalse(fits(bad, schema), bad)
        for schema in ({"type": ["string", "null"]}, {"anyOf": [{"type": "string"}, {"type": "null"}]}):
            self.assertEqual([fits(v, schema) for v in ("да", None, 5, True)], [True, True, False, False], schema)

    def test_local_model_serves_agents_with_personal_data(self):
        seen, reply = [], {"text": '{"тема": "общежитие"}', "reason": "stop"}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                data = json.dumps({"choices": [{"message": {"content": reply["text"]}, "finish_reason": reply["reason"]}]})
                self.send_response(200)
                self.end_headers()
                self.wfile.write(data.encode())

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
        with mock.patch.dict(os.environ, {"KUAM_AI_URL": url, "KUAM_AI_MODEL": "test"}):
            ai = AI(mode="local", external=False)
            self.assertEqual(ai.ask_json("т", "и", "Иванов И. И. пишет про общежитие", {"type": "object"}), {"тема": "общежитие"})
            self.assertNotIn("Иванов", str(seen))
            self.assertIn("на сервере вуза", ai.status())
            reply["reason"] = "length"
            self.assertIsNone(ai.ask_json("т", "и", "д", {}))
        for url in ("https://8.8.8.8/v1", "http://127.0.0.1:1/v1", "file:///etc/passwd", ""):
            with mock.patch.dict(os.environ, {"KUAM_AI_URL": url or "ftp://x", "KUAM_AI_MODEL": "test"}):
                self.assertIsNone(AI(mode="local").ask_json("т", "и", "д", {}), url)
        self.assertEqual(len(seen), 2)


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.runner = temp_runner({"echo": Echo()})
        self.addCleanup(self.runner.close)

    def test_demo_run_saves_everything(self):
        run_id = self.runner.demo("echo", "тест")
        run = self.runner.store.run(run_id)
        self.assertEqual((run["status"], run["summary"], run["demo"]), ("done", "Строк: 1", True))
        self.assertEqual(self.runner.result(run_id)["files"], ["Отчёт.xlsx"])
        self.assertEqual(self.runner.store.pending_counts(), {"echo": 1})
        self.assertIsNone(self.runner.store.verify_journal())

    def test_crash_is_contained_and_not_leaked(self):
        run_id, folder = self.runner.prepare()
        path = folder / "in" / "a.csv"
        path.write_text("Название;Сумма\nСБОЙ;1\n", encoding="utf-8")
        with self.assertLogs("kuam", "ERROR"):
            self.runner.start(run_id, "echo", {"table": [path]}, {}, "тест", wait=True)
        run = self.runner.store.run(run_id)
        self.assertEqual(run["status"], "failed")
        self.assertNotIn("секретная", run["error"])

    def test_finding_without_source_is_refused(self):
        with self.assertRaises(ValueError):
            Result("x", findings=[Finding("high", "t", "d", "e", " ", "a")]).check()

    def test_inputs_and_params_are_checked(self):
        run_id, _ = self.runner.prepare()
        with self.assertRaisesRegex(InputError, "Не хватает файла"):
            self.runner.start(run_id, "echo", {}, {}, "тест")
        self.assertFalse(self.runner.run_dir(run_id).exists())
        specs = Echo.manifest.params
        self.assertEqual(check_params(specs, {"limit": "2,5"}), {"limit": "2.5"})
        for bad in ("abc", "1000", "0"):
            with self.assertRaises(InputError):
                check_params(specs, {"limit": bad})

    def test_limit_may_have_one_side(self):
        for limits, given, text in (({"minimum": 1}, "0", "от 1"), ({"maximum": 10_000_000}, "99999999", "до 10000000")):
            with self.assertRaisesRegex(InputError, f"допустимо {text}\\.$"):
                check_params((Param("n", "Цена", "5", kind="number", **limits),), {"n": given})

    def test_two_runs_do_not_spoil_memory_of_agent(self):
        class Counter(Echo):
            def run(self, inputs, params, ctx):
                path = ctx.state_dir / "n.txt"
                seen = int(path.read_text()) if path.exists() else 0
                time.sleep(0.05)
                path.write_text(str(seen + 1))
                return Result("готово")
        self.runner.agents["echo"] = Counter()
        for _ in range(4):
            run_id, folder = self.runner.prepare()
            self.runner.start(run_id, "echo", self.runner.agents["echo"].demo_inputs(folder / "in"), {}, "тест")
        self.runner.pool.shutdown(wait=True)
        self.assertEqual((self.runner.state_dir("echo") / "n.txt").read_text(), "4")

    def test_cut_result_is_not_shown(self):
        with mock.patch.object(Path, "write_text", autospec=True,
                               side_effect=lambda path, text, **_: (path.write_bytes(text.encode()[:20]), 1 / 0)):
            run_id, folder = self.runner.prepare()
            files = {"table": [folder / "in" / "a.csv"]}
            files["table"][0].write_bytes("Название;Сумма\nСтол;1\n".encode())
            with self.assertLogs("kuam", "ERROR"):
                self.runner.start(run_id, "echo", files, {}, "тест", wait=True)
        self.assertEqual(self.runner.store.run(run_id)["status"], "failed")
        self.assertIsNone(self.runner.result(run_id))

    def test_draft_number_is_never_reused(self):
        run_id = self.runner.demo("echo", "тест")
        first = self.runner.store.drafts(run_id)[0]["id"]
        self.runner.delete(run_id, "тест")
        self.assertNotEqual(self.runner.store.drafts(self.runner.demo("echo", "тест"))[0]["id"], first)

    def test_command_line_keeps_files_with_the_same_name(self):
        self.runner.agents["echo"].manifest = dataclasses.replace(
            Echo.manifest, inputs=(dataclasses.replace(Echo.manifest.inputs[0], multiple=True),))
        given = []
        for name in ("Стол", "Стул"):
            path = self.runner.data_dir / name / "в.csv"
            path.parent.mkdir()
            path.write_text(f"Название;Сумма\n{name};1\n", encoding="utf-8")
            given += ["--file", f"table={path}"]
        with mock.patch.object(command_line, "Runner", return_value=self.runner), redirect_stdout(io.StringIO()):
            self.assertEqual(command_line.main(["run", "echo", *given]), 0)
            self.assertEqual(command_line.main(["run", "echo", *given, "--param", "limti=5"]), 2)
        run_id = self.runner.store.runs("echo")[0]["id"]
        texts = [p.read_text(encoding="utf-8") for p in (self.runner.run_dir(run_id) / "in" / "table").iterdir()]
        self.assertEqual(sorted("Стол" in t for t in texts), [False, True])

    def test_journal_detects_tampering(self):
        for i in range(3):
            self.runner.store.log("login", f"u{i}")
        db = sqlite3.connect(self.runner.store.path)
        db.execute("UPDATE journal SET user='другой' WHERE id=2")
        db.commit()
        db.close()
        self.assertEqual(self.runner.store.verify_journal(), 2)

    def test_decision_is_final(self):
        run_id = self.runner.demo("echo", "тест")
        draft = self.runner.store.drafts(run_id)[0]
        first = self.runner.store.decide(draft["id"], True, "проректор", "Новый текст")
        self.assertEqual((first["status"], first["final_body"]), ("approved", "Новый текст"))
        self.assertIsNone(self.runner.store.decide(draft["id"], False, "другой"))

    def test_inbox_starts_agent_once_per_new_file(self):
        self.runner.inbox("echo")
        path = self.runner.data_dir / "inbox" / "echo" / "table" / "выгрузка.csv"
        path.write_text("Название;Сумма\nСтол;1\n", encoding="utf-8")
        self.assertEqual(self.runner.tick(), [], "файл ещё копируется")
        old = time.time() - 60
        os.utime(path, (old, old))
        self.assertEqual(len(self.runner.tick()), 1)
        self.assertEqual(self.runner.tick(), [])
        path.write_text("Название;Сумма\nСтол;2\n", encoding="utf-8")
        os.utime(path, (old + 1, old + 1))
        self.assertEqual(len(self.runner.tick()), 1)
        self.assertTrue(path.exists(), "исходный файл не трогаем")

    def test_busy_file_in_folder_is_taken_next_time(self):
        self.runner.inbox("echo")
        path, old = self.runner.data_dir / "inbox" / "echo" / "table" / "в.csv", time.time() - 60
        path.write_text("Название;Сумма\nСтол;1\n", encoding="utf-8")
        os.utime(path, (old, old))
        with mock.patch.object(runner_module.shutil, "copy2", side_effect=PermissionError), self.assertLogs("kuam", "WARNING"):
            self.assertEqual(self.runner.tick(), [])
        self.assertEqual(list((self.runner.data_dir / "runs").iterdir()), [], "пустая папка запуска не остаётся")
        self.assertEqual(len(self.runner.tick()), 1)

    def test_file_added_last_is_the_new_one(self):
        self.runner.inbox("echo")
        for name, age in (("старый.csv", 60), ("новый.csv", 864_000)):
            path = self.runner.data_dir / "inbox" / "echo" / "table" / name
            path.write_text("Название;Сумма\nСтол;1\n", encoding="utf-8")
            os.utime(path, (time.time() - age,) * 2)          # выгрузку сделали давно, а положили сейчас
            time.sleep(0.05)
        self.assertEqual([p.name for p in self.runner.inbox("echo")["table"]], ["новый.csv"])

    def test_cleanup_removes_abandoned_upload(self):
        kept, _ = self.runner.prepare()
        _, folder = self.runner.prepare()
        folder.rename(folder.with_name("20200101-000000-0123abcd"))
        self.runner.cleanup(1)
        self.assertEqual([p.name for p in (self.runner.data_dir / "runs").iterdir()], [kept])

    def test_cleanup_removes_files(self):
        run_id = self.runner.demo("echo", "тест")
        self.assertEqual(self.runner.cleanup(1), 0)
        with sqlite3.connect(self.runner.store.path) as db:
            db.execute("UPDATE runs SET started='2020-01-01T00:00:00+05:00'")
        db.close()
        self.assertEqual(self.runner.cleanup(1), 1)
        self.assertFalse(self.runner.run_dir(run_id).exists())
        self.assertEqual(self.runner.store.drafts(run_id), [])

    def test_personal_files_do_not_stay_in_inbox(self):
        old = time.time() - 10 * 86400
        for data, stays in (("internal", True), ("personal", False)):
            agent = Echo()
            agent.manifest = dataclasses.replace(Echo.manifest, data=data)
            runner = temp_runner({"echo": agent})
            self.addCleanup(runner.close)
            runner.inbox("echo")
            path = runner.data_dir / "inbox" / "echo" / "table" / "в.csv"
            path.write_text("Название;Сумма\nСтол;1\n", encoding="utf-8")
            runner.cleanup(1)
            self.assertTrue(path.exists(), "свежий файл не трогаем")
            os.utime(path, (old, old))
            runner.cleanup(1)
            self.assertEqual(path.exists(), stays)

    def test_external_ai_only_for_open_data(self):
        self.assertFalse(self.runner.new_ai("echo", "тест").external)
        self.runner.agents["echo"].manifest = dataclasses.replace(Echo.manifest, data="open")
        self.assertTrue(self.runner.new_ai("echo", "тест").external)

    def test_anchor_reveals_rewritten_journal(self):
        anchor = self.runner.data_dir / "anchor.txt"
        with mock.patch.dict(os.environ, {"KUAM_ANCHOR": str(anchor)}):
            self.runner.store.log("login", "первый")
            self.runner.anchor()
            self.assertIsNone(self.runner.broken_anchor())
            with sqlite3.connect(self.runner.store.path) as db:
                db.execute("DELETE FROM journal")
                db.execute("DELETE FROM sqlite_sequence")
            db.close()
            self.runner.store.log("login", "другой")
            self.assertIsNone(self.runner.store.verify_journal(), "сама цепочка выглядит целой")
            self.assertEqual(self.runner.broken_anchor(), 1)

    def test_broken_agent_does_not_stop_the_rest(self):
        real = importlib.import_module
        def fail(name, *args):
            if name == "agents.site_watchdog.agent":
                raise ImportError("нет модуля")
            return real(name, *args)
        with mock.patch("kuam_core.runner.importlib.import_module", fail), self.assertLogs("kuam", "ERROR"):
            runner = temp_runner()
        self.addCleanup(runner.close)
        self.assertEqual(runner.broken, ["site_watchdog"])
        self.assertGreater(len(runner.agents), 5)

    def test_every_agent_is_loaded(self):
        self.assertEqual(sorted(discover()), agent_folders())

    def test_money_keeps_all_digits(self):
        spec = (Param("price", "Стоимость", "1", "", "number"),)
        for given, expected in (("1234567.55", "1234567.55"), ("1 200 000", "1200000"), ("100", "100"), ("0,50", "0.5")):
            self.assertEqual(check_params(spec, {"price": given}), {"price": expected})

    def test_rejected_file_is_not_kept(self):
        run_id, folder = self.runner.prepare()
        path = folder / "in" / "t.csv"
        path.write_text("Другое\nданные\n", encoding="utf-8")
        self.runner.start(run_id, "echo", {"table": [path]}, {}, "тест", wait=True)
        self.assertEqual(self.runner.store.run(run_id)["status"], "failed")
        self.assertFalse((folder / "in").exists())

    def test_broken_book_is_not_kept(self):
        run_id, folder = self.runner.prepare()
        path = folder / "in" / "t.xlsx"
        book = openpyxl.Workbook()
        book.save(path)
        with zipfile.ZipFile(path) as z:
            parts = {name: z.read(name) for name in z.namelist()}
        with zipfile.ZipFile(path, "w") as z:
            for name, data in parts.items():
                z.writestr(name, data[:len(data) // 2] if name == "xl/workbook.xml" else data)
        self.runner.start(run_id, "echo", {"table": [path]}, {}, "тест", wait=True)
        self.assertIn("не открывается как таблица Excel", self.runner.store.run(run_id)["error"])
        self.assertFalse((folder / "in").exists())

    def test_temporary_folder_is_removed(self):
        runner = temp_runner({"echo": Echo()})
        runner.close()
        self.assertFalse(runner.data_dir.exists())

    def test_safe_name(self):
        self.assertEqual(safe_name("../../etc/pass wd.csv"), "pass wd.csv")
        self.assertEqual(safe_name("C:\\x\\a:b?.xlsx"), "a_b_.xlsx")


class NormsTest(unittest.TestCase):
    HEAD = "Ключ;Правило;Значение;Источник;Редакция;Ссылка;Сверено с текстом\n"

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.agent, self.own = Path(self.tmp.name) / "echo", Path(self.tmp.name) / "norms"
        self.agent.mkdir()
        self.own.mkdir()
        (self.agent / "norms.csv").write_text(
            self.HEAD + "credits;Кредитов;240;Приказ № 2;20.07.2022;;да\nhours;Часов;30;Правила;;;\n", encoding="utf-8")

    def test_university_overrides_one_row(self):
        (self.own / "echo.csv").write_text(self.HEAD + "hours;Часов;25,5;Положение вуза;01.09.2026;;да\n", encoding="utf-8")
        norms = Norms.load(self.agent, self.own)
        self.assertEqual((norms.number("credits"), norms.number("hours")), (240, Decimal("25.5")))
        self.assertEqual(norms.ref("hours"), "Положение вуза, ред. 01.09.2026")
        self.assertEqual(norms.notes(), [])

    def test_only_used_norms_are_shown(self):
        norms = Norms.load(self.agent)
        self.assertIsNone(norms.table())
        norms.number("hours")
        self.assertEqual([r[0] for r in norms.table().rows], ["Часов"])
        self.assertEqual(norms.notes(), ["Не сверено с официальным текстом, проверьте до использования: Часов."])
        with self.assertRaisesRegex(InputError, "нет строки"):
            norms.get("нет")

    def test_own_rule_is_not_called_unchecked_law(self):
        (self.own / "echo.csv").write_text(self.HEAD + "hours;Часов;25;Правило вуза, уточнить;;;нет\n", encoding="utf-8")
        norms = Norms.load(self.agent, self.own)
        norms.number("hours")
        self.assertEqual(norms.table().rows[0][-1], "утверждает вуз")
        self.assertEqual(norms.notes(), ["Предложенные правила, их утверждает университет: Часов."])

    def test_bad_row_is_explained(self):
        (self.own / "echo.csv").write_text(self.HEAD + "hours;Часов;;Положение;;;да\n", encoding="utf-8")
        with self.assertRaisesRegex(InputError, "строка 2"):
            Norms.load(self.agent, self.own)


class WebTest(unittest.TestCase):
    def setUp(self):
        self.runner = temp_runner({"echo": Echo()})
        self.client = TestClient(create_app(self.runner))
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def wait(self, url):
        for _ in range(100):
            page = self.client.get(url)
            if 'http-equiv="refresh"' not in page.text:
                return page
            time.sleep(0.05)
        self.fail("агент не закончил")

    def test_full_cycle(self):
        self.assertIn("Проверочный", self.client.get("/").text)
        answer = self.client.post("/agents/echo/run", headers=LOCAL, data={"param_limit": "5"},
                                  files={"file_table": ("в.csv", "Название;Сумма\nСтол;7\n".encode())})
        page = self.wait(answer.url.path)
        self.assertIn("Строк: 1", page.text)
        link = re.search(r'href="(/runs/[^"]+/files/[^"]+)"', page.text).group(1)
        self.assertEqual(self.client.get(link).status_code, 200)
        draft = self.runner.store.drafts(status="pending")[0]
        page = self.client.post(f"/drafts/{draft['id']}", headers=LOCAL, data={"action": "approve", "body": "Правка"})
        self.assertIn("Утверждено", page.text)
        self.assertIn("Черновик утверждён", self.client.get("/journal").text)

    def test_html_from_files_is_escaped(self):
        page = self.wait(self.client.post("/agents/echo/demo", headers=LOCAL).url.path)
        self.assertNotIn("<script>alert", page.text)
        self.assertIn("&lt;script&gt;alert", page.text)

    def test_wrong_finding_is_marked_and_restored(self):
        run_id = self.runner.demo("echo", "тест")
        page = self.client.post(f"/runs/{run_id}/findings/0", headers=LOCAL, data={"wrong": "1"})
        self.assertIn("Вернуть замечание", page.text)
        self.assertIn("отметили неверными", self.client.get("/agents/echo").text)
        self.client.post(f"/runs/{run_id}/findings/0", headers=LOCAL, data={"wrong": "0"})
        self.assertEqual(self.runner.store.wrong_count("echo"), 0)
        self.assertEqual(self.client.post(f"/runs/{run_id}/findings/9", headers=LOCAL, data={}).status_code, 404)

    def test_passport(self):
        answer = self.client.get("/agents/echo/passport")
        self.assertEqual(answer.status_code, 200)
        path = self.runner.data_dir / "p.docx"
        path.write_bytes(answer.content)
        text = "\n".join(b.text for b in read_blocks(path))
        for part in ("Проверочный", "запрещена в коде", "низкая", "Согласование"):
            self.assertIn(part, text)

    def test_wrong_file_is_explained(self):
        page = self.client.post("/agents/echo/run", headers=LOCAL, files={"file_table": ("в.exe", b"x")})
        self.assertEqual(page.status_code, 422)
        self.assertIn("не подходит", page.text)

    def test_foreign_site_cannot_post(self):
        for headers in ({}, {"origin": "https://evil.example"}):
            self.assertEqual(self.client.post("/agents/echo/demo", headers=headers).status_code, 403)

    def test_paths_outside_run_are_closed(self):
        run_id = self.runner.demo("echo", "тест")
        for url in (f"/runs/{run_id}/files/result.json", f"/runs/{run_id}/files/..%2Fresult.json", "/runs/..%2F..",
                    "/agents/нет", "/docs"):
            self.assertEqual(self.client.get(url).status_code, 404, url)

    def test_refusals_of_server_are_in_russian(self):
        many = [("file_table", (f"{i}.csv", b"x")) for i in range(201)]
        for answer, status in ((self.client.get("/agents/echo/run"), 405), (self.client.get("/drafts/abc/docx"), 404),
                               (self.client.post("/agents/echo/run", headers=LOCAL, files=many), 400)):
            self.assertEqual(answer.status_code, status)
            self.assertIn("Не получилось", answer.text)
            self.assertNotRegex(answer.text, "Too many|Not Allowed|detail")

    def test_text_from_address_is_not_shown(self):
        self.assertNotIn("Позвоните", self.client.get("/agents/echo", params={"error": "Позвоните по номеру"}).text)

    def test_russian_login_and_strange_cookie(self):
        with mock.patch.object(auth_module, "ITERATIONS", 1000):
            Auth(self.runner.data_dir).add("проректор", "длинный пароль 1", "Проректор", admin=True)
            late = self.client.post("/agents/echo/run", headers=LOCAL, follow_redirects=False)
            self.assertEqual(late.headers["location"], "/login?next=/", "адрес формы после входа не открывается")
            strange = self.client.get("/", headers={"cookie": "kuam_session=я|б|9|в".encode()}, follow_redirects=False)
            self.assertEqual(strange.status_code, 303)
            page = self.client.post("/login", headers=LOCAL, data={"login": "проректор", "password": "длинный пароль 1"})
            self.assertEqual((page.status_code, page.url.path), (200, "/"))

    def test_login_and_rights(self):
        with mock.patch.object(auth_module, "ITERATIONS", 1000):
            store = Auth(self.runner.data_dir)
            store.add("boss", "длинный пароль 1", "Проректор", admin=True)
            store.add("guest", "длинный пароль 2", "Гость", agents=("other",))
            self.assertEqual(self.client.get("/", follow_redirects=False).status_code, 303)
            bad = self.client.post("/login", headers=LOCAL, data={"login": "boss", "password": "нет"})
            self.assertEqual(bad.status_code, 401)
            self.client.post("/login", headers=LOCAL, data={"login": "guest", "password": "длинный пароль 2"})
            self.assertEqual(self.client.get("/agents/echo").status_code, 403)
            self.assertEqual(self.client.get("/journal").status_code, 403)
            self.client.post("/logout", headers=LOCAL)
            self.client.post("/login", headers=LOCAL, data={"login": "boss", "password": "длинный пароль 1"})
            self.assertEqual(self.client.get("/agents/echo").status_code, 200)
            real = self.client.cookies["kuam_session"]
            for forged in ("boss|x|9999999999|forged", real[:-1] + ("0" if real[-1] != "0" else "1"),
                           real.replace("boss", "root", 1), "", "|||"):
                self.client.cookies.clear()
                self.client.cookies.set("kuam_session", forged)
                self.assertEqual(self.client.get("/", follow_redirects=False).status_code, 303, forged)

    def test_closed_file_only_for_authorized(self):
        run_id, folder = self.runner.prepare()
        path = folder / "in" / "t.csv"
        path.write_text("Название;Сумма\nЗАКРЫТО;7\n", encoding="utf-8")
        self.runner.start(run_id, "echo", {"table": [path]}, {}, "тест", wait=True)
        link = f"/runs/{run_id}/files/Отчёт.xlsx"
        with mock.patch.object(auth_module, "ITERATIONS", 1000):
            store = Auth(self.runner.data_dir)
            store.add("boss", "длинный пароль 1", "Администратор", admin=True)
            store.add("trusted", "длинный пароль 2", "Уполномоченный", agents=("echo",), confidential=True)
            for login, password, status in (("boss", "длинный пароль 1", 403), ("trusted", "длинный пароль 2", 200)):
                self.client.post("/login", headers=LOCAL, data={"login": login, "password": password})
                self.assertIn("только для уполномоченного", self.client.get(f"/runs/{run_id}").text)
                self.assertEqual(self.client.get(link).status_code, status, login)

    def test_approved_text_is_downloaded_with_edits(self):
        self.runner.demo("echo", "тест")
        draft = self.runner.store.drafts(status="pending")[0]["id"]
        self.assertEqual(self.client.get(f"/drafts/{draft}/docx").status_code, 404)
        page = self.client.post(f"/drafts/{draft}", headers=LOCAL, data={"action": "approve", "body": "Первая\nВторая"})
        self.assertIn(f"/drafts/{draft}/docx", page.text)
        path = self.runner.data_dir / "d.docx"
        path.write_bytes(self.client.get(f"/drafts/{draft}/docx").content)
        self.assertEqual([b.text for b in read_blocks(path)], ["Письмо", "Первая", "Вторая"])

    def test_login_is_locked_after_failures(self):
        with mock.patch.object(auth_module, "ITERATIONS", 1000):
            store = Auth(self.runner.data_dir)
            store.add("boss", "длинный пароль 1", "Проректор", admin=True)
            for _ in range(auth_module.MAX_FAILS):
                self.assertIsNone(store.login("boss", "нет"))
            self.assertIsNone(store.login("boss", "длинный пароль 1"))


if __name__ == "__main__":
    unittest.main()
