"""Тесты перезачёта кредитов. Эталонные числа посчитаны вручную, расчёт записан рядом."""

import datetime as dt
import json
import unittest
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import openpyxl

from agents.credit_transfer import agent as module
from agents.credit_transfer import demo, personal, rules
from kuam_core.ai import AI
from kuam_core.contract import Context, InputError
from kuam_core.docs import read_text
from kuam_core.norms import Norms
from kuam_core.runner import check_params, temp_runner

FOLDER = Path(module.__file__).parent
HEAD = "Номер заявления;Основание;Семестр;Код;Дисциплина;Кредиты;Оценка\n"
PLAN = """Код;Дисциплина;Название на казахском;Кредиты;Цикл;Компонент;Семестр
H1;История Казахстана;Қазақстан тарихы;5;ООД;ОК;1
M1;Математика 1;;5;БД;ВК;1
L1;Иностранный язык;Шетел тілі;5;ООД;ОК;1
L2;Иностранный язык;Шетел тілі;5;ООД;ОК;2
M2;Математика 2;;5;БД;ВК;2
E1;Веб-технологии / Компьютерная графика;;5;БД;КВ;2
P1;Философия;Философия;5;ООД;ОК;3
"""
PAIRS = "Дисциплина в транскрипте;Откуда;Дисциплина плана;Решение;Протокол\n"
LETTERS = rules.letters_of("A, A-, B+, B, B-, C+, C, C-, D+, D")


def grade(*texts, small=False):
    return rules.read_grade(list(texts), small, Decimal(50), LETTERS)


def line(name, credits=5, mark="B", semester=1, code="", case="7", base="перевод"):
    return f"{case};{base};{semester};{code};{name};{credits};{mark}\n"


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def write(self, name, text, encoding="utf-8"):
        path = self.dir / name
        path.write_bytes(text.encode(encoding))
        return path

    def run_agent(self, transcript, plan=PLAN, pairs=None, own_norms=None, **params):
        files = {"transcript": transcript if isinstance(transcript, list) else [transcript], "curriculum": [plan]}
        files |= {"equivalents": [pairs]} if pairs else {}
        files = {k: [v if isinstance(v, Path) else self.write(f"{k}{i}.csv", v) for i, v in enumerate(group)]
                 for k, group in files.items()}
        self.out = self.dir / "out"
        self.out.mkdir(exist_ok=True)
        ctx = Context(self.out, dt.date(2027, 8, 18), AI(mode="off"), norms=Norms.load(FOLDER, own_norms))
        result = module.AGENT.run(files, check_params(module.AGENT.manifest.params, params), ctx)
        result.check()
        return result

    def numbers(self, *args, **kw):
        """Засчитать, решает комиссия, досдать."""
        return [m.value for m in self.run_agent(*args, **kw).metrics[1:]]


