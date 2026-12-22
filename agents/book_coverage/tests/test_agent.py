"""Тесты карты книгообеспеченности. Эталонные числа посчитаны вручную, расчёт записан рядом."""

import datetime as dt
import json
import os
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import openpyxl

from agents.book_coverage import agent as module
from agents.book_coverage import demo, parse, rules
from agents.book_coverage.intake import Intake
from kuam_core.ai import AI
from kuam_core.contract import Context, InputError
from kuam_core.docs import Block, read_blocks
from kuam_core.norms import Norms
from kuam_core.runner import check_params, temp_runner

TODAY = dt.date(2026, 12, 1)
FOLDER = Path(module.__file__).parent
FUND = "Инвентарный номер;Автор;Название;Год издания;Язык;Экземпляров;Дата поступления;ОП\n"
BOOK = "F1;Примеров А.Б.;Базы данных: учебник;2021;русский;12;10.10.2026;6B06199\n"
LIST = "Код дисциплины;Дисциплина;ОП;Язык обучения;Вид;Библиографическая запись\n"
AUTHOR = "Примеров А.Б."
RECORD = "Примеров А.Б. Базы данных: учебник. – Алматы, 2021. – 320 с."
LINE = f"DB1;Базы данных;6B06199;русский;основная;{RECORD}\n"
STUDENTS = "Код дисциплины;ОП;Язык обучения;Студентов\n"
EBS = "Автор;Название;Год издания;Язык;Доступ до;Ссылка\n"
WORDS = Intake(FOLDER / "words.csv", TODAY).words


def book(text):
    return parse.parse_record(text, 2027, WORDS)[0]


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.state = self.dir / "state"
        self.state.mkdir()

    def write(self, name, text, encoding="utf-8"):
        path = self.dir / name
        path.write_bytes(text.encode(encoding))
        return path

    def run_agent(self, ai=None, own_norms=None, params=None, **texts):
        """Запуск без сервера. Значения — текст CSV или готовый путь."""
        files = {k: [v if isinstance(v, Path) else self.write(f"{k}.csv", v)] for k, v in texts.items()}
        out = self.dir / "out"
        out.mkdir(exist_ok=True)
        ctx = Context(out, TODAY, ai or AI(mode="off"), state_dir=self.state, norms=Norms.load(FOLDER, own_norms))
        result = module.AGENT.run(files, check_params(module.AGENT.manifest.params, params or {}), ctx)
        result.check()
        return result

    def sheet(self, name, *rows):
        book = openpyxl.Workbook()
        for row in rows:
            book.active.append(row)
        book.save(self.dir / name)
        return self.dir / name

    @staticmethod
    def rows(result, title):
        return next((t.rows for t in result.tables if t.title == title), [])


class DemoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with mock.patch.dict(os.environ):
            os.environ.pop("KUAM_AI", None)
            cls.runner = temp_runner({"book_coverage": module.AGENT})
            with mock.patch("socket.socket.connect", side_effect=AssertionError("показ не должен выходить в сеть")):
                cls.run_id = cls.runner.demo("book_coverage", "тест")
        cls.result = cls.runner.result(cls.run_id)
        cls.out = cls.runner.run_dir(cls.run_id) / "out"

    @classmethod
    def tearDownClass(cls):
        cls.runner.close()

    def test_whole_demo(self):
        r = self.result
        self.assertEqual(r["metrics"][0]["value"], "9 из 10")
        self.assertLessEqual(len(r["findings"]), 15)
        self.assertIn("«Микроэкономика», казахский", r["findings"][0]["title"])
        self.assertEqual([d["kind"] for d in r["drafts"]], ["document", "task", "message"])
        self.assertTrue(any("ИИ выключен" in n for n in r["notes"]))
        self.assertTrue(all(len(t["columns"]) <= 7 for t in r["tables"]))

    def test_control_set_has_no_false_pairs_and_shows_numbers(self):
        self.assertIn("Контрольный набор, 60 записей с известным ответом: точно найдено 39, из них ошибочно 0; "
                      "решением библиотекаря 1; верная книга ждёт проверки 5; пропущено 0; "
                      "книги в фонде и ЭБС нет 15.", self.result["notes"])

    def test_example_from_task(self):
        need = next(t for t in self.result["tables"] if t["title"] == "Лист закупки")["rows"]
        row = next(r for r in need if r[0].startswith("Примеров А.Б. Базы данных: учебник. 2021"))
        self.assertEqual(row[2:5], [60, 12, 18])
        self.assertIn("60 × 0,5 − 12 = 18", row[6])

    def test_files_open_in_excel(self):
        self.assertEqual(self.result["files"], ["Карта книгообеспеченности.xlsx", "Лист закупки.xlsx",
                                                "Пары на подтверждение.xlsx", "Сводка по программам.docx"])
        card = openpyxl.load_workbook(self.out / "Карта книгообеспеченности.xlsx")
        self.assertEqual(card["Записи силлабусов"].max_row, 60 + 4)
        colours = {c.value: c.fill.fgColor.rgb[-6:] for c in card.worksheets[0]["G"]}
        self.assertEqual(colours[rules.LACK], "F9D9D5")
        self.assertEqual(openpyxl.load_workbook(self.out / "Лист закупки.xlsx").active["E5"].value, "Купить")
        self.assertIn("6B04199 Экономика", [b.text for b in read_blocks(self.out / "Сводка по программам.docx")])


