"""Тесты предпроверки: показ, парный чистый набор, расчёты на числах, посчитанных вручную, неудобные файлы, ИИ."""

import json
import re
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from openpyxl import Workbook
from pypdf import PdfWriter

from agents.program_precheck import agent as module
from agents.program_precheck import demo, documents, rules
from kuam_core.ai import AI
from kuam_core.contract import Context, InputError, Table
from kuam_core.docs import Block, read_blocks
from kuam_core.export import save_docx
from kuam_core.norms import Norms
from kuam_core.runner import check_params, temp_runner

FOLDER = Path(module.__file__).parent
WORDS = documents.Words(FOLDER / "words.csv")
ACTS = module.read_acts(FOLDER / "acts.csv")
HEAD = "Код;Дисциплина;Цикл;Компонент;Семестр;Кредиты;Часы всего;РО;Пререквизиты"
NORMS_HEAD = "Ключ;Правило;Значение;Источник;Редакция;Ссылка;Сверено с текстом\n"

# Десять заложенных ошибок: (часть заголовка, часть основания, расхождение по правилу или проверить человеку)
PLANTED = [
    ("Кредитов меньше", "238 из 240, не хватает 2", True),
    ("Пререквизит стоит позже",
     "4 семестр, её пререквизит «Анализ и проектирование информационных систем» — 5 семестр", True),
    ("формируют РО7", "РО7 «Планирует ИТ-проект", True),
    ("Часы не соответствуют", "5 × 30 = 150 часов, в плане 135", True),
    ("по применению ИИ", "прочитано результатов обучения: 8", False),
    ("Дисциплины паспорта, которых нет в плане", "«Цифровая трансформация организаций»", True),
    ("«Базы данных»", "кредиты: в плане 5, в силлабусе 4; часы: в плане 150, в силлабусе 120", True),
    ("Почти одинаковые темы", "близки 5 из 7 тем", False),
    ("утратил силу", "№ 604", True),
    ("Не найдены разделы в силлабусе: «Информационная безопасность»", "нет в тексте: оценивание", False),
]


def grid(*texts, table=1):
    """Таблица Word: графы строки разделены «|»."""
    return [Block(line, f"таблица {table}, строка {n}", tuple(c.strip() for c in line.split("|")))
            for n, line in enumerate(texts, start=1)]


def lines(*texts, place="абзац"):
    return [Block(text, "с. 1" if place == "с." else f"{place} {n}") for n, text in enumerate(texts, start=1)]


def parse(blocks):
    return documents.parse("документ", blocks, WORDS)


def outcomes(blocks):
    return {n: b.text for n, b in documents.outcome_texts(parse(blocks)).items()}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.out = self.dir / "out"
        self.out.mkdir()

    def csv(self, *rows, name="план.csv", head=HEAD, encoding="utf-8"):
        path = self.dir / name
        path.write_bytes("\n".join([head, *rows]).encode(encoding))
        return path

    def passport(self, credits="240", level="Бакалавриат"):
        facts = [["Образовательная программа", "Условная"], ["Кредиты", credits], ["Уровень образования", level]]
        return save_docx(self.dir / "паспорт.docx", "Паспорт", [
            ("", [Table("", ["Показатель", "Значение"], facts)]),
            ("Результаты обучения", ["РО1. Применяет инструменты искусственного интеллекта"])])

    def run_agent(self, inputs, norms=None, ai=None, **params):
        ctx = Context(self.out, demo.TODAY, ai or AI(mode="off"), norms=norms or Norms.load(FOLDER))
        result = module.AGENT.run(inputs, check_params(module.AGENT.manifest.params, params), ctx)
        result.check()
        return result

    def run_plan(self, *rows, level="Бакалавриат", credits="240", **params):
        """Запуск на плане из строк и коротком паспорте."""
        return self.run_agent({"curriculum": [self.csv(*rows)], "passport": [self.passport(credits, level)]}, **params)

    def finding(self, result, title):
        hits = [f for f in result.findings if title in f.title]
        self.assertEqual(len(hits), 1, (title, [f.title for f in result.findings]))
        return hits[0]