class Demo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runner = temp_runner({"credit_transfer": module.AGENT})
        run_id = cls.runner.demo("credit_transfer", "тест")
        cls.record, cls.result = cls.runner.store.run(run_id), cls.runner.result(run_id)
        cls.out = cls.runner.run_dir(run_id) / "out"

    @classmethod
    def tearDownClass(cls):
        cls.runner.close()

    def test_numbers_match_a_separate_count(self):
        """Пересчитано отдельным скриптом, где пары расставлены вручную: 98+50+10+65, 10+3+29+0, 12+7+29+0."""
        self.assertEqual(self.record["status"], "done")
        self.assertEqual([m["value"] for m in self.result["metrics"]], ["4", "223", "42", "48"])
        self.assertIn("82", self.result["metrics"][3]["note"])                # 48 + 34 спорных кредита прошлых семестров
        totals = self.result["tables"][0]["rows"]
        self.assertEqual([row[3:7] for row in totals],
                         [[120, 98, 10, 12], [60, 50, 3, 7], [60, 10, 21, 29], [60, 60, 0, 0]])

    def test_seeded_problems_are_found_and_clean_application_is_quiet(self):
        titles = " | ".join(f["title"] for f in self.result["findings"])
        for part in ("2027-034: проверить, завершён ли первый", "«Теория вероятностей и статистика» и",
                     "«Компьютерные сети» — кредитов меньше", "оценка ниже проходной — 2", "дисциплина плана уже закрыта",
                     "«Основы информационных систем» и «Введение", "комиссия раньше отказала", "нет в учебном плане"):
            self.assertIn(part, titles)
        self.assertNotIn("2027-038", titles)
        self.assertEqual(self.result["findings"][0]["severity"], "high")

    def test_every_credit_is_counted_once(self):
        bars = self.result["charts"][1]["bars"]
        self.assertEqual(sum(b["value"] for b in bars), sum(c[3] for a in demo.APPLICATIONS for c in a[4]))      # 297

    def test_files_open_and_protocol_keeps_questions_open(self):
        text = read_text(self.out / "Проект протокола комиссии.docx")
        for part in ("ПРОЕКТ ПРОТОКОЛА", "Заявление № 2027-038", "Решение комиссии", "академическую разницу 12", "п. 31"):
            self.assertIn(part, text)
        book = openpyxl.load_workbook(self.out / "Карта соответствий.xlsx")
        self.assertEqual(book.sheetnames, ["Итог по заявлениям", "Транскрипт", "План", "Академическая разница"])
        self.assertEqual(book["Транскрипт"].max_row, 5 + 74)

    def test_letters_are_ready_for_every_applicant(self):
        drafts = self.result["drafts"]
        self.assertEqual([d["kind"] for d in drafts], ["task"] + ["message"] * 4)
        self.assertIn("Академической разницы нет.", drafts[4]["body"])
        self.assertNotIn("силлабус", drafts[4]["body"])


class Matching(Case):
    def test_same_name_is_credited_and_similar_is_only_proposed(self):
        # план до 3-го семестра 30: засчитать 5, спорно 5, досдать 20
        self.assertEqual(self.numbers(HEAD + line("История Казахстана") + line("Высшая математика 2", semester=2)),
                         ["5", "5", "20"])

    def test_other_language_roman_numbers_and_latin_letters_are_the_same_name(self):
        text = HEAD + line("Қазақстан тарихы") + line("математика I") + line("Филоcофия", semester=2)      # латинская c
        self.assertEqual(self.numbers(text), ["15", "0", "20"])

    def test_different_numbers_and_prefixes_are_different_disciplines(self):
        self.assertEqual(rules.similarity("Математика 1", "Математика 2")[0], 0)
        self.assertEqual(rules.similarity("Микроэкономика", "Макроэкономика")[0], 0)
        self.assertLess(rules.similarity("Менеджмент", "Финансовый менеджмент")[0], 0.7)
        self.assertGreater(rules.similarity("Основы программирования", "Программирование")[0], 0.7)

    def test_same_code_with_another_name_goes_to_the_board(self):
        result = self.run_agent(HEAD + line("Логика", code="Н1"))                                  # русская «Н» в коде
        self.assertEqual(result.metrics[2].value, "5")
        self.assertIn("Код совпал", " ".join(f.detail for f in result.findings))

    def test_elective_is_closed_by_any_of_its_options(self):
        self.assertEqual(self.numbers(HEAD + line("Компьютерная графика") + line("Веб-технологии")), ["5", "0", "25"])

    def test_two_parts_close_two_plan_rows_and_a_repeat_does_not(self):
        parts = line("Иностранный язык", semester=1) + line("Иностранный язык", semester=2)
        self.assertEqual(self.numbers(HEAD + parts), ["10", "0", "20"])
        self.assertEqual(self.numbers(HEAD + parts + line("Иностранный язык", semester=3)), ["10", "0", "20"])
        self.assertEqual(self.numbers(HEAD + line("Философия") * 2), ["5", "0", "30"])
        self.assertEqual(self.numbers([HEAD + parts, HEAD + parts]), ["10", "0", "20"])            # файл загружен дважды

    def test_repeated_name_without_semester_is_a_question(self):
        """Повтор это или вторая часть, по файлу не понять: 5 засчитать, 5 спорно, 20 досдать."""
        self.assertEqual(self.numbers(HEAD + line("Иностранный язык", semester="") * 2), ["5", "5", "20"])

    def test_one_large_discipline_closes_both_parts(self):
        self.assertEqual(self.numbers(HEAD + line("Шетел тілі", credits=12)), ["10", "0", "20"])

    def test_shortage_is_shown_and_enters_the_difference(self):
        result = self.run_agent(HEAD + line("История Казахстана", credits=3))
        self.assertEqual([m.value for m in result.metrics[1:]], ["3", "0", "27"])
        self.assertTrue(any("меньше, чем в плане, на 2" in f.title for f in result.findings))

    def test_low_grade_is_not_credited_until_passed(self):
        self.assertEqual(self.numbers(HEAD + line("История Казахстана", mark="FX")), ["0", "0", "30"])
        passed = HEAD + line("История Казахстана", mark="F") + line("История Казахстана", mark="C", semester=2)
        result = self.run_agent(passed)
        self.assertEqual(result.metrics[1].value, "5")
        self.assertFalse([f for f in result.findings if "ниже проходной" in f.title or f.severity == "high"])

    def test_target_semester_from_file_wins(self):
        text = "Дисциплина;Кредиты;Оценка;Зачислить на семестр\nФилософия;5;A;2\n"
        self.assertEqual(self.numbers(text, semester="5"), ["5", "0", "15"])                       # план 1-го семестра 15


