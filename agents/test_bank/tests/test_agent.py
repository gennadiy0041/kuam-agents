"""Тесты экспертизы тестовых заданий. Эталоны показа посчитаны отдельным скриптом, малые примеры — вручную."""

import json
import re
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import openpyxl

from agents.test_bank import agent as module
from agents.test_bank import demo, report, rules, stats
from kuam_core.ai import AI
from kuam_core.contract import Context, InputError
from kuam_core.docs import read_text
from kuam_core.norms import Norms
from kuam_core.runner import temp_runner

FOLDER = Path(module.__file__).parent
HEAD = "№;Вопрос;A;B;C;D;E;Ключ;Тема\n"
LIMITS = stats.Limits(50, 100, 10, Decimal(27), 0.1, 0.3, 0.2, 40, 5, 95, 25)
LETTER_KEY = re.compile(r"(?<![\w/])[A-E](?![\w/–])")              # одиночная буква варианта; «A–E» — не ключ


def question(n: int, key: str = "", topic: str = "Тема 1", options: str = "") -> str:
    """Чистый вопрос: ключи по очереди A, B, C, D, E."""
    options = options or ";".join(f"ответ {n}{x}" for x in "абвгд")
    return f"{n};Что означает понятие «{'ю' * n}»?;{options};{key or 'ABCDE'[n % 5]};{topic}\n"


def item(n: int, key: int | None = 0, options=("да", "нет", "иногда", "редко", "всегда"), text="", **extra) -> rules.Item:
    return rules.Item(n, str(n), str(n), text or f"вопрос {n}", list(options), key, "" if key is None else "ABCDE"[key], **extra)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.norms = Norms.load(FOLDER)

    def write(self, name: str, text: str, encoding: str = "utf-8") -> Path:
        path = self.dir / name
        path.write_bytes(text.encode(encoding))
        return path

    def run_agent(self, bank, head: str = HEAD, **files):
        inputs = {"bank": [bank if isinstance(bank, Path) else self.write("банк.csv", head + bank)]}
        inputs.update({key: [self.write(f"{key}.csv", text)] for key, text in files.items()})
        self.out = Path(tempfile.mkdtemp(dir=self.dir))
        result = module.AGENT.run(inputs, {"subject": ""}, Context(self.out, demo.TODAY, AI(mode="off"), norms=self.norms))
        result.check()
        return result

    def titles(self, result) -> list[str]:
        return [f.title for f in result.findings]


class DemoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        runner = temp_runner()
        run_id = runner.demo("test_bank", "тест")
        cls.run_info, cls.result = runner.store.run(run_id), runner.result(run_id)
        out = runner.run_dir(run_id) / "out"
        cls.note = read_text(out / report.NOTE_FILE)
        cls.book = openpyxl.load_workbook(out / report.FIX_FILE)
        runner.close()

    def test_planted_errors_are_found(self):
        self.assertEqual(self.run_info["status"], "done", self.run_info["error"])
        self.assertEqual([m["value"] for m in self.result["metrics"]], ["40", "6", "2", "2"])
        titles = [f["title"] for f in self.result["findings"]]
        for title in ("Вопрос 20: вероятно, неверный ключ", "Вопрос 32: вероятно, неверный ключ", "Вопрос 7: не указан ключ",
                      "Вопрос 15: ключ указывает на пустой вариант", "Вопрос 12: варианты ответа совпадают",
                      "Вопрос 25: повтор вопроса", "Верные ответы распределены по вариантам неравномерно",
                      "Тема «Информационная безопасность»: не хватает 2\u00a0заданий", "Вопрос 33: почти совпадает с другим вопросом",
                      "Вопрос 38: почти не различает уровень подготовки", "Вопрос 4: почти все отвечают верно"):
            self.assertIn(title, titles)
        self.assertEqual(len(titles), 15)              # и ничего лишнего
        fix = next(t for t in self.result["tables"] if t["title"] == "Исправить до экзамена")
        self.assertEqual([r[0] for r in fix["rows"]], ["7", "12", "15", "20", "25", "32"])

    def test_numbers_match_independent_count(self):
        """Числа получены в pandas по тем же файлам."""
        rows = {r[0]: r for r in next(t for t in self.result["tables"] if t["title"].startswith("Как вопросы"))["rows"]}
        self.assertEqual(rows["20"][2:], [119, 1, 23, "−0,23", "вероятно, неверный ключ"])
        self.assertEqual(rows["32"][2:], [119, 1, 32, "−0,35", "вероятно, неверный ключ"])
        self.assertEqual(rows["38"][2:], [120, 0, 34, "0,00", "почти не различает"])
        proof = next(f for f in self.result["findings"] if f["title"].startswith("Вопрос 20"))["evidence"].replace("\u00a0", " ")
        self.assertIn("верно 27 из 119 (23 %); сильные работы (36): другой вариант — 92 %, ключ — 6 %; "
                      "слабые работы (37): другой вариант — 54 %, ключ — 27 %", proof)
        verdicts = [r[-1] for r in rows.values()]
        self.assertEqual((verdicts.count("различает хорошо"), verdicts.count("различает удовлетворительно")), (21, 11))
        idle = next(f for f in self.result["findings"] if f["title"].startswith("Есть варианты"))
        self.assertIn("17\u00a0вопросов", idle["title"])
        self.assertTrue(idle["evidence"].endswith(": 24"))

    def test_keys_are_only_in_the_restricted_file(self):
        self.assertEqual(self.result["restricted"], [report.FIX_FILE])
        public = {k: v for k, v in self.result.items() if k not in ("files", "restricted")}
        public["tables"] = [t for t in public["tables"] if not t["title"].startswith("Правила")]
        for text in (json.dumps(public, ensure_ascii=False), self.note):
            self.assertEqual(LETTER_KEY.findall(text), [])
        self.assertIn("Номера не показаны", json.dumps(public, ensure_ascii=False))
        self.assertNotIn("Вопрос 22", json.dumps(public, ensure_ascii=False))          # верный ответ длиннее: номер — подсказка

    def test_restricted_book_tells_what_to_check(self):
        self.assertEqual(self.book.sheetnames, ["Правки", "Какой вариант проверить", "Выбор вариантов", "Ключи по буквам",
                                                "Темы банка"])
        rows = {r[0]: r for r in self.book["Какой вариант проверить"].iter_rows(values_only=True)}
        self.assertEqual(rows["20"][2:10], ("A", 6, 27, "−0,23", "C: DNS", 92, 54, "+0,33"))
        self.assertEqual(rows["15"][6], "C: Вопросительный знак")                       # ключа нет, но ответы подсказывают
        self.assertEqual([r[1] for r in self.book["Ключи по буквам"].iter_rows(min_row=6, values_only=True)], [7, 11, 15, 4, 1])

    def test_drafts(self):
        self.assertEqual([d["addressee"] for d in self.result["drafts"]],
                         [report.COMMISSION, report.AUTHORS, report.CENTER, report.AUTHORS])
        self.assertIn("7, 12, 15, 20, 25, 32", self.result["drafts"][2]["body"])