class DemoTest(Base):
    def test_all_planted_errors_are_found_through_runner(self):
        runner = temp_runner({"program_precheck": module.AGENT})
        self.addCleanup(runner.close)
        run_id = runner.demo("program_precheck", "тест")
        result = runner.result(run_id)
        self.assertEqual(len(result["findings"]), len(PLANTED), "лишних замечаний нет")
        for title, evidence, strict in PLANTED:
            hits = [f for f in result["findings"] if title in f["title"] and evidence in f["evidence"]]
            self.assertEqual(len(hits), 1, title)
            self.assertTrue(hits[0]["detail"].startswith(module.STRICT if strict else module.DOUBT), title)
        self.assertEqual([m["value"] for m in result["metrics"]], ["238", "7", "3", "6"])
        self.assertIn("238 из 240", result["summary"])
        self.assertEqual(len(result["drafts"]), 3)
        self.assertEqual({d["kind"] for d in result["drafts"]}, {"task"})
        for name in result["files"]:
            self.assertGreater((runner.run_dir(run_id) / "out" / name).stat().st_size, 5000)
        self.assertIn("ИИ выключен", result["notes"][-1])

    def test_clean_pair_has_no_findings(self):
        result = self.run_agent(demo.build(self.dir, clean=True))
        self.assertEqual([f.title for f in result.findings], [])
        self.assertEqual((result.metrics[0].value, result.drafts), ("240", []))
        credits = {row[0]: row[1] for row in result.tables[0].rows}
        self.assertEqual(credits, {"Вся программа": 240, "Цикл ООД": 56, "Обязательный компонент ООД": 51,
                                   "Циклы БД и ПД с практиками": 176, "Итоговая аттестация": 8, "1-й год обучения": 60,
                                   "2-й год обучения": 60, "3-й год обучения": 60, "4-й год обучения": 60})

    def test_every_finding_has_file_place_and_edition(self):
        result = self.run_agent(demo.build(self.dir))
        for f in result.findings:
            self.assertRegex(f.source, r"\.(docx|xlsx), (строка|абзац|таблица|сумма|весь|раздел)", f.title)
            self.assertTrue(re.search(r"[«\d]|нет в тексте: ", f.evidence), f.title)
            if "п. " in f.detail and "правило вуза" not in f.detail.lower():
                self.assertRegex(f.detail, r"ред\. \d\d\.\d\d\.\d{4}", f.title)

    def test_no_scores_and_no_comparison(self):
        result = self.run_agent(demo.build(self.dir))
        text = json.dumps(result.to_dict(), ensure_ascii=False, default=str).lower()
        protocol = "\n".join(b.text for b in read_blocks(self.out / "Протокол предпроверки.docx")).lower()
        for word in ("балл", "рейтинг", "% качества", "лучше других", "кафедр"):
            self.assertNotIn(word, text)
            self.assertNotIn(word, protocol)

    def test_protocol_has_everything_for_a_decision(self):
        self.run_agent(demo.build(self.dir))
        text = "\n".join(b.text for b in read_blocks(self.out / "Протокол предпроверки.docx"))
        for title, evidence, _ in PLANTED:
            self.assertIn(evidence, text, title)
        for part in ("Не проверено", "Решение", "верно, неверно или не относится", "Академический комитет"):
            self.assertIn(part, text)