class Board(Case):
    def test_approved_pair_is_credited_and_refused_is_not_proposed(self):
        text = HEAD + line("Прикладная математика 1") + line("Высшая математика 1", semester=2)
        pairs = (PAIRS + "Прикладная математика 1;;Математика 1;засчитывать;№ 3\n"
                 "Высшая математика 1;;Математика 1;не засчитывать;№ 3\n")
        self.assertEqual(self.numbers(text, pairs=pairs), ["5", "0", "25"])

    def test_pair_from_another_place_or_without_decision_stays_a_question(self):
        text = "Номер заявления;Откуда;Дисциплина;Кредиты;Оценка\n1;Вуз Б;Прикладная статистика;5;A\n"
        self.assertEqual(self.numbers(text, pairs=PAIRS + "Прикладная статистика;Вуз А;Математика 1;засчитывать;№ 3\n"),
                         ["0", "5", "25"])
        self.assertEqual(self.numbers(text, pairs=PAIRS + "Прикладная статистика;;Математика 1;;\n"), ["0", "0", "30"])

    def test_college_needs_an_approved_pair(self):
        text = HEAD + line("История Казахстана", mark="4", base="после колледжа")
        self.assertEqual(self.numbers(text), ["0", "5", "25"])
        norms = self.dir / "norms"
        norms.mkdir()
        (norms / "credit_transfer.csv").write_text(
            "Ключ;Правило;Значение;Источник\ncollege;Колледж;засчитывать;Правило вуза\n", encoding="utf-8")
        self.assertEqual(self.numbers(text, own_norms=norms), ["5", "0", "25"])

    def test_questions_file_becomes_memory(self):
        text = HEAD + line("Высшая математика 2") + line("История Казахстана", base="колледж", case="8")
        self.assertEqual(self.numbers(text), ["0", "10", "50"])
        path = self.out / "Вопросы комиссии.xlsx"
        book = openpyxl.load_workbook(path)
        sheet = book.active
        head = next(r for r in range(1, 9) if sheet.cell(r, 1).value == "Дисциплина в транскрипте")
        self.assertEqual(self.numbers(text, pairs=path), ["0", "10", "50"])                        # решений ещё нет
        for r in (head + 1, head + 2):
            sheet.cell(r, 5).value = "засчитывать"
        book.save(self.dir / "решения.xlsx")
        self.assertEqual(self.numbers(text, pairs=self.dir / "решения.xlsx"), ["10", "0", "50"])