class KeyTest(Base):
    def key(self, text, options=("да", "нет", "иногда", "редко", ""), others=("B", "C")):
        return rules.read_key(text, list(options), rules.alphabet([text, *others]))

    def test_forms_of_the_key(self):
        for text, expected in (("B", 1), ("b)", 1), ("Вариант C", 2), ("2", 1), ("нет", 1), ("С", 2), ("В", 1)):
            self.assertEqual(self.key(text), (expected, "ok"), text)
        self.assertEqual(self.key("E"), (None, "empty"))
        self.assertEqual(self.key(" "), (None, "none"))
        self.assertEqual(self.key("F"), (None, "bad"))
        for text in ("A, C", "AC", "A и C", "1;3"):
            self.assertEqual(self.key(text), (None, "several"), text)

    def test_russian_letters(self):
        """В ряду А Б В Г Д буква «В» — третья, а среди A B C D E — вторая. Если смешаны оба ряда, не угадываем."""
        self.assertEqual(self.key("В", others=("А", "Б", "Г")), (2, "ok"))
        self.assertEqual(self.key("В", others=("A", "Б", "D")), (None, "bad"))

    def test_digit_that_is_also_an_answer(self):
        self.assertEqual(self.key("3", ("1", "2", "3", "4", "5")), (2, "ok"))
        self.assertEqual(self.key("3", ("1", "3", "5", "7", "9")), (None, "bad"))      # третий вариант или ответ «3»

    def test_same_options_keep_signs_and_case(self):
        for a, b in (("Да", "да."), ("0,5", "0.50"), ("«Абай»", '"Абай"'), ("Два  слова", "два слова")):
            self.assertEqual(rules.clean(a), rules.clean(b))
        for a, b in (("-5", "5"), ("Co", "CO"), ("x + 1", "x - 1"), ("1/2", "1.2"), ("мВт", "МВт"), ("5 %", "5")):
            self.assertNotEqual(rules.clean(a), rules.clean(b))

    def test_long_key_boundary(self):
        def found(size: int) -> bool:
            bank = [item(1, 0, ("я" * size, "б" * 40, "в" * 10, "г", "д"))]
            return any(i.kind == "long" for i in rules.bank_issues(bank, 0.9, 1.5, 20))
        self.assertTrue(found(60))                     # 60 = 1,5 × 40 и длиннее на 20
        self.assertFalse(found(59))


    def test_rows_of_letters(self):
        """А В С Д Е — это A B C D E, где вместо D набрана русская «Д». А Ә Б В Г — казахский ряд."""
        for letter, place in zip("АВСДЕ", range(5)):
            self.assertEqual(rules.read_key(letter, list("пятьо"), rules.alphabet("АВСДЕ")), (place, "ok"), letter)
        for letter, place in zip("АӘБВГ", range(5)):
            self.assertEqual(rules.read_key(letter, list("пятьо"), rules.alphabet("АӘБВГ")), (place, "ok"), letter)
        self.assertEqual(self.key("Д", others=("B", "D")), (None, "bad"))                # рядом есть D: «Д» — это D или пятый

    def test_file_where_every_key_is_a_number(self):
        """Ключи 1–5 во всём файле — номера вариантов, даже если среди ответов есть такие же числа."""
        letters = rules.alphabet(["1)", "3", "5", 2])
        self.assertEqual(rules.read_key("3", ["1", "3", "5", "7", "9"], letters), (2, "ok"))
        self.assertEqual(rules.read_key("1)", ["1", "3", "5", "7", "9"], letters), (0, "ok"))


    def test_file_where_keys_are_texts(self):
        letters = rules.alphabet(["HTTPS", "ДНС", "Астана", "3"])
        self.assertEqual(rules.read_key("3", ["1", "3", "5", "7", "9"], letters), (1, "ok"))
        self.assertEqual(rules.read_key("АСТАНА", ["Алматы", "Астана"], letters), (1, "ok"))


class RepeatTest(Base):
    def kinds(self, *items):
        return [(i.kind, [x.label for x in i.items]) for i in rules.repeats(list(items), 0.9)]

    def test_exact_and_conflict(self):
        first = item(1, 0, text="Столица Казахстана?", options=("Астана", "Алматы", "Семей", "Тараз", "Актау"))
        moved = item(2, 1, text="столица  Казахстана", options=("Алматы", "Астана", "Семей", "Тараз", "Актау"))
        wrong = item(3, 0, text="Столица Казахстана?", options=("Алматы", "Астана", "Семей", "Тараз", "Актау"))
        self.assertEqual(self.kinds(first, moved), [("repeat", ["2"])])
        self.assertEqual(self.kinds(first, wrong), [("conflict", ["3", "1"])])

    def test_similar_but_different_questions_are_not_reported(self):
        for a, b in (("Какое из этих утверждений верно?", "Какое из этих утверждений неверно?"),
                     ("Сколько байтов занимает число длиной 8 бит?", "Сколько байтов занимает число длиной 9 бит?"),
                     ("Что относится к устройствам ввода данных?", "Что не относится к устройствам ввода данных?")):
            self.assertEqual(self.kinds(item(1, text=a), item(2, text=b)), [], a)
        same = "Выберите верное утверждение"
        self.assertEqual(self.kinds(item(1, text=same), item(2, text=same, options=("a1", "b1", "c1", "d1", "e1"))), [])
        self.assertEqual(self.kinds(item(1, 0, text="Что вычисляет функция MAX в таблице?"),
                                    item(2, 1, text="Что вычисляет функция MIN в таблице?")), [])      # ответы разные

    def test_true_or_false_questions_are_not_compared_by_options(self):
        a, b = "Верно ли, что процессор использует память в системе?", "Верно ли, что процессор использует кэш в системе?"
        yes = ("Верно", "Неверно")
        self.assertEqual(self.kinds(item(1, text=a, options=yes), item(2, text=b, options=yes)), [])
        self.assertEqual(self.kinds(item(1, text=a, options=yes), item(2, text=a, options=yes)), [("repeat", ["2"])])

    def test_similar(self):
        a, b = "Что понимают под рентабельностью продаж?", "Что понимается под рентабельностью продаж?"
        self.assertEqual(self.kinds(item(1, text=a), item(2, text=b)), [("similar", ["2"])])


