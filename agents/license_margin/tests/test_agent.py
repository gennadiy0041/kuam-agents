"""Тесты запаса по лицензионным требованиям. Эталонные доли посчитаны вручную."""

import datetime as dt
import json
import math
import tempfile
import unittest
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from unittest import mock

import openpyxl

from agents.license_margin import agent as module
from agents.license_margin import demo, report, rules
from kuam_core.ai import AI
from kuam_core.contract import Context, InputError
from kuam_core.docs import read_text
from kuam_core.norms import Norms
from kuam_core.runner import check_params, temp_runner

FOLDER = Path(module.__file__).parent
HEAD = "Код преподавателя;Направление подготовки;Уровень;Форма занятости;Степень или звание;Договор до\n"
NORMS_HEAD = "Ключ;Правило;Значение;Источник;Редакция;Ссылка;Сверено с текстом\n"
BEFORE, SINCE = dt.date(2027, 2, 15), dt.date(2027, 2, 16)
PERCENT = "\u00a0%"
BOOK = rules.parse_directions(module.read_table(FOLDER / "directions.csv", module.BOOK), "directions.csv")


def people(place: str, staff_yes: int, staff_no: int, part: int = 0, level: str = "бакалавриат", start: int = 1) -> str:
    kinds = ["штатный;есть"] * staff_yes + ["штатный;нет"] * staff_no + ["совместитель;есть"] * part
    return "".join(f"К{n};{place};{level};{kind};\n" for n, kind in enumerate(kinds, start=start))


class Num(float):
    """Число из ячейки: деление на ноль даёт nan, потому что Python считает и ту ветку ЕСЛИ, которую Excel пропустит."""
    __add__ = __radd__ = lambda a, b: Num(float(a) + float(b))
    __mul__ = __rmul__ = lambda a, b: Num(float(a) * float(b))
    __sub__, __rsub__ = (lambda a, b: Num(float(a) - float(b))), (lambda a, b: Num(float(b) - float(a)))
    __truediv__ = lambda a, b: Num(float(a) / float(b)) if b else Num("nan")


class Blank(Num):
    """Пустая ячейка: в расчёте ноль, при сравнении с "" — истина."""
    __eq__, __hash__ = (lambda a, b: b == ""), None


def excel(formula: str, numbers: tuple) -> object:
    """Посчитать формулу калькулятора для строки 5 при других числах в ячейках C–H."""
    cells = {f"{letter}5": Num(n) if n != "" else Blank() for letter, n in zip("CDEFGH", numbers)}
    code = formula[1:].replace('=""', '==""').replace("&", "+")
    return eval(code, {"IF": lambda test, yes, no: yes if test else no, "OR": lambda *a: any(a),
                       "ROUND": lambda n, digits: n if math.isnan(n) else Num(round(n, digits)),
                       "ROUNDUP": lambda n, _: "" if math.isnan(n) else str(math.ceil(n)), **cells})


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

    def run_agent(self, staff: str, day: dt.date = demo.TODAY, encoding: str = "utf-8", head: str = HEAD, **files):
        inputs = {"staff": [self.write("преподаватели.csv", head + staff, encoding)]}
        inputs.update({key: [self.write(f"{key}.csv", text)] for key, text in files.items()})
        self.out = Path(tempfile.mkdtemp(dir=self.dir))
        ctx = Context(self.out, day, AI(mode="off"), norms=self.norms)
        result = module.AGENT.run(inputs, check_params(module.AGENT.manifest.params, {}), ctx)
        result.check()
        return result

    def override(self, *rows: str) -> None:
        own = self.dir / "own"
        own.mkdir(exist_ok=True)
        (own / "license_margin.csv").write_text(NORMS_HEAD + "\n".join(rows), encoding="utf-8")
        self.norms = Norms.load(FOLDER, own)