class Reading(Case):
    def test_grades(self):
        good = [("В+",), ("А-", "91"), ("D",), ("50",), ("85/100",), ("4 (хорошо)",), ("Зачёт",), ("жақсы",)]
        low = [("FХ",), ("F", "22"), ("49,99",), ("0",), ("неуд.",), ("не зачтено",), ("қанағаттанарлықсыз",)]
        doubt = [("I",), ("н/я",), ("B+ (45)",), ("2",), ("3",), ("101",), ("",)]
        for group, state in ((good, rules.PASS), (low, rules.FAIL), (doubt, rules.UNCLEAR)):
            for texts in group:
                self.assertEqual(grade(*texts), state, texts)
        self.assertEqual(grade("3", small=True), rules.PASS)                  # в заявлении нет чисел больше 5
        self.assertEqual(grade("2", small=True), rules.UNCLEAR)               # «неуд» или GPA 2,0

    def test_semesters(self):
        for value, expected in ((1.0, [1]), ("III", [3]), ("1-2", [1, 2]), ("1, 2", [1, 2]), (1.2, [1, 2]),
                                ("2 семестр", [2]), ("осень 2025", []), (None, [])):
            self.assertEqual(rules.semesters(value), expected, value)

    def test_unreadable_rows_are_listed(self):
        text = (HEAD + line("История Казахстана") + line("Философия", case="8") +
                ";;1;;Математика 1;5;A\n8;;1;;;5;A\n8;;1;;Логика;;\n")
        found = [f for f in self.run_agent(text).findings if "не разобраны" in f.title]
        self.assertIn("строки 4–6", found[0].source)

    def test_missing_credits_are_a_question_and_plan_gaps_are_shown(self):
        plan = PLAN + "X;Экология;;3;БД;ВК;\nY;Логика;;;БД;ВК;2\n"
        result = self.run_agent(HEAD + line("История Казахстана", credits="нет"), plan)
        self.assertEqual([m.value for m in result.metrics[1:]], ["0", "5", "25"])
        self.assertTrue(any("учебного плана" in f.title and "Экология" in f.evidence and "Логика" in f.evidence
                            for f in result.findings))

    def test_merged_cells_headings_and_long_disciplines(self):
        book = openpyxl.Workbook()
        sheet = book.active
        for row in (["УЧЕБНЫЙ ПЛАН"], ["Семестр", "Дисциплина", "Кредиты"], [1, "История Казахстана", 5],
                    [None, "Физика", 5], ["1, 2", "Иностранный язык", 10], ["", "Итого", 20]):
            sheet.append(row)
        sheet.merge_cells("A3:A4")
        book.save(self.dir / "план.xlsx")
        text = "Дисциплина;Кредиты;Оценка\n1 семестр;;\nФизика;5;80\n2 семестр;;\nИностранный язык;5;85\n"
        result = self.run_agent(text, self.dir / "план.xlsx", semester="2")
        self.assertEqual([m.value for m in result.metrics[1:]], ["10", "0", "5"])         # план 15: история осталась
        self.assertTrue(any("разделены поровну" in n for n in result.notes))

    def test_kazakh_headers_in_old_encoding(self):
        text = self.write("т.csv", "Өтініш нөмірі;Семестрі;Пән;Кредиттер;Баға\n7;1;Қазақстан тарихы;5;В+\n", "kz1048")
        self.assertEqual(self.numbers(text), ["5", "0", "25"])

    def test_bad_files_are_explained(self):
        for text, part in (("", "пустой"), ("Дисциплина;Кредиты;Оценка\n", "нет строк"),
                           ("Дисциплина;Кредиты\nЛогика;5\n", "Оценка"),
                           ("ФИО;Дисциплина;Кредиты;Оценка\nОбразцов И.И.;Логика;5;A\n", "ФИО"),
                           ("Дисциплина;Кредиты;Оценка\nИтого;5;\n", "только итоги")):
            with self.assertRaises(InputError) as caught:
                self.run_agent(text)
            self.assertIn(part, str(caught.exception))

    def test_first_period_question_only_after_a_real_fail(self):
        high = [f for f in self.run_agent(HEAD + line("Логика", mark="F")).findings if f.severity == "high"]
        self.assertIn("п. 31", high[0].source)
        self.assertFalse([f for f in self.run_agent(HEAD + line("Логика", mark="F", semester=2)).findings
                          if f.severity == "high"])