class BalanceTest(Base):
    def test_chi_square_table(self):
        for value, df in ((3.841, 1), (5.991, 2), (7.815, 3), (9.488, 4)):             # таблица NIST для 0.05
            self.assertAlmostEqual(rules.chi_tail(value, df), 0.05, 4)

    def test_by_hand(self):
        """25 ключей: 10, 5, 5, 5, 0. Ожидается по 5: (25 + 0 + 0 + 0 + 25) / 5 = 10."""
        keys = [0] * 10 + [1] * 5 + [2] * 5 + [3] * 5
        balance = rules.key_balance([item(n, k) for n, k in enumerate(keys)])
        self.assertEqual((balance.counts, balance.chi), ([10, 5, 5, 5, 0], 10))
        self.assertAlmostEqual(balance.p, 0.0404, 4)
        self.assertIsNone(rules.key_balance([item(n, 0) for n in range(24)]))          # меньше пяти на вариант

    def test_plan(self):
        bank = "".join(question(n, topic="Право" if n < 4 else "Экономика ") for n in range(1, 8))
        result = self.run_agent(bank, plan="Тема;Количество\nПраво;2\nправо;3\nЭкономика;4\nИтого;9\nЭтика;много\n")
        self.assertIn("Тема «право»: не хватает 2\u00a0заданий", self.titles(result))    # 2 + 3 = 5, в банке 3
        self.assertEqual(result.metrics[3].value, "2")
        self.assertTrue(any("Этика" in str(r) for t in result.tables if t.title == "Не разобрано" for r in t.rows))


    def test_topics_named_differently(self):
        bank = "".join(question(n, topic="Право" if n < 4 else "Экономика") for n in range(1, 8))
        result = self.run_agent(bank, plan="Тема;Количество\n1. Право;3 задания\nТема 2. Экономика;4\nИтого заданий;7\n")
        self.assertEqual((self.titles(result), result.metrics[3].value), ([], "0"))
        result = self.run_agent(bank, plan="Тема;Количество\nПраво;3\nЭкономическая теория;4\n")
        self.assertEqual((self.titles(result), result.metrics[3].value), (["Темы плана не найдены в банке: 1"], "0"))
        self.assertEqual(result.drafts, [])                                              # писать новые задания не просим

    def test_plan_without_topics_in_the_bank(self):
        result = self.run_agent("".join(question(n, topic=" ") for n in range(1, 8)), plan="Тема;Количество\nПраво;3\n")
        self.assertEqual((self.titles(result), result.metrics[3].value), ([], "—"))
        self.assertIn("План по темам не сверён", " ".join(result.notes))

    def test_small_shift_in_a_big_bank_is_not_reported(self):
        """1000 ключей: 230, 230, 180, 180, 180. Хи-квадрат 15, p = 0,5 %, но выигрыш от угадывания — 3 %."""
        def skewed(counts):
            keys = "".join(letter * n for letter, n in zip("ABCDE", counts))
            rows = "".join(f"{n};Понятие {n * 7919};{';'.join(f'ответ {n}{x}' for x in 'абвгд')};{k};Т\n"
                           for n, k in enumerate(keys, 1))
            return any("неравномерно" in t for t in self.titles(self.run_agent(rows)))
        self.assertFalse(skewed((230, 230, 180, 180, 180)))
        self.assertTrue(skewed((260, 185, 185, 185, 185)))


