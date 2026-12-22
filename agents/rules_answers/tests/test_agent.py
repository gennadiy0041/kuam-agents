"""Ответы по правилам: показ, качество поиска на отдельном наборе, расхождения, пороги и неудобные файлы."""

import csv
import datetime as dt
import json
import os
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

import docx
import openpyxl

from agents.rules_answers import agent as module
from agents.rules_answers import demo
from agents.rules_answers.clauses import Clause, approved, split
from agents.rules_answers.report import LABEL, QUOTE, quote
from agents.rules_answers.rules import (CHECK, CONFLICT, FOUND, NONE, Index, Limits, answer, disagree, group, say, values,
                                        wanted)
from agents.rules_answers.words import Dictionary, is_kazakh
from kuam_core.ai import AI
from kuam_core.contract import Context, InputError
from kuam_core.docs import Block, read_blocks
from kuam_core.norms import Norms
from kuam_core.runner import check_params, temp_runner

FOLDER = Path(module.__file__).parent
TESTS = Path(__file__).parent
LIMITS = Limits(0.65, 0.40, 0.05)
BOOK = module._dictionary([])

# Ответы показа, найденные человеком в документах: строка файла → итог и пункт (для вариантов — нужный среди них)
LEAVE_VS_MEMO, FEE, APPEAL = {"п. 2.2", "строка 5"}, {"п. 2.1", "строка 24"}, {"п. 4.1", "строка 21"}
BY_HAND = {5: (CONFLICT, LEAVE_VS_MEMO), 6: (FOUND, {"п. 3.1"}), 7: (CONFLICT, FEE), 8: (NONE, set()),
           9: (CHECK, {"п. 3.2"}), 10: (FOUND, {"строка 14"}), 11: (CONFLICT, LEAVE_VS_MEMO), 12: (FOUND, {"п. 3.1"}),
           13: (FOUND, {"п. 1.2"}), 14: (FOUND, {"строка 8"}), 15: (NONE, set()), 16: (CHECK, {"п. 4.1"}),
           17: (FOUND, {"п. 1.1"}), 18: (CONFLICT, LEAVE_VS_MEMO), 19: (CONFLICT, APPEAL), 21: (NONE, set()),
           22: (FOUND, {"п. 3.1"}), 23: (FOUND, {"строка 11"}), 24: (FOUND, {"п. 2.4"}), 25: (CONFLICT, FEE),
           26: (FOUND, {"п. 2.1"}), 27: (NONE, set()), 28: (CHECK, {"строка 17"}), 29: (FOUND, {"п. 1.2"}),
           30: (FOUND, {"п. 4.2"}), 31: (FOUND, {"п. 3.1"}), 32: (CONFLICT, APPEAL), 33: (NONE, set()),
           34: (FOUND, {"п. 3.2"}), 35: (FOUND, {"п. 2.3"}), 36: (NONE, set()), 37: (FOUND, {"п. 1.3"}),
           38: (FOUND, {"п. 3.1"}), 39: (CHECK, {"п. 5.1"}), 40: (FOUND, {"п. 5.1"}), 41: (NONE, set())}


def clause(text: str, document: str = "А", place: str = "п. 1") -> Clause:
    return Clause(document, place, text)


def ask(question: str, *clauses: Clause, limits: Limits = LIMITS, book: Dictionary = BOOK):
    return answer(question, 1, Index(list(clauses), book), limits)


def blocks(text: str) -> list[Block]:
    return [Block(line, f"абзац {i}") for i, line in enumerate(text.strip().splitlines(), start=1)]


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def file(self, name: str, text: str, encoding: str = "utf-8") -> Path:
        path = self.dir / name
        path.write_bytes(text.encode(encoding))
        return path

    def run_agent(self, documents=None, questions=None, params=None, **more):
        inputs = demo.files(Path(tempfile.mkdtemp(dir=self.dir)))
        inputs |= {k: v for k, v in (("documents", documents), ("questions", questions and [questions])) if v} | more
        ctx = Context(Path(tempfile.mkdtemp(dir=self.dir)), demo.TODAY, AI(mode="off"), norms=Norms.load(FOLDER))
        result = module.AGENT.run(inputs, check_params(module.AGENT.manifest.params, params or {}), ctx)
        result.check()
        return result

    def outcomes(self, *args, **kwargs) -> dict[int, str]:
        return {r[0]: r[2] for r in self.run_agent(*args, **kwargs).tables[0].rows}