class CalculationTest(Base):
    def test_pedagogy_needs_three(self):
        limit = Fraction(60, 100)
        self.assertEqual(rules.hires_needed(11, 20, limit), 3)
        self.assertEqual(report.pct(rules.share(14, 23)), "60,87" + PERCENT)
        self.assertEqual(report.pct(rules.share(13, 22)), "59,09" + PERCENT)
        self.assertLess(rules.share(13, 22), limit)
        self.assertEqual(rules.promotions_needed(11, 20, limit), 1, "12 / 20 = 60 %")

    def test_it_has_no_margin(self):
        self.assertEqual(rules.can_leave(4, 12, Fraction(30, 100)), 0)
        self.assertEqual(rules.hires_needed(4, 12, Fraction(30, 100)), 0)
        self.assertEqual(report.pct(rules.share(3, 11)), "27,27" + PERCENT)

    def test_need_and_margin_are_exact_on_every_small_case(self):
        """Проверка перебором: меньше найденного числа не хватает, больше запаса уйти не может."""
        for percent in (30, 40, 50, 60, 70, 80):
            limit = Fraction(percent, 100)
            for whole in range(1, 25):
                for part in range(whole + 1):
                    need, spare = rules.hires_needed(part, whole, limit), rules.can_leave(part, whole, limit)
                    self.assertGreaterEqual(Fraction(part + need, whole + need), limit)
                    if need:
                        self.assertLess(Fraction(part + need - 1, whole + need - 1), limit)
                    if spare:
                        self.assertGreaterEqual(Fraction(part - spare, whole - spare), limit)
                    if not need and part > spare and whole > spare + 1:
                        self.assertLess(Fraction(part - spare - 1, whole - spare - 1), limit)

    def test_equal_share_is_enough_and_not_rounded(self):
        unit = rules.Unit(BOOK["042"], "bachelor", 18, 12, 9)
        check = rules.Thresholds(self.norms).check(unit, "degree", demo.TODAY)
        self.assertEqual((check.share, check.state, check.need, check.spare), (Fraction(1, 2), "edge", 0, 0))
        self.assertEqual(rules.hires_needed(5999, 10000, Fraction(60, 100)), 3, "59,99 % — это меньше 60 %")

    def test_full_share_and_empty_unit(self):
        self.assertIsNone(rules.hires_needed(9, 10, Fraction(1)))
        self.assertEqual(rules.hires_needed(10, 10, Fraction(1)), 0)
        self.assertIsNone(rules.share(0, 0))
        self.assertEqual(report.pct(None), "нет данных")

    def test_part_timers_count_in_the_whole_only(self):
        result = self.run_agent(people("6B042 Право", 9, 3, 6))
        self.assertEqual(result.tables[0].rows[0][2:4], ["9 из 18", "50" + PERCENT])
        self.assertEqual(result.tables[1].rows[0][2:4], ["12 из 18", "66,67" + PERCENT])

    def test_margin_is_shown(self):
        row = self.run_agent(people("7M041 Бизнес и управление", 9, 1, 1, "магистратура")).tables[0].rows[0]
        self.assertEqual(row[-1], "запас 4", "5 / 7 = 71,43 %, а 4 / 6 = 66,67 % ниже 70 %")