class StatisticsTest(Base):
    def test_correlation_by_hand(self):
        """Вопрос 1: верно в работах 1 и 2, остаток 1; 0,5; 0,5; 0. Связь 0,5 / √(1 × 0,5) = 0,7071."""
        works = [{"1": 0, "2": 0, "3": 0}, {"1": 0, "2": 0, "3": 1}, {"1": 1, "2": 1, "3": 0}, {"1": 1, "2": 1, "3": 1}]
        limits = stats.Limits(4, 4, 2, Decimal(27), 0.1, 0.3, 0.2, 40, 5, 95, 25)
        first = stats.count([item(1), item(2), item(3)], stats.Answers(works), limits)[0]
        self.assertAlmostEqual(first.link, 0.7071, 4)
        self.assertEqual((first.share, first.upper_n, first.lower_n, first.verdict), (50, 1, 1, "good"))

    @staticmethod
    def exam(works: int, special, questions: int = 12) -> tuple[list, stats.Answers]:
        """Вопросы 1–12 с ключом A: работа номер w верно отвечает на первые из них. Вопрос 13 отвечает special(w)."""
        items = [item(n) for n in range(1, questions + 2)]
        answers = [{**{str(n): int(n > w * (questions + 1) // works) for n in range(1, questions + 1)},
                    str(questions + 1): special(w)} for w in range(works)]
        return items, stats.Answers(answers)

    def verdict(self, works: int, special) -> stats.Stat:
        items, answers = self.exam(works, special)
        return stats.count(items, answers, LIMITS)[-1]

    def test_wrong_key(self):
        """Сильные выбирают C, слабые — ключ A."""
        found = self.verdict(60, lambda w: 2 if w >= 30 else 0)
        self.assertEqual((found.verdict, found.rival), ("suspect", 2))
        nobody = self.verdict(60, lambda w: 2 if w >= 20 else 3)                       # ключ не выбрал никто
        self.assertEqual((nobody.share, nobody.link, nobody.verdict, nobody.rival), (0, None, "suspect", 2))

    def test_other_verdicts(self):
        self.assertEqual(self.verdict(60, lambda w: 0 if w >= 30 else 1).verdict, "good")
        self.assertEqual(self.verdict(60, lambda w: 0 if w < 30 else 1 + w % 4).verdict, "reverse")
        self.assertEqual(self.verdict(60, lambda w: 0 if w % 2 else 1).verdict, "weak")
        self.assertEqual(self.verdict(60, lambda w: 1 if w == 59 else 0).verdict, "easy")     # одна ошибка — не «обратная связь»
        self.assertEqual(self.verdict(60, lambda w: w % 5).verdict, "hard")                    # ровно 20 %, как при угадывании

    def test_threshold_of_answers(self):
        self.assertEqual(self.verdict(49, lambda w: 0).verdict, "few")
        self.assertNotEqual(self.verdict(50, lambda w: 0).verdict, "few")

    def answers_csv(self, picked: list[dict], numbers: list[str]) -> str:
        return ";".join(["Номер попытки", *numbers]) + "\n" + "".join(
            ";".join([f"П-{n}", *("ABCDE"[w[q]] if q in w else "" for q in numbers)]) + "\n" for n, w in enumerate(picked, 1))

    def bank_and_answers(self, works: int = 60):
        _, answers = self.exam(works, lambda w: 2 if w >= works // 2 else 0)
        bank = "".join(question(n, "A") for n in range(1, 14))
        return bank, answers.works, [str(n) for n in range(1, 14)]

    def test_wide_and_long_tables_agree(self):
        bank, works, numbers = self.bank_and_answers()
        wide = self.run_agent(bank, answers=self.answers_csv(works, numbers))
        long = self.run_agent(bank, answers="Попытка;Вопрос;Ответ\n" + "".join(
            f"П-{n};Вопрос {q};{'ABCDE'[a].lower()}\n" for n, w in enumerate(works, 1) for q, a in w.items()))
        self.assertIn("Вопрос 13: вероятно, неверный ключ", self.titles(wide))
        self.assertIn("предварительно: ответов меньше 100", wide.findings[0].evidence)
        self.assertEqual(self.titles(wide), self.titles(long))
        self.assertEqual([f.evidence for f in wide.findings], [f.evidence for f in long.findings])

    def test_foreign_answers_give_one_warning(self):
        """Варианты в выгрузке перемешаны: у вопросов через один связь обратная, а виноват файл."""
        bank, works, numbers = self.bank_and_answers()
        mixed = [{q: (1 - a if int(q) % 2 and a < 2 else a) for q, a in w.items()} for w in works]
        result = self.run_agent(bank, answers=self.answers_csv(mixed, numbers))
        self.assertEqual(result.findings[0].title, "Похоже, ответы прошлого экзамена не подходят к банку")
        self.assertFalse(any("неверный ключ" in t for t in self.titles(result)))
        self.assertEqual(result.metrics[2].value, "—")

    def test_marks_instead_of_options_are_refused(self):
        bank, works, numbers = self.bank_and_answers()
        for right, wrong in (("1", "0"), ("+", "-"), ("Верно", "Неверно")):
            text = "Попытка;" + ";".join(numbers) + "\n" + "".join(
                f"П-{n};" + ";".join(wrong if a else right for a in w.values()) + "\n" for n, w in enumerate(works, 1))
            with self.assertRaisesRegex(InputError, "а нужны выбранные варианты"):
                self.run_agent(bank, answers=text)

    def test_unread_answers_are_not_counted(self):
        """Вопрос 1 без варианта E, а его выбрали многие: доля верных среди остальных ответов ничего не значит."""
        bank, works, numbers = self.bank_and_answers()
        bank = bank.replace("ответ 1д", "")
        odd = [{**w, "1": 4 if n % 3 == 0 else w["1"]} for n, w in enumerate(works)]
        result = self.run_agent(bank, answers=self.answers_csv(odd, numbers))
        rows = next(t for t in result.tables if t.title.startswith("Как вопросы")).rows
        self.assertEqual(rows[0][-1], report.VERDICTS["unread"])
        self.assertIn("таких строк: 20", next(t for t in result.tables if t.title == "Не разобрано").rows[0][2])
        text = self.answers_csv(works, numbers).replace(";A", ";Ж")
        result = self.run_agent(bank, answers=text)
        self.assertEqual(result.findings[0].title, "Ответы прошлого экзамена не подходят к банку")
        self.assertIn("не распознано ответов", result.findings[0].evidence)

    def test_total_row_under_the_answers(self):
        bank, works, numbers = self.bank_and_answers()
        text = self.answers_csv(works, numbers)
        result = self.run_agent(bank, answers=text + "Среднее" + ";0,5" * 13 + "\n")
        self.assertFalse(any(t.title == "Не разобрано" for t in result.tables))
        self.assertIn("строка 62: это итог, а не ответы", " ".join(result.notes))

    def test_unused_options(self):
        """Верно 90 %: на четыре остальных варианта приходится по 2,5 %, и это не их недостаток."""
        self.assertEqual(self.verdict(100, lambda w: 0 if w >= 10 else 1).unused, [])
        self.assertEqual(self.verdict(100, lambda w: 0 if w >= 40 else 1 + w % 2).unused, [3, 4])

    def test_dirty_answers(self):
        bank, works, numbers = self.bank_and_answers()
        text = "Экзамен, осень\n" + self.answers_csv(works, numbers).replace("Номер попытки", "Код работы").replace(
            "\n", ";15\n").replace(";13;15\n", ";13;Балл\n")
        lines = text.splitlines()
        text = "\n".join([lines[0], lines[1], "Ключ" + ";A" * 13, *lines[2:], lines[5], "П-900;Я" + ";" * 12, ""])
        clean, dirty = self.run_agent(bank, answers=self.answers_csv(works, numbers)), self.run_agent(bank, answers=text)
        self.assertEqual(clean.findings[0].evidence, dirty.findings[0].evidence)       # служебные строки числа не изменили
        notes = " ".join(dirty.notes)
        for part in ("это ключи, а не ответы", "полный повтор попытки П-4", "колонки, которых нет в банке или их номер повторяется: Балл"):
            self.assertIn(part, notes)
        rows = next(t for t in dirty.tables if t.title == "Не разобрано").rows
        self.assertIn("ответ «Я» не совпадает", rows[0][2])

    def test_personal_data_is_refused(self):
        bank = question(1) + question(2)
        for text in ("ФИО;1;2\nОбразцов И. Т.;A;B\n", "Студент;1;2\nОбразцов Иван;A;B\n", "Попытка;1;2\n990101300001;A;B\n",
                     "Попытка;Вопрос;Ответ\nПримерова Анна Тестовна;1;A\n", "Попытка;Электронная почта;1;2\n7;a@b.example;A;B\n"):
            with self.assertRaisesRegex(InputError, "не принят"):
                self.run_agent(bank, answers=text)

    def test_answers_without_known_questions(self):
        with self.assertRaisesRegex(InputError, "не найдены ответы"):
            self.run_agent(question(1), answers="Попытка;81;82\n1;A;B\n")


class BankFileTest(Base):
    def test_clean_bank_has_no_findings(self):
        result = self.run_agent("".join(question(n) for n in range(1, 41)))
        self.assertEqual((result.findings, result.drafts, result.charts), ([], [], []))
        self.assertIn("Ошибок, которые мешают экзамену, не найдено", result.summary)
        self.assertEqual([m.value for m in result.metrics], ["40", "0", "—", "—"])

    def test_kazakh_headers_and_other_order(self):
        result = self.run_agent("A;Логистика;1;Сұрақ бір;бірінші;екінші;үшінші\n;Логистика;2;Сұрақ екі;төрт;бес;алты\n",
                                "Дұрыс жауап;Тақырып;Сұрақ нөмірі;Сұрақ;A нұсқасы;B нұсқасы;C нұсқасы\n")
        self.assertEqual(self.titles(result), ["Вопрос 2: не указан ключ"])

    def test_russian_option_headers(self):
        result = self.run_agent("1;Вопрос;один;два;три;четыре;В\n2;Второй;пять;шесть;;восемь;В\n3;Третий;а1;б1;в1;г1;Г\n",
                                "Номер;Текст вопроса;А;Б;В;Г;Правильный ответ\n")
        self.assertEqual(self.titles(result), ["Вопрос 2: ключ указывает на пустой вариант"])

    def test_messy_workbook(self):
        """Название сверху, тема объединена на три строки, раздел внутри таблицы, второй лист, числа вместо текста."""
        book = openpyxl.Workbook()
        sheet = book.active
        for row in (["Банк заданий кафедры"], [], ["Тема", "№ вопроса", "Вопрос", "Вариант 1", "Вариант 2", "Вариант 3", "Ключ"],
                    ["Алгебра", 1, "2 + 2?", 3, 4, 5, 2], [None, 2.0, "3 + 3?", 6, 6.0, 7, 1], [None, 3, "4 + 4?", 8, 9, 10, 1],
                    ["Раздел 2. Геометрия"], ["Геометрия", 3, "Углов у квадрата?", 3, 4, 5, "B"]):
            sheet.append(row)
        sheet.merge_cells("A4:A6")
        book.create_sheet("Черновик").append(["старое"])
        path = self.dir / "банк.xlsx"
        book.save(path)
        result = self.run_agent(path)
        self.assertIn("Вопрос 2: варианты ответа совпадают", self.titles(result))
        self.assertEqual(sum("номер вопроса повторяется" in t for t in self.titles(result)), 2)
        self.assertEqual([r[:3] for r in next(t for t in result.tables if t.title == "Темы банка").rows],
                         [["Алгебра", 3, 2], ["Геометрия", 1, 1]])
        self.assertFalse(any(t.title == "Не разобрано" for t in result.tables))
        self.assertIn("заголовки разделов: строка 7 — «Раздел 2. Геометрия»", " ".join(result.notes))

    def test_sections_and_totals(self):
        """Темы записаны строками-заголовками, внизу итог. Ключ вопроса-картинки на экран не попадает."""
        bank = ("Раздел: Право;;;;;;;\n" + question(1).rsplit(";", 1)[0] + "\nРаздел: Учёт;;;;;;;\n"
                + question(2).rsplit(";", 1)[0] + "\n3;;;;;;;D\nИтого;3;;;;;;\n")
        result = self.run_agent(bank, HEAD.replace(";Тема", ""), plan="Тема;Количество\nПраво;1\nУчёт;1\n")
        self.assertEqual(self.titles(result), ["Не разобрано: 1\u00a0запись"])
        self.assertEqual(result.findings[0].evidence, "строка 6 — нет ни вопроса, ни вариантов: «3»")
        self.assertEqual([r[:3] for r in next(t for t in result.tables if t.title == "Темы банка").rows],
                         [["Право", 1, 1], ["Учёт", 1, 1]])

    def test_kazakh_row_of_letters(self):
        head = "№;Сұрақ;А;Ә;Б;В;Г;Дұрыс жауап\n"
        bank = "".join(question(n, "АӘБВГ"[n % 5]).rsplit(";", 1)[0] + "\n" for n in range(1, 11))
        self.assertEqual(self.titles(self.run_agent(bank, head)), [])
        self.assertEqual(self.titles(self.run_agent(bank.replace("ответ 1б", ""), head)),
                         ["Вопрос 1: ключ указывает на пустой вариант"])

    def test_yes_no_questions_in_the_bank_are_normal(self):
        bank = "".join(question(n) for n in range(1, 31)) + "31;Верно ли, что байт — это 8 бит?;Верно;Неверно;;;;A;Тема 1\n"
        self.assertEqual(self.titles(self.run_agent(bank)), [])
        short = question(31, "A", options="раз;два;три;четыре;")
        self.assertEqual(self.titles(self.run_agent("".join(question(n) for n in range(1, 31)) + short)),
                         ["Вопрос 31: вариантов меньше, чем в других вопросах"])

    def test_bank_without_numbers(self):
        result = self.run_agent("Первый;да;нет;A\nВторой;да;нет;\n", "Вопрос;Вариант A;Вариант B;Ключ\n")
        self.assertIn("Вопрос 2: не указан ключ", self.titles(result))
        self.assertTrue(any("пронумерованы по порядку" in n for n in result.notes))

    def test_many_equal_problems_become_one_finding(self):
        result = self.run_agent("".join(question(n, " ") for n in range(1, 11)))
        self.assertEqual(self.titles(result), ["Не указан ключ: 10\u00a0вопросов"])
        self.assertIn("строки 2–11", result.findings[0].source)
        self.assertIn("ещё 5 — в таблице", result.findings[0].evidence)

    def test_bad_files(self):
        for text, message in (("", "пустой"), (HEAD, "нет строк с данными"), ("Вопрос;Ключ\nЧто?;A\n", "не найдены колонки"),
                              (HEAD + "1;;;;;;;A;Тема\n", "нет ни одного вопроса")):
            with self.assertRaisesRegex(InputError, message):
                self.run_agent(self.write("банк.csv", text))

    def test_norms_can_be_changed_by_the_university(self):
        own = self.dir / "own"
        own.mkdir()
        (own / "test_bank.csv").write_text("Ключ;Правило;Значение;Источник\nlong.signs;Длина;5;Правило вуза\n", encoding="utf-8")
        bank = question(1, "A", options="подробный длинный ответ;краткий;ответ;нет;да") + question(2)
        self.assertEqual(self.titles(self.run_agent(bank)), [])
        self.norms = Norms.load(FOLDER, own)
        self.assertEqual(self.titles(self.run_agent(bank)), ["Верный ответ заметно длиннее остальных: 1\u00a0вопрос"])


if __name__ == "__main__":
    unittest.main()