class MatchTest(unittest.TestCase):
    def reasons(self, record, title, year, language="русский", isbn="", author=AUTHOR):
        in_fund = parse.catalogue_book(author, title, year, isbn, WORDS)
        edition = rules.Edition(in_fund, "", rules.languages(language), ["1"], "")
        return rules.compare(book(record), edition, "русский", Decimal(100), Decimal(80))

    def test_same_book_in_different_notation(self):
        for text in ("Примеров А.Б. Базы данных. – Алматы, 2021. – 320 с.",
                     "А. Б. Примеров. Базы данных. Алматы: Эко, 2021",
                     "Базы данных : учебник / А. Б. Примеров, В. Г. Образцова. – Алматы : Эко, 2021.",
                     "Примеров, А. Б. Базы данных [Текст] : учебник для вузов. - 2-е изд., перераб. - М.: Эко, 2021",
                     "Примеров Алексей Борисович. Базы данных. – Алматы, 2021"):
            with self.subTest(text):
                self.assertEqual(self.reasons(text, "Базы данных: учебник", "2021"), [])

    def test_other_book_is_never_exact(self):
        cases = {
            "год": ("Примеров А.Б. Базы данных. – Алматы, 2019", "Базы данных", "2021"),
            "часть": ("Примеров А.Б. Базы данных. Ч. 1. – Алматы, 2021", "Базы данных. Ч. 2", "2021"),
            "часть римской цифрой": ("Примеров А.Б. Базы данных. Ч. II. – Алматы, 2021", "Базы данных. Ч. 1", "2021"),
            "часть только в фонде": ("Примеров А.Б. Базы данных. – Алматы, 2021", "Базы данных. Ч. 2", "2021"),
            "другая дисциплина, та же часть": ("Примеров А.Б. Математика Ч. 1. – Алматы, 2021", "Физика Ч. 1", "2021"),
            "практикум": ("Примеров А.Б. Базы данных: практикум. – Алматы, 2021", "Базы данных: учебник", "2021"),
            "пособие": ("Примеров А.Б. Базы данных: учеб. пособие. – Алматы, 2021", "Базы данных: учебник", "2021"),
            "инициалы": ("Примеров В.Г. Базы данных. – Алматы, 2021", "Базы данных", "2021"),
            "другой автор": ("Макетов Ж.З. Базы данных. – Алматы, 2021", "Базы данных", "2021"),
            "продолжение названия": ("Примеров А.Б. Базы данных. Язык SQL. – Алматы, 2021", "Базы данных", "2021"),
            "продолжение перед годом": ("Примеров А.Б. Базы данных. Практика, 2021", "Базы данных", "2021"),
            "без автора": ("Базы данных. – Алматы, 2021", "Базы данных", "2021"),
            "без года": ("Примеров А.Б. Базы данных. – Алматы", "Базы данных", "2021"),
            "перевод": ("Примеров А.Б. Микроэкономика: оқулық. – Алматы, 2021", "Микроэкономика", "2021"),
        }
        for name, (record, *in_fund) in cases.items():
            with self.subTest(name):
                self.assertNotEqual(self.reasons(record, *in_fund), [])

    def test_isbn(self):
        text = "Примеров А.Б. Базы данных. – Алматы, 2021. – 9 с. – ISBN 978-68-00000-02-0 – 99 с."
        self.assertEqual(self.reasons(text, "Базы данных", "2021", isbn="9786800000020", author=""), [])
        self.assertIn("ISBN отличается", self.reasons(text, "Базы данных", "2021", isbn="9786800000037"))
        other = self.reasons(text, "Почвоведение", "2021", isbn="9786800000020", author="Макетов Ж.З.")
        self.assertIn("ISBN совпал", other)
        self.assertEqual(parse.find_isbns("978-68-00000-02-1"), frozenset(), "неверная контрольная цифра")
        self.assertEqual(parse.find_isbns("0-306-40615-2"), {"9780306406157"})

    def test_notation_seen_in_real_lists(self):
        cases = {
            "без пробелов": ("Базы данных: учебник /А.Б.Примеров.-Алматы, 2021.-320 с.", "Базы данных"),
            "номер издания": ("Примеров А.Б. Базы данных. Изд. 2-е, испр. – Алматы, 2021", "Базы данных"),
            "год после тире": ("Примеров А.Б. Базы данных – Алматы – 2021", "Базы данных"),
            "английское издание": ("Примеров А.Б. Базы данных. 9th ed. Алматы: Эко, 2021", "Базы данных"),
            "том из трёх": ("Примеров А.Б. Базы данных. В 3 т. Т. 2. – Алматы, 2021", "Базы данных. Т. 2"),
            "название латиницей": ("Примеров А.Б. SQL. – Алматы, 2021", "SQL"),
        }
        for name, (record, title) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.reasons(record, title, "2021"), [])
        kazakh = "Примеров А.Б. Деректер қоры. 3-ші басылым. – Алматы, 2021. – 200 б."
        self.assertEqual(self.reasons(kazakh, "Деректер қоры", "2021", "қаз"), [])

    def test_year_inside_the_title_is_not_cut_off(self):
        text = "Примеров А.Б. История края, 1991 год. – Алматы, 2015. – 200 с."
        self.assertEqual(self.reasons(text, "История края, 1991 год", "2015"), [])
        self.assertNotEqual(self.reasons(text, "История края", "2015"), [])
        text = "Примеров А.Б. История края. – Алматы, 2015"
        self.assertNotEqual(self.reasons(text, "История края, 1991 год", "2015"), [])

    def test_collection_without_author(self):
        text = "Қазақ әдебиетінің тарихы. 10 томдық. 1-т. – Алматы, 2008. – 800 б."
        first, seventh = "Қазақ әдебиетінің тарихы. 10 томдық. 1-том", "Қазақ әдебиетінің тарихы. 10 томдық. 7-том"
        self.assertEqual(self.reasons(text, first, "2008", "қаз", author=""),
                         ["автор не указан ни в силлабусе, ни в фонде"])
        self.assertIn("отличается том или часть", self.reasons(text, seventh, "2008", "қаз", author=""))
        self.assertIsNotNone(self.reasons("Базы данных. Под общ. ред. А.Б. Примерова. М.: Эко, 2021",
                                          "Базы данных", "2021"))

    def test_language_of_the_book(self):
        text = "Примеров А.Б. Психология. – Алматы, 2020"
        self.assertEqual(self.reasons(text, "Психология", "2020", "рус."), [])
        self.assertIn("не видно", self.reasons(text, "Психология", "2020", "қазақ тілі")[0])
        self.assertIn("отличается", self.reasons(text + ". – 200 б.", "Психология", "2020")[0])
        self.assertIn("не указан", self.reasons(text, "Психология", "2020", "")[0])

    def test_doubt_has_a_reason(self):
        self.assertEqual(self.reasons("Примеров А.Б. Базы данных. – Алматы, 2019", "Базы данных", "2021"),
                         ["год: в силлабусе 2019, в фонде 2021"])
        self.assertEqual(self.reasons("Бух. учёт / А.Б. Примеров. – Алматы, 2021", "Бухгалтерский учёт", "2021"),
                         ["название отличается"])
        self.assertIsNone(self.reasons("Примеров А.Б. Почвоведение, 2021", "Базы данных", "2021"))

    def test_two_equal_editions_go_to_check(self):
        rows = [parse.catalogue_book(AUTHOR, "Психология", "2020", "", WORDS)] * 2
        shelf = rules.Shelf([rules.Edition(b, "", frozenset({language}), [language], "")
                             for b, language in zip(rows, ("русский", "казахский"))])
        entry = rules.Entry(rules.Unit("", "П", "", "казахский"), "основная", "т", "м",
                            book("Примеров А.Б. Психология. – Алматы, 2020"))
        rules.match(entry, shelf, Decimal(100), Decimal(80))
        self.assertEqual((entry.found, len(entry.doubts)), ([], 2))