class ThresholdTest(Base):
    def limits(self, code: str, level: str, day: dt.date, kind: str = "degree"):
        found = rules.Thresholds(self.norms).at(kind, BOOK[code], level, day)
        return found and int(found.percent)

    def test_date_switches_the_row(self):
        self.assertEqual([self.limits("011", "bachelor", d) for d in (BEFORE, SINCE)], [50, 60])
        self.assertEqual([self.limits("042", "bachelor", d) for d in (BEFORE, SINCE)], [50, 50])
        before, since = (self.run_agent(people("6B011", 11, 9), day) for day in (BEFORE, SINCE))
        self.assertEqual(before.tables[0].rows[0][4:6], ["50" + PERCENT, "60" + PERCENT])
        self.assertEqual(since.tables[0].rows[0][4:6], ["60" + PERCENT, "60" + PERCENT])
        self.assertEqual([r.metrics[0].value for r in (before, since)], ["0", "1"])

    def test_transition_ends_after_twelve_months(self):
        text = people("6B011", 11, 9)
        waiting, late = self.run_agent(text, dt.date(2028, 2, 15)), self.run_agent(text, dt.date(2028, 2, 16))
        self.assertIn("16.02.2028", waiting.summary)
        self.assertNotIn("16.02.2028", late.summary)
        self.assertEqual([r.findings[0].severity for r in (waiting, late)], ["medium", "high"])

    def test_values_by_direction_and_level(self):
        expected = {("061", "bachelor"): 30, ("062", "bachelor"): 40, ("020", "bachelor"): 60, ("063", "master"): 50,
                    ("011", "master"): 70, ("041", "doctor"): 80}
        self.assertEqual({key: self.limits(*key, SINCE) for key in expected}, expected)
        self.assertEqual([self.limits(c, "bachelor", SINCE, "staff") for c in ("041", "011")], [40, 60])

    def test_missing_threshold_is_said_aloud(self):
        self.assertIsNone(self.limits("041", "master", SINCE, "staff"))
        result = self.run_agent(people("Дизайн будущего", 3, 1))
        self.assertEqual(result.tables[0].rows[0][3:], ["75" + PERCENT] + ["порог не задан"] * 3)
        self.assertTrue(any("порог не задан" in f.title for f in result.findings))

    def test_new_norm_changes_the_answer(self):
        self.assertEqual(self.run_agent(people("6B011", 11, 9)).metrics[2].value, "3")
        self.override("degree.bachelor.01.new;Педагогика;65;Приказ;;;да")
        self.assertEqual(self.run_agent(people("6B011", 11, 9)).metrics[2].value, "6", "17 / 26 = 65,38 %")
        self.override("new_from;Дата;01.09.2027;Приказ;;;да")
        self.assertEqual(self.limits("011", "bachelor", SINCE), 50)

    def test_own_table_of_the_university(self):
        head = "Направление;Уровень;Показатель;Порог, %;Действует с;Действует по;Документ и пункт\n"
        own = head + "6B011;бакалавриат;доля со степенью;55;;31.08.2027;Положение вуза, п. 3\n"
        result = self.run_agent(people("6B011", 11, 9), thresholds=own)
        self.assertEqual(result.tables[0].rows[0][4:], ["55" + PERCENT, "55" + PERCENT, "запас 0"])
        finding = next(f for f in result.findings if "запаса нет" in f.title)
        self.assertIn("Положение вуза, п. 3, не проверено", finding.source)
        for bad, message in (("6B011;бакалавриат;возраст;55;;;Д\n", "показатель"),
                             ("6B011;;доля штатных;155;;;Д\n", "число до 100"),
                             ("6B011;;доля штатных;55;скоро;;Д\n", "дату"),
                             ("6B011;;доля со степенью;55;;;Д\n6B011;;доля со степенью;56;;;Д\n", "разные пороги")):
            with self.subTest(bad), self.assertRaisesRegex(InputError, message):
                self.run_agent(people("6B011", 11, 9), thresholds=head + bad)


    def test_own_threshold_from_a_percent_cell(self):
        head = "Направление;Уровень;Показатель;Порог, %;Действует с;Документ и пункт;Дата проверки;Кто проверил\n"
        own = (head + "6B011;бакалавриат;доля со степенью;0,65;;Положение вуза;20.12.2026;Тестов Т.Т.\n"
               "6B061;бакалавриат;доля со степенью;45;01.09.2027;Положение вуза;;\n")
        result = self.run_agent(people("6B011", 11, 9) + people("6B061", 4, 8, start=50), thresholds=own)
        self.assertEqual(result.tables[0].rows[0][4:], ["65" + PERCENT, "65" + PERCENT, "не хватает 6"],
                         "17 / 26 = 65,38 %")
        self.assertIn("проверено 20.12.2026", result.findings[0].source)
        self.assertNotIn("Тестов", str(result.to_dict()))
        self.assertTrue(any("строка 3 — порог действует только с 01.09.2027" in n for n in result.notes))

    def test_full_share_cannot_be_reached_by_hiring(self):
        own = "Направление;Уровень;Показатель;Порог, %;Документ\n6B011;бакалавриат;доля со степенью;100;Приказ вуза\n"
        result = self.run_agent(people("6B011", 11, 9), thresholds=own)
        self.assertEqual((result.tables[0].rows[0][-1], result.metrics[2].value), ("приёмом не достичь", "—"))
        self.assertNotIn("не хватает 0", str(result.to_dict()))

    def test_current_violation_is_not_softened_by_the_transition(self):
        """45 % ниже и порога 50 %, который уже действует: срок до 2028 года дан только для роста до 60 %."""
        finding = self.run_agent(people("6B011", 9, 11)).findings[0]
        self.assertEqual(finding.severity, "high")
        self.assertIn("действует сейчас и не выполнен", finding.detail)
        self.assertIn("до порога 50\u00a0% не хватает 2", finding.evidence, "11 / 22 = 50 %")