class DemoTest(Case):
    def test_every_question_matches_the_answer_found_by_hand(self):
        rows = {r[0]: r for r in self.run_agent().tables[0].rows}
        self.assertEqual(list(rows), list(BY_HAND), "строка 20 без вопроса")
        for row, (outcome, places) in BY_HAND.items():
            shown = {line.rsplit("», ")[1] for line in rows[row][3].splitlines()} if rows[row][3] != "—" else set()
            self.assertEqual(rows[row][2], outcome, rows[row][1])
            self.assertTrue(places <= shown if outcome in (CONFLICT, CHECK) else places == shown, (rows[row][1], shown))

    def test_numbers_on_screen_and_no_ai(self):
        runner = temp_runner({"rules_answers": module.AGENT})
        self.addCleanup(runner.close)
        with mock.patch.dict(os.environ, {"KUAM_AI": "local", "KUAM_AI_MODEL": "test"}), \
                mock.patch.object(AI, "_local") as local, mock.patch.object(AI, "_claude") as claude:
            run_id = runner.demo("rules_answers", "тест")
        local.assert_not_called()
        claude.assert_not_called()
        self.assertEqual(runner.store.run(run_id)["error"] or "", "")
        result = runner.result(run_id)
        # посчитано по BY_HAND: 18 + 4 + 7 + 7 = 36 вопросов, ещё одна строка пустая
        expected = Counter(outcome for outcome, _ in BY_HAND.values())
        self.assertEqual([expected[o] for o in (FOUND, CHECK, CONFLICT, NONE)], [18, 4, 7, 7])
        self.assertEqual([m["value"] for m in result["metrics"]], ["18", "4", "7", "7"])
        self.assertEqual([(b["label"], b["value"]) for b in result["charts"][1]["bars"]][:2],
                         [("Сколько раз можно пересдать экзамен с FX?", 4),
                          ("Можно ли оформить свободное посещение, если я работаю?", 3)])
        self.assertEqual([len(t["rows"]) for t in result["tables"][:4]], [36, 4, 3, 4])
        self.assertEqual(len(result["dialogs"][0]["turns"]), 8)
        self.assertEqual(result["files"], ["Журнал ответов.xlsx", "Черновики ответов.docx", "Вопросы к правилам.docx"])
        self.assertNotIn("Образцов", json.dumps(result, ensure_ascii=False), "ФИО из вопроса скрыто")

    def test_three_conflicts_with_both_values(self):
        table = next(t for t in self.run_agent().tables if t.title == "Где документы расходятся")
        plain = lambda text: text.replace("\u00a0", " ")
        self.assertEqual({r[0]: ({plain(r[3]), plain(r[6])}, r[7]) for r in table.rows}, {
            "Академический отпуск": ({"1 февраля, 15 сентября", "1 марта, 15 октября"}, 3),
            "Общежитие": ({"12 000 тенге", "15 000 тенге"}, 2),
            "Апелляция": ({"1 рабочий день", "3 рабочих дня"}, 2)})
        self.assertTrue(all("2026)" in r[8] and "02.09.2024" in r[8] for r in table.rows), "видно, какой документ новее")

    def test_quotes_are_verbatim(self):
        """Каждая цитата целиком есть в исходном файле, который прочитан без кода агента."""
        files = demo.files(self.dir)["documents"]
        raw = {p.name: p.read_text(encoding="utf-8-sig") if p.suffix == ".txt" else
               "\n".join(x.text for x in docx.Document(str(p)).paragraphs) for p in files}
        checked = 0
        for r in self.run_agent().tables[0].rows:
            if r[2] == FOUND:
                name = r[3][1:].split("»")[0]
                self.assertIn(r[4], raw[name])
                checked += 1
        self.assertEqual(checked, 18)

    def test_files_open_and_letters_are_ready(self):
        result = self.run_agent(params={"sign": "Центр обслуживания"})
        book = openpyxl.load_workbook(result.files[0])
        self.assertEqual(book.sheetnames, ["Вопросы и ответы", "Вопросы без ответа", "Где документы расходятся",
                                           "Что спрашивают чаще", "Какие документы прочитаны"])
        text = "\n".join(p.text for p in docx.Document(str(result.files[1])).paragraphs)
        # 18 найденных: FX спросили 4 раза на двух языках → 15 тем и 16 писем
        self.assertEqual((text.count("Здравствуйте!"), text.count("Сәлеметсіз бе!")), (13, 3))
        self.assertEqual(text.count("Центр обслуживания\n") + text.endswith("Центр обслуживания"), 13)
        self.assertIn("Ваш вопрос: «Я потерял студенческий билет.", text)
        self.assertIn("3.1-тармақ", text)
        self.assertEqual(len(docx.Document(str(result.files[2])).tables), 4)


