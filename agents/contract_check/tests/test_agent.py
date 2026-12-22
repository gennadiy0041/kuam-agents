"""Проверка договоров: показ, числительные, спецификация, пустые места, сроки, условия и неудобные файлы.

Эталонные суммы и даты посчитаны отдельно от кода агента.
"""

import datetime as dt
import random
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import openpyxl

from agents.contract_check import agent as module
from agents.contract_check import demo, rules
from agents.contract_check.numerals import parse_money, parse_number
from agents.contract_check.reading import read_contract, sentences
from kuam_core.ai import AI
from kuam_core.contract import Context, InputError, Table
from kuam_core.docs import read_text
from kuam_core.export import save_docx
from kuam_core.norms import Norms
from kuam_core.runner import check_params, temp_runner

FOLDER = Path(module.__file__).parent
CONDITIONS = module.read_conditions(FOLDER / "conditions.csv")
UNI = "Учреждение «Условный университет»"
START = f"{UNI}, именуемое в дальнейшем «Заказчик», и ТОО «Пример», именуемое в дальнейшем «Поставщик», заключили договор:"
CLEAN = ("1. Предмет договора: мебель.", "2. Общая сумма договора составляет 1 000 000 (один миллион) тенге.",
         "3. Оплата в течение 5 (пяти) дней после подписания накладной.", "4. Срок поставки: до 15 марта 2027 года.",
         "5. За просрочку начисляется пеня 0,1 % за каждый день.", "6. Договор действует до 31 декабря 2027 года.",
         "7. Договор может быть расторгнут по соглашению сторон.")
END = ("Реквизиты сторон", f"{UNI}, БИН 000000000000", "ТОО «Пример», БИН 000000000000", "Директор ____________")