class SummaryTest(Base):
    def test_rows_out_of_calculation_are_in_the_summary(self):
        unclear = "".join(f"Б{n};6B042;бакалавриат;штатный;доцент;\n" for n in range(3))
        result = self.run_agent(people("6B011", 3, 1) + unclear)
        self.assertIn("Не учтено: 3\u00a0спорные строки, вывод предварительный", result.summary)
        self.assertIn("Не посчитаны совсем: Право, бакалавриат", next(
            f.detail for f in result.findings if f.title.startswith("Не вошли")))

    def test_no_threshold_is_not_success(self):
        self.assertIn("Порог не задан ни для одного", self.run_agent(people("Дизайн будущего", 3, 1)).summary)

    def test_share_of_all_staff_is_in_the_summary(self):
        """Право: со степенью 10 / 20 = 50 % — хватает, а штатных 11 / 20 = 55 % при пороге 60 %."""
        result = self.run_agent(people("6B042", 10, 1, 9))
        self.assertIn("Доля всех штатных ниже порога: Право, бакалавриат", result.summary)
        self.assertIn("не хватает штатных — 3", result.findings[0].title, "14 / 23 = 60,87 %")


class RowsTest(Base):
    def test_repeat_is_counted_once(self):
        result = self.run_agent(people("6B011", 11, 9) + "К1;Педагогика и психология;бакалавриат;штатный;есть;\n")
        self.assertEqual(result.tables[0].rows[0][2], "11 из 20")
        finding = next(f for f in result.findings if f.title.startswith("Повторы"))
        self.assertIn("строки 2 и 22", finding.evidence)

    def test_private_columns_are_refused(self):
        for column in ("ИИН", "Дата рождения", "ФИО преподавателя", "Возраст", "Туған күні",
                       "Фамилия, имя, отчество (при его наличии)", "Год и место рождения", "Дата рожд.",
                       "Дата рождения (дд.мм.гггг)", "Индивидуальный идентификационный номер",
                       "Тегі, аты, әкесінің аты"):
            head = HEAD.replace("\n", f";{column}\n")
            with self.subTest(column), self.assertRaisesRegex(InputError, "лишние персональные данные"):
                self.run_agent(people("6B011", 1, 1), head=head)
        with self.assertRaisesRegex(InputError, "похоже на ИИН"):
            self.run_agent("000000000000;6B011;;штатный;есть;\n")
        with self.assertRaisesRegex(InputError, "лишние персональные данные"):
            self.run_agent(people("6B011", 1, 1),
                           courses="Код;Вид курса;Часы;Дата окончания;ИИН\nК1;ИИ;18;01.09.2026;1\n")

    def test_private_values_are_refused_and_not_repeated(self):
        for value, message in (("Тестов Тест Тестович", "похожа на ФИО"), ("ИИН 000000 000000", "похоже на ИИН")):
            with self.subTest(value), self.assertRaisesRegex(InputError, message) as caught:
                self.run_agent(f"К1;6B011;;штатный;есть;;{value}\n", head=HEAD.replace("\n", ";Преподаватель\n"))
            self.assertNotIn(value[4:], str(caught.exception), "текст ошибки сохраняется в журнале запуска")

    def test_unclear_rows_are_shown_not_guessed(self):
        bad = ("Б1;6B011;бакалавриат;штатный;;\nБ2;6B011;бакалавриат;почасовик;есть;\n"
               ";6B011;бакалавриат;штатный;есть;\n"
               "Б4;;бакалавриат;штатный;есть;\nБ5;7M011;бакалавриат;штатный;есть;\nБ6;Педагогика;;штатный;доцент;\n"
               "Б7;6B011;;штатный;есть;\nБ7;6B042;;штатный;нет;\n")
        result = self.run_agent(people("6B011", 11, 9) + bad)
        self.assertEqual(result.tables[0].rows[0][2], "11 из 20")
        self.assertEqual([row[1] for row in result.tables[-1].rows], list(range(22, 30)))
        finding = next(f for f in result.findings if "Не вошли" in f.title)
        self.assertIn("8\u00a0строк", finding.title)
        self.assertIn("11 / 25 = 44\u00a0%", finding.detail, "худший случай: Б1, Б2, строка без кода, Б5 и Б7")

    def test_words_people_really_write(self):
        cases = {"кандидат педагогических наук": True, "к.п.н.": True, "к.ф.-м.н.": True, "доктор PhD": True,
                 "к.п.н., доцент": True, "Доктор PhD, ассоциированный профессор": True, "п.ғ.к.": True,
                 "PhD докторы": True,
                 "Есть": True, "бар": True, "магистр": False, "магистр педагогических наук": False, "нет": False,
                 "докторант": None, "магистр, докторант PhD": None, "доцент": None, "": None, "-": None}
        self.assertEqual({text: rules.parse_degree(text) for text in cases}, cases)
        places = {"6B01101 Педагогика": "011", "6В012": "012", "7М061 ИКТ": "061", "Құқық": "042", "икт": "061",
                  "6B06 Информационно-коммуникационные технологии": "", "Педагогические науки": "01"}
        self.assertEqual({text: rules.find_direction(text, BOOK)[0].code for text in places}, places)

    def test_title_in_its_own_column(self):
        head = "ID;Образовательная программа;Форма занятости;Ученая степень;Ученое звание\n"
        rows = ("1;6B04201 Юриспруденция;штатный;нет;доцент\n2;6B04201 Юриспруденция;штатный;к.ю.н.;\n"
                "3;6B04201 Юриспруденция;штатный;нет;-\n4;6B04201 Юриспруденция;штатный;магистр;лектор\n")
        result = self.run_agent(rows, head=head)
        self.assertEqual(result.tables[0].rows[0][:3], ["Право", "бакалавриат", "2 из 3"])
        self.assertIn("«магистр, лектор»", result.tables[-1].rows[0][3], "прочерк — звания нет, «лектор» решают кадры")

    def test_one_cell_with_two_values_is_not_guessed(self):
        result = self.run_agent(people("6B011", 11, 9) + "Б1;6B011, 6B042;;штатный;есть;\n"
                                "Б2;Право;бакалавриат, магистратура;штатный;есть;\n")
        self.assertEqual([row[2] for row in result.tables[0].rows], ["11 из 20"])
        self.assertEqual([row[1] for row in result.tables[-1].rows], [22, 23])

    def test_service_rows_are_not_people(self):
        result = self.run_agent("1;2;3;4;5;6\n" + people("6B011", 11, 9) + "Барлығы;20;;;;\n")
        self.assertEqual(result.tables[0].rows[0][2], "11 из 20")
        self.assertFalse(any("Не вошли" in f.title for f in result.findings))
        self.assertTrue(any("строки 2, 23" in n for n in result.notes))

    def test_two_contract_dates_of_one_code(self):
        rows = people("6B061", 4, 8).replace("К1;6B061;бакалавриат;штатный;есть;", "К1;6B061;бакалавриат;штатный;есть;"
                                             "31.08.2028", 1) + "К1;6B061;бакалавриат;штатный;есть;01.03.2027\n"
        result = self.run_agent(rows)
        self.assertTrue(any("договоры заканчиваются" in f.title for f in result.findings), "взят ближайший срок")
        self.assertIn("разные сроки договора (строки 2, 14)", result.tables[-1].rows[0][3])

    def test_inconvenient_files(self):
        text = people("6B011", 11, 9)
        for encoding in ("cp1251", "utf-8-sig", "utf-16"):
            self.assertEqual(self.run_agent(text, encoding=encoding).metrics[2].value, "3", encoding)
        extra = text.replace("\n", ";лишнее\n") + "Итого;20;;;;;\n"
        result = self.run_agent(extra, head=HEAD.replace("\n", ";Кафедра\n"))
        self.assertEqual(result.tables[0].rows[0][2], "11 из 20")
        self.assertIn("строка 22", next(n for n in result.notes if n.startswith("Пропущены строки с итогами")))
        for staff, head, message in (("", "", "пустой"), ("", HEAD, "нет строк"),
                                     ("К1;6B011;x\n", "Код;Направление;X\n", "Форма занятости"),
                                     ("К1;6B011;;штатный;;\n", HEAD, "нет ни одной строки")):
            with self.subTest(message), self.assertRaisesRegex(InputError, message):
                self.run_agent(staff, head=head)

    def test_contracts(self):
        rows = people("6B061", 4, 8).splitlines()
        rows[0] += "31.05.2027"
        rows[5] += "01.02.2026"
        rows[6] += "бессрочно"
        result = self.run_agent("\n".join(rows) + "\n")
        finding = next(f for f in result.findings if "договоры" in f.title)
        self.assertIn("3 / 11 = 27,27", finding.evidence)
        self.assertEqual([row[1:] for row in result.tables[-1].rows],
                         [[7, "6B061", "срок договора уже прошёл", "да"]], "бессрочный договор — не ошибка")
        self.assertEqual(result.tables[0].rows[0][2], "4 из 12")