class QualityTest(Case):
    def measure(self, name: str) -> Counter:
        files = demo.files(self.dir)["documents"]
        sets = {"показ": [c for p in files for c in split(p.name, read_blocks(p))]}
        for key, file in (("приказ 152", "prikaz_152_ru.txt"), ("приказ 152, казахский текст", "prikaz_152_kk.txt")):
            sets[key] = split("prikaz", read_blocks(TESTS / file))
        indexes, result = {k: Index(v, BOOK) for k, v in sets.items()}, Counter()
        with open(TESTS / name, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f, delimiter=";"):
                question = LABEL.sub(" ", module._clean(r["Вопрос"], BOOK))              # как в работе: имена уже скрыты
                a, places = answer(question, 1, indexes[r["Набор"]], LIMITS), r["Место"].split("|")
                right = [h.clause.place in places and h.clause.document.startswith(tuple(r["Документ"].split("|")))
                         for h in a.hits]
                if places == ["нет"]:
                    result[{NONE: "верно", CHECK: "лишний вариант"}.get(a.outcome, "ложный ответ")] += 1
                elif a.outcome in (FOUND, CONFLICT):
                    result["верно" if right[0] else "ложный ответ"] += 1
                else:
                    result["пропущен" if a.outcome == NONE else "среди вариантов" if any(right) else "варианты не те"] += 1
        return result

    def test_control_set_is_not_worse_than_in_readme(self):
        """48 вопросов, составленных до проверки. Первый слепой прогон: верно 29, среди вариантов 14, ложных 0."""
        got = self.measure("control.csv")
        self.assertEqual(sum(got.values()), 48)
        self.assertEqual(got["ложный ответ"], 0, got)
        self.assertGreaterEqual(got["верно"], 33, got)
        self.assertGreaterEqual(got["верно"] + got["среди вариантов"], 43, got)

    def test_tuning_set_has_no_false_answers(self):
        got = self.measure("tuning.csv")
        self.assertEqual((sum(got.values()), got["ложный ответ"]), (214, 0), got)
        self.assertGreaterEqual(got["верно"], 130, got)

    def test_trap_questions_get_no_confident_answer(self):
        """165 вопросов независимой проверки, на 124 из них ответа в документах показа нет: «как получить стипендию»."""
        got = self.measure("verify.csv")
        self.assertEqual((sum(got.values()), got["ложный ответ"]), (165, 0), got)
        self.assertGreaterEqual(got["верно"], 43, got)