class CreditsTest(Base):
    def test_238_and_240(self):
        short = self.run_plan("A1;Первая;БД;ВК;1;200;;РО1;", "A2;Вторая;БД;ВК;3;38;;РО1;")
        found = self.finding(short, "Кредитов меньше")
        self.assertIn("238 из 240, не хватает 2", found.evidence)
        self.assertIn("п. 31 ГОСО высшего образования", found.detail)
        exact = self.run_plan("A1;Первая;БД;ВК;1;200;;РО1;", "A2;Вторая;БД;ВК;3;40;;РО1;")
        self.assertFalse([f for f in exact.findings if "Кредитов меньше" in f.title])

    def test_changed_norm_changes_result_without_code(self):
        own = self.dir / "norms"
        own.mkdir()
        (own / "program_precheck.csv").write_text(
            NORMS_HEAD + "credits_bachelor;Объём;238;Новый приказ;01.09.2027;;да\n"
            "hours_per_credit;Часы;27;Новый приказ;;;да\n",
            encoding="utf-8")
        result = self.run_agent(demo.build(self.dir), Norms.load(FOLDER, own))
        titles = [f.title for f in result.findings]
        self.assertNotIn("Кредитов меньше, чем требует норма", titles)
        self.assertIn("Циклы БД и ПД с практиками: другой объём кредитов", titles, "эта норма осталась прежней")
        self.assertIn("Объём программы в паспорте и плане разный", titles)
        hours = self.finding(result, "Часы не соответствуют кредитам: 46")
        self.assertIn("5 × 27 = 135 часов, в плане 150", hours.evidence)
        self.assertNotIn("Компьютерные сети", hours.evidence, "5 × 27 = 135: эта строка теперь верна")

    def test_levels_have_their_own_limits(self):
        rows = ("A1;Первая;БД;ВК;1;35;;РО1;", "A2;Вторая;ПД;ВК;2;53;;РО1;", "A3;Третья;ИА;;3;32;;;")
        ok = self.run_plan(*rows, level="Магистратура (научно-педагогическая)", credits="120")
        self.assertEqual([r[:2] for r in ok.tables[0].rows[:3]],
                         [["Вся программа", 120], ["Цикл БД", 35], ["Цикл ПД", 53]])
        self.assertFalse([f for f in ok.findings if f.detail.startswith(module.STRICT) and "кредит" in f.title.lower()])
        phd = self.run_plan(*rows, level="Докторантура", credits="120")
        self.assertIn("120 из 180, не хватает 60", self.finding(phd, "Кредитов меньше").evidence)

    def test_unknown_level_is_said_aloud(self):
        result = self.run_plan("A1;Первая;БД;ВК;1;60;;РО1;", level="Магистратура", credits="60")
        self.assertIn("в паспорте не найден уровень", str(result.tables[-1].rows))
        self.assertFalse([f for f in result.findings if "Кредитов меньше" in f.title])

    def test_special_total(self):
        rows = ("A1;Первая;БД;ВК;1;180;;РО1;",)
        enough = self.run_plan(*rows, credits="180", total="180")
        self.assertFalse([f for f in enough.findings if "Кредитов меньше" in f.title])
        more = self.run_plan(*rows, credits="180", total="300")
        self.assertIn("180 из 300, не хватает 120", self.finding(more, "Кредитов меньше").evidence)
        with self.assertRaisesRegex(InputError, "Особый объём"):
            self.run_plan(*rows, total="много")

    def test_choice_group_is_counted_once(self):
        head = HEAD + ";Группа выбора"
        path = self.csv("A1;Первая;ПД;КВ;1;5;;РО1;;В1", "A2;Вторая;ПД;КВ;1;5;;РО1;;В1",
                        "A3;Третья;ПД;КВ;1;6;;РО1;;В2", "A4;Четвёртая;ПД;КВ;1;4;;РО1;;В2", head=head)
        plan = documents.read_plan(path, WORDS)
        self.assertEqual(sum(r.credits for r in rules.counted(plan.rows)), 11)
        issues = rules.check_rows(plan, rules.group_courses(plan.rows, 80), Decimal(30), "")
        self.assertEqual([i.title for i in issues], ["В группе выбора «В2» разные кредиты"])

    def test_repeats_total_row_and_unread_credits(self):
        result = self.run_plan("A1;Первая;БД;ВК;1;5;;РО1;", "A1;Первая;БД;ВК;1;5;;РО1;",
                               "A2;Вторая;БД;ВК;2;пять;;РО1;", ";Базовые дисциплины;;;;;;;", ";Итого;;;;12;;;")
        self.assertIn("строка 2 и строка 3", self.finding(result, "Строка повторяется").evidence)
        self.assertIn("«пять»", self.finding(result, "Кредиты не распознаны").evidence)
        self.assertIn("«Итого» 12, сумма по дисциплинам 5", self.finding(result, "Строка «Итого»").evidence)
        self.assertTrue(self.finding(result, "Кредитов меньше").detail.startswith(module.DOUBT),
                        "часть строк не прочитана, поэтому вывод проверяет человек")
        self.assertIn("посчитаны заголовками и подписями: строка 5", str(result.tables[-1].rows))

    def test_repeat_without_semester_stays_in_calculation(self):
        plan = documents.read_plan(self.csv("Первая;5", "Первая;5", head="Дисциплина;Кредиты"), WORDS)
        plan, issues = rules.drop_repeats(plan)
        self.assertEqual((len(plan.rows), [i.strict for i in issues]), (2, [False]))
        self.assertIn("вошли обе строки", issues[0].detail)

    def test_right_total_row_is_not_a_discipline(self):
        plan = documents.read_plan(self.csv("A1;Первая;БД;ВК;1;5;;;", ";Итого;;;;5;;;", ";Итого по БД;;;;5;;;"), WORDS)
        self.assertEqual((len(plan.rows), len(plan.totals)), (1, 2))
        self.assertEqual(rules.check_rows(plan, rules.group_courses(plan.rows, 80), Decimal(30), ""), [])


class PlanLayoutTest(Base):
    """Верные планы в разном оформлении: расхождений по правилу быть не должно."""

    def book(self, rows, *merged):
        book, path = Workbook(), self.dir / "план.xlsx"
        for row in rows:
            book.active.append(row)
        for area in merged:
            book.active.merge_cells(area)
        book.save(path)
        return documents.read_plan(path, WORDS)

    def test_merged_credits_are_counted_once_and_semester_for_every_row(self):
        plan = self.book([["Код", "Дисциплина", "Компонент", "Семестр", "Кредиты"], ["A1", "Оптика", "КВ", 5, 5],
                          ["A2", "Акустика", "КВ", None, None], ["A3", "Физика", "ВК", None, 4]], "D2:D4", "E2:E3")
        self.assertEqual([r.semesters for r in plan.rows], [(5,), (5,), (5,)])
        self.assertEqual(sum(r.credits for r in rules.counted(plan.rows)), 9, "5 за одну из двух и 4")
        self.assertEqual([r.name for r in plan.shared], ["Акустика"])

    def test_marks_near_credits_and_roman_outcomes(self):
        plan = self.book([["Дисциплина", "Кредиты", "РО"], ["Оптика", "5*", "II, IV"], ["Физика", "4 кр.", "РО1"],
                          ["Химия", 3, 1.3], ["Практика", 2, "нет"]])
        self.assertEqual([r.credits for r in plan.rows], [5, 4, 3, 2])
        self.assertEqual([r.garbled for r in plan.rows], [True, False, True, False])

    def test_same_choice_lines_are_not_a_proven_repeat(self):
        plan = documents.read_plan(self.csv(*["KV;Дисциплина по выбору;ПД;КВ;5;5;;;"] * 2), WORDS)
        plan, issues = rules.drop_repeats(plan)
        self.assertEqual((len(plan.rows), [i.strict for i in issues]), (2, [False]))

    def test_open_choice_explains_extra_credits(self):
        result = self.run_plan("A1;Экология;ООД;КВ;1;5;;РО1;", "A2;Право;ООД;КВ;1;5;;РО1;",
                               "A3;История;ООД;ОК;1;51;;;", "A4;Физика;БД;ВК;2;176;;РО1;", "A5;Диплом;ИА;;8;8;;;",
                               ";Итого;;;;240;;;")
        for title, evidence in (("Цикл ООД", "61 из 56, больше на 5"), ("Строка «Итого»", "по дисциплинам 245"),
                                ("Объём программы", "в паспорте 240, в плане 245")):
            found = self.finding(result, title)
            self.assertIn(evidence, found.evidence)
            self.assertTrue(found.detail.startswith(module.DOUBT), title)
            self.assertIn("Группа выбора", found.detail)

    def test_contact_hours_in_most_rows_are_not_an_error(self):
        plan = documents.read_plan(self.csv(*(f"A{n};Дисциплина {n};БД;ВК;1;5;{hours};;"
                                              for n, hours in enumerate((45, 45, 150)))), WORDS)
        issues = rules.check_rows(plan, rules.group_courses(plan.rows, 101), Decimal(30), "")
        self.assertEqual([i.strict for i in issues], [False, False])
        self.assertIn("аудиторные", issues[0].detail)

    def test_nameless_row_is_unread_not_wrong(self):
        result = self.run_plan("A1;Физика;БД;ВК;1;5;;РО1;", ";;БД;ВК;2;5;;РО1;")
        self.assertTrue(self.finding(result, "без названия").detail.startswith(module.DOUBT))


