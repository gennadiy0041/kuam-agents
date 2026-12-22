"""Тесты сверки показателей. Эталоны показа размечены вручную по тексту документов, без кода агента."""

import csv
import datetime as dt
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path

import docx
import openpyxl

from agents.figures_check import agent as module
from agents.figures_check import demo, report
from agents.figures_check.grid import Grid, Row
from agents.figures_check.passport import parse
from agents.figures_check.rules import DIFF, DISTANT, DOUBT, OK, Rules, read_text
from agents.figures_check.text import sentences, stem, tokenize
from kuam_core.contract import Context, InputError, Table
from kuam_core.docs import Block, read_text as document_text
from kuam_core.export import save_docx
from kuam_core.norms import Norm, Norms
from kuam_core.runner import temp_runner

FOLDER = Path(module.__file__).parent
KEYS = ("name", "aliases", "value", "unit", "day", "tolerance", "source", "owner", "formula")
STUDENTS, TEACHERS, DEGREE = "Численность студентов", "Численность преподавателей", "Доля преподавателей со степенью"
HEAD = "Показатель;Как ещё называют;Значение;Единица;На дату;Допуск;Формула\n"


def passport(rows=demo.PASSPORT):
    return parse([dict(zip(KEYS, row), _row=n) for n, row in enumerate(rows, start=2)], Decimal(0))


RULES = Rules(passport()[0], demo.TODAY, Decimal(5))


def read(text, rules=RULES):
    """[(показатель, статус, число как написано)]"""
    return [(x.item.name, x.status, x.text) for x in read_text(text, rules)[0]]


def grid(*rows, rules=RULES):
    return Grid([Row(f"строка {n}", list(map(str, row))) for n, row in enumerate(rows, start=1)], rules).result()


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def file(self, name, text, encoding="utf-8"):
        path = self.dir / name
        path.write_bytes(text.encode(encoding))
        return path

    def run_agent(self, *docs, source=None, today=demo.TODAY, norms=None):
        source = source or demo.files(self.dir)["passport"][0]
        out = self.dir / "out"
        out.mkdir(exist_ok=True)
        ctx = Context(out_dir=out, today=today, ai=None, norms=norms or Norms.load(FOLDER))
        result = module.AGENT.run({"passport": [source], "documents": list(docs)}, {}, ctx)
        result.check()
        return result