class SplitTest(unittest.TestCase):
    def test_numbered_document(self):
        parts = split("П.docx", blocks("""
УТВЕРЖДЕНО решением от 28.08.2026, протокол № 1
Глава 1. Перевод
1. Перевод проводится в каникулы.
Заявление подают в офис регистратора.
2. К заявлению прилагают:
1) транскрипт;
2) копию удостоверения.
Сноска. Пункт 2 в редакции приказа от 01.01.2020."""))
        self.assertEqual([(c.place, c.text.count("\n"), c.section) for c in parts],
                         [("п. 1", 1, "Глава 1. Перевод"), ("п. 2", 2, "Глава 1. Перевод")])

    def test_heading_before_table_and_date_in_quotes(self):
        parts = split("П.docx", [Block("«05» сентября 2025 г.", "абзац 1"), Block("1.10 Вход по пропускам.", "абзац 2"),
                                 Block("3. Сроки обслуживания", "абзац 3"), Block("Услуга | Срок", "таблица 1, строка 1", ("Услуга", "Срок")),
                                 Block("Справка | 1 день", "таблица 1, строка 2", ("Справка", "1 день"))])
        self.assertEqual([(c.place, c.section) for c in parts], [("п. 1.10", ""), ("таблица 1, строка 2", "3. Сроки обслуживания")])
        self.assertEqual(approved([Block("«05» сентября 2025 г.", "абзац 1")]), dt.date(2025, 9, 5))

    def test_document_without_numbers_and_table_rows(self):
        parts = split("Памятка.txt", [Block("Стипендия", "строка 1"), Block("Стипендию перечисляют до 25 числа.", "строка 2"),
                                      Block("Форма; Время", "таблица 1, строка 1", ("Форма", "Время")),
                                      Block("Устный; 20 минут", "таблица 1, строка 2", ("Устный", "20 минут"))])
        self.assertEqual([(c.place, c.text) for c in parts], [("строка 2", "Стипендию перечисляют до 25 числа."),
                                                              ("таблица 1, строка 2", "Форма: Устный; Время: 20 минут")])

    def test_long_list_is_cut_into_items_and_official_text_is_whole(self):
        for name, day in (("prikaz_152_ru.txt", dt.date(2023, 4, 4)), ("prikaz_152_kk.txt", dt.date(2023, 4, 5))):
            source = read_blocks(TESTS / name)
            parts = split(name, source)
            numbers = {c.place.split(",")[0] for c in parts if c.place.startswith("п. ")}
            self.assertEqual(numbers, {f"п. {n}" for n in range(1, 58)}, "в приказе 57 пунктов")
            self.assertTrue(any(c.place == "п. 2, пп. 4" for c in parts))
            self.assertEqual(approved(source), day, "дата редакции из сноски в начале файла")

    def test_pdf_lines_are_joined(self):
        lines = ["Положение", "1. Заявление подаётся не позднее 15 сентября", "в осеннем семестре.", "1", "2. Приказ издают за 3 дня."]
        parts = split("П.pdf", [Block(t, "с. 1") for t in lines])
        self.assertEqual(parts[0].text, "1. Заявление подаётся не позднее 15 сентября в осеннем семестре.")
        self.assertEqual([c.place for c in parts], ["п. 1", "п. 2"])


class WordsTest(unittest.TestCase):
    def test_slang_typos_and_kazakh_mean_the_same(self):
        one = BOOK.terms("академический отпуск")
        for text in ("академка", "академ отпуск", "академического отпуска", "академиялық демалысқа", "академиялык демалыс"):
            self.assertEqual(BOOK.terms(text), one, text)
        rule = clause("Заявление на апелляцию подают в течение 3 рабочих дней.")
        self.assertEqual(ask("за сколько дней подать апеляцию", rule).outcome, FOUND, "одна опечатка")

    def test_language(self):
        self.assertTrue(is_kazakh("Жатақхана ақысы қанша?"))
        self.assertTrue(is_kazakh("Стипендия кашан туседи?"))
        self.assertFalse(is_kazakh("Когда стипендия?"))