class ScenarioTest(Base):
    HEAD = "Направление;Уровень;Действие;Сколько человек;Форма занятости;Степень;Дата\n"

    def play(self, steps: str):
        return self.run_agent(people("6B011", 11, 9) + people("6B061", 4, 8, start=50), scenario=self.HEAD + steps)

    def test_before_and_after(self):
        rows = self.play("6B061;;уход;1;штатный;есть;01.06.2027\n6B011;;приём;1;;есть;01.09.2027\n"
                         "6B011;;приём;2;;есть;01.03.2027\n").tables[2].rows
        self.assertEqual([r[3:] for r in rows], [
            ["55" + PERCENT, "59,09" + PERCENT, "60" + PERCENT, "не хватает 1"],
            ["33,33" + PERCENT, "27,27" + PERCENT, "30" + PERCENT, "не хватает 1"],
            ["59,09" + PERCENT, "60,87" + PERCENT, "60" + PERCENT, "запас 0"]])

    def test_threshold_of_the_step_date(self):
        rows = self.play("6B011;;защита;1;;;15.02.2027\n").tables[2].rows
        self.assertEqual(rows[0][4:], ["60" + PERCENT, "50" + PERCENT, "запас 4"], "8 / 16 = 50 %, а 7 / 15 меньше")

    def test_everyone_leaves(self):
        text = "К1;6B021;;штатный;есть;\n"
        rows = self.run_agent(text, scenario=self.HEAD + "6B021;;уход;1;;есть;\n").tables[2].rows
        self.assertEqual((rows[0][4], rows[0][6]), ("нет данных", "нет данных"))

    def test_impossible_steps_are_not_applied(self):
        result = self.play("6B061;;уход;5;;есть;\n6B061;;уход;два;;есть;\n;;приём;1;;есть;\n6B061;;приём;1;;;\n"
                           "6B061;;приём;1;;есть;\n")
        self.assertEqual([r[4] for r in result.tables[2].rows], ["38,46" + PERCENT], "применён один шаг: 5 / 13")
        self.assertEqual(sorted(r[1] for r in result.tables[-1].rows), [2, 3, 4, 5])


    def test_step_in_the_past_is_not_applied(self):
        result = self.play("6B011;;приём;3;;есть;01.09.2026\n")
        self.assertEqual([t.title for t in result.tables if t.title.startswith("Что если")], [])
        self.assertIn("дата раньше даты расчёта", result.tables[-1].rows[0][3])