class RealFiles(Case):
    """Обычные выгрузки: нумерация семестров по годам, заголовки, подписи, две графы кредитов."""

    def book(self, name, rows):
        book = openpyxl.Workbook()
        for row in rows:
            book.active.append(row)
        book.save(self.dir / name)
        return self.dir / name

    def test_semesters_that_start_again_every_year(self):
        """До 3-го семестра в плане 15 кредитов, а не 20: первый семестр второго курса — третий."""
        text = HEAD + line("История Казахстана") + line("Математика 2", semester=2)
        by_column = "Курс;Семестр;Дисциплина;Кредиты\n1;1;История Казахстана;5\n1;2;Математика 2;5\n1;2;Физика;5\n" \
                    "2;1;Философия;5\n"
        in_cell = "Дисциплина;Кредиты;Семестр\nИстория Казахстана;5;1 курс, 1 семестр\nМатематика 2;5;1 курс, 2 семестр\n" \
                  "Физика;5;1 курс, 2 семестр\nФилософия;5;2 курс, 1 семестр\n"
        through = "Курс;Семестр;Дисциплина;Кредиты\n1;1;История Казахстана;5\n1;2;Математика 2;5\n1;2;Физика;5\n" \
                  "2;3;Философия;5\n"
        for plan in (by_column, in_cell, through):
            self.assertEqual(self.numbers(text, plan), ["10", "0", "5"])

    def test_same_semester_number_in_another_year_is_not_a_repeat(self):
        plan = "Дисциплина;Кредиты;Семестр\nФизкультура;2;1\nФизкультура;2;3\n"
        text = "Учебный год;Семестр;Дисциплина;Кредиты;Оценка\n2025-2026;1;Физкультура;2;A\n" \
               "2026-2027;1;Физкультура;2;A\n2026-2027;1;Логика;5;F\n"
        result = self.run_agent(text, plan, semester="5")
        self.assertEqual([m.value for m in result.metrics[1:]], ["4", "0", "0"])
        self.assertFalse([f for f in result.findings if f.severity == "high" or "повтор" in f.title])

    def test_period_headings_belong_to_the_rows_below(self):
        plan = "Дисциплина;Кредиты;Семестр\nФизкультура;2;1\nФизкультура;2;3\nФилософия;5;3\n"
        text = "Дисциплина;Кредиты;Оценка\n2025-2026 учебный год;;\n1 семестр;2;\nФизкультура;2;A\n" \
               "2026-2027 учебный год;;\n1 семестр;7;\nФизкультура;2;A\nФилософия;5;B\nИтого;9;\n"
        self.assertEqual(self.numbers(text, plan, semester="5"), ["9", "0", "0"])

    def test_cycle_sums_and_signatures_are_not_disciplines(self):
        plan = self.book("план.xlsx", [
            ["УТВЕРЖДАЮ", "Проректор Образцов И.И."], ["Код", "Дисциплина", "Кредиты", "Семестр"],
            ["", "Цикл общеобразовательных дисциплин", 56, ""], ["", "1 семестр", 5, ""], ["H1", "История Казахстана", 5, 1],
            ["", "Компонент по выбору", 60, ""], ["", "Компонент по выбору 1", 5, 2], ["", "Итоговая аттестация", 12, 8],
            ["", "Всего кредитов", 240, ""], ["", "Декан _________ Примеров А.А.", "", ""]])
        result = self.run_agent(HEAD + line("История Казахстана"), plan)
        self.assertEqual([m.value for m in result.metrics[1:]], ["5", "0", "5"])        # осталось место «по выбору 1»
        self.assertFalse([f for f in result.findings if "Строки" in f.title])
        rows = openpyxl.load_workbook(self.out / "Карта соответствий.xlsx")["План"].iter_rows(values_only=True)
        self.assertIn("Итоговая аттестация", [r[3] for r in rows])
        self.assertTrue(any("строки 3–4, 6, 9–10" in n for n in result.notes))

    def test_ects_column_wins_over_old_credits(self):
        result = self.run_agent("Дисциплина;Кредиты;ECTS;Оценка\nИстория Казахстана;3;5;A\n")
        self.assertEqual(result.metrics[1].value, "5")
        self.assertTrue(any("взяты ECTS" in n for n in result.notes))
        self.assertEqual(self.numbers("Дисциплина;ECTS;Оценка\nИстория Казахстана;5 кр.;A\n"), ["5", "0", "25"])

    def test_grade_with_scale(self):
        for text in ("95/4.0", "90/4,0", "95/100", "A/95/4.0", "Үздік", "отл."):
            self.assertEqual(grade(text), rules.PASS, text)
        self.assertEqual(grade("30/4.0"), rules.FAIL)

    def test_case_numbers(self):
        """Номер один раз над группой строк, «№» в самой графе, порядковый номер вместо номера заявления."""
        head = "Номер заявления;Дисциплина;Кредиты;Оценка\n"
        text = head + "№ 1.1;История Казахстана;5;A\n;Математика 1;5;A\n;Философия;5;A\n№ 1.10;История Казахстана;5;A\n" \
                      ";Математика 1;5;A\n;Философия;5;A\n"
        result = self.run_agent(text)
        self.assertEqual([row[0] for row in result.tables[0].rows], ["1.1", "1.10"])
        self.assertEqual(result.metrics[1].value, "30")
        self.assertFalse(any("№ №" in f.title for f in result.findings))
        self.assertTrue(any("из строки выше" in n for n in result.notes))
        with self.assertRaises(InputError) as caught:
            self.run_agent("ID;Дисциплина;Кредиты;Оценка\n1;Логика;5;A\n2;Физика;5;A\n3;Химия;5;A\n4;Право;5;A\n")
        self.assertIn("порядковый номер", str(caught.exception))

    def test_other_sheets_and_separate_electives_are_mentioned(self):
        path = self.book("два листа.xlsx", [["Дисциплина", "Кредиты", "Оценка"], ["История Казахстана", 5, "A"]])
        book = openpyxl.load_workbook(path)
        book.create_sheet("Студент 2").append(["Дисциплина"])
        book.save(path)
        plan = "Дисциплина;Кредиты;Семестр;Компонент\nИстория Казахстана;5;1;ОК\nРиторика;5;2;КВ\nЛогика;5;2;КВ\n"
        notes = " ".join(self.run_agent(path, plan).notes)
        self.assertIn("Не прочитаны: Студент 2", notes)
        self.assertIn("строки 3–4. Каждая посчитана обязательной", notes)

    def test_difference_depends_on_the_board_only_for_past_semesters(self):
        """Спорная пара прошлого семестра меняет разницу, спорная пара будущего — нет."""
        plan = "Дисциплина;Кредиты;Семестр\nМатематика;5;1\nФинансы;5;5\n"
        past = self.run_agent(HEAD + line("Высшая математика"), plan)
        self.assertIn("если комиссия согласится", past.summary)
        self.assertIn("не больше чем на 5", past.drafts[1].body)
        self.assertIn("разница составит до 5\u00a0кредитов", read_text(self.out / "Проект протокола комиссии.docx"))
        later = self.run_agent(HEAD + line("Математика") + line("Основы финансов"), plan)
        self.assertEqual([m.value for m in later.metrics[1:]], ["5", "5", "0"])
        self.assertTrue(later.summary.endswith("Академической разницы нет."))
        self.assertIn("Академической разницы нет.", later.drafts[1].body)