class SyllabusTest(unittest.TestCase):
    def read(self, *lines, place="абзац"):
        return parse.read_syllabus([Block(t, f"{place} {n}") for n, t in enumerate(lines, start=1)], WORDS)

    def test_sections_and_labels(self):
        about, items, _ = self.read("Код дисциплины: DB1", "Дисциплина | Базы данных | Язык обучения | русский",
                                 "Преподаватель: Демонов Д.Д.", "7. Основная литература (печатная):", "1. Первая книга",
                                 "Дополнительная литература", "Вторая книга", "Политика дисциплины", "Не опаздывать")
        self.assertEqual(about, {"код": "DB1", "дисциплина": "Базы данных", "язык": "русский"})
        self.assertEqual([i[:2] for i in items], [("основная", "1. Первая книга"), ("дополнительная", "Вторая книга")])

    def test_lines_of_pdf_are_joined(self):
        _, items, _ = self.read("Негізгі әдебиет", "1. Примеров А.Б. Базы дан-", "ных. – Алматы, 2021.", "– 320 с.",
                             "2. Макетов Ж.З. Аудит. –", "Алматы, 2020.", place="с.")
        self.assertEqual([i[1] for i in items], ["1. Примеров А.Б. Базы данных. – Алматы, 2021. – 320 с.",
                                                 "2. Макетов Ж.З. Аудит. – Алматы, 2020."])

    def test_records_in_one_cell(self):
        text = "1. Условный Д.Е. SQL. Ч. 2. М.: Эко, 2020. 2. Макетов Ж.З. Аудит. – Алматы, 2020. 3. https://a.example"
        _, items, _ = self.read("Основная литература | " + text)
        self.assertEqual([i[1] for i in items], ["1. Условный Д.Е. SQL. Ч. 2. М.: Эко, 2020.",
                                                 "2. Макетов Ж.З. Аудит. – Алматы, 2020.", "3. https://a.example"])
        self.assertTrue(items[2][2].endswith("запись 3"))

    def test_table_with_separate_columns(self):
        _, items, _ = self.read("Основная литература", "Автор, название | Год",
                             "1 | Примеров А.Б. | Базы данных | 2021 | 12")
        self.assertEqual(len(items), 1)
        found = book(items[0][1])
        self.assertEqual((found.title, found.year, found.authors[0].surname), ("базы данных", 2021, "примеров"))

    def test_records_in_one_cell_without_numbers(self):
        text = "Примеров А.Б. Базы данных. – Алматы, 2021. – 320 с. Макетов Ж.З. Аудит. – Алматы, 2020. – 100 с."
        _, items, _ = self.read("Основная литература | " + text)
        self.assertEqual([book(i[1]).title for i in items], ["базы данных", "аудит"])
        single = "Примеров А.Б. Базы данных. – Алматы, 2021. – 320 с. ISBN 978-68-00000-02-0"
        self.assertEqual(len(self.read("Основная литература", single)[1]), 1)

    def test_paragraphs_of_word_cell_are_records(self):
        row = Block("", "таблица 1, строка 2", (
            "Литература", "Основная литература\nПримеров А.Б. Базы данных. – Алматы, 2021\nМакетов Ж.З. Аудит\n– Алматы, 2020\n"
            "Дополнительная литература\nУсловный Д.Е. SQL. – М.: Эко, 2020"))
        items = parse.read_syllabus([row], WORDS)[1]
        self.assertEqual([(kind, book(text).title, book(text).year) for kind, text, _ in items],
                         [(parse.MAIN, "базы данных", 2021), (parse.MAIN, "аудит", 2020), (parse.EXTRA, "sql", 2020)])

    def test_service_lines_are_not_books(self):
        _, items, skipped = self.read(
            "Обязательная литература:", "1. " + RECORD, "Рассмотрено на заседании кафедры, протокол № 1 от 28.08.2026",
            "Составитель: Демонов Д.Д.", "Ст. преподаватель Демонов Д.Д.", "demo@example.org")
        self.assertEqual([i[1] for i in items], ["1. " + RECORD])
        self.assertEqual(skipped, [(f"абзац {n}", parse.SERVICE) for n in (3, 4, 5, 6)])

    def test_electronic_resources_are_not_lost_silently(self):
        _, items, skipped = self.read("Основная литература", RECORD, "Интернет-ресурсы:", "1. Макетов Ж.З. Аудит, 2020",
                                      "2. https://learn.example", "Политика курса", "Не опаздывать")
        self.assertEqual((len(items), skipped), (1, [("абзац 4", parse.RESOURCES), ("абзац 5", parse.RESOURCES)]))