class CourseTest(Base):
    HEAD = "Код;Вид курса;Часы;Дата окончания\n"

    def test_states(self):
        rows = ("К1;по профилю;72;21.12.2023\nК2;профильный;72;21.06.2024\nК3;по профилю;72;22.06.2024\n"
                "К4;по профилю;72;20.12.2023\nК4;искусственный интеллект;17;01.09.2026\nК5;ИИ;18;01.09.2026\n"
                "К9;ИИ;18;01.09.2026\nК5;танцы;72;01.09.2026\n"
                "К3;ИИ;18;01.09.2027\nК1;инклюзивное образование;72;01.01.2020\n")
        result = self.run_agent(people("6B011", 3, 2, 1), courses=self.HEAD + rows)
        self.assertEqual([r[1:] for r in result.tables[2].rows], [
            ["по профилю дисциплин", 1, 2, 1, 1], ["по искусственному интеллекту", 1, 0, 0, 5],
            ["по инклюзивному образованию", 1, 0, 0, 0]])
        self.assertEqual([r[1] for r in result.tables[-1].rows], [6, 8, 9, 10],
                         "мало часов, чужой код, неизвестный вид, курс ещё идёт")

    def test_missing_inclusive_course(self):
        result = self.run_agent(people("6B011", 3, 2), courses=self.HEAD + "К1;инклюзия;36;01.09.2026\n")
        self.assertTrue(any("инклюзивному" in f.title for f in result.findings))

    def test_hours_with_a_unit(self):
        rows = "К1;ИИ;18 ч.;01.09.2026\nК2;ИИ;много;01.09.2026\n"
        result = self.run_agent(people("6B011", 1, 1), courses=self.HEAD + rows)
        self.assertEqual(result.tables[2].rows[1][1:], ["по искусственному интеллекту", 1, 0, 0, 1])
        self.assertEqual([row[3] for row in result.tables[-1].rows], ["курс не учтён: часы «много» не распознаны"])

    def test_group_of_each_course_is_explained(self):
        """Профильный курс приказ требует от штатных (3), курс по ИИ — от всех (4)."""
        result = self.run_agent(people("6B011", 2, 1, 1), courses=self.HEAD + "К1;инклюзия;72;01.09.2026\n")
        profile, ai = ((f.title[-4:], f.detail) for f in result.findings if f.title.startswith("Курсы"))
        self.assertEqual((profile[0], ai[0]), ("из 3", "из 4"))
        self.assertIn("основное место работы", profile[1])
        self.assertIn("не выделяет совместителей", ai[1])

    def test_hours_come_from_norms(self):
        self.override("course.ai.hours;Часов;36;Приказ;;;да")
        result = self.run_agent(people("6B011", 1, 1), courses=self.HEAD + "К1;ИИ;18;01.09.2026\n")
        self.assertIn("часов 18, а нужно не меньше 36", str(result.tables[-1].rows))