class CompareTest(Base):
    """Силлабус и паспорт против плана: где правило доказано, а где решает человек."""

    def compare(self, *facts, row="A1;Физика;БД;ВК;3;5;150;;"):
        plan = documents.read_plan(self.csv(row + ";Экзамен", head=HEAD + ";Форма контроля"), WORDS)
        issues, _ = rules.compare_syllabus(parse(lines(*facts)), rules.group_courses(plan.rows, 80)[0], plan, WORDS)
        return [(i.title.split(" в силлабусе")[0], i.strict) for i in issues]

    def test_syllabus_against_plan(self):
        cases = {
            ("Семестр: 3", "Кредиты: 5", "Часы: 150", "Форма контроля: Экзамен"): [],
            ("Семестр: 2 курс, 1 семестр",): [],
            ("Семестр: 1 (осенний)",): [("Разный семестр", False)],
            ("Семестр: 2 (весенний)",): [("Разный семестр", True)],
            ("Семестр: 5",): [("Разный семестр", True)],
            ("Кредиты: 5", "Часы: 45"): [("Разные часы", False)],
            ("Кредиты: 4", "Часы: 120"): [("Разные кредиты и часы", True)],
            ("Форма контроля: курсовая работа и экзамен",): [],
            ("Форма контроля: дифференцированный зачёт",): [("Разная форма контроля", True)],
        }
        for facts, expected in cases.items():
            with self.subTest(facts):
                self.assertEqual(self.compare(*facts), expected)

    def test_longest_name_of_control_wins(self):
        self.assertEqual(WORDS.find_all("контроль", "Дифференцированный зачёт, экзамен"),
                         {"дифференцированный зачёт", "экзамен"})

    def test_choice_disciplines_of_passport_may_be_absent_in_plan(self):
        plan = documents.read_plan(self.csv("A1;Физика;БД;ВК;1;5;;;", "A2;Дисциплина по выбору;ПД;КВ;2;5;;;"), WORDS)
        courses = rules.group_courses(plan.rows, 80)
        listed = documents.listed_disciplines(parse(grid(
            "Код | Дисциплина | Компонент | Кредиты", "A1 | Физика | ВК | 5", "A3 | Химия | ВК | 5",
            "A4 | Оптика | КВ | 5")), WORDS)
        matches = [rules.Match("п", d.place, d.name, rules.find_course(d.code, d.name, courses, 80)[0]) for d in listed]
        issues = rules.compare_lists(matches, listed, plan, courses)
        self.assertEqual([(i.strict, "Химия" in i.proof(), "Оптика" in i.proof()) for i in issues],
                         [(True, True, False), (False, False, True), (False, False, False)])

    def test_pdf_never_proves_a_violation(self):
        doc = parse(lines("Кредиты 4", place="с."))
        issue = rules.Issue("силлабус", True, "Разные кредиты", "", "", "")
        self.assertFalse(rules.from_document(doc, [issue])[0].strict)
        self.assertTrue(rules.from_document(parse(lines("Кредиты: 4")), [issue])[0].strict)