class Show(unittest.TestCase):
    """Показ целиком: 48 упоминаний, из них 42 сошлось, 5 не сходится, 1 спорное; один итог, одна доля, одна старая дата."""

    @classmethod
    def setUpClass(cls):
        cls.runner = temp_runner()
        cls.addClassCleanup(cls.runner.close)
        run_id = cls.runner.demo("figures_check", "тест")
        assert cls.runner.store.run(run_id)["status"] == "done", cls.runner.store.run(run_id)["error"]
        cls.result, cls.folder = cls.runner.result(run_id), cls.runner.run_dir(run_id)

    def test_numbers(self):
        self.assertEqual([m["value"] for m in self.result["metrics"]], ["48", "42", "7", "1"])
        self.assertEqual([(b["label"], b["text"]) for b in self.result["charts"][0]["bars"]],
                         [("Отчёт министерству", "16 из 17"), ("Самооценка для аккредитации", "10 из 12"),
                          ("Анкета рейтинга", "9 из 11"), ("Страница сайта О нас", "7 из 8")])

    def test_planted_errors(self):
        titles = [f["title"].replace("\u00a0", " ") for f in self.result["findings"]]
        self.assertEqual(titles, [
            "Отчёт министерству: Численность преподавателей — 398 чел., в паспорте 412 чел.",
            "Самооценка для аккредитации: Численность студентов — 6 240 чел., в паспорте 5 980 чел. на 01.10.2025",
            "Анкета рейтинга: Иностранные студенты — 178 чел., в паспорте 187 чел.",
            "Анкета рейтинга: Доходы университета — 4,85 млн тенге, в паспорте 4 850 млн тенге",
            "Страница сайта О нас: Численность студентов — 5 980 чел., в паспорте 6 240 чел.",
            "Отчёт министерству: итог таблицы не равен сумме строк",
            "Самооценка для аккредитации: доля не равна части от целого",
            "Разные числа об одном и том же: 5 показателей",
            "Паспорт: пора обновить 1 показатель",
            "Самооценка для аккредитации: проверить, относится ли 5 410 чел. к показателю «Численность студентов»"])
        self.assertIn("= 6\u00a0276", self.result["findings"][5]["evidence"])               # 1480+1362+1215+1118+1101
        self.assertIn("78,82", self.result["findings"][6]["evidence"])                      # 1012 / 1284
        fixes = next(t for t in self.result["tables"] if t["title"] == "Что исправить")["rows"]
        self.assertEqual(fixes[5][4].replace("\u00a0", " "), "проверить строки: в сумме 6 276")      # итог 6 240 верен по паспорту
        self.assertIn("Итог совпадает с паспортом", fixes[5][5])

    def test_files_are_ready_documents(self):
        text = document_text(self.folder / "out" / "Лист исправлений.docx")
        self.assertIn("насчитывает 412 человек, из них 296", text)
        self.assertIn("1 284 выпускников (78,8 %)", text)
        self.assertNotIn("..", text)
        book = openpyxl.load_workbook(self.folder / "out" / "Сверка показателей.xlsx")
        self.assertEqual(book.sheetnames, ["Показатель × документ", "Что исправить", "Проверить человеку", "Паспорт уточнить",
                                           "Все упоминания", "Не взято в сверку"])
        self.assertEqual(sum(c.value is not None for c in book["Все упоминания"]["A"]) - 3, 48)     # без названий и шапки

    def test_founding_year_is_not_of_a_real_university(self):
        self.assertIn("основан в 1987 году", demo.PAGE)
        self.assertIn([14, "Год основания", 1987, "", ""], demo.SURVEY)

    def test_drafts(self):
        self.assertEqual([d["kind"] for d in self.result["drafts"]], ["task"] * 4 + ["message"])
        self.assertEqual(self.result["drafts"][-1]["addressee"], "Библиотека")
        self.assertTrue(any("ИИ" in n for n in self.result["notes"]))