def words(n: int) -> str:
    """Независимый эталон: число словами по школьному правилу."""
    ones = "один два три четыре пять шесть семь восемь девять десять одиннадцать двенадцать тринадцать четырнадцать " \
           "пятнадцать шестнадцать семнадцать восемнадцать девятнадцать".split()
    tens = "двадцать тридцать сорок пятьдесят шестьдесят семьдесят восемьдесят девяносто".split()
    hundreds = "сто двести триста четыреста пятьсот шестьсот семьсот восемьсот девятьсот".split()
    result = []
    for size, forms in ((10**9, "миллиард миллиарда миллиардов"), (10**6, "миллион миллиона миллионов"),
                        (1000, "тысяча тысячи тысяч"), (1, "")):
        group, n = divmod(n, size)
        if not group:
            continue
        part = [hundreds[group // 100 - 1]] if group > 99 else []
        rest = group % 100
        part += [tens[rest // 10 - 2]] if rest > 19 else []
        last = rest if rest < 20 else rest % 10
        if last:
            part.append({1: "одна", 2: "две"}.get(last, ones[last - 1]) if size == 1000 else ones[last - 1])
        form = 2 if last == 0 or last > 4 else 0 if last == 1 else 1
        result += part + ([forms.split()[form]] if forms else [])
    return " ".join(result)


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def ctx(self, today=demo.TODAY, own=None) -> Context:
        return Context(Path(tempfile.mkdtemp(dir=self.dir)), today, AI(mode="off"), norms=Norms.load(FOLDER, own))

    def run_agent(self, *paths, params=None, own=None, **inputs):
        result = module.AGENT.run({"contracts": list(paths), **inputs},
                                  check_params(module.AGENT.manifest.params, params or {}), self.ctx(own=own))
        result.check()
        return result

    def txt(self, *lines, title="ДОГОВОР ПОСТАВКИ № 1", start=START, end=END, name="договор.txt") -> Path:
        path = self.dir / name
        path.write_text("\n".join((title, start, *lines, *end)), encoding="utf-8")
        return path

    def check(self, *lines, **kw):
        return module.check(read_contract(self.txt(*lines, **kw)), CONDITIONS, self.ctx())

    def swap(self, number: int, text: str, **kw):
        """Чистый договор с одним заменённым пунктом."""
        return self.check(*(text if i == number else x for i, x in enumerate(CLEAN, start=1)), **kw)

    def spec(self, *rows, head=("№", "Наименование", "Кол-во", "Цена", "Сумма"), total="1 000 000 (один миллион)", extra=()):
        lines = [START, *(x.replace("1 000 000 (один миллион)", total) for x in CLEAN), *extra]
        path = save_docx(self.dir / "договор.docx", "ДОГОВОР ПОСТАВКИ № 1", [
            ("", [*lines, Table("", list(head), [list(r) for r in rows])]), (END[0], list(END[1:]))])
        return module.check(read_contract(path), CONDITIONS, self.ctx())

    def titles(self, checked) -> list[str]:
        return [r.title for r in checked.remarks]


class DemoTest(Case):
    def test_demo_is_complete(self):
        runner = temp_runner({"contract_check": module.AGENT})
        self.addCleanup(runner.close)
        run_id = runner.demo("contract_check", "тест")
        self.assertEqual(runner.store.run(run_id)["error"] or "", "")
        result = runner.result(run_id)
        self.assertEqual([m["value"] for m in result["metrics"]], ["8", "10", "6", "15.03.2027"])
        self.assertEqual({b["label"]: b["value"] for b in result["charts"][0]["bars"]},
                         dict(zip(rules.CHECKS, (1, 1, 3, 2, 1, 1, 1))))
        found = {(f["source"].split(".docx")[0], f["title"]) for f in result["findings"]}
        self.assertEqual(found, {
            ("14-П Компьютеры", "Сумма договора не равна сумме строк спецификации"),
            ("15-У Лифты", "Число цифрами не равно числу прописью"),
            ("16-А Кофейня", "Срок заканчивается раньше, чем начинается"), ("16-А Кофейня", "Пустое место"),
            ("17-Р Ремонт аудиторий", "Срок поставки или работ позже окончания договора"),
            ("17-Р Ремонт аудиторий", "Не найдено условие «Приёмка работ или услуг»"),
            ("17-Р Ремонт аудиторий", "Предоплата выше порога"),
            ("18-У Полиграфия", "Название стороны в реквизитах другое")})
        details = " ".join(f["detail"] for f in result["findings"]).replace("\u00a0", " ")
        for text in ("в спецификации (таблица 2) 6 строк на 12 440 000 ₸, разница 40 000 ₸", "прописью 3 060 000 ₸",
                     "позже на 20 дней", "Предоплата 70 %, порог 50 %"):
            self.assertIn(text, details)
        self.assertEqual(len(result["drafts"]), 6)
        self.assertEqual(result["files"], ["Протокол замечаний.docx", "Календарь сроков.xlsx"])

        out = runner.run_dir(run_id) / "out"
        self.assertIn("не даёт юридического заключения", read_text(out / "Протокол замечаний.docx"))
        rows = list(openpyxl.load_workbook(out / "Календарь сроков.xlsx")["Календарь сроков"].iter_rows(min_row=6, values_only=True))
        self.assertEqual(len(rows), 14)
        refusals = {(r[4][-4:], f"{r[0]:%d.%m.%Y}", r[1], f"{r[2]:%d.%m.%Y}") for r in rows if r[3] == rules.REFUSAL}
        self.assertEqual(refusals, {("15-У", "01.12.2027", 310, "17.11.2027"), ("19-С", "30.05.2028", 491, "16.05.2028")})
        self.assertEqual([r[1] for r in rows if "с замечанием" in r[6]], ["—", "—"], "спорная дата в календарь не идёт")

    def test_clean_contract_has_no_remarks(self):
        checked = self.check(*CLEAN)
        self.assertEqual(checked.remarks, [])
        self.assertEqual(checked.statuses[rules.WORDS], "сходится: 2")
        self.assertEqual(checked.statuses[rules.PARTIES], "сходится: 2")


class NumeralsTest(Case):
    def test_round_trip_up_to_billions(self):
        rng = random.Random(12)
        numbers = [1, 11, 19, 20, 21, 100, 101, 999, 1000, 2000, 12_000, 1_000_000, 1_000_001, 999_999_999_999] + \
                  [rng.randrange(1, 10 ** rng.randrange(2, 13)) for _ in range(500)]
        for n in numbers:
            self.assertEqual(parse_number(words(n)), n, words(n))

    def test_cases_joined_words_kazakh_and_coins(self):
        for text, number in {"двухсот пятидесяти тысяч": 250_000, "десяти рабочих дней": 10, "тысяча двести": 1200,
                             "двестипятьдесят тысяч": 250_000, "екі миллион үш жүз елу мың он бес": 2_350_015}.items():
            self.assertEqual(parse_number(text), number, text)
        self.assertEqual(parse_money("Сто тысяч тенге 50 тиын"), Decimal("100000.5"))
        self.assertEqual(parse_money("сто тенге двадцать пять тиын"), Decimal("100.25"))

    def test_impossible_words_are_not_guessed(self):
        for text in ("двести триста", "двести писят тысяч", "двадцать двенадцать", "два миллиона три миллиона", "десять пять", ""):
            self.assertIsNone(parse_number(text), text)


class SumsTest(Case):
    def test_amounts_in_figures_and_words(self):
        for amount in ("1 000 000 (Один миллион) тенге 00 тиын", "1.000.000,50 (один миллион тенге 50 тиын)",
                       "1 000 000 (один миллион) тенге 50 тиын", "1 000 000,50 (один миллион) тенге 50 тиын"):
            self.assertEqual(self.titles(self.swap(2, f"2. Общая сумма договора {amount}.")), [], amount)
        checked = self.swap(2, "2. Общая сумма договора 1 000 000,50 (один миллион) тенге.")
        self.assertIn("разница 0,50", checked.remarks[0].why)

    def test_unread_words_go_to_a_person_and_other_brackets_are_ignored(self):
        checked = self.swap(2, "2. Общая сумма договора 250 000 (двести писят тысяч) тенге (далее — Цена).")
        self.assertEqual([(r.severity, r.title) for r in checked.remarks], [("low", "Сумма прописью не прочитана")])
        self.assertEqual(self.titles(self.swap(3, "3. Оплата по накладной в течение 5 (десяти) дней (см. п. 4).")),
                         ["Число цифрами не равно числу прописью"])

    def test_specification(self):
        good = [("1", "2", "3", "4", "5"), ("", "Мебель", "", "", ""), ("1", "Стол", "10", "60 000", "600 000"),
                ("2", "Стул", "20", "20000.00", "400,000.00"), ("Итого:", "", "", "", "1 000 000"),
                ("В том числе НДС", "", "", "", "137 931")]
        checked = self.spec(*good)
        self.assertEqual((self.titles(checked), checked.statuses[rules.SPEC]), ([], "сходится: 2\u00a0строки"))
        self.assertEqual(self.titles(self.spec(("1", "Стол", "10", "60 000", "700 000"), ("2", "Стул", "20", "15 000", "300 000"))),
                         ["В строке спецификации количество × цена не равно сумме"])
        self.assertEqual(self.titles(self.spec(("1", "Стол", "10", "60 000", "600 000"), ("", "Итого", "", "", "1 000 000"))),
                         ["«Итого» спецификации не равно сумме строк"])

    def test_specification_tolerance_vat_and_unread_row(self):
        self.assertEqual(self.titles(self.spec(("1", "Стол", "1", "999 999", "999 999"))), [], "1 тенге — округление")
        self.assertEqual(self.titles(self.spec(("1", "Стол", "1", "999 998", "999 998"))),
                         ["Сумма договора не равна сумме строк спецификации"])
        vat = self.spec(("1", "Стол", "1", "862 069", "862 069"), extra=("Цены указаны без НДС.",))
        self.assertEqual(vat.remarks[0].severity, "low", "разница в налоге — проверить человеку")
        unread = self.spec(("1", "Стол", "10", "60 000", "по запросу"), ("2", "Стул", "20", "20 000", "400 000"))
        self.assertEqual(self.titles(unread), ["Строка спецификации не прочитана"])

    def test_prepayment_limit(self):
        def share(text):
            return [r.why.replace("\u00a0", " ") for r in self.swap(3, f"3. {text}. Оплата в течение 5 дней после подписания накладной.").remarks]
        self.assertEqual(share("Предоплата 50 (пятьдесят) % от суммы договора"), [])
        self.assertEqual(share("Предоплата 50,5 % от суммы договора"), ["Предоплата 50,5 %, порог 50 %."])
        self.assertEqual(share("Аванс 600 000 тенге"), ["Предоплата 60 % (600 000 ₸ из 1 000 000 ₸), порог 50 %."])
        self.assertEqual(share("Предоплата не предусмотрена, 100 % по акту"), [])
        own = self.dir / "norms"
        own.mkdir()
        (own / "contract_check.csv").write_text("Ключ;Правило;Значение;Источник\nprepay_limit;Предоплата;20;Правило вуза\n", "utf-8")
        result = self.run_agent(self.txt(*CLEAN[:2], "3. Предоплата 30 %, оплата в течение 5 дней после накладной.", *CLEAN[3:]), own=own)
        self.assertEqual([f.title for f in result.findings], ["Предоплата выше порога"])


class TextTest(Case):
    def test_blanks_but_not_signatures(self):
        start = START.replace("заключили", "в лице директора __________, заключили")
        checked = self.check("0. Г. ________ и [указать адрес], штраф ХХХ тенге.", "1.1. Срок до подписания акта ________.",
                             "Заказчик ____________ Поставщик ____________", "____________________", *CLEAN, start=start,
                             title="ДОГОВОР ПОСТАВКИ № ___ от «__» ______ 2027 г.",
                             end=(*END, "БИК ________", "________ Образцов О. О.", "Приложение № 1 к договору № ____"))
        self.assertEqual([r.line.where for r in checked.remarks], ["строка 2", "п. 0 (строка 3)", "п. 1.1 (строка 4)", "строка 18"])
        self.assertIn("мест в строке: 3", checked.remarks[1].why)
        self.assertEqual(checked.later, ["ДОГОВОР ПОСТАВКИ № ___ от «__» ______ 2027 г.", "Приложение № 1 к договору № ____"])

    def test_dates(self):
        cases = {"4. Поставка с 1 марта 2027 года по 15 февраля 2027 года.": ["Срок заканчивается раньше, чем начинается"],
                 "4. Поставка с 1 сентября по 30 июня 2027 года.": [],
                 "4. Срок поставки: до 31.12.2027 г.": [], "4. Срок поставки: до 01.01.2028.":
                     ["Срок поставки или работ позже окончания договора"],
                 "4. Срок поставки: до 31 июня 2027 года.": ["Такой даты нет в календаре"],
                 "4. Срок поставки: до 1 марта 2027 г. Гарантийный срок до 01.03.2030, ГОСТ 12.34.5678.": []}
        for text, expected in cases.items():
            self.assertEqual(self.titles(self.swap(4, text)), expected, text)
        ended = self.check(*CLEAN, title="ДОГОВОР ПОСТАВКИ № 1 от 10.01.2028")
        self.assertEqual(self.titles(ended), ["Договор заканчивается раньше даты договора"])

    def test_last_day_to_refuse_renewal(self):
        self.assertEqual(rules.refusal_day(dt.date(2027, 12, 31), 1, "м"), dt.date(2027, 11, 30))
        self.assertEqual(rules.refusal_day(dt.date(2028, 3, 31), 1, "м"), dt.date(2028, 2, 29))
        self.assertEqual(rules.refusal_day(dt.date(2028, 1, 31), 2, "н"), dt.date(2028, 1, 17))
        base = "6. Договор действует до 31 декабря 2027 года"

        def refusal(text):
            checked = self.swap(6, base + text)
            return self.titles(checked), [(e.date, e.how) for e in checked.events if e.what == rules.REFUSAL]
        self.assertEqual(refusal(" и продлевается автоматически, если сторона не откажется за 5 (пять) дней."),
                         ([], [(dt.date(2027, 12, 26), "31.12.2027 минус 5\u00a0дней; это выходной, лучше отправить до 24.12.2027, пятницы")]))
        self.assertEqual(refusal(", автоматически пролонгируется, отказ за два месяца.")[1][0][0], dt.date(2027, 10, 31))
        self.assertEqual(refusal(", автоматически продлевается, отказ за 10 рабочих дней."),
                         ([], [(None, "за 10\u00a0рабочих дней до окончания договора")]))
        self.assertEqual(refusal(" и автоматически продлевается."), (["Автоматическое продление без понятного срока отказа"], []))
        self.assertEqual(refusal(" и автоматически не продлевается."), ([], []))

    def test_party_names(self):
        def end(name):
            return (END[0], END[1], f"{name}, БИН 000000000000, АО «Банк Пример»")
        self.assertEqual(self.titles(self.check(*CLEAN, end=end("Товарищество с ограниченной ответственностью «ПРИМЕР»"))), [])
        self.assertEqual(self.titles(self.check(*CLEAN, end=end("ТОО «Примерный»"))), ["Название стороны в реквизитах другое"])
        self.assertEqual(self.titles(self.check(*CLEAN, end=end("АО «Пример»"))), ["Название стороны в реквизитах другое"])
        self.assertEqual(self.titles(self.check(*CLEAN, end=(END[0], "Заказчик: Условный университет", "ТОО Пример, БИН 0"))), [])
        bare = self.check(*CLEAN, end=(END[0], "БИН 000000000000, ИИК KZ00"))
        self.assertEqual((self.titles(bare), bare.statuses[rules.PARTIES]), ([], "проверить человеку: в реквизитах нет названий"))
        lost = self.check(*CLEAN, end=end("ТОО «Другая фирма»")).remarks
        self.assertEqual([(r.severity, r.title) for r in lost], [("low", "Сторона не найдена в реквизитах")])

    def test_required_conditions_depend_on_contract_kind(self):
        gone = self.check(*CLEAN[:2], "3. ТОО отвечает за качество.", *CLEAN[5:])
        self.assertEqual(self.titles(gone), [f"Не найдено условие «{x}»" for x in (
            "Срок оплаты", "Срок поставки", "Ответственность сторон", "Приёмка товара")])
        free = self.check("1. Предмет договора: практика.", "2. Стороны несут ответственность по закону.", "3. Расторжение по согласию.",
                          title="ДОГОВОР О СОТРУДНИЧЕСТВЕ № 5")
        self.assertEqual(self.titles(free), [])
        extra = self.check("1. Срок поставки перенести на 10 дней.", title="ДОПОЛНИТЕЛЬНОЕ СОГЛАШЕНИЕ № 1 к договору поставки № 1")
        self.assertEqual(self.titles(extra), [], "в допсоглашении остальных условий не требуем")

    def test_limited_liability_company_is_not_a_liability_clause(self):
        start = START.replace("ТОО", "Товарищество с ограниченной ответственностью")
        checked = self.check(*CLEAN[:4], *CLEAN[5:], start=start)
        self.assertEqual(self.titles(checked), ["Не найдено условие «Ответственность сторон»"])

    def test_sentences_keep_abbreviations(self):
        self.assertEqual(sentences("Адрес: г. Кокшетау, им. А. Б. Образцова. Срок до 1 мая 2027 г. Оплата по ст. 5."),
                         ["Адрес: г. Кокшетау, им. А. Б. Образцова.", "Срок до 1 мая 2027 г.", "Оплата по ст. 5."])


class FilesTest(Case):
    def test_wrapped_lines_give_the_same_result(self):
        long = "6. Настоящий договор вступает в силу со дня его подписания обеими сторонами и действует до 31"
        checked = self.swap(6, f"{long}\nдекабря 2027 года, а в части расчётов — до полного исполнения.")
        self.assertEqual(self.titles(checked), [])
        self.assertIn((dt.date(2027, 12, 31), rules.END), [(e.date, e.what) for e in checked.events])

    def test_bilingual_table_and_kazakh_contract(self):
        rows = [["1. Шарт мәні: жиһаз.", CLEAN[0]], ["2. Жалпы сома 1 000 000 (бір миллион) теңге.", "\n".join(CLEAN[1:])],
                ["Реквизиттер", "\n".join(END)]]
        path = save_docx(self.dir / "два языка.docx", "ДОГОВОР ПОСТАВКИ № 1", [("", [Table("", ["«Үлгі» ЖШС, бұдан әрі", START], rows)])])
        checked = module.check(read_contract(path), CONDITIONS, self.ctx())
        self.assertEqual((self.titles(checked), checked.statuses[rules.WORDS]), ([], "сходится: 3"))
        text = self.txt("1. Шарттың мәні: қызмет.", "2. Шарттың жалпы сомасы 200 000 (үш жүз мың) теңге.", "3. Төлем 10 күн ішінде, төленеді.",
                        "4. Қызметті қабылдау акт бойынша.", "5. Тараптардың жауапкершілігі заң бойынша.", "6. Шартты бұзу келісіммен.",
                        title="ҚЫЗМЕТ КӨРСЕТУ ШАРТЫ № 5", start="«Үлгі» ЖШС, бұдан әрі «Орындаушы»", end=("БСН 000000000000",))
        result = self.run_agent(text)
        self.assertEqual([f.title for f in result.findings], ["Число цифрами не равно числу прописью"])
        self.assertTrue(any("на казахском" in n for n in result.notes))

    def test_bad_files_do_not_stop_the_others(self):
        broken, letter = self.dir / "битый.docx", self.txt(title="Служебная записка", start="Прошу рассмотреть", end=("Спасибо",), name="письмо.txt")
        broken.write_bytes(b"not a zip")
        good, copy = self.txt(*CLEAN, name="а.txt"), self.txt(*CLEAN, name="б.txt")
        result = self.run_agent(broken, letter, good, copy)
        self.assertEqual([f.source for f in result.findings], ["битый.docx", "письмо.txt"])
        self.assertEqual(result.metrics[0].value, "1")
        self.assertTrue(any("«б.txt» повторяет «а.txt»" in n for n in result.notes))
        self.assertEqual(result.tables[0].rows[0][3], "не найдены")
        with self.assertRaisesRegex(InputError, "повреждён"):
            self.run_agent(broken)
        with self.assertRaisesRegex(InputError, "нет договоров"):
            self.run_agent(letter)

    def test_own_checklist(self):
        def table(text):
            path = self.dir / "условия.csv"
            path.write_text(text, encoding="utf-8")
            return [path]
        contract = self.txt(*CLEAN)
        result = self.run_agent(contract, checklist=table(
            "Обязательное условие;Признаки;Вид договора;Важность;Основание\nФорс-мажор;форс-мажор, непреодолим;все;низкая;Устав вуза, п. 5\n"
            "Страховка;страхов;услуги;высокая;\n"))
        self.assertEqual([f.title for f in result.findings], ["Проверить человеку: Не найдено условие «Форс-мажор»"])
        self.assertIn("Устав вуза, п. 5", result.findings[0].evidence)
        for text, error in (("Условие;Признаки в тексте\nФорс-мажор;\n", "строка 2"),
                            ("Условие;Признаки в тексте;Виды договоров\nА;б;ремонт\n", "неизвестный вид"),
                            ("Условие;Признаки в тексте;Важность\nА;б;очень\n", "непонятна")):
            with self.assertRaisesRegex(InputError, error):
                self.run_agent(contract, checklist=table(text))

    def test_manifest_and_norms(self):
        manifest = module.AGENT.manifest
        self.assertLessEqual(len(manifest.tagline), 90)
        norms = Norms.load(FOLDER)
        for key in {"words", "spec", "blanks", "dates", "parties", "renewal", "prepay_limit", *(c.norm for c in CONDITIONS)}:
            self.assertTrue(norms.ref(key))
        with self.assertRaisesRegex(InputError, "целое число"):
            self.run_agent(self.txt(*CLEAN), params={"remind": "1,5"})


class RealContractsTest(Case):
    """Формулировки из обычных договоров: на чистых замечаний быть не должно."""

    def table(self, *rows, amount="1 000 000 (один миллион)", head=("№", "Товар", "К-во", "Цена", "Сумма")):
        checked = self.spec(*rows, head=head, total=amount)
        return self.titles(checked), checked

    def test_vat_row_subtotals_and_thousands(self):
        desks, chairs = ("1", "Стол", "50", "60 000", "3 000 000"), ("2", "Стул", "100", "20 000", "2 000 000")
        with_vat = ("Итого без НДС", "", "", "", "5 000 000"), ("НДС 16 %", "", "", "", "800 000"), ("Всего с НДС", "", "", "", "5 800 000")
        amount = "5 800 000 (пять миллионов восемьсот тысяч)"
        self.assertEqual(self.table(desks, chairs, *with_vat, amount=amount)[0], [])
        self.assertEqual(self.table(desks, chairs, *with_vat[1:], amount=amount)[0], [], "есть только итог с НДС")
        titles, checked = self.table(desks, *with_vat[1:], amount=amount)
        self.assertEqual(titles, ["«Итого» спецификации не равно сумме строк"])
        self.assertIn("3 000 000 ₸ и НДС 800 000 ₸, разница 2 000 000 ₸", checked.remarks[0].why.replace("\u00a0", " "))
        sections = desks, ("Итого по разделу 1", "", "", "", "3 000 000"), chairs, ("Итого по разделу 2", "", "", "", "2 000 000")
        self.assertEqual(self.table(*sections, amount="5 000 000 (пять миллионов)")[0], [])
        thousands = ("№", "Товар", "Кол-во", "Цена, тыс. тенге", "Сумма, тыс. тенге")
        self.assertEqual(self.table(("1", "Стол", "10", "60", "600"), ("2", "Стул", "20", "20", "400"), head=thousands)[0], [])

    def test_rounded_price_is_not_an_error(self):
        def paper(value, words):
            return self.table(("1", "Бумага", "2400", "12,34", value), amount=f"{value} ({words})")[0]
        self.assertEqual(paper("29 628", "двадцать девять тысяч шестьсот двадцать восемь"), [], "12 тенге — округление цены")
        self.assertEqual(paper("29 629", "двадцать девять тысяч шестьсот двадцать девять"),
                         ["В строке спецификации количество × цена не равно сумме"])

    def test_percent_in_words_and_monthly_rate(self):
        base = "3. Предоплата 30 % ({}), остальное в течение 5 дней после подписания накладной."
        self.assertEqual(self.titles(self.swap(3, base.format("тридцать процентов"))), [])
        self.assertEqual(self.titles(self.swap(3, base.format("триста тысяч тенге"))), [], "ставка и сумма — разные числа")
        self.assertEqual(self.swap(3, base.format("сорок процентов")).remarks[0].why, "Цифрами 30\u00a0%, прописью 40\u00a0%.")
        for text, amount in (("2. Общая сумма договора 1 200 000 тенге, выплачивается ежемесячно.", 1_200_000),
                             ("2. Стоимость договора 100 000 (сто тысяч) тенге в месяц.", None)):
            found = rules.contract_sum(self.swap(2, text).contract)
            self.assertEqual(found and found[0], amount, text)

    def test_what_is_not_a_prepayment(self):
        for text in ("Окончательный расчёт 70 % производится за вычетом ранее выплаченного аванса в течение 5 дней",
                     "Поставщик вносит обеспечение аванса 100 % банковской гарантией", "Оплата 100 % по факту без предварительной оплаты",
                     "Предоплата не требуется, 100 % по накладной"):
            checked = self.swap(3, f"3. {text}. Оплата в течение 5 дней после подписания накладной.")
            self.assertEqual((self.titles(checked), checked.statuses[rules.PREPAY]), ([], "нет в тексте"), text)
        vat = self.swap(3, "3. Аванс 600 000 тенге, в том числе НДС 16 %, оплата в течение 5 дней после подписания накладной.")
        self.assertIn("Предоплата 60", vat.remarks[0].why)
        unclear = self.swap(3, "3. Аванс в размере семидесяти процентов, оплата в течение 5 дней после подписания накладной.")
        self.assertEqual(unclear.statuses[rules.PREPAY], "проверить человеку: размер не найден")

    def test_dates_after_the_end_that_are_normal(self):
        for text in ("Арендатор возвращает помещение по акту до 5 февраля 2028 года.", "Акт сверки взаиморасчётов подписывают до 20.01.2028.",
                     "Исполнитель представляет акт выполненных работ до 10.01.2028.", "Удостоверение действительно до 01.02.2027.",
                     "Обеспечение исполнения договора действует до 01.02.2027."):
            self.assertEqual(self.titles(self.swap(4, f"4. {text} Поставка до 1 марта 2027 года.")), [], text)
        for text in ("4. Товар передаётся по накладной до 15 января 2028 года.", "4. Срок поставки: до 15.01.28 г."):
            self.assertEqual(self.titles(self.swap(4, text)), ["Срок поставки или работ позже окончания договора"], text)

    def test_deadline_is_named_by_action_not_by_trigger(self):
        for text, kind in (("Товар поставляется с даты получения предоплаты", rules.WORK), ("После поставки товара Заказчик оплачивает", rules.PAY),
                           ("Договор со дня подписания действует", rules.END), ("Остаток оплачивается после подписания акта", rules.PAY)):
            self.assertEqual(rules.date_kind(text), kind, text)

    def test_renewal_wording(self):
        base = "6. Договор действует до 31 декабря 2027 года"
        for text, date in ((" и автоматически продлевается, если сторона не уведомит о намерении не продлевать договор за 30 дней.", dt.date(2027, 12, 1)),
                           (" и продлевается на год, если ни одна из сторон не заявит об отказе за 30 дней.", dt.date(2027, 12, 1)),
                           (" и автоматически пролонгируется.\n6.1. Об отказе от продления уведомляют за 30 дней.", dt.date(2027, 12, 1)),
                           (" и не может быть автоматически продлён.", None)):
            checked = self.swap(6, base + text)
            self.assertEqual((self.titles(checked), next((e.date for e in checked.events if e.what == rules.REFUSAL), None)), ([], date), text)

    def test_same_party_written_differently(self):
        def names(first, second):
            start = START.replace("ТОО «Пример»", first)
            return self.titles(self.check(*CLEAN, start=start, end=(END[0], END[1], f"{second}, БИН 000000000000", "АО «Kaspi Bank»")))
        for first, second in (("Индивидуальный предприниматель Тестбаев Тест Тестович", "ИП Тестбаев Т.Т."), ("ТОО «Cтрой Oбразец»", "ТОО «Строй Образец»"),
                              ("ТОО «Центр им. А. Образцова»", "ТОО «Центр имени А.Образцова»")):
            self.assertEqual(names(first, second), [], first)
        self.assertEqual(names("ИП Тестбаев Тест Тестович", "ИП Образцов О. О."), ["Сторона не найдена в реквизитах"])

    def test_kinds_and_place_of_goods(self):
        def kind(title):
            return self.check(*CLEAN, title=title).contract.kind
        self.assertEqual([kind(x) for x in ("ДОГОВОР ОКАЗАНИЯ ОБРАЗОВАТЕЛЬНЫХ УСЛУГ № 1", "Договор на выполнение ремонтных работ № 1",
                                            "МЕМОРАНДУМ о сотрудничестве", "Договор оказания услуг № 1")], ["обучение", "подряд", "безвозмездный", "услуги"])
        self.assertEqual(kind("ДОГОВОР № 45/27\nна оказание услуг связи"), "услуги")
        named = self.check(*CLEAN, end=("Статья 8. Юридические адреса и реквизиты Сторон", *END[1:]))
        self.assertEqual((self.titles(named), named.statuses[rules.PARTIES]), ([], "сходится: 2"))
        placed = self.swap(4, "4. Местонахождение склада: ул. ________. Срок поставки до 1 марта 2027 года.")
        self.assertEqual(self.titles(placed), ["Пустое место"], "местонахождение склада — не раздел реквизитов")

    def test_lease_payment_and_blanks_in_appendix(self):
        lease = self.check("1. Предмет договора: помещение.", "2. Арендная плата вносится до 10 числа.", "3. Пеня 0,1 %.", "4. Договор может быть досрочно прекращён.",
                           title="ДОГОВОР АРЕНДЫ № 1", end=(*END, "Приложение № 1", "Место: ________"))
        self.assertEqual(self.titles(lease), [])
        self.assertEqual(lease.later, ["в приложениях 1\u00a0строка с пустыми местами: бланк или пропуск"])

    def test_text_file_keeps_date_line_apart(self):
        start = "г. Кокшетау                                        «___» __________ 2027 года\n" + START
        self.assertEqual(self.titles(self.check(*CLEAN, start=start)), [])

    def test_summary_for_one_clean_contract(self):
        self.assertTrue(self.run_agent(self.txt(*CLEAN)).summary.startswith("Проверен 1\u00a0проект договора: замечаний нет."))


if __name__ == "__main__":
    unittest.main()