DISCIPLINES = """История Казахстана|Философия Нового Времени|Иностранный язык|Казахский (русский) язык|Физическая культура
Информационно-коммуникационные технологии|Социология|Политология|Культурология|Детская психология|Линейная алгебра
Дифференциальные уравнения|Теория вероятностей и математическая статистика|Сопротивление материалов|Детали машин
Теория механизмов и машин|Бухгалтерский учёт|Основы финансов|Гражданский процесс|Трудовое право|Деловой русский язык
Право Европейского Союза|История Великой Отечественной войны|Органическая химия|Анализ алгоритмов|Базы данных
Технология продуктов питания|Разведение животных|Цифровой маркетинг|Правовой режим земель|Организация перевозок
Рынок ценных бумаг|Латинский язык|Творчество Сакена Сейфуллина|Методика преподавания иностранных языков
Мировая экономика
Программирование на языке C++|Химические формулы|Итоговая аттестация|Управление рисками|Қазақстан тарихы|Шетел тілі
Ұлы Дала тарихы|Дене шынықтыру|Абай Құнанбаев мұрасы|Мұхтар Әуезов шығармашылығы|Ақпараттық қауіпсіздік|Құқық негіздері
Мал азығын дайындау|Экономика және кәсіпкерлік негіздері|Бухгалтерлік есеп|Рухани жаңғыру|Machine Learning|Data Mining
World Economy|Academic Writing|Modern History Of Kazakhstan|Business English|Game Theory|Supply Chain"""
DISCIPLINES = [name for text in DISCIPLINES.splitlines() for name in text.split("|")]