class Phrases(unittest.TestCase):
    def test_control_phrases(self):
        """199 фраз с ответами человека. Ложное «не сходится» не допускается, разойтись с человеком можно не больше чем в 14."""
        with open(FOLDER / "tests" / "control_phrases.csv", encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh, delimiter=";"))
        self.assertEqual(len(rows), 199)
        misses = []
        for row in rows:
            got = {f"{name}={status}" for name, status, _ in read(row["Фраза"])}
            options = [set() if o == "—" else set(o.split(", ")) for o in row["Ожидание"].split("|")]
            if got not in options:
                misses.append(row["Фраза"])
                self.assertFalse(any(g.endswith(DIFF) for g in got - set.union(*options)), row["Фраза"])
        self.assertLessEqual(len(misses), 14, misses)

    def test_foreign_numbers_are_not_values(self):
        kinds = {t.text: t.kind for t in tokenize("п. 3.2, №14, форма 4, 6B01101, 225-64-12, 2-й, 2026 г., 2026/2027 уч. год, 2015 чел.")}
        self.assertEqual([k for k, v in kinds.items() if v == "num"], ["2015"])
        self.assertEqual([k for k, v in kinds.items() if v == "date"], ["2026 г.", "2026/2027 уч. год"])

    def test_words_and_sentences(self):
        self.assertEqual({stem(w) for w in ("численность", "численности", "Численностью")}, {"численност"})
        self.assertEqual(sentences("На 1 октября 2026 г. обучается 6 240 чел. Численность ППС — 412. Доля 71,8 %"),
                         ["На 1 октября 2026 г. обучается 6 240 чел.", "Численность ППС — 412.", "Доля 71,8 %"])

    def test_tolerance_and_rounding_borders(self):
        for text, status in (("71,9 %", OK), ("71,7 %", OK), ("72,0 %", DIFF), ("72 %", OK), ("71 %", DIFF), ("71,84 %", OK)):
            self.assertEqual(read(f"{DEGREE} — {text}.")[0][1], status, text)
        for text, status in (("38 700 кв. м", OK), ("38 701 кв. м", DIFF), ("38,5 тыс. кв. м", OK)):
            self.assertEqual(read(f"Площадь учебных корпусов — {text}.")[0][1], status, text)
        for text, status in (("6,2 тыс.", OK), ("6,3 тыс.", DIFF), ("6,240", OK), ("6.240", OK)):
            self.assertEqual(read(f"{STUDENTS} — {text} человек.")[0][1], status, text)
        strict = Rules(RULES.items, demo.TODAY, Decimal(5), rounding=False)
        self.assertEqual(read(f"{DEGREE} — 72 %.", strict)[0][1], DIFF)

    def test_dates(self):
        self.assertEqual(read(f"{STUDENTS} на 01.10.2025 — 5 980."), [(STUDENTS, OK, "5 980")])
        self.assertEqual(read(f"{STUDENTS} на 01.10.2025 — 6 240."), [(STUDENTS, DIFF, "6 240")])
        self.assertEqual(read(f"{STUDENTS} на 01.10.2024 — 5 710."), [])                      # сравнить не с чем
        self.assertEqual(read(f"{STUDENTS} на 15.01.2027 — 6 198."), [(STUDENTS, DOUBT, "6 198")])
        self.assertEqual(read(f"{STUDENTS} к 2030 году — 8 000."), [])
        self.assertEqual(read(f"{STUDENTS} — 6 340 чел. (в 2025 г. — 5 980 чел.)."), [(STUDENTS, DIFF, "6 340")])
        self.assertEqual(read("Обучается 6 240 студентов, в 2028 году откроется новый корпус."), [(STUDENTS, OK, "6 240")])

    def test_shares(self):
        found = [read_text(f"Степень имеют 296 из 412 преподавателей ({p} %).", RULES)[2] for p in ("71,8", "71,9", "72", "74,2")]
        self.assertEqual([len(x) for x in found], [0, 0, 0, 1])                                # 296 / 412 = 71,84
        self.assertEqual(found[3][0].real, "71,8\u00a0%")

    def test_share_must_explain_the_fraction(self):
        for text, count in (("В 3 из 5 факультетов уровень трудоустройства поднялся до 85 %.", 0), ("Степень имеют 296 из 412, что составляет 74,2 %.", 1),
                            ("Сдали 45 из 50 человек, или 80 %.", 1), ("В 4 из 5 вузов средний балл вырос на 12 %.", 0)):
            self.assertEqual(len(read_text(text, RULES)[2]), count, text)

    def test_part_of_university_is_not_the_total(self):
        for text in ("В опросе приняли участие 368 преподавателей.", "Средняя нагрузка преподавателей — 680 часов.",
                     "Доля преподавателей со степенью на кафедре физики — 64 %.", "Курсы вели 390 преподавателей других вузов.",
                     "К концу 2026 года контингент достигнет 6 500 студентов.", "Остепенённость, % 70,1 71,8"):
            self.assertEqual([x for x in read(text) if x[1] != OK], [], text)
        self.assertEqual(read("Обучается 6 240 студентов, 120 студентов — на заочной форме."), [(STUDENTS, OK, "6 240")])
        self.assertEqual(read("В университете 120 студентов."), [(STUDENTS, DOUBT, "120")])            # часть или ошибка — решит человек
        self.assertEqual(read("В университете 624 студента."), [(STUDENTS, DIFF, "624")])               # ровно в 10 раз — пропущен знак

    def test_long_line_takes_linear_time(self):
        """Строка без точек на много страниц. Раньше время росло как квадрат и куб её длины: 32 000 знаков — 52 секунды."""
        head = "Сегодня в университете учится 5 980 студентов, "
        for text, statuses in ((head + "".join(f"Ы{i} " for i in range(18_000)), [DIFF]),                          # 120 000 знаков
                               (head + "ы. " * 10_000, [DIFF]), ("6 240 студентов, " * 300, [OK] * 300),
                               ("5 980 студентов, 398 ППС, " * 150, [DIFF] * 300), (head + "2026 г. " * 3_000, [DIFF])):
            start = time.perf_counter()
            self.assertEqual([x[1] for x in read(text)], statuses, text[:60])
            self.assertLess(time.perf_counter() - start, 5, text[:60])

    def test_far_numbers_are_listed(self):
        found, skipped, _ = read_text(f"{STUDENTS} — 6 240" + "".join(f", {i}" for i in range(11, 61)), RULES)
        self.assertEqual([(x.text, x.status) for x in found], [("6 240", OK)])
        self.assertEqual((len(skipped), sum(x.reason == DISTANT for x in skipped)), (50, 21))
        years = "".join(f", {y} г. — 5 {y - 1500}" for y in range(2001, 2025))                  # ряд по годам короче предела
        self.assertFalse([x for x in read_text(f"{STUDENTS}: 2025 г. — 5 980{years}", RULES)[1] if x.reason == DISTANT])

    def test_very_long_number_is_not_a_value(self):
        for number in ("7" * 40, "6" + " 240" * 12, "0," + "7" * 40):
            self.assertEqual(read(f"{STUDENTS} — {number}. ППС — 412."), [(TEACHERS, OK, "412")])

    def test_invisible_space_from_a_web_page(self):
        self.assertEqual(read("Численность\u200bстудентов — 6 420 чел."), [(STUDENTS, DIFF, "6 420")])

    def test_quotes_stay_short(self):
        """Цитата и замена берутся вокруг числа, а не всей строкой."""
        share = read_text("ы " * 500 + "82,8 балла, из 1 284 трудоустроены 1 012 из 1 284 (82,8 %), " + "ы " * 500, RULES)[2][0]
        self.assertLess(len(report.sum_quote(share)), 260)
        self.assertIn("82,8 балла", report.fixed_sum(share))
        self.assertIn("(78,8 %)", report.fixed_sum(share))
        solid = read_text("ы" * 500 + ",5980,студентов," + "ы" * 500, RULES)[0][0]
        self.assertIn("5980", report.quote(solid))
        self.assertLess(len(report.quote(solid)), 260)

    def test_replacement_keeps_units(self):
        def fix(text):
            return report.fixed(read_text(text, RULES)[0][0]).replace("\u00a0", " ")
        self.assertEqual(fix("Книжный фонд — 421,3 тыс. экз."), "Книжный фонд — 412,3 тыс. экз.")
        self.assertEqual(fix("Доходы университета — 4,58 млрд тенге."), "Доходы университета — 4,85 млрд тенге.")
        self.assertEqual(fix("Доля иностранных студентов — 2,5 %."), "Доля иностранных студентов — 3,0 %.")