class RunTest(Case):
    def test_purchase_formula_and_border(self):
        for copies, buy in ((12, [18]), (29, [1]), (30, []), (45, [])):        # 60 × 0,5 = 30
            with self.subTest(copies):
                result = self.run_agent(references=LIST + LINE, fund=FUND + BOOK.replace(";12;", f";{copies};"),
                                        students=STUDENTS + "DB1;6B06199;русский;60\n")
                self.assertEqual([r[4] for r in self.rows(result, "Лист закупки")], buy)

    def test_norms_change_the_result(self):
        own = self.dir / "norms"
        own.mkdir()
        head = "Ключ;Правило;Значение;Источник\n"
        texts = dict(references=LIST + LINE, fund=FUND + BOOK, students=STUDENTS + "DB1;;русский;60\n")
        (own / "book_coverage.csv").write_text(head + "copies_main;Норма;0,25;Приказ ректора\n", encoding="utf-8")
        self.assertEqual(self.rows(self.run_agent(own_norms=own, **texts), "Лист закупки")[0][4], 3)     # 15 − 12
        (own / "book_coverage.csv").write_text(head + "min_titles;Изданий;2;Приказ ректора\n", encoding="utf-8")
        self.assertEqual(self.run_agent(own_norms=own, **texts).metrics[0].value, "0 из 1")
        (own / "book_coverage.csv").write_text(head + "max_age;Возраст;4;Приказ ректора\n", encoding="utf-8")
        self.assertTrue(any("Старше 4 лет" in f.title for f in self.run_agent(own_norms=own, **texts).findings))
        self.assertFalse(any("Старше" in f.title for f in self.run_agent(**texts).findings))

    def test_age_border(self):
        for year, old in ((2016, False), (2015, True)):                        # 2026 − 10 = 2016 ещё не старое
            result = self.run_agent(references=LIST + LINE.replace("2021", str(year)),
                                    fund=FUND + BOOK.replace("2021", str(year)))
            self.assertEqual(any("Старше 10 лет" in f.title for f in result.findings), old, year)

    def test_other_language_does_not_cover(self):
        result = self.run_agent(references=LIST + LINE.replace("русский", "казахский"), fund=FUND + BOOK,
                                students=STUDENTS + "DB1;6B06199;каз;40\n")
        self.assertEqual(result.metrics[0].value, "0 из 1")
        self.assertIn("не хватает основной литературы", result.findings[0].title)
        need = self.rows(result, "Лист закупки")[0]
        self.assertEqual(need[3:5], [0, 20], "русские экземпляры не уменьшают потребность")
        self.assertIn("на казахском языке", need[0])

    def test_ebs_dates(self):
        line = "Примеров А.Б.;Базы данных: учебник;2021;русский;{};https://ebs.example/1\n"
        for until, works in (("30.11.2026", False), ("01.12.2026", True), ("бессрочно", True), ("", False)):
            with self.subTest(until):
                result = self.run_agent(references=LIST + LINE, ebs=EBS + line.format(until),
                                        fund=FUND + BOOK.replace("Базы данных", "Почвоведение"))
                self.assertEqual(result.metrics[1].value, "1 из 1" if works else "0 из 1")
                self.assertNotEqual(any("Доступ к ЭБС не действует" in f.title for f in result.findings), works)

    def test_doubt_about_paper_stops_purchase_even_with_ebs(self):
        ebs = "Примеров А.Б.;Базы данных: учебник;2021;русский;бессрочно;https://ebs.example/1\n"
        result = self.run_agent(references=LIST + LINE, ebs=EBS + ebs, fund=FUND + BOOK.replace("2021", "2019"),
                                students=STUDENTS + "DB1;;русский;60\n")
        self.assertEqual((result.metrics[1].value, result.metrics[2].value), ("1 из 1", "1"))
        self.assertEqual(self.rows(result, "Лист закупки"), [])

    def test_confirmed_pair_is_not_asked_again(self):
        texts = dict(references=LIST + LINE.replace("2021", "2019"), fund=FUND + BOOK)
        first = self.run_agent(**texts)
        self.assertEqual((first.metrics[1].value, first.metrics[2].value), ("0 из 1", "1"))
        path = self.dir / "out" / "Пары на подтверждение.xlsx"
        sheet = openpyxl.load_workbook(path)
        sheet.active["D5"] = "да"
        answers = self.dir / "ответы.xlsx"
        sheet.save(answers)
        second = self.run_agent(**texts, confirmed=answers)
        self.assertEqual((second.metrics[1].value, second.metrics[2].value), ("1 из 1", "0"))
        third = self.run_agent(**texts)
        self.assertEqual(third.metrics[2].value, "0", "решение помнит сам агент")
        moved = self.run_agent(references=texts["references"], fund=FUND + BOOK.replace("А.Б.", "В.Г."))
        self.assertEqual(moved.metrics[1].value, "0 из 1", "под тем же номером теперь другая книга")
        self.assertTrue(any("решений не применено: 1" in n for n in moved.notes))

    def test_refused_pair_disappears(self):
        texts = dict(references=LIST + LINE.replace("2021", "2019"), fund=FUND + BOOK)
        record = RECORD.replace("2021", "2019")
        answer = f"Запись из силлабуса;ID фонда;Решение\n{record};F1;нет\nдругая;F1;возможно\n"
        result = self.run_agent(**texts, confirmed=answer)
        self.assertEqual(result.metrics[2].value, "0")
        self.assertIn("нужно «да» или «нет»", str(self.rows(result, "Не разобрано или не учтено")))

    def test_renewal_by_program(self):
        received = [(97, "01.09.2020", "6B1"), (3, "02.12.2025", "6B1"), (971, "01.09.2020", "6B2"),
                    (29, "01.12.2026", "6B2"), (97, "01.09.2020", "6B3"), (2, "", "6B3"), (1, "05.05.2026", "6B3")]
        rows = "".join(f"F{n};Макетов Ж.З.;Книга {n};2020;русский;{copies};{date};{program}\n"
                       for n, (copies, date, program) in enumerate(received))
        result = self.run_agent(references=LIST + LINE, fund=FUND + rows)
        got = {r[0]: (r[4], r[5]) for r in self.rows(result, "Обновление фонда по ОП")}
        self.assertEqual(got["6B1"], ("3,0", "норма выполнена"))                                 # 3 / 100
        self.assertEqual(got["6B2"], ("2,9", "ниже нормы"))                                      # 29 / 1000
        self.assertTrue(got["6B3"][1].startswith("рассчитать нельзя"))                           # от 1 % до 3 %
        later = self.run_agent(references=LIST + LINE, fund=FUND + rows, params={"since": "2025-12-03"})
        self.assertEqual(self.rows(later, "Обновление фонда по ОП")[0][5], "ниже нормы")

    def test_no_dates_no_renewal(self):
        fund = "ID;Автор;Название;Год;Язык\n" + "".join(
            f"{n};Примеров А.Б.;Базы данных: учебник;2021;рус\n" for n in (1, 2))
        result = self.run_agent(references=LIST + LINE, fund=fund, students=STUDENTS + "DB1;;рус;60\n")
        self.assertTrue(any("рассчитать нельзя" in f.title and "нет даты поступления" in f.evidence
                            for f in result.findings))
        self.assertEqual(self.rows(result, "Лист закупки")[0][3:5], [2, 28], "каждая строка — один экземпляр")
        self.assertTrue(any("не найдена колонка «Экземпляров»" in n for n in result.notes))

    def test_short_name_of_copies_column(self):
        for title in ("Кол-во экз.", "Количество экземпляров", "Дана саны"):
            fund = FUND.replace("Экземпляров", title) + BOOK.replace(";12;", ";12 экз.;")
            result = self.run_agent(references=LIST + LINE, fund=fund, students=STUDENTS + "DB1;;рус;60\n")
            self.assertEqual(self.rows(result, "Лист закупки")[0][3:6], [12, 18, "не проверен"], title)

    def test_one_book_in_two_courses(self):
        extra = LINE.replace("DB1;Базы данных", "IS2;Системы").replace("основная", "дополнительная")
        result = self.run_agent(references=LIST + LINE + extra, fund=FUND + BOOK,
                                students=STUDENTS + "DB1;;русский;60\nIS2;;русский;41\n")
        need = self.rows(result, "Лист закупки")
        self.assertEqual((len(need), need[0][2], need[0][4]), (1, 101, 29))       # 30 + 10,25 − 12 = 28,25 → 29
        self.assertIn("28,25, вверх до 29", need[0][6])

    def test_purchase_order(self):
        records = [("один", "основная"), ("два", "дополнительная"), ("три", "основная"), ("четыре", "основная")]
        lines = "".join(f"K{n};Курс {n};;русский;{kind};Макетов Ж.З. Книга {title}. – Алматы, 2020\n"
                        for n, (title, kind) in enumerate(records))
        students = "".join(f"K{n};;русский;{count}\n" for n, count in enumerate((20, 90, 50, 80)))
        ebs = "Макетов Ж.З.;Книга четыре;2020;русский;бессрочно;https://ebs.example/4\n"
        result = self.run_agent(references=LIST + lines, fund=FUND + BOOK, students=STUDENTS + students, ebs=EBS + ebs)
        order = [r[0].split("Книга ")[1].split(".")[0] for r in self.rows(result, "Лист закупки")]
        self.assertEqual(order, ["три", "один", "четыре", "два"])

    def test_dirty_files(self):
        fund = FUND + BOOK + BOOK + "F2;Макетов Ж.З.;Аудит;2020;русский;много;;\n;;;;;;;\nИтого;;;;;12;;\n"
        students = STUDENTS + "DB1;;русский;60\nDB1;;русский;шестьдесят\nВсего;;;60\n"
        result = self.run_agent(references=self.write("список.csv", LIST + ";;;;;без дисциплины\n" + LINE, "cp1251"),
                                fund=fund, students=students)
        self.assertEqual(self.rows(result, "Лист закупки")[0][3:5], [12, 18], "повтор строки не удваивает фонд")
        problems = str(self.rows(result, "Не разобрано или не учтено"))
        for part in ("fund.csv, строка 3", "полностью повторяет строку 2", "число экземпляров не указано",
                     "строку-итог", "шестьдесят", "нет дисциплины"):
            self.assertIn(part, problems)

    def test_same_book_in_two_halls_is_added(self):
        head = ["Инв. №", "Автор", "Заглавие", "Год изд.", "Язык", "Кол-во", "Зал"]
        row = ["F1", AUTHOR, "Базы данных: учебник", 2021, "рус", 12]
        fund = self.sheet("фонд.xlsx", head, [*row, "Абонемент"], [*row, "Читальный зал"], [*row, "Читальный зал"])
        result = self.run_agent(references=LIST + LINE, fund=fund, students=STUDENTS + "DB1;;русский;60\n")
        self.assertEqual(self.rows(result, "Лист закупки")[0][3:5], [24, 6])      # 60 × 0,5 − (12 + 12) = 6
        self.assertTrue(any("одинаковых строк 1" in n for n in result.notes))

    def test_groups_of_equal_size_are_added(self):
        students = "Код дисциплины;Группа;Язык обучения;Студентов\n" + "".join(
            f"DB1;ИС-{n};русский;{count}\n" for n, count in enumerate((25, 25, 10), start=1))
        result = self.run_agent(references=LIST + LINE, fund=FUND + BOOK, students=students)
        self.assertEqual(self.rows(result, "Лист закупки")[0][2:5], [60, 12, 18])

    def test_unknown_copies_are_not_bought(self):
        fund = FUND + BOOK.replace(";12;", ";;") + "F2;Макетов Ж.З.;Аудит;2020;русский;5;;\n"
        result = self.run_agent(references=LIST + LINE, fund=fund, students=STUDENTS + "DB1;;русский;60\n")
        self.assertEqual(self.rows(result, "Лист закупки"), [])
        self.assertEqual(self.rows(result, "Карта по дисциплинам")[0][6], rules.UNSURE)
        self.assertTrue(any("не указано число экземпляров, изданий: 1" in n for n in result.notes))

    def test_short_names_of_languages(self):
        fund = FUND + BOOK.replace(";русский;", ";RU;") + BOOK.replace("F1", "F2").replace(";русский;", ";KZ;")
        for language in ("р/о", "к/о", "KZ", "рус"):
            result = self.run_agent(references=LIST + LINE.replace("русский", language) + LINE.replace(
                "русский", language).replace("DB1", "DB2"), fund=fund.replace("F2;Примеров А.Б.", "F2;Макетов Ж.З."),
                students=STUDENTS + f"DB1;;{language};60\n")
            self.assertEqual(self.rows(result, "Карта по дисциплинам")[0][1],
                             "русский" if language[0] == "р" else "казахский")
        strange = self.run_agent(references=LIST + LINE.replace("русский", "ко"), fund=FUND + BOOK)
        self.assertTrue(any("Непонятный язык обучения: «ко»" in n for n in strange.notes))

    def test_bilingual_book_is_counted_once(self):
        fund = FUND + BOOK.replace(";русский;12;", ";казахский, русский;30;")
        students = STUDENTS + "DB1;;русский;60\nDB1;;казахский;40\n"
        result = self.run_agent(references=LIST + LINE + LINE.replace("русский", "казахский"), fund=fund,
                                students=students)
        self.assertEqual([r[2:5] for r in self.rows(result, "Лист закупки")], [[100, 30, 20]])  # 100 × 0,5 − 30

    def test_dates_in_any_form(self):
        # 46280 — 15.09.2026 числом Excel; с 02.12.2025 поступили 4 из 5
        dates = (dt.date(2026, 9, 15), 46280, "15.09.2026 г.", "2026-09-15T00:00:00", "01.09.2020")
        rows = [[f"F{n}", "Макетов Ж.З.", f"Книга {n}", 2020, "рус", 1, date, "6B1"] for n, date in enumerate(dates)]
        fund = self.sheet("фонд.xlsx", FUND.strip().split(";"), *rows)
        result = self.run_agent(references=LIST + LINE, fund=fund)
        self.assertEqual(self.rows(result, "Обновление фонда по ОП")[0][1:5], [5, 4, 0, "80,0"])

    def test_lost_letters_are_reported(self):
        fund = FUND + "F1;Примеров А.Б.;Деректер ?орын жобалау;2021;казахский;12;;\n"
        result = self.run_agent(references=LIST + LINE, fund=fund)
        self.assertTrue(any("знаки «?»: 1" in n for n in result.notes))
        self.assertIn("вместо букв", str(self.rows(result, "Не разобрано или не учтено")))

    def test_course_named_total_is_not_a_total(self):
        text = f"Дисциплина;Язык обучения;Библиографическая запись\nTotal Quality Management;русский;{RECORD}\n"
        result = self.run_agent(references=text, fund=FUND + BOOK)
        self.assertEqual(result.metrics[0].value, "1 из 1")

    def test_list_without_kind(self):
        text = f"Дисциплина;Язык обучения;Библиографическая запись\nБазы данных;русский;{RECORD}\n"
        result = self.run_agent(references=text, fund=FUND + BOOK)
        self.assertTrue(any("вид литературы не указан, строк 1" in n for n in result.notes))

    def test_merged_cells_and_kazakh_header(self):
        audit = "Макетов Ж.З. Аудит. – Алматы, 2020. – 100 с."
        references = self.sheet(
            "список.xlsx", ["Кафедра информатики"], [], ["№", "Пән коды", "Пән атауы", "Оқыту тілі", "Түрі", "Әдебиет"],
            [1, "DB1", "Базы данных", "орыс", "негізгі", RECORD], [2, None, None, None, None, audit],
            [3, "DB2", "Право", "орыс", "негізгі", audit.replace("Аудит", "Право")], [4, None, None, None, None, audit],
            [5, "DB3", "Логика", "орыс", "негізгі", None])
        students = self.sheet("контингент.xlsx", ["Код дисциплины", "Язык обучения", "Студентов"],
                              ["DB1", "рус", 60], [None, "каз", 25], ["DB2", "рус", 30])
        result = self.run_agent(references=references, fund=FUND + BOOK, students=students)
        self.assertEqual([r[::3] for r in self.rows(result, "Карта по дисциплинам")],
                         [["Базы данных", 2, rules.PART], ["Право", 2, rules.LACK], ["Логика", 0, rules.UNSURE]])
        need = {r[0]: r[2:5] for r in self.rows(result, "Лист закупки")}
        self.assertEqual(need[audit], [90, 0, 45], "одна книга в двух дисциплинах: (60 + 30) × 0,5")
        self.assertTrue(any("строк с пустой дисциплиной 2" in n for n in result.notes))

    def test_book_without_year_is_not_bought(self):
        lost = LINE.replace(RECORD, "Макетов Ж.З. Аудит")
        result = self.run_agent(references=LIST + lost, fund=FUND + BOOK, students=STUDENTS + "DB1;;русский;60\n")
        self.assertEqual(self.rows(result, "Лист закупки"), [])
        self.assertIn(rules.NO_YEAR, str(self.rows(result, "Не разобрано или не учтено")))

    def test_unusual_author_goes_to_check(self):
        record = "John R. Exampleton. Introduction to Hotels. – London: Demo, 2019. – 300 p."
        result = self.run_agent(references=LIST + LINE.replace(RECORD, record).replace("русский", "английский"),
                                fund=FUND + "F1;Exampleton J.;Introduction to Hotels;2019;английский;5;;\n",
                                students=STUDENTS + "DB1;;английский;60\n")
        self.assertEqual((result.metrics[2].value, self.rows(result, "Лист закупки")), ("1", []))

    def test_teacher_does_not_get_into_result(self):
        for name in ("Силлабус Демонов Д.Д.", "Силлабус_Д.Д._Демонов", "Демонов Демон Демонович"):
            path = self.write(name + ".txt", "Дисциплина: Базы данных\nПреподаватель: Демонов Д.Д.\n"
                              f"Язык обучения: русский\nОсновная литература\n1. {RECORD}\n2. Конспект\n"
                              "Составитель: Демонов Д.Д., +7 700 000 00 00\n")
            result = self.run_agent(syllabi=path, fund=FUND + BOOK)
            text = str(result) + "".join(str(c.value) for f in result.files if f.suffix == ".xlsx"
                                         for ws in openpyxl.load_workbook(f) for row in ws for c in row)
            self.assertNotIn("Демонов", text)
            self.assertNotIn("700 000", text)
            self.assertIn("силлабус «Базы данных», строка 6", text)

    def test_syllabus_without_books_stays_on_the_card(self):
        empty = self.write("этика.txt", "Дисциплина: Этика\nЯзык обучения: русский\nЦель курса\n")
        result = self.run_agent(syllabi=empty, references=LIST + LINE, fund=FUND + BOOK)
        self.assertEqual([r[0] for r in self.rows(result, "Карта по дисциплинам")], ["Этика", "Базы данных"])
        self.assertEqual(result.metrics[0].value, "1 из 2")

    def test_label_of_a_bar_fits_the_slide(self):
        name = "Теория и методика воспитательной работы в организациях среднего образования"
        chart = self.run_agent(references=LIST + LINE.replace("Базы данных;", name + ";"), fund=FUND + BOOK).charts[0]
        self.assertLessEqual(len(chart.bars[0].label), 45)
        self.assertRegex(chart.bars[0].label, "^Теория и методика .*…, русский$")

    def test_unread_records_have_a_place(self):
        path = self.write("силлабус.txt", "Дисциплина: Право\nЯзык обучения: русский\nОсновная литература\n"
                                          "1. Конспект\n2. Макетов Ж.З. Статья // Вестник. 2020. № 3\n")
        result = self.run_agent(syllabi=path, fund=FUND + BOOK)
        self.assertEqual([r[0] for r in self.rows(result, "Не разобрано или не учтено")],
                         ["силлабус.txt, строка 4", "силлабус.txt, строка 5"])

    def test_syllabus_without_language(self):
        path = self.write("силлабус.txt", f"Дисциплина: Базы данных\nОсновная литература\n1. {RECORD}\n")
        result = self.run_agent(syllabi=path, fund=FUND + BOOK)
        self.assertIn("не указан язык обучения", str(self.rows(result, "Не разобрано или не учтено")))
        self.assertEqual(result.metrics[1].value, "0 из 1")

    def test_missing_students_are_named(self):
        result = self.run_agent(references=LIST + LINE, fund=FUND + BOOK, students=STUDENTS + "XX9;;русский;60\n")
        self.assertTrue(any("Не найдено число студентов" in n and "Базы данных (русский)" in n for n in result.notes))

    def test_optional_files_are_mentioned(self):
        notes = " ".join(self.run_agent(references=LIST + LINE, fund=FUND + BOOK).notes)
        self.assertIn("Файла ЭБС нет", notes)
        self.assertIn("Данных о контингенте нет", notes)

    def test_input_errors(self):
        cases = {"Нужны силлабусы": dict(fund=FUND + BOOK), "пустой": dict(references="", fund=FUND + BOOK),
                 "Автор": dict(references=LIST + LINE, fund="ID;Название\n1;Книга\n"),
                 "неизвестное значение": dict(references=LIST + LINE, fund=FUND + BOOK,
                                              words="Значение;Фраза\nглава;Литература\n"),
                 "ни одной записи": dict(syllabi=self.write("с.txt", "Программа курса"), fund=FUND + BOOK)}
        for message, texts in cases.items():
            with self.subTest(message), self.assertRaisesRegex(InputError, message):
                self.run_agent(**texts)

    def test_own_words_replace_built_in(self):
        path = self.write("с.txt", f"Предмет: Базы данных\nЯзык: русский\nКниги\n1. {RECORD}\n")
        words = "Значение;Фраза\nдисциплина;Предмет\nязык;Язык\nосновная;Книги\nгород;Алматы\n"
        self.assertEqual(self.run_agent(syllabi=path, fund=FUND + BOOK, words=words).metrics[0].value, "1 из 1")

    def test_broken_memory_is_reported(self):
        (self.state / "pairs.json").write_text("{", encoding="utf-8")
        self.assertIn("повреждена", self.run_agent(references=LIST + LINE, fund=FUND + BOOK).notes[0])