class PlanTest(Base):
    def issues(self, *rows):
        plan = documents.read_plan(self.csv(*rows), WORDS)
        return rules.prerequisite_issues(plan, rules.group_courses(plan.rows, 80), 80, "п. 2")

    def test_prerequisites(self):
        self.assertEqual(self.issues("A1;Физика 1;БД;ВК;1;5;;;нет", "A2;Физика 2;БД;ВК;2;5;;;Физика 1"), [])
        same = self.issues("A1;Физика;БД;ВК;2;5;;;", "A2;Оптика;БД;ВК;2;5;;;A1")
        self.assertEqual((len(same), same[0].strict), (1, False))
        late = self.issues("A1;Анализ, синтез и оценка;БД;ВК;4;5;;;",
                           "A2;Оптика;БД;ВК;3;5;;;Анализ, синтез и оценка")
        self.assertEqual((len(late), late[0].strict), (1, True))
        self.assertEqual(self.issues("IS1;Физика;БД;ВК;1;5;;;", "IS1202;Оптика;БД;ВК;2;5;;;",
                                     "IS1203;Лазеры;БД;ВК;3;5;;;IS1202 Оптика"), [], "код и название вместе")
        lost = self.issues("A1;Физика;БД;ВК;2;5;;;Школьный курс физики, химия")
        self.assertEqual((len(lost), lost[0].strict), (1, False))
        self.assertIn("2", lost[0].title)

    def test_similarity_boundaries(self):
        self.assertEqual(rules.similarity("Проектирование баз данных", "Проектирование баз данных"), 100)
        self.assertEqual(rules.similarity("Математика 1", "Математика 2"), 0)
        self.assertGreater(rules.similarity("Базы данных и их проектирование", "Проектирование баз данных"), 90)
        self.assertLess(rules.similarity("Базы данных", "Анализ данных"), 80)

    def test_matching_prefers_code_and_marks_doubt(self):
        rows = ("АВ 1201;Базы данных;БД;ВК;1;5;;;", "AB1202;Анализ данных;БД;ВК;1;5;;;")
        courses = rules.group_courses(documents.read_plan(self.csv(*rows), WORDS).rows, 80)
        self.assertEqual(rules.find_course("AB-1201", "Базы данных", courses, 80), (courses[0], ""),
                         "русские и латинские буквы в коде равны")
        self.assertEqual(rules.find_course("", "базы  данных", courses, 80), (courses[0], ""))
        self.assertIn("коды разные", rules.find_course("ZZ9", "Базы данных", courses, 80)[1])
        self.assertIn("названия разные", rules.find_course("AB1201", "Философия", courses, 80)[1])
        self.assertIn("похожи", rules.find_course("", "Анализ больших данных", courses, 70)[1])
        self.assertEqual(rules.find_course("", "Философия", courses, 80), (None, ""))

    def test_doubtful_pair_is_listed_and_not_compared(self):
        files = demo.build(self.dir, clean=True)
        row = {"Код": "XX1", "Дисциплина": "Базы данных", "Кредиты": "9", "Семестр": "1", "Форма контроля": "Зачёт",
               "РО": "РО1", "Пререквизиты": ""}
        files["syllabi"] = [demo.syllabus(self.dir, row, clean=True)]
        result = self.run_agent(files)
        self.assertEqual(result.findings, [])
        pairs = next(t for t in result.tables if t.title == "Неуверенные пары")
        self.assertEqual(pairs.rows[0][1:], ["Базы данных", "Базы данных", "названия совпали, коды разные"])

    def test_outcomes_without_disciplines_and_back(self):
        rows = ("A1;Первая;БД;ВК;1;5;;РО1, РО4;", "A2;Вторая;БД;КВ;1;5;;;", "A3;Язык;ООД;ОК;1;5;;;")
        plan = documents.read_plan(self.csv(*rows), WORDS)
        known = {1: Block("Первый", "с. 1"), 2: Block("Второй", "с. 1")}
        courses = rules.group_courses(plan.rows, 80)
        issues = rules.outcome_issues(plan, courses, known, parse([]), "п. 21")
        self.assertEqual([(i.title, i.strict) for i in issues], [
            ("Нет дисциплин, которые формируют РО2", True), ("В плане есть коды, которых нет в паспорте: РО4", True),
            ("Дисциплины без результатов обучения: 1", True)])
        mentioned = parse(lines("Результаты обучения", "РО3–РО5. Владеет профессиональной лексикой"))
        self.assertFalse(rules.outcome_issues(plan, courses, known, mentioned, "")[1].strict,
                         "РО4 в паспорте есть, но формулировка не прочитана: решает человек")

    def test_other_program_is_compared(self):
        files = demo.build(self.dir, clean=True)
        files["compare"] = [self.csv("M1;Анализ данных;БД;ВК;1;5;;;", "M2;История Казахстана;ООД;ОК;1;5;;;",
                                     "M3;Квантовая оптика;ПД;ВК;1;5;;;", name="магистратура.csv")]
        found = self.finding(self.run_agent(files), "и в другой программе: 1")
        self.assertIn("«Анализ данных» (строка 34) и «Анализ данных» (строка 2)", found.evidence)