class Tables(unittest.TestCase):
    def test_columns_with_dates_and_plan(self):
        found, skipped, _ = grid(["Показатель", "", "2025", "", "2026", ""], ["", "Ед.", "план", "факт", "план", "факт"],
                                 [STUDENTS, "чел.", 6000, 5980, 6300, 6204], [DEGREE, "%", 0.7, 0.69, 0.72, 0.718])
        self.assertEqual([(x.text, x.status) for x in found], [("5980", OK), ("6204", DIFF), ("0.718", OK)])
        self.assertEqual({x.text for x in skipped if "колонка" in x.reason}, {"6000", "6300", "0.7", "0.72"})

    def test_other_indicator_and_unit(self):
        found, skipped, _ = grid(["Показатель", "Значение"], [f"{STUDENTS} магистратуры", 318], [f"{STUDENTS} очной формы", 5410],
                                 ["Доходы университета, млрд тенге", "4,85"], ["Книжный фонд, %", 12])
        self.assertEqual([(x.text, x.status) for x in found], [("5410", DOUBT), ("4,85", OK)])
        self.assertEqual([x.text for x in skipped], ["318", "12"])

    def test_total_row(self):
        head = ["Факультет", STUDENTS, "Средний балл"]
        self.assertEqual(grid(head, ["А", 3000, 70], ["Б", 3240, 80], ["Итого", 6240, 75])[2], [])
        wrong = grid(head, ["А", 3000, 70], ["Б", 3204, 80], ["Итого", 6240, 75])[2]
        self.assertEqual([(x.written.replace("\u00a0", ""), x.real.replace("\u00a0", "")) for x in wrong], [("6240", "6204")])
        self.assertEqual(grid(head, ["А", 3000, 70], ["в том числе грант", 900, 70], ["Б", 3240, 80], ["Итого", 6240, 75])[2], [])
        self.assertEqual(grid(["Кафедра", "Человек"], ["А", 10], ["Б", 5], ["Итого 1", 15], ["В", 3], ["Г", 2], ["Итого 2", 5],
                              ["Всего", 20])[2], [])

    def test_real_errors_are_not_hidden(self):
        """Слова рядом с числом не должны прятать ошибку: либо «не сходится», либо вопрос человеку."""
        for text, status in (("Всего в университете 6 420 студентов.", DIFF), ("Высшее образование получают 6 420 студентов.", DOUBT),
                             ("Опубликована 141 статья в Scopus и Web of Science.", DIFF), ("Опубликовано 183 статьи в Scopus и Web of Science.", DIFF),
                             ("В прошлом месяце сверили данные, в университете 6 420 студентов.", DIFF),
                             ("Книжный фонд составляет 421 300 экземпляров, это больше, чем у других вузов области.", DIFF)):
            self.assertEqual([x[1] for x in read(text)], [status], text)

    def test_total_of_a_part_is_a_question(self):
        """«Итого» по одному факультету — не численность вуза."""
        head = ["Программа", STUDENTS]
        self.assertEqual(grid(head, ["А", 400], ["Б", 600], ["Итого", 1000])[0], [])
        self.assertEqual([x.status for x in grid(head, ["А", 3000], ["Б", 2660], ["Итого", 5660])[0]], [DOUBT])
        self.assertEqual([x.status for x in grid(head, ["А", 3000], ["Б", 2980], ["Итого", 5980])[0]], [DIFF], "прошлогоднее число")

    def test_nested_rows_are_not_added_twice(self):
        rows = ["Факультет А", 30], ["кафедра 1", 10], ["кафедра 2", 20], ["Факультет Б", 15], ["кафедра 3", 15]
        self.assertEqual(grid(["Подразделение", "Ставок"], *rows, ["Всего", 45])[2], [])
        self.assertEqual(len(grid(["Подразделение", "Ставок"], *rows, ["Всего", 48])[2]), 1)

    def test_indicator_in_header(self):
        found = grid(["Год", STUDENTS, "ППС"], ["2025", 5980, 398], ["2026", 6420, 412])[0]
        self.assertEqual([(x.item.name, x.text, x.status) for x in found],
                         [(STUDENTS, "5980", OK), (TEACHERS, "398", OK), (STUDENTS, "6420", DIFF), (TEACHERS, "412", OK)])