class AITest(Case):
    LOST = "Конспект о базах данных, автор Примеров"
    TEXTS = dict(references=LIST + LINE.replace(RECORD, LOST),
                 fund=FUND + BOOK.replace("Базы данных", "Конспект по базам данных")
                 + "F2;Макетов Ж.З.;Аудит;2020;русский;5;;\n")

    def ask(self, *pairs, **extra):
        ai = AI(mode="local", external=False)
        with mock.patch.object(AI, "_local", return_value=json.dumps({"pairs": list(pairs)})) as call:
            result = self.run_agent(ai=ai, **{**self.TEXTS, **extra})
        return result, call

    def test_good_answer_goes_only_to_check(self):
        result, call = self.ask({"record": 1, "id": "F1", "quote": "Конспект о базах"})
        self.assertEqual((result.metrics[1].value, result.metrics[2].value), ("0 из 1", "1"))
        self.assertIn("предложил ИИ", self.rows(result, "Пары на подтверждение")[0][3])
        self.assertNotIn("Примеров", call.call_args.args[1], "фамилии заменены метками")

    def test_answer_against_data_is_dropped(self):
        for pair in ({"record": 1, "id": "F99", "quote": "Конспект"}, {"record": 1, "id": "F2", "quote": "Конспект"},
                     {"record": 7, "id": "F1", "quote": "Конспект"}, {"record": 1, "id": "F1", "quote": "Аудит"},
                     {"record": "1", "id": "F1"}):
            with self.subTest(pair):
                self.assertEqual(self.ask(pair)[0].metrics[2].value, "0")

    def test_refused_pair_is_not_offered_by_ai(self):
        answer = f"Запись из силлабуса;ID фонда;Решение\n{self.LOST};F1;нет\n"
        result, _ = self.ask({"record": 1, "id": "F1", "quote": "Конспект о базах"}, confirmed=answer)
        self.assertEqual(result.metrics[2].value, "0")

    def test_model_is_silent(self):
        with mock.patch.object(AI, "ask_json", return_value=None):
            result = self.run_agent(ai=AI(mode="local"), **self.TEXTS)
        self.assertEqual(result.metrics[1].value, "0 из 1")


if __name__ == "__main__":
    unittest.main()