class ResultTest(Base):
    def test_demo(self):
        runner = temp_runner({"license_margin": module.AGENT})
        self.addCleanup(runner.close)
        run_id = runner.demo("license_margin", "тест")
        result, out = runner.result(run_id), runner.run_dir(run_id) / "out"
        self.assertEqual([m["value"] for m in result["metrics"]], ["0", "1", "3", "2"])
        self.assertIn("не хватает 3\u00a0штатных преподавателей", result["summary"])
        self.assertIn("(11 + 3) / (20 + 3) = 60,87", result["findings"][0]["evidence"])
        self.assertLessEqual(len(result["findings"]), 15)
        self.assertTrue(all(len(t["columns"]) <= 7 for t in result["tables"]))
        self.assertNotIn("Не сверено", str(result["notes"]))
        self.assertEqual(len(result["files"]), 4)
        self.assertEqual(result["restricted"], ["Только для кадров — коды и сроки.xlsx"])
        self.assertTrue(any("не проверяет пп. 15.4" in n and "20 % вместо 10 %" in n for n in result["notes"]))
        self.assertLessEqual(len(result["summary"]), 260)
        self.assertLessEqual(max(len(m["label"]) for m in result["metrics"]), 28)
        self.assert_no_codes(result, out, [row[0] for row in demo.staff_rows()])

    def assert_no_codes(self, result: dict, out: Path, codes: list[str]):
        """Коды есть только в файле для кадров: ни на экране, ни в черновиках, ни в файлах для руководства."""
        texts = {"result.json": json.dumps(result, ensure_ascii=False),
                 "docx": read_text(out / "Справка для ректора.docx")}
        for path in out.glob("*.xlsx"):
            book = openpyxl.load_workbook(path)
            texts[path.name] = " ".join(str(cell) for sheet in book for row in sheet.iter_rows(values_only=True)
                                        for cell in row if cell)
        private = texts.pop("Только для кадров — коды и сроки.xlsx")
        self.assertTrue(any(code in private for code in codes))
        for name, text in texts.items():
            self.assertEqual([code for code in codes if code in text], [], name)

    def test_only_one_file_is_needed(self):
        result = self.run_agent(people("6B011", 11, 9))
        self.assertEqual([p.name for p in result.files],
                         ["Справка для ректора.docx", "Запас по направлениям.xlsx", "Калькулятор что если.xlsx"])
        self.assertTrue(any("курсах не загружен" in n for n in result.notes))
        self.assertTrue(any("Нет шагов сценария" in n for n in result.notes))

    def test_calculator_has_formulas_and_safe_names(self):
        self.run_agent(people("=1+1", 3, 1) + people("6B011", 11, 9, start=50))
        sheet = openpyxl.load_workbook(self.out / "Калькулятор что если.xlsx").active
        self.assertEqual([sheet.cell(5, c).value for c in range(3, 9)], [20, 11, 60, 0, 0, 0])
        self.assertEqual((sheet["A6"].value, sheet["A6"].data_type), ("=1+1", "s"))
        wrong = ("нет данных", "проверьте число людей")
        cases = {(20, 11, 60, 0, 0, 0): (11 / 20, "не хватает 3"), (20, 11, 60, 3, 0, 0): (14 / 23, "порог выполнен"),
                 (20, 11, 60, 0, 0, 1): (12 / 20, "порог выполнен"), (12, 4, 30, 0, 1, 0): (3 / 11, "не хватает 1"),
                 (1000, 333, 33.3, 0, 0, 0): (333 / 1000, "порог выполнен"),
                 (10, 9, 100, 0, 0, 0): (9 / 10, "приёмом не достичь"),
                 (10, 9, "", 0, 0, 0): (9 / 10, "порог не задан"),
                 (9, 9, 30, 1, 0, 2): wrong,                                  # со степенью стало бы 12 из 10
                 (20, 11, 60, 5, 12, 0): wrong, (3, 3, 50, 0, 3, 0): wrong}   # уходят 12 из 11; уходят все
        for numbers, expected in cases.items():
            with self.subTest(numbers):
                self.assertEqual(tuple(excel(sheet[cell].value, numbers) for cell in ("I5", "J5")), expected)

    def test_rector_note_names_what_did_not_fit(self):
        codes = ("011", "012", "013", "014", "015", "016", "017", "018")
        self.run_agent("".join(people(f"6B{code}", 1, 9, start=n * 10) for n, code in enumerate(codes)))
        text = read_text(self.out / "Справка для ректора.docx")
        self.assertIn("Ещё направлений в таблице XLSX: 2", text)
        self.assertIn("Ещё случаев ниже порога: 6", text)

    def test_many_directions_stay_readable(self):
        codes = [key for key in sorted(BOOK) if key.isdigit()][1:30]
        result = self.run_agent("".join(people(f"6B{code}", 1, 9, start=n * 10) for n, code in enumerate(codes)))
        self.assertEqual((len(result.findings), len(result.charts[0].bars)), (15, 12))
        self.assertIn("15 замечаний из", result.notes[0])
        labels = [bar.label for bar in result.charts[0].bars]
        self.assertLessEqual(max(map(len, labels)), 45)
        self.assertEqual(len(set(labels)), len(labels), "сокращённые названия не совпадают")