class DocumentTest(Base):
    def test_values_are_found_in_any_layout(self):
        layouts = {
            "две колонки": grid("3 | Кредиты (ECTS) | 5", "4 | Часы | 150"),
            "четыре колонки": grid("Кредиты | 5 | Часы | 150"),
            "подпись не в первой графе": grid("Факультет | ИТ | Кредиты | 5", "Курс | 2 | Часы | 150"),
            "дисциплина одной строкой": grid("Код | Дисциплина | Кредиты | Часы", "IS1 | Сети | 5 | 150"),
            "шапка в два этажа": grid("Дисциплина | Кредиты | Часы", " | Кредиты | Часы", "Сети | 5 | 150"),
            "строка с двоеточием": lines("2. Кредиты: 5", "Часы: 150"),
            "абзац с переносами": lines("Кредиты: 5\nЧасы: 150"),
            "строка PDF": lines("Кредиты 5", "Часы 150", place="с."),
            "пары в строке PDF": lines("Кредиты 5 Часы 150", place="с."),
            "подпись PDF на двух строках": lines("Объем в", "кредитах 5", "Общий объем", "часов 150", place="с."),
        }
        for name, blocks in layouts.items():
            with self.subTest(name):
                doc = parse(blocks)
                self.assertEqual((doc.text("кредиты"), doc.text("часы")), ("5", "150"))

    def test_syllabus_in_one_table(self):
        doc = parse(grid("1 | Код и название дисциплины | IS2208 Базы данных", "2 | Кредиты/часы | 5/150",
                         "3 | Результаты обучения | РО3, РО4", "4 | Содержание дисциплины | Модель; Нормализация\nSQL",
                         "5 | Политика оценки | 60/40", "6 | Литература | Учебник"))
        self.assertEqual(doc.text("дисциплина"), "IS2208 Базы данных")
        self.assertEqual([t.text for t in documents.topics(doc)], ["Модель", "Нормализация", "SQL"])
        self.assertEqual(rules.missing_fields(doc, ["кредиты", "темы", "оценивание", "литература"], "", "", ""), [])

    def test_longer_labels_are_understood_but_topics_are_not_labels(self):
        doc = parse(lines("Язык обучения Казахский", "4. Ожидаемые результаты обучения по дисциплине", "РО2", "Темы",
                          "Критерии оценивания моделей", place="с."))
        self.assertEqual(doc.text("язык обучения"), "Казахский")
        self.assertEqual(documents.outcome_codes(doc.sections["результаты обучения"][-1].text, True), (2,))
        self.assertNotIn("оценивание", doc.sections)
        self.assertEqual([t.text for t in documents.topics(doc)], ["Критерии оценивания моделей"])

    def test_passport_list_with_section_rows(self):
        doc = parse(grid("Код | Дисциплина | Кредиты", "Вузовский компонент | | ", "A1 | Физика | 5",
                         "Код | Дисциплина | Кредиты", "Компонент по выбору | | ", "A2 | Химия | 5", "A3 | | 5",
                         " | Итого | 10"))
        listed = documents.listed_disciplines(doc, WORDS)
        self.assertEqual([(d.code, d.name, d.credits, d.component) for d in listed],
                         [("A1", "Физика", 5, "ВК"), ("A2", "Химия", 5, "КВ")], "повтор шапки — не дисциплина")
        self.assertEqual([b.place for b in doc.unread], ["таблица 1, строка 7"])

    def test_topics_skip_header_and_numbers(self):
        doc = parse([*lines("Темы"), *grid("№ | Тема | Часы", "1 | Нормализация | 2"), *lines("Литература", "Учебник")])
        self.assertEqual([t.text for t in documents.topics(doc)], ["Нормализация"])
        listed = parse(lines("Темы", "Тема 1. Нормализация", place="с."))
        self.assertEqual([t.text for t in documents.topics(listed)], ["Нормализация"])

    def test_outcomes_in_any_layout(self):
        first, second = "Применяет методы анализа", "Проектирует базы данных"
        layouts = {
            "абзацы": lines(f"РО1. {first}.", f"РО2. {second}."),
            "один абзац": lines(f"РО1 {first}; РО2 {second}."),
            "подпункты": lines(f"РО1.1 {first}", f"РО2.1 {second}"),
            "номера без РО": lines("Результаты обучения", f"1. {first}", f"2) {second}"),
            "строки таблицы": grid("№ | Код | Результат", f"1 | РО1 | {first}", f"2 | РО2 | {second}"),
            "столбцы таблицы": grid("РО1 | РО2", f"{first} | {second}"),
            "казахский код": lines(f"ОН1. {first}", f"ОН2. {second}"),
            "PDF, перенос": lines("Результаты обучения", "РО1. Применяет методы", "анализа", f"РО2. {second}",
                                  place="с."),
        }
        for name, blocks in layouts.items():
            with self.subTest(name):
                self.assertEqual(outcomes(blocks), {1: first, 2: second})
        apart = lines("Результаты обучения", "РО1 РО2", "Применяет методы Проектирует базы", place="с.")
        self.assertEqual(outcomes(apart), {}, "коды отдельно от формулировок: не угадываем")

    def test_codes_and_semesters(self):
        self.assertEqual(documents.outcome_codes("РО1, РО 3–РО5; 7"), (1, 3, 4, 5, 7))
        self.assertEqual(documents.outcome_codes("РО-2 на неделе 5, ОН 4", prefix_required=True), (2, 4))
        cases = {"1–2": (1, 2), "3 семестр": (3,), "01.02.2027": (), "2 курс, 1 семестр": (3,),
                 "2 курс, 3 семестр": (3,), "5 (2026/2027)": (5,)}
        self.assertEqual({t: documents.semesters(t) for t in cases}, cases)

    def test_empty_section_differs_from_missing(self):
        doc = parse(lines("Темы", "Литература", "Учебник"))
        issue = rules.missing_fields(doc, ["темы", "литература", "оценивание"], "силлабус", "", "силлабусе")[0]
        self.assertEqual((issue.evidence, issue.strict), ("нет в тексте: оценивание; без содержания: темы", False))

    def test_topic_overlap_boundary(self):
        def syllabus(name, themes):
            return parse(lines("Темы", *themes)), rules.Match(name, "", name, None)
        common = ["Нормализация таблиц", "Транзакции", "Индексы"]
        first = syllabus("а", [*common, "Репликация", "Резервное копирование"])
        pair = [first, syllabus("б", [*common, "Оптика", "Механика", "Акустика"])]
        for share, count in ((60, 1), (61, 0)):                       # 3 из 5 тем меньшего силлабуса — ровно 60 %
            self.assertEqual(len(rules.similar_topics(pair, 80, Decimal(share), "")), count, share)

    def test_cancelled_acts(self):
        cases = {"Приказ № 604 от 31.10.2018": [True], "2018 жылғы 31 қазандағы № 604 бұйрық": [True],
                 "см. приказ № 604": [False], "Приказ ректора № 604 от 01.02.2026": [],
                 "Приказ № 6041 от 31.10.2018": [], "Приказ от 20.07.2022 № 2": []}
        for text, strict in cases.items():
            issues = rules.act_issues(documents.Document("с.docx", [Block(text, "абзац 1")]), "силлабус", ACTS)
            self.assertEqual([i.strict for i in issues], strict, text)

    def test_approval_date(self):
        for text, count in (("28.05.2026", 0), ("16.11.2026", 0), ("17.11.2026", 1), ("в мае", 1)):
            doc = parse(lines(f"Дата утверждения: {text}"))
            self.assertEqual(len(rules.approval_issue(doc, demo.TODAY)), count, text)