class PersonalData(Case):
    """Агент обещает не принимать файл с ФИО и ИИН. Все имена вымышлены."""

    def refusal(self, *args, **kw):
        with self.assertRaises(InputError) as caught:
            self.run_agent(*args, **kw)
        text = str(caught.exception)
        for part in ("Образцов", "Примеров", "Нурлан", "Айгерим", "Kim", "Olga", "Үлгібаев", "0512500123", "123-45",
                     "12345"):
            self.assertNotIn(part, text)
        return text

    def everything(self, result):
        """Всё, что увидит человек: страница, протокол, карта, вопросы комиссии."""
        texts = [json.dumps({**asdict(result), "files": []}, ensure_ascii=False, default=str)]
        for path in result.files:
            if path.suffix == ".docx":
                texts.append(read_text(path))
            else:
                book = openpyxl.load_workbook(path)
                texts += [str(row) for sheet in book for row in sheet.iter_rows(values_only=True)]
        return " ".join(texts)

    def book(self, rows, name="т.xlsx", sheet="Лист1"):
        book = openpyxl.Workbook()
        book.active.title = sheet
        for row in rows:
            book.active.append(row)
        book.save(self.dir / name)
        return self.dir / name

    def test_person_in_the_case_number_is_refused(self):
        for value in (40512500123, 1205500123, "040512 500123", "Образцов Нурлан", "Образцов Нурлан Ерланович, ПО-24-1",
                      "Образцов Нурлан 5", "нурлан 5", "Kim Olga 5", "Ким 5", "КИМ 5", "КИМ А.Б., 12", "ЕМ А.Б., 12",
                      "+7 701 123-45-67", 7011234567, "12.05.2004", "заявление", "Заявление Образцова № 5"):
            with self.subTest(value):
                text = self.refusal(self.book([["Номер заявления", "Дисциплина", "Кредиты", "Оценка"],
                                               [value, "История Казахстана", 5, "A"]]))
                self.assertIn("трока 2", text)

    def test_ordinary_case_numbers_are_accepted(self):
        values = ("7", "№ 1.10", "2027-031", "ПО-24-1", "Заявление № 15", "ЗАЯВЛЕНИЕ 16", "Перевод 5",
                  "Восстановление 3/2027", "Өтініш № 7", "Заявка 2027/001", "KUAM-2027-15", "12-б", "вх. № 15",
                  "ID 2027", "№ 15 от 12.08.2027", "ОР-2027/031-П", "2027000531", 46398.0)
        rows = [[v, "История Казахстана", 5, "A"] for v in values for _ in range(2)]
        result = self.run_agent(self.book([["Номер заявления", "Дисциплина", "Кредиты", "Оценка"], *rows]))
        self.assertEqual(result.metrics[0].value, str(len(values)))

    def test_person_in_any_other_cell_is_refused(self):
        head, good = ["Номер заявления", "Дисциплина", "Кредиты", "Оценка", "Вид"], ["7", "Логика", 5, "A", ""]
        for name, rows in {
            "над таблицей": [["Студент: Образцов Нурлан"], head, good],
            "над таблицей в двух ячейках": [["Студент", "Kim Olga"], head, good],
            "строка с именем": [head, good, ["", "Kim Olga"], good],
            "вместо оценки": [head, ["7", "Студент", "", "Kim Olga", ""], good],
            "лишняя графа": [head, [*good[:4], "Kim Olga"]],
            "одна фамилия": [head, [*good[:4], "Үлгібаев"]],
            "ИИН числом": [head, [*good[:4], 40512500123]],
            "телефон": [head, [*good[:4], "8 701 123-45-67"]],
            "подпись": [head, good, ["", "Декан Примеров А.А."]],
            "в дисциплине": [head, ["7", "Логика, Образцов Нурлан", 5, "A", ""]],
            "в вузе": [["Откуда", *head[1:]], ["Образцова Айгерим", *good[1:]]],
        }.items():
            with self.subTest(name):
                self.assertIn("лишние персональные данные (строка", self.refusal(self.book(rows)))
        pairs = PAIRS.replace("Протокол", "Протокол;Кто внёс") + "Логика;;Философия;засчитывать;№ 3;Примерова Айгерим\n"
        self.assertIn("персональные", self.refusal(HEAD + line("Логика"), pairs=pairs))

    def test_ordinary_disciplines_places_and_posts_are_accepted(self):
        """60 названий: как в плане, Каждое Слово С Заглавной и ПРОПИСНЫМИ."""
        self.assertEqual(len(DISCIPLINES), 60)
        places = ("Кокшетауский университет имени Абая Мырзахметова", "КУ им. Ш. Уалиханова", "Назарбаев Университет",
                  "Satbayev University", "Университет Ш. Уалиханова", "Қ.И. Сәтбаев атындағы Қазақ ұлттық университеті")
        posts = ("Старший Преподаватель", "И.О. Доцента", "Associate Professor", "Аға Оқытушы", "Заведующий Кафедрой")
        names = [*DISCIPLINES, *(" ".join(w[:1].upper() + w[1:] for w in name.split()) for name in DISCIPLINES),
                 *map(str.upper, DISCIPLINES)]
        rows = [["Кокшетауский университет имени Абая Мырзахметова"], ["АКАДЕМИЧЕСКАЯ СПРАВКА"],
                ["Номер Заявления", "Откуда", "Учебный Год", "Дисциплина", "Количество Кредитов", "Буквенная Оценка",
                 "Должность"]]
        rows += [["7", places[i % 6], "2026-2027", name, 5, "Өте Жақсы", posts[i % 5]] for i, name in enumerate(names)]
        result = self.run_agent(self.book(rows))
        self.assertIn(f"дисциплин в транскриптах: {len(names)}", result.metrics[0].note)

    def test_file_and_sheet_names_do_not_show_a_person(self):
        rows = [["Дисциплина", "Кредиты", "Оценка"], ["История Казахстана", 5, "A"], ["Высшая математика 2", 5, "B"],
                ["", 5, "B"]]
        for name in ("Образцов Нурлан.xlsx", "Транскрипт_нурлан.xlsx", "Kim Olga.xlsx", "040512500123.xlsx",
                     "[ФИО].xlsx"):
            path = self.book(rows, name)
            book = openpyxl.load_workbook(path)
            book.create_sheet("Примерова Айгерим").append(["Дисциплина"])
            book.save(path)
            with self.subTest(name):
                text = self.everything(self.run_agent(path))
                self.assertIn("без номера («Транскрипт 1»)", text)
                self.assertIn("«Транскрипт 1», строка 3", text)
                for part in (path.stem, "нурлан", "Примерова", "Айгерим"):
                    self.assertNotIn(part, text)
        two = self.run_agent([self.book(rows, "Образцов.xlsx"), self.book(rows, "Транскрипт 2027-031.xlsx")])
        self.assertEqual([row[0] for row in two.tables[0].rows],
                         ["без номера («Транскрипт 1»)", "без номера («Транскрипт 2027-031.xlsx»)"])

    def test_refusals_do_not_quote_a_person(self):
        path = self.book([["Дисциплина", "Кредиты"], ["Логика", 5]], "Образцов Нурлан.xlsx")
        self.assertIn("«Транскрипт 1» не найдены колонки: Оценка", self.refusal(path))
        text = self.refusal(self.book([["Kim Olga", 40512500123, "Образцов Нурлан"], ["Логика", 5, "A"]]))
        self.assertIn("не найдены колонки", text)
        path = self.book([["ФИО: Нурлан", "Дисциплина", "Кредиты", "Оценка"], ["", "Логика", 5, "A"]])
        self.assertIn("графа со словом «ФИО»", self.refusal(path))

    def test_long_cells_are_checked_quickly(self):
        started = dt.datetime.now()
        for text in ("А" * 30_000, "А. " * 10_000, "А Б-" * 10_000):
            personal.kind(text, True)
        self.assertLess((dt.datetime.now() - started).total_seconds(), 10)


if __name__ == "__main__":
    unittest.main()