class AITest(Base):
    def explain(self, change=None):
        """Подменить ответ модели: по умолчанию верный, change портит его."""
        def ask(_self, _task, _instructions, data, _schema, **_):
            self.sent = data
            items = [{"id": 0, "ru": "Доля 55\u00a0% при пороге 60\u00a0%. Не хватает 3 специалистов.",
                      "kk": "Үлесі 55\u00a0%, шекті мән 60\u00a0%. 3 маман жетіспейді."}]
            return {"items": change(items) if change else items}
        with mock.patch.object(AI, "ask_json", ask):
            result = self.run_agent(people("6B011", 11, 9))
        return next(d.body for d in result.drafts if d.title.startswith("Пояснение"))

    def test_correct_answer_is_used_and_no_codes_are_sent(self):
        body = self.explain()
        self.assertIn("Не хватает 3 специалистов", body)
        self.assertIn("3 маман жетіспейді", body)
        self.assertNotIn("К1", self.sent)

    def test_answer_against_data_is_dropped(self):
        def replace(old, new):
            return lambda items: [{**i, "ru": i["ru"].replace(old, new)} for i in items]
        cases = {"чужое число": replace("3 спец", "5 спец"), "другая доля": replace("55", "65"),
                 "нет порога": replace(" при пороге 60\u00a0%", ""), "чужая дата": replace("Доля", "С 01.01.2030 доля"),
                 "скрыта нехватка": replace("Не хватает 3", "Запас 3"),
                 "чужое направление": lambda items: [{**items[0], "id": 7}],
                 "пусто": lambda items: []}
        for name, change in cases.items():
            with self.subTest(name):
                body = self.explain(change)
                self.assertIn("Не хватает штатных со степенью: 3.", body)
                self.assertNotIn("маман", body, "отбрасываются оба языка")

    def test_own_text_passes_own_check(self):
        thresholds = rules.Thresholds(self.norms)
        for part, whole in ((11, 20), (4, 12), (9, 18), (12, 18)):
            check = thresholds.check(rules.Unit(BOOK["011"], "bachelor", whole, whole, part), "degree", BEFORE)
            picture = report.Picture(BEFORE, SINCE, "ф", thresholds, [check], [])
            for text in report.explain(check, picture).values():
                self.assertTrue(report.truthful(text, text, check), text)


class NormsFileTest(Base):
    def test_every_row_is_complete(self):
        columns = [module.Column(*pair) for pair in (("key", "Ключ"), ("value", "Значение"), ("url", "Ссылка"),
                                                     ("ok", "Сверено с текстом"))]
        table = module.read_table(FOLDER / "norms.csv", tuple(columns))
        self.assertTrue(all(r["url"].startswith("https://") and r["ok"] == "да" for r in table))
        self.assertTrue(all(Decimal(r["value"]) > 0 for r in table if r["key"] != "new_from"))


if __name__ == "__main__":
    unittest.main()