class RulesTest(unittest.TestCase):
    def test_values_and_disagreement(self):
        self.assertEqual(values("до 15 сентября и 01.02.2027"), {"дата": {("09", "15"), ("02", "01")}})
        self.assertEqual(values("в течение 2 недель"), values("14 календарных дней"))
        self.assertEqual(say("срок", {("1", "рабочих дней")}), "1\u00a0рабочий день")
        self.assertEqual([wanted(q) for q in ("Когда сессия?", "Сколько стоит?", "Сколько раз?", "Кто решает?")],
                         ["срок", "сумма", "число", ""])
        self.assertIsNone(disagree("срок", "до 1 марта", "до 1 марта и 1 октября"), "часть сроков — не спор")
        self.assertIsNone(disagree("срок", "3 рабочих дня", "до 25 числа"))
        self.assertTrue(disagree("срок", "3 рабочих дня", "5 рабочих дней"))

    def test_clause_numbers_and_gpa_are_not_dates(self):
        for text in ("2.10. Заявление подаётся в деканат.", "3.12 Перевод оформляет деканат", "согласно пункту 2.10",
                     "1.20-тармақ бойынша", "2.5. Общие положения"):
            self.assertEqual(values(text), {}, text)
        self.assertEqual(values("GPA не ниже 2.50"), {"число": {("2,5", "GPA")}})
        self.assertEqual(values("с 9.00 до 18:30"), {"время": {("09", "00"), ("18", "30")}})
        self.assertEqual(values("айдың 25-күніне дейін"), values("до 25 числа"))
        rule = clause("2.10. Заявление о переводе подаётся в деканат.", place="п. 2.10")
        self.assertNotEqual(ask("Когда подать заявление о переводе?", rule).outcome, FOUND)

    def test_same_term_in_other_units_is_not_a_conflict(self):
        for one, two in (("12 месяцев", "1 года"), ("2 часов", "120 минут"), ("24 часов", "1 дня"), ("2 недель", "14 дней")):
            self.assertIsNone(disagree("срок", f"не более {one}", f"не более {two}"), (one, two))
        for one, two in (("до 25 числа", "до 20 числа"), ("GPA не ниже 2,0", "средний балл не ниже 2,33"), ("до 23:00", "до 22.00")):
            self.assertTrue(disagree("", one, two), (one, two))

    def test_confident_answer_needs_what_was_asked(self):
        """Тема совпала, но спросили о другом: готового ответа быть не должно."""
        pay = clause("Стипендию перечисляют на карту до 25 числа каждого месяца.")
        summer = clause("Запись на летний семестр проводится до 10 июня.")
        away = clause("Перевод из другого вуза проводится в период каникул.")
        sheet = clause("После отчисления обучающийся сдаёт обходной лист.")
        library = clause("Библиотека работает с 9.00 до 18.00.")
        for question, rule in (("Как получить стипендию?", pay), ("Кому платят стипендию?", pay), ("Когда стипендия магистрантам?", pay),
                               ("Когда начинается летний семестр?", summer), ("Когда летний семестр?", summer),
                               ("Можно ли перевестись от вас в другой университет?", away), ("Сколько длятся каникулы?", away),
                               ("Где взять обходной лист?", sheet), ("Кто подписывает обходной лист?", sheet),
                               ("Где находится библиотека?", library)):
            self.assertNotEqual(ask(question, rule).outcome, FOUND, question)
        for question, rule in (("Когда стипендия?", pay), ("скока числа стипендия, до какого?", pay), ("До скольки работает библиотека?", library),
                               ("До какого числа запись на летний семестр?", summer), ("Можно перевестись из другого вуза?", away)):
            self.assertEqual(ask(question, rule).outcome, FOUND, question)

    def test_third_document_also_disagrees(self):
        rules = [clause(f"Заявление на апелляцию подаётся в течение {n} рабочих дней.", name) for n, name in ((3, "А"), (5, "В"))]
        rules.insert(1, clause("Заявление на апелляцию подают в течение 3 рабочих дней.", "Б"))
        self.assertEqual(ask("В течение скольких дней подать апелляцию?", *rules).outcome, CONFLICT)

    def test_two_language_versions_are_one_rule(self):
        ru = clause("Апелляция рассматривается в течение 2 рабочих дней.", "Правила", "п. 4")
        kk = clause("Апелляция 2 жұмыс күні ішінде қаралады.", "Ережелер", "п. 4")
        for question, own in (("Сколько дней рассматривают апелляцию?", ru), ("Апелляцияны неше күн қарайды?", kk)):
            found = ask(question, ru, kk)
            self.assertEqual((found.outcome, found.best.clause), (FOUND, own), question)

    def test_conflict_only_between_documents_about_one_thing(self):
        ours = clause("Заявление на апелляцию подаётся в течение 1 рабочего дня.", "А")
        other = clause("Заявление на апелляцию подают в течение 3 рабочих дней.", "Б")
        question = "В течение скольких дней подать апелляцию?"
        self.assertEqual(ask(question, ours, other).conflict[2:], ("1\u00a0рабочий день", "3\u00a0рабочих дня"))
        same = clause("Заявление на апелляцию подают в течение 1 рабочего дня.", "Б")
        self.assertEqual(ask(question, ours, same).outcome, FOUND)
        far = clause("Заявление о переводе рассматривается в течение 10 рабочих дней.", "Б")
        self.assertEqual(ask(question, ours, far).outcome, FOUND, "перевод и апелляция — разные темы")

    def test_threshold_borders(self):
        rule = clause("Стипендию перечисляют на карту до 25 числа каждого месяца.")
        others = [clause("Книги выдают на 14 дней.", place="п. 2"), clause("Экзамен длится 120 минут.", place="п. 3")]
        question = "До какого числа каждого месяца стипендия?"
        share = ask(question, rule, *others).best.share
        self.assertTrue(0 < share <= 1)
        self.assertEqual(ask("Когда стипендия придёт на карту мамы?", rule, *others, limits=Limits(0.1, 0.1, 0.05)).reason,
                         "в пункте нет слова «мамы»", "без одного слова готового ответа нет при любом пороге")
        for limits, outcome in ((Limits(share, 0.1, 0.05), FOUND), (Limits(share + 0.001, 0.1, 0.05), CHECK),
                                (Limits(1, share, 0.05), CHECK), (Limits(1, share + 0.001, 0.05), NONE)):
            self.assertEqual(ask(question, rule, *others, limits=limits).outcome, outcome, limits)

    def test_no_answer_when_the_main_word_is_missing(self):
        fee = clause("Проживание в общежитии стоит 12 000 тенге в месяц.")
        self.assertNotEqual(ask("Сколько стоит парковка в месяц?", fee).outcome, FOUND)
        self.assertEqual(ask("Как получить дубликат диплома?", fee).outcome, NONE)
        self.assertNotEqual(ask("Когда платить за общежитие?", clause("Общежитие оплачивает студент.")).outcome, FOUND,
                            "на «когда» нужен срок")

    def test_groups(self):
        rule = clause("Экзамен с оценкой FX можно пересдать один раз.")
        items = [ask(q, rule) for q in ("Можно пересдать FX?", "Как подключить вайфай?", "fx емтиханды қайта тапсыру",
                                        "Есть ли скидка для сирот?")]
        self.assertEqual([[a.question for a in g.answers] for g in group(items)][0],
                         ["Можно пересдать FX?", "fx емтиханды қайта тапсыру"])
        self.assertEqual(len(group(items)), 3)

    def test_long_quote_keeps_the_needed_part(self):
        filler = "Обучающийся соблюдает правила внутреннего распорядка университета. "
        long = clause("1. " + filler * 8 + "Гостей пускают до 21:00. " + filler * 8)
        found = ask("До скольки пускают гостей?", long)
        text = quote(found.best, found, Index([long], BOOK))
        self.assertIn("Гостей пускают до 21:00.", text)
        self.assertLessEqual(len(text), QUOTE + 4)
        self.assertIn(text.strip("… "), long.text)