class Passports(Case):
    def test_doubts_are_shown(self):
        items, doubts = passport([
            ["Всего программ", "программы", 10, "ед.", "01.10.2026", "", "", "", ""],
            ["Всего программ", "", 12, "ед.", "01.10.2026", "", "", "", ""], ["Новые программы", "программы", 4, "ед.", "", "", "", "", ""],
            ["Фонд", "", "много", "экз.", "", "", "", "", ""], ["Доля новых", "", 45, "%", "", "чуть", "", "", "Новые программы / Всего программ"],
            ["Доля старых", "", 60, "%", "", "", "", "", "Старые / Все"]])
        text = " | ".join(d.what for d in doubts)
        for part in ("другое значение, 10", "не читается как одно число", "допуск «чуть»", "другое название", "= 40", "не разобрана"):
            self.assertIn(part, text)
        self.assertEqual(items[0].forms, [("всег", "программ")])

    def test_year_instead_of_date(self):
        """Старое значение стоит первым: оно не должно стать действующим."""
        for old, new in ((2025, 2026), ("2025 год", "2026 год"), ("2025/2026 уч. год", "2026/2027 уч. год")):
            items, doubts = passport([[STUDENTS, "студентов", 5980, "чел.", old, "", "", "", ""], [STUDENTS, "", 6240, "чел.", new, "", "", "", ""]])
            rules = Rules(items, demo.TODAY, Decimal(5))
            self.assertEqual(doubts, [])
            self.assertEqual(read("На 1 октября 2026 года обучается 6 240 студентов.", rules), [(STUDENTS, OK, "6 240")])
            self.assertEqual(read("На 1 октября 2025 года обучалось 6 240 студентов.", rules), [(STUDENTS, DIFF, "6 240")])
        self.assertEqual(report.base(read_text("На 1 октября 2025 года обучалось 6 240 студентов.", rules)[0][0]).replace("\u00a0", " "),
                         "5 980 чел. за 2025/2026 уч. год")

    def test_two_values_without_dates(self):
        items, doubts = passport([[STUDENTS, "", 5980, "чел.", "", "", "", "", ""], [STUDENTS, "", 6240, "чел.", "", "", "", "", ""]])
        self.assertIn("подходит любое из двух", doubts[-1].what)
        rules = Rules(items, demo.TODAY, Decimal(5))
        self.assertEqual([read(f"{STUDENTS} — {n}.", rules)[0][1] for n in ("5 980", "6 240", "6 400")], [OK, OK, DOUBT])

    def test_unit_inside_the_name_and_synonyms(self):
        items, _ = passport([["Общая численность студентов, чел.", "", 6240, "", "01.10.2026", "", "", "", ""],
                             ["Доходы университета (млн тенге)", "", 4850, "", 2025, "", "", "", ""], ["Доля ППС со степенью", "", 0.718, "", 2026, "", "", "", ""]])
        self.assertEqual([(i.name, i.unit) for i in items], [("Общая численность студентов", "чел."), ("Доходы университета", "млн тенге"), ("Доля ППС со степенью", "%")])
        rules = Rules(items, demo.TODAY, Decimal(5))
        self.assertEqual([x[1:] for x in read("Количество студентов — 6 240. Доходы университета за 2025 год — 4,85 млрд тенге. Доля ППС со степенью — 71,8 %.", rules)],
                         [(OK, "6 240"), (OK, "4,85"), (OK, "71,8")])

    def test_kazakh_columns_merged_cells_and_text_dates(self):
        book = openpyxl.Workbook()
        sheet = book.active
        for row in (["Паспорт"], ["Күні", "Мәні", "Көрсеткіш", "Өлшем бірлігі"], ["1 қазан 2026 ж.", "6 240", "Студенттер саны", "адам"],
                    ["01.10.2025", 5980, None, "адам"], ["01.10.2026", 0.718, "Остепенённость", "%"]):
            sheet.append(row)
        sheet.merge_cells("C3:C4")
        book.create_sheet("Лишний").append(["x"])
        book.save(self.dir / "кз.xlsx")
        result = self.run_agent(self.file("а.txt", "Студенттердің саны 2025 жылы — 5 980 адам.\nСтуденттер саны 6 140 адамды құрайды.\n"
                                                   "Остепенённость — 71,8 %."), source=self.dir / "кз.xlsx")
        self.assertEqual([m.value for m in result.metrics], ["3", "2", "1", "0"])
        self.assertIn("прочитано как 71,8", result.tables[-1].rows[0][2])

    def test_stale_border(self):
        source = self.file("п.csv", HEAD + "ППС;;412;чел.;01.10.2025;;\n", "cp1251")
        for day, stale in ((dt.date(2027, 1, 1), False), (dt.date(2027, 1, 2), True)):          # 15 месяцев
            result = self.run_agent(self.file("а.txt", "ППС — 412."), source=source, today=day)
            self.assertEqual(any("пора обновить" in f.title for f in result.findings), stale)

    def test_bad_passports(self):
        document = self.file("а.txt", "ППС — 412.")
        for text, part in ((HEAD, "нет строк"), ("Имя;Сколько\nППС;5\n", "не найдены колонки"), (HEAD + "ППС;;много;;;;\n", "много")):
            with self.assertRaisesRegex(InputError, part):
                self.run_agent(document, source=self.file("п.csv", text))