class BadFilesTest(Base):
    def scan(self, name):
        writer, path = PdfWriter(), self.dir / name
        writer.add_blank_page(200, 200)
        writer.write(path)
        return path

    def broken(self, name):
        path = self.dir / name
        path.write_bytes(b"not a document")
        return path

    def test_passport_errors_name_file_and_action(self):
        plan = self.csv("A1;Первая;БД;ВК;1;5;;РО1;")
        for path in (self.scan("скан.pdf"), self.broken("битый.docx")):
            with self.assertRaisesRegex(InputError, f"{path.name}.*сохраните его как DOCX"):
                self.run_agent({"passport": [path], "curriculum": [plan]})
        other = save_docx(self.dir / "письмо.docx", "Письмо", [("", ["Добрый день"])])
        with self.assertRaisesRegex(InputError, "письмо.docx.*не похож на паспорт"):
            self.run_agent({"passport": [other], "curriculum": [plan]})

    def test_plan_errors_name_file_and_action(self):
        cases = (("план.csv.*Кредиты.*Переименуйте", "Дисциплина;Семестр\nПервая;1"),
                 ("план.csv.*Заполните колонку «Кредиты»", f"{HEAD}\nA1;Первая;БД;ВК;1;;;;"),
                 ("план.csv", ""), ("план.csv", HEAD))
        for message, text in cases:
            with self.subTest(text), self.assertRaisesRegex(InputError, message):
                self.run_agent({"passport": [self.passport()], "curriculum": [self.csv(head=text)]})

    def test_bad_syllabus_does_not_stop_the_rest(self):
        files = demo.build(self.dir, clean=True)
        files["syllabi"] += [self.scan("Силлабус скан.pdf"), self.broken("Силлабус битый.docx")]
        result = self.run_agent(files)
        self.assertEqual((result.metrics[3].value, result.findings), ("6", []))
        rows = str(next(t for t in result.tables if t.title == "Не проверено").rows)
        self.assertIn("скан без текста", rows)
        self.assertIn("Силлабус битый.docx", rows)

    def test_syllabus_without_a_name_is_not_checked(self):
        files = demo.build(self.dir, clean=True)
        files["syllabi"] = [save_docx(self.dir / f"{name}.docx", "Программа", [("", ["Кредиты: 5", *extra])])
                            for name, extra in (("Документ 1", []), ("Базы данных", []), ("К", ["Дисциплина: Оптика"]))]
        result = self.run_agent(files)
        self.assertIn("«Документ 1.docx» и план', 'название и код дисциплины не прочитаны", str(result.tables[-1].rows))
        self.assertIn("«Оптика»", self.finding(result, "Дисциплины силлабуса нет в плане").evidence)
        matching = next(m for m in result.metrics if m.label == "Силлабусы")
        self.assertEqual(matching.value, "3")

    def test_minimal_plan_in_cp1251_with_extra_columns(self):
        path = self.csv("Первая;5;x", "Вторая;5;y", head="Наименование дисциплины;Кредиты ECTS;Примечание",
                        encoding="cp1251")
        result = self.run_agent({"passport": [self.passport("10")], "curriculum": [path]}, total="10")
        rows = str(result.tables[-1].rows)
        for part in ("Часы дисциплин", "Порядок пререквизитов", "Кредиты по годам", "нет колонки «РО»", "Силлабусы"):
            self.assertIn(part, rows)
        self.assertEqual([f.title for f in result.findings if "редит" in f.title and "паспорте" not in f.title], [])

    def test_own_dictionary_and_acts_replace_built_in(self):
        files = demo.build(self.dir)
        files["acts"] = [self.csv("999;01.01.2020;Приказ;другой приказ;—", name="акты.csv",
                                  head="Номер;Дата;Название;Чем отменён;Источник")]
        result = self.run_agent(files)
        self.assertFalse([f for f in result.findings if "утратил силу" in f.title])
        files["words"] = [self.csv("поле;темы;темы", name="слова.csv", head="Группа;Название;Варианты")]
        with self.assertRaisesRegex(InputError, "слова.csv.*нет групп"):
            self.run_agent(files)

    def test_same_findings_are_collapsed_and_listed_in_file(self):
        result = self.run_plan(*(f"A{n};Дисциплина {n};БД;ВК;1;5;100;РО1;" for n in range(1, 21)))
        found = self.finding(result, "Часы не соответствуют кредитам: 20")
        self.assertIn("«Дисциплина 1» 5 × 30 = 150 часов, в плане 100 (план.csv, строка 2)", found.evidence)
        self.assertTrue(found.evidence.endswith("и ещё 14"))
        text = "\n".join(b.text for b in read_blocks(self.out / "Протокол предпроверки.docx"))
        self.assertEqual(text.count("5 × 30 = 150 часов, в плане 100"), 20)

    def test_screen_shows_requested_number_and_file_shows_all(self):
        result = self.run_agent(demo.build(self.dir), top="4")
        self.assertEqual(len(result.findings), 4)
        self.assertIn("4 из 10 замечаний, остальные — в протоколе", result.notes[0])
        text = "\n".join(b.text for b in read_blocks(self.out / "Протокол предпроверки.docx"))
        self.assertTrue(all(evidence in text for _, evidence, _ in PLANTED))