class InputTest(Case):
    def test_text_file_and_kazakh_headers(self):
        self.assertEqual(self.outcomes(questions=self.file("в.txt", "Сколько раз можно пересдать FX?\n\nКогда выпускной?\n")),
                         {1: FOUND, 3: NONE})
        csv_file = self.file("с.csv", "Күні;Тілі;Сұрақ\nертең;қаз;Шәкіртақы қашан түседі?\n11.01.2027;рус;Когда стипендия?\n")
        result = self.run_agent(questions=csv_file)
        self.assertEqual([r[2] for r in result.tables[0].rows], [FOUND, FOUND])
        self.assertIn("строка 2", " ".join(result.notes), "непонятная дата названа")
        self.assertEqual(self.outcomes(questions=self.file("к.csv", "Обращение\nКогда стипендия?\n", "cp1251")), {2: FOUND})

    def test_workbook_with_title_merged_cells_and_blank_rows(self):
        book = openpyxl.Workbook()
        sheet = book.active
        for row in (["Обращения за январь"], [], ["№", "Дата", "Вопрос студента"], [1, dt.datetime(2027, 1, 11), "Когда стипендия?"],
                    [2, None, "Сколько длится летний семестр?"], ["Итого", 2, None]):
            sheet.append(row)
        sheet.merge_cells("B4:B5")
        book.create_sheet("Архив").append(["старое"])
        book.save(self.dir / "ж.xlsx")
        result = self.run_agent(questions=self.dir / "ж.xlsx")
        self.assertEqual([(r[0], r[2]) for r in result.tables[0].rows], [(4, FOUND), (5, FOUND)])
        self.assertTrue(any("Строки без вопроса: 1" in f.title and "6" in f.evidence for f in result.findings))

    def test_chat_file_total_row_and_thanks(self):
        asked = self.file("в.csv", "Вопрос\n1. Меня зовут Асель. Когда перечисляют стипендию?\nСпасибо!\nИтого: 2\n")
        result = self.run_agent(questions=asked)
        self.assertEqual([r[:3] for r in result.tables[0].rows], [[2, "Когда перечисляют стипендию?", FOUND]])
        self.assertIn("строка 3", next(f.evidence for f in result.findings if "Строки без вопроса" in f.title))
        self.assertTrue(result.summary.startswith("Разобран 1\u00a0вопрос: на 1 найден ответ с цитатой."), result.summary)

    def test_people_are_hidden_everywhere_and_the_answer_is_still_found(self):
        cases = (("Нурлан Образцов, группа ПО-24-1: как получить дубликат зачётки?", NONE, "Нурлан Образцов"),
                 ("Мен Үлгібай Айгеріммін, шәкіртақы қашан түседі?", FOUND, "Үлгібай Айгерім"),
                 ("ИИН 040512 500 123, когда перечисляют стипендию?", FOUND, "040512 500"),
                 ("Здравствуйте! Kim Olga, когда перечисляют стипендию?", FOUND, "Kim Olga"),
                 ("ИИН40512500123: когда перечисляют стипендию?", FOUND, "40512500"),
                 ("Образцова, когда перечисляют стипендию?", FOUND, "Образцова"),
                 ("Стипендия Примеровой когда придёт?", FOUND, "Примеровой"),
                 ("Меня зовут Асель Примерова-Образцова. Когда перечисляют стипендию?", FOUND, "Асель Примерова Образцова"),
                 ("Менің атым Үлгібай, шәкіртақы қашан түседі?", FOUND, "Үлгібай"))
        result = self.run_agent(questions=self.file("Вопросы_Образцова_Нурлана 040512500123.txt", "\n".join(c[0] for c in cases)))
        self.assertEqual([r[2] for r in result.tables[0].rows], [c[1] for c in cases])
        sheets = openpyxl.load_workbook(result.files[0]).worksheets
        papers = [docx.Document(str(path)) for path in result.files[1:]]
        shown = [repr(result), *(str(row) for s in sheets for row in s.iter_rows(values_only=True)),
                 *(p.text for d in papers for p in d.paragraphs),
                 *(c.text for d in papers for t in d.tables for row in t.rows for c in row.cells)]
        for secret in {word for c in cases for word in c[2].split()} | {"040512500123"}:
            self.assertFalse([text for text in shown if secret in text], secret)
        self.assertIn("«Вопросы [ФИО] [ИИН].txt»", result.findings[0].source)
        letters = "\n".join(p.text for p in papers[0].paragraphs)
        self.assertIn("Ваш вопрос: «Когда перечисляют стипендию?»", letters, "в письме студенту меток нет")
        self.assertIn("Сұрағыңыз: «Шәкіртақы қашан түседі?»", letters)

    def test_file_name_is_clean_in_the_error_too(self):
        with self.assertRaises(InputError) as caught:
            self.run_agent(questions=self.file("Образцова Асель.csv", "Вопрос\nСпасибо!\n"))
        self.assertIn("«[ФИО].csv»", str(caught.exception))

    def test_words_of_the_rules_are_not_taken_for_names(self):
        """«АКАДЕМИЧЕСКИЙ ОТПУСК» похож на фамилию с именем: без него агент уверенно отвечал про апелляцию."""
        asked = ("ДО КАКОГО ЧИСЛА МОЖНО ПОДАТЬ ЗАЯВЛЕНИЕ НА АКАДЕМИЧЕСКИЙ ОТПУСК?", "КОГДА СТИПЕНДИЯ", "Опоздал На Экзамен, допустят?")
        rows = self.run_agent(questions=self.file("в.txt", "\n".join(asked))).tables[0].rows
        self.assertEqual([(r[1], r[2]) for r in rows], list(zip(asked, (CONFLICT, FOUND, FOUND))))
        self.assertIn("п. 2.2", rows[0][3])
        for text in ("Какова продолжительность летнего семестра?", "Готов ли диплом?", "Басқа ЖОО-ға ауыссам, грант сақтала ма?",
                     "Целевой грант сохраняется?", "Можно ли сдать справку [копию]?"):
            self.assertEqual(LABEL.sub(" ", module._clean(text, BOOK)), text)
        self.assertEqual(module._clean("Долгов Пример, когда стипендия?", BOOK), "[ФИО], когда стипендия?", "бывает и фамилией")

    def test_many_questions_keep_the_screen_short(self):
        words = "аквапарк батут вертолёт гончар дельфин ёлка жираф зонт ирис йога кактус лыжи мяч нота опера".split()
        result = self.run_agent(questions=self.file("в.txt", "\n".join([f"Есть ли {w}?" for w in words] + ["Кто может восстановиться?"])))
        self.assertEqual(sum(f.title.startswith("Ответ не найден") for f in result.findings), 6)
        self.assertTrue(any(f.title.startswith("Проверить человеку") for f in result.findings), "не вытеснено с экрана")
        self.assertIn("Ещё 9", " ".join(result.notes))
        self.assertIn("Ещё 5\u00a0тем", result.drafts[-1].body)

    def test_bad_files_are_explained(self):
        for text, words in (("", "пустой"), ("Вопрос;Дата\n", "нет строк"), ("А;Б\n1;2\n", "Вопрос"), ("Вопрос;Дата\n???;1\n", "нет ни одного")):
            with self.assertRaisesRegex(InputError, words):
                self.run_agent(questions=self.file("плохой.csv", text))
        broken = self.file("битый.docx", "это не docx")
        with self.assertRaisesRegex(InputError, "повреждён"):
            self.run_agent(documents=[broken])

    def test_one_broken_document_does_not_hide_the_rest(self):
        good = demo.files(self.dir)["documents"][0]
        result = self.run_agent(documents=[self.file("битый.docx", "это не docx"), good],
                                questions=self.file("в.txt", "Сохраняется ли грант в академе?"))
        self.assertEqual(result.tables[0].rows[0][2], FOUND)
        self.assertEqual((result.findings[0].severity, result.findings[0].title), ("high", "Документ «битый.docx» не прочитан"))
        self.assertIn("Не прочитано документов: 1", result.summary)

    def test_own_words(self):
        asked = self.file("в.txt", "Когда дают степку?")
        self.assertEqual(self.outcomes(questions=asked), {1: NONE})
        own = self.file("слова.csv", "Понятие;Варианты\nстипендия;степка|стёпка\n")
        self.assertEqual(self.outcomes(questions=asked, synonyms=[own]), {1: FOUND})

    def test_same_document_twice_is_one_answer(self):
        exams = demo.files(self.dir)["documents"][1]
        copy = self.dir / "Копия.docx"
        copy.write_bytes(exams.read_bytes())
        self.assertEqual(self.outcomes(documents=[exams, copy], questions=self.file("в.txt", "Сколько раз пересдать FX?")), {1: FOUND})


if __name__ == "__main__":
    unittest.main()