class Documents(Case):
    def test_broken_document_does_not_stop_others(self):
        broken = self.file("битый.docx", "PK")
        result = self.run_agent(broken, self.file("а.txt", "ППС — 412."))
        self.assertIn("Не прочитано документов: 1", result.summary)
        self.assertTrue(any(f.title == "Документ не прочитан" for f in result.findings))
        with self.assertRaisesRegex(InputError, "повреждён"):
            self.run_agent(broken)
        with self.assertRaisesRegex(InputError, "нет текста"):
            self.run_agent(self.file("пусто.txt", " \n"))

    def test_clean_document(self):
        result = self.run_agent(self.file("а.txt", "ППС — 412 человек.\nВ 2020 году открыт новый корпус."))
        self.assertFalse([f for f in result.findings if f.severity == "high"])
        self.assertEqual([m.value for m in result.metrics], ["1", "1", "0", "0"])

    def test_other_sheets_are_reported(self):
        book = openpyxl.Workbook()
        book.active.append([STUDENTS, 6240])
        book.create_sheet("Кадры").append(["ППС", 398])
        book.save(self.dir / "анкета.xlsx")
        result = self.run_agent(self.dir / "анкета.xlsx")
        self.assertEqual([(f.severity, f.title) for f in result.findings if "лист" in f.title], [("low", "Прочитан только первый лист: «анкета.xlsx»")])

    def test_long_row_is_mentioned_in_notes(self):
        self.assertFalse([n for n in self.run_agent(self.file("а.txt", "ППС — 412, 5, 6.")).notes if "больше 30 чисел" in n])
        result = self.run_agent(self.file("а.txt", "ППС — 412" + ", 5" * 40))
        self.assertTrue([n for n in result.notes if "больше 30 чисел" in n and "11" in n], result.notes)

    def test_nothing_found(self):
        result = self.run_agent(self.file("а.txt", "Расписание звонков: 8.30, 9.30."))
        self.assertEqual([m.value for m in result.metrics], ["0", "0", "0", "0"])
        self.assertEqual(result.charts[0].bars[0].text, "упоминаний нет")

    def test_same_names_and_conflict(self):
        save_docx(self.dir / "x.docx", "Т", [("", ["ППС — 398.", Table("", ["Показатель", "Факт"], [["ППС", 412]])])])
        result = self.run_agent(self.file("x.txt", "ППС — 412."), self.dir / "x.docx")
        self.assertEqual([b.label for b in result.charts[0].bars], ["x.txt", "x.docx"])
        conflict = next(f for f in result.findings if f.title.startswith("Разные числа"))
        self.assertIn("412\u00a0чел. — x.txt, x.docx; 398\u00a0чел. — x.docx", conflict.evidence)

    def test_pdf_lines_are_joined(self):
        lines = ["1. Общие сведения", "В университете обучается", "6 240 студентов, число преподавателей состав-", "ляет 398 человек.", "2. ППС", "7"]
        blocks = module._paragraphs([Block(x, "с. 1") for x in lines])
        self.assertEqual([b.text for b in blocks], [lines[0], "В университете обучается 6 240 студентов, число преподавателей "
                                                    "составляет 398 человек.", "2. ППС"])
        self.assertEqual(read("Численность преподавателей 398 412"), [(TEACHERS, DOUBT, "398 412")])      # две колонки PDF

    def test_own_rule_changes_result(self):
        items = Norms.load(FOLDER)._items | {"approx.percent": Norm("approx.percent", "Приблизительно", "1", "Правило вуза")}
        document = self.file("а.txt", "У нас работает более 400 преподавателей.")
        self.assertEqual([m.value for m in self.run_agent(document).metrics], ["1", "1", "0", "0"])
        self.assertEqual([m.value for m in self.run_agent(document, norms=Norms(list(items.values()))).metrics], ["1", "0", "0", "1"])


if __name__ == "__main__":
    unittest.main()