class AiTest(Base):
    GOOD = {"kind": "outcome_unclear", "document": "паспорт",
            "quote": "Анализирует требования и проектирует информационные системы",
            "comment": "Не видно, каким способом студент покажет результат."}

    def ask(self, *remarks, files=None):
        answer = json.dumps({"remarks": list(remarks)}, ensure_ascii=False)
        with mock.patch.object(AI, "_claude", return_value=answer) as call:
            result = self.run_agent(files or demo.build(self.dir, clean=True), ai=AI(mode="claude"))
        return result, call.call_args.args[1]

    def test_good_remark_is_shown_as_a_hint(self):
        result, _ = self.ask(self.GOOD)
        self.assertEqual(len(result.findings), 1)
        found = result.findings[0]
        self.assertTrue(found.title.startswith("Возможно"))
        self.assertTrue(found.detail.startswith(module.DOUBT))
        self.assertIn(self.GOOD["quote"], found.evidence)
        self.assertRegex(found.source, r"Паспорт программы.docx, абзац \d+")
        self.assertEqual(result.metrics[1].value, "0", "ИИ не добавляет расхождений по правилу")

    def test_remarks_that_contradict_documents_are_dropped(self):
        result, _ = self.ask({**self.GOOD, "quote": "Студент управляет космическими аппаратами"},
                             {**self.GOOD, "document": "силлабус 99"},
                             {**self.GOOD, "comment": "Нужно 777 кредитов."}, {**self.GOOD, "comment": " "})
        self.assertEqual(result.findings, [])
        self.assertEqual(result.metrics[0].value, "240")

    def test_no_answer_is_said_aloud(self):
        with mock.patch.object(AI, "_claude", return_value="не json"):
            result = self.run_agent(demo.build(self.dir), ai=AI(mode="claude"))
        self.assertEqual(len(result.findings), 10)
        self.assertIn("ИИ не использован", str(result.tables))

    def test_authors_do_not_reach_the_model(self):
        files = demo.build(self.dir, clean=True)
        files["syllabi"] = [save_docx(self.dir / "Силлабус Образцов.docx", "Силлабус", [
            ("", ["Дисциплина: Базы данных", "Автор: Образцов Пример"]),
            ("Темы", ["Метод Образцов для выборки", "Индексы"])]),
            save_docx(self.dir / "Образцов П.docx", "Программа", [("Темы", ["Репликация"])])]
        _, sent = self.ask(files=files)
        self.assertNotIn("Образцов", sent)
        for part in ("Индексы", "Репликация"):
            self.assertIn(part, sent)


if __name__ == "__main__":
    unittest.main()
