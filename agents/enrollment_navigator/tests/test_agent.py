"""Тесты навигатора зачисления: пункты приёмки, границы порогов, неудобные файлы, ИИ и показ."""

import datetime as dt
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import openpyxl

from agents.enrollment_navigator import agent as module
from agents.enrollment_navigator import demo, reading, rules
from kuam_core.ai import AI
from kuam_core.contract import Context, InputError
from kuam_core.docs import read_blocks
from kuam_core.norms import Norms
from kuam_core.runner import temp_runner

TODAY = dt.date(2027, 8, 10)
APPS = "ID заявки;Программа;Уровень;Язык общения;Дата заявки;Текущий этап;Дата этапа;Статус;Источник\n"
STEPS = "ID заявки;Шаг;Выполнен;Дата\n"
CONTACTS = "ID заявки;Дата;Шаг;Результат\n"
CHECKLIST = ("Шаг;Порядок;Уровень;Обязательный;Крайний срок;Напомнить через, дней;Текст на русском;Текст на казахском\n"
             "Аттестат;1;все;да;15.08;5;[имя], нужен аттестат до {срок};[есімі], аттестат {срок} дейін керек\n"
             "Договор;2;все;да;;3;[имя], подпишите договор до {срок};\n"
             "Общежитие;3;все;нет;;1;;\n")
NORMS_HEAD = "Ключ;Правило;Значение;Источник\n"


def app(key, level="бакалавриат", language="рус", applied="01.08.2027", stage="Документы", status="активна",
        program="Право", source="сайт"):
    return f"{key};{program};{level};{language};{applied};{stage};{applied};{status};{source}\n"


class Case(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.norms_dir = self.dir / "norms"
        self.norms_dir.mkdir()

    def write(self, name, text, encoding="utf-8"):
        path = self.dir / f"{name}.csv"
        path.write_bytes(text.encode(encoding))
        return [path]

    def book(self, name, *sheets):
        """XLSX из листов, лист — список строк."""
        path, book = self.dir / f"{name}.xlsx", openpyxl.Workbook()
        book.remove(book.active)
        for number, rows in enumerate(sheets, start=1):
            sheet = book.create_sheet(f"Лист {number}")
            for row in rows:
                sheet.append(row)
        book.save(path)
        return [path]

    def run_agent(self, apps, steps=None, contacts=None, checklist=CHECKLIST, price="", limit="30", ai=None,
                  today=TODAY, head=APPS, steps_head=STEPS, **files):
        inputs = {"applications": self.write("Заявки", head + apps),
                  "steps": self.write("Шаги", steps_head + (steps or "A-1;Аттестат;нет;\n"))} | files
        if contacts is not None:
            inputs["contacts"] = self.write("Касания", CONTACTS + contacts)
        if checklist:
            inputs["checklist"] = self.write("Список", checklist)
        out = self.dir / "out"
        out.mkdir(exist_ok=True)
        ctx = Context(out, today, ai or AI(mode="off"), norms=Norms.load(module.HERE, self.norms_dir))
        result = module.AGENT.run(inputs, {"price": price, "limit": limit}, ctx)
        result.check()
        return result

    def override(self, key, value):
        (self.norms_dir / "enrollment_navigator.csv").write_text(
            f"{NORMS_HEAD}{key};Правило;{value};Приказ вуза\n", encoding="utf-8")


def listed(result):
    return [row[0] for row in result.tables[0].rows]


def addressees(result):
    return {key for d in result.drafts if d.kind == "message" for key in d.addressee.split(", ")}


def problems(result):
    """Замечания к файлам: место → что не так."""
    table = next((t for t in result.tables if t.title == "Что исправить в выгрузке"), None)
    return {(r[0], r[1]): r[3] for r in table.rows} if table else {}


def excluded(result):
    return {b.label: b.value for b in result.charts[0].bars if b.label in rules.EXCLUDED}


class AcceptanceTest(Case):
    def test_funnel_and_excluded_equal_unique_ids(self):
        apps = (app("A-1") + app("A-2", stage="Договор") + app("A-3", status="зачислен") + app("A-4", status="отказ")
                + app("A-5") + app("A-5") + app("A-6") + app("A-6", status="отказ") + app("A-7", stage="Космос")
                + app("A-8", applied="01.06.2026") + app("A-9", status="?") + ";;;;;;;активна;\n")
        result = self.run_agent(apps, contacts="A-2;01.08.2027;;просил больше не писать\n")
        self.assertEqual(sum(b.value for b in result.charts[0].bars), 9)
        self.assertEqual(excluded(result), {"Зачислены": 1, "Отказ": 1, "Просили не писать": 1,
                                            "Прошлый набор": 1, "Данные под вопросом": 2})
        self.assertIn(("Космос", 1), [(b.label, b.value) for b in result.charts[0].bars])

    def test_closed_step_gets_no_more_messages(self):
        before = self.run_agent(app("A-1"))
        self.assertEqual(listed(before), ["A-1"])
        self.assertIn("аттестат", before.drafts[0].body)
        after = self.run_agent(app("A-1"), steps="A-1;Аттестат;нет;\nA-1;Аттестат;да;09.08.2027\n")
        self.assertEqual((listed(after), after.drafts), ([], []))

    def test_contact_gap_boundary(self):
        two = self.run_agent(app("A-1"), contacts="A-1;08.08.2027;Аттестат;не ответил\n")
        three = self.run_agent(app("A-1"), contacts="A-1;07.08.2027;Аттестат;не ответил\n")
        self.assertEqual((listed(two), listed(three)), ([], ["A-1"]))

    def test_after_three_reminders_human_decides(self):
        touches = "".join(f"A-1;{day}.08.2027;Аттестат;не ответил\n" for day in ("01", "04"))
        self.assertEqual(addressees(self.run_agent(app("A-1"), contacts=touches)), {"A-1"})
        result = self.run_agent(app("A-1"), contacts=touches + "A-1;07.08.2027;Аттестат;не ответил\n")
        self.assertEqual((listed(result), result.drafts), (["A-1"], []))
        self.assertEqual(result.tables[0].rows[0][5], rules.CALL)

    def test_reference_amount(self):
        apps = "".join(app(f"A-{n}") for n in range(1, 41)) + app("A-41", status="зачислен")
        amount = self.run_agent(apps, price="600 000").metrics[-1]
        self.assertEqual(amount.value, "24\u00a0000\u00a0000\u00a0₸")
        self.assertIn("40 × 600\u00a0000\u00a0₸", amount.note)
        self.assertIn("не прогноз", amount.note)

    def test_order_ignores_program_source_and_price(self):
        def rows(program, source):
            return (app("A-1", applied="04.08.2027", program=program, source=source) + app("A-2", applied="01.08.2027")
                    + app("A-3", applied="02.08.2027", program=source, source=program))
        first = self.run_agent(rows("Право", "сайт"), price="100")
        second = self.run_agent(rows("Туризм", "звонок"), price="9 999 999")
        self.assertEqual(listed(first), ["A-2", "A-3", "A-1"])
        self.assertEqual(listed(second), listed(first))

    def test_personal_columns_are_refused(self):
        body = "A-1;Право;бакалавриат;рус;01.08.2027;Документы;01.08.2027;активна;сайт;{}\n"
        for title in ("ИИН", "ИИН абитуриента", "ФИО", "Ф.И.О.", "Мобильный телефон (контакт)", "E-mail",
                      "Основной контакт", "Номер телефона", "Почтовый адрес", "Заявитель", "Аты-жөні"):
            files = {"applications": self.write("Заявки", APPS.strip() + f";{title}\n" + body.format("x"))}
            with self.subTest(title), self.assertRaisesRegex(InputError, "удалите колонку"):
                module.AGENT.run(files | {"steps": self.write("Шаги", STEPS + "A-1;Аттестат;нет;\n")},
                                 {"price": "", "limit": "30"}, Context(self.dir, TODAY, AI(mode="off"),
                                                                       norms=Norms.load(module.HERE)))

    def test_personal_values_are_refused_without_quoting(self):
        for secret in ("000000 000000", "+7 700 000 00 00", "a.student@mail.example", "Примеров Пример Примерович"):
            with self.subTest(secret), self.assertRaisesRegex(InputError, "строка 2: похоже на") as caught:
                self.run_agent(app("A-1"), contacts=f"A-1;01.08.2027;Аттестат;{secret}\n")
            self.assertNotIn(secret, str(caught.exception))
        self.run_agent(app("A-1", program="Педагогика им. А. Примерова"))

    def test_no_text_in_language_no_draft(self):
        done = "A-1;Аттестат;да;02.08.2027\nA-2;Аттестат;нет;\n"
        result = self.run_agent(app("A-1", language="каз") + app("A-2", language="турецкий"), steps=done)
        self.assertEqual((sorted(listed(result)), result.drafts), (["A-1", "A-2"], []))
        finding = next(f for f in result.findings if "Нет текста" in f.title)
        self.assertIn("A-1: шаг «Договор», язык «казахский»", finding.evidence)
        self.assertIn("A-2: шаг «Аттестат», язык «турецкий»", finding.evidence)


class RulesTest(Case):
    ENDS = ((28, 8), (10, 1))

    def test_deadlines(self):
        day = dt.date
        self.assertEqual(rules.campaign_end(day(2027, 7, 5), self.ENDS), day(2027, 8, 28))
        self.assertEqual(rules.campaign_end(day(2027, 8, 28), self.ENDS), day(2027, 8, 28))
        self.assertEqual(rules.campaign_end(day(2027, 11, 5), self.ENDS), day(2028, 1, 10))
        end = day(2027, 8, 25)
        cases = [(None, day(2027, 7, 1), end), ((15, 8), day(2027, 7, 1), day(2027, 8, 15)),
                 ((15, 8), day(2027, 8, 15), day(2027, 8, 15)), ((15, 8), day(2027, 8, 16), end),
                 ((30, 8), day(2027, 7, 1), end)]
        for own, applied, expected in cases:
            step = rules.Step("Шаг", 2, 1, ("бакалавриат",), True, own, 5, {})
            self.assertEqual(rules.step_deadline(step, applied, end), expected, (own, applied))
        for bad in ("31.02", "25/08", "август", "5.8"):
            with self.assertRaises(InputError):
                rules.day_month(bad)

    def test_last_mark_wins_and_undated_yes_is_final(self):
        def closed(*marks):
            history = [rules.Mark("Ш", row, done, date) for row, (done, date) in enumerate(marks)]
            return rules.last_marks(history)["Ш"].done
        early, late = dt.date(2027, 8, 1), dt.date(2027, 8, 5)
        self.assertTrue(closed((False, None), (True, early)))
        self.assertTrue(closed((True, early), (False, None)))
        self.assertFalse(closed((True, early), (False, late)))
        self.assertTrue(closed((True, None), (False, late)))

    def test_list_thresholds(self):
        """Срок 25.08: договор. Напомнить через 3 дня, срок близко за 5, нет движения больше 14."""
        def reason(moved, today=TODAY):
            result = self.run_agent(app("A-1", applied="20.07.2027"), steps=f"A-1;Аттестат;да;{moved}\n", today=today)
            return result.tables[0].rows[0][4].replace("\u00a0", " ") if result.tables[0].rows else ""
        self.assertEqual(reason("08.08.2027"), "")
        self.assertEqual(reason("07.08.2027"), "ждёт 3 дня")
        self.assertEqual(reason("27.07.2027"), "ждёт 14 дней")
        self.assertEqual(reason("26.07.2027"), "нет движения 15 дней")
        self.assertEqual(reason("18.08.2027", dt.date(2027, 8, 19)), "")
        self.assertEqual(reason("19.08.2027", dt.date(2027, 8, 20)), "до срока 5 дней")
        self.assertEqual(reason("24.08.2027", dt.date(2027, 8, 25)), "срок сегодня")

    def test_late_step_goes_to_human(self):
        result = self.run_agent(app("A-1"), today=dt.date(2027, 8, 17))
        self.assertEqual(result.tables[0].rows[0][5], rules.LATE)
        self.assertEqual(result.drafts, [])
        self.assertIn("Срок шага прошёл", result.findings[0].title)

    def test_ready_application_is_shown(self):
        result = self.run_agent(app("A-1"), steps="A-1;Аттестат;да;02.08.2027\nA-1;Договор;да;03.08.2027\n")
        self.assertEqual(listed(result), [])
        self.assertIn("Все шаги закрыты", result.findings[0].title)

    def test_changed_norms_change_result(self):
        contacts = "A-1;07.08.2027;Аттестат;не ответил\n"
        self.assertEqual(listed(self.run_agent(app("A-1"), contacts=contacts)), ["A-1"])
        self.override("contact_gap_days", "4")
        self.assertEqual(listed(self.run_agent(app("A-1"), contacts=contacts)), [])
        self.override("max_reminders", "1")
        self.assertEqual(self.run_agent(app("A-1"), contacts=contacts).drafts, [])
        self.override("enroll_end_bachelor", "12.08")
        self.assertEqual(self.run_agent(app("A-1")).tables[0].rows[0][3], dt.date(2027, 8, 12))


class FilesTest(Case):
    def test_two_files_are_enough(self):
        result = self.run_agent(app("A-1"), steps="A-1;Заявление;да;01.08.2027\n", checklist=None)
        row = result.tables[0].rows[0]
        self.assertEqual((row[1], row[2], row[3]), ("Аттестат или диплом", 9, dt.date(2027, 8, 25)))
        self.assertIn("Журнал касаний не загружен", result.notes[0])
        self.assertEqual(result.metrics[-1].value, "не посчитана")

    def test_awkward_rows_are_shown(self):
        apps = (app("A-1", language="Қазақша", level="Бакалавр") + app("A-2", applied="вчера")
                + app("A-3", applied="01.09.2027")
                + app("A-4", level="курсы") + app("A-5") + app("A-5", stage="Оплата") + "Итого;;;;;;;;5\n")
        steps = ("A-1;аттестат;частично;\nA-1;Анкета;да;\nA-77;Аттестат;да;01.08.2027\nA-1;Договор;нет;12.12.2027\n")
        result = self.run_agent(apps, steps, contacts="A-1;когда-то;Аттестат;\nA-1;01.08.2027;Анкета;\n")
        table = next(t for t in result.tables if t.title == "Что исправить в выгрузке")
        # в строках 3 и 4 испорчены обе даты: заявки и этапа
        self.assertEqual([(r[0], r[1]) for r in table.rows],
                         [("Заявки.csv", n) for n in (3, 3, 4, 4, 5, 7, 8)] + [("Шаги.csv", n) for n in (2, 3, 4, 5)]
                         + [("Касания.csv", n) for n in (2, 3)])
        self.assertEqual(excluded(result), {"Данные под вопросом": 4})
        self.assertEqual(listed(result), [], "непонятную дату касания считаем сегодняшней")

    def test_cp1251_and_text_dates(self):
        text = APPS + app("A-1", applied="2027-08-01")
        words = reading.Words(module.HERE / "words.csv")
        apps = reading.read_applications(self.write("Заявки", text, "cp1251")[0], words, TODAY, [], set(rules.LEVELS))
        self.assertEqual((apps["A-1"].applied, apps["A-1"].language), (dt.date(2027, 8, 1), "русский"))

    def test_bad_files_are_explained(self):
        good = app("A-1")
        cases = [
            ({"apps": ""}, "нет строк с данными"), ({"apps": "Итого;;;;;;;;1\n"}, "нет ни одной заявки"),
            ({"steps": "B-1;Аттестат;да;\n"}, "не подходит к заявкам"),
            ({"steps": "A-1;Анкета;да;\n"}, "не подходит к заявкам"),
            ({"price": "дорого"}, "нужно число"), ({"price": "0"}, "больше нуля"),
            ({"checklist": CHECKLIST.replace("{срок};[есімі]", "{дата};[есімі]")}, "допустимо только поле"),
            ({"checklist": CHECKLIST + "Договор;4;магистратура;да;;3;;\n"}, "уже есть"),
            ({"checklist": CHECKLIST.replace("15.08", "скоро")}, "строка 2: Срок «скоро»"),
            ({"checklist": CHECKLIST.replace("1;все", "1;колледж")}, "не распознан"),
        ]
        for change, message in cases:
            with self.subTest(message), self.assertRaisesRegex(InputError, message):
                self.run_agent(**{"apps": good} | change)
        with self.assertRaisesRegex(InputError, "не найдены колонки: Язык общения"):
            path = self.write("x", (APPS + good).replace("Язык общения", "Речь"))[0]
            reading.Book(path, reading.APPLICATIONS, TODAY, [])

    def test_own_dictionary_replaces_builtin(self):
        text = (module.HERE / "words.csv").read_text(encoding="utf-8") + "этап;космос;Документы\n"
        self.assertEqual(reading.Words(self.write("Словарь", text)[0]).find("этап", "Космос"), "Документы")
        with self.assertRaisesRegex(InputError, "нет строк вида «статус.*«не писать»"):
            reading.Words(self.write("Словарь", "Вид;В выгрузке;Значение\nэтап;а;б\n")[0])

    def test_builtin_texts_are_complete(self):
        steps = reading.read_checklist(module.HERE / "steps.csv", reading.Words(module.HERE / "words.csv"))
        for step in (s for s in steps if s.required):
            self.assertIn("[имя]", step.texts["русский"])
            self.assertIn("[есімі]", step.texts["казахский"])
            for text in step.texts.values():
                self.assertEqual(text.count(rules.DEADLINE), 1, step.name)
        for level, names in demo.STEPS.items():
            self.assertEqual([s.name for s in steps if s.required and level in s.levels], names)

    def test_limit_keeps_rest_in_file(self):
        result = self.run_agent("".join(app(f"A-{n}") for n in range(1, 6)), limit="2")
        self.assertEqual(listed(result), ["A-1", "A-2"])
        self.assertEqual(addressees(result), {"A-1", "A-2"})
        self.assertEqual(result.metrics[1].note, "ещё в очереди: 3")
        sheet = openpyxl.load_workbook(result.files[0])["Все заявки"]
        states = {r[0]: r[-1] for r in sheet.iter_rows(values_only=True) if str(r[0]).startswith("A-")}
        self.assertEqual(states, {"A-1": "в списке", "A-2": "в списке", "A-3": "в очереди", "A-4": "в очереди",
                                  "A-5": "в очереди"})


class RealExportsTest(Case):
    """Выгрузки, какими их делают на самом деле. Ожидания посчитаны вручную."""

    def test_crm_stage_replaces_missing_status_and_edit_date_is_not_movement(self):
        head = "ID;Название сделки;Этап сделки;Дата создания;Дата изменения;Уровень;Язык\n"
        rows = ("101;Сделка 1;Первичный контакт;15.07.2027 14:35:12;10.08.2027 09:00:01;Бакалавриат;Қазақ тілі\n"
                "102;Сделка 2;Успешно реализовано;01.07.2027 10:00:00;05.08.2027 09:00:01;Бакалавриат;Русский\n"
                "103;Сделка 3;Закрыто и не реализовано;01.07.2027 10:00:00;05.08.2027 09:00:01;Бакалавриат;Русский\n"
                "104;Сделка 4;Думает;01.08.2027 10:00:00;05.08.2027 09:00:01;Бакалавриат;Русский\n")
        result = self.run_agent(rows, "101;Аттестат;нет;\n", head=head)
        self.assertEqual(excluded(result), {"Зачислены": 1, "Отказ": 1, "Данные под вопросом": 1})
        self.assertEqual([(r[0], r[2], r[6]) for r in result.tables[0].rows], [("101", 26, "казахский")])
        self.assertEqual(problems(result), {("Заявки.csv", "—"): "Нет колонки «Статус» или она пустая",
                                            ("Заявки.csv", 5): "Непонятный этап: «Думает»"})

    def test_final_stage_of_finished_application_is_not_a_problem(self):
        result = self.run_agent(app("A-1") + app("A-2", stage="Успешно реализовано", status="Успешно реализовано"))
        self.assertEqual((excluded(result), problems(result)), ({"Зачислены": 1}, {}))

    def test_kazakh_headers(self):
        apps = ("Өтінім нөмірі;Білім беру бағдарламасы;Деңгейі;Тілі;Өтінім күні;Кезең;Мәртебесі\n"
                "Ө-1;Құқық;бакалавриат;қазақша;05.08.2027;Құжаттар;белсенді\n")
        result = self.run_agent("", "Ө-1;Өтініш;иә;05.08.2027\n", head=apps, checklist=None,
                                steps_head="Өтінім нөмірі;Қадам;Орындалды;Күні\n")
        row = result.tables[0].rows[0]
        self.assertEqual((row[0], row[1], row[6]), ("Ө-1", "Аттестат или диплом", "казахский"))
        self.assertEqual(problems(result), {})

    def test_total_and_signature_are_not_applications(self):
        rows = [["Приём 2027"], [], APPS.strip().split(";")]
        rows += [["A-1", "Право", "бакалавриат", "рус", dt.datetime(2027, 8, 1), "Документы", None, "активна"], [],
                 ["Барлығы: 1"], ["Исполнитель: Примеров А. Б."]]
        result = self.run_agent("", applications=self.book("Приём", rows))
        self.assertEqual(sum(b.value for b in result.charts[0].bars), 1)
        self.assertEqual(problems(result), {("Приём.xlsx", 6): "Строка с итогом",
                                            ("Приём.xlsx", 7): "Подпись или пояснение, а не заявка"})
        self.assertNotIn("Примеров", str(result))

    def test_excel_serial_dates(self):
        """В Excel 46600 — это 01.08.2027."""
        rows = [APPS.strip().split(";"), ["A-1", "Право", "бакалавриат", "рус", 46600, "Документы", 46600.5, "активна"]]
        result = self.run_agent("", applications=self.book("Числа", rows))
        self.assertEqual((result.tables[0].rows[0][2], problems(result)), (9, {}))

    def test_missing_and_unknown_language(self):
        apps = app("A-1", language="") + app("A-2", language="суахили") + app("A-3", language="орысша")
        result = self.run_agent(apps)
        self.assertEqual(problems(result), {("Заявки.csv", 2): "Язык не указан",
                                            ("Заявки.csv", 3): "Непонятный язык: «суахили»"})
        self.assertEqual((listed(result), addressees(result)), (["A-1", "A-2", "A-3"], {"A-3"}))

    def test_empty_contact_log(self):
        result = self.run_agent(app("A-1"), contacts="")
        self.assertEqual(listed(result), ["A-1"])
        self.assertIn("нет записей об этих заявках", result.notes[0])
        self.assertIn("касаний в журнале нет", result.drafts[0].basis)

    def test_touches_without_step_count_after_last_movement(self):
        """Движение 02.08. Касание 02.08 могло быть о прошлом шаге, остальные три — только о договоре."""
        steps = "A-1;Аттестат;да;02.08.2027\n"
        touches = "".join(f"A-1;0{day}.08.2027;;не ответил\n" for day in (2, 3, 5))
        self.assertEqual(addressees(self.run_agent(app("A-1"), steps, touches)), {"A-1"})
        result = self.run_agent(app("A-1"), steps, touches + "A-1;07.08.2027;;не ответил\n")
        self.assertEqual((result.tables[0].rows[0][5], result.drafts), (rules.CALL, []))

    def test_request_for_silence_is_found_by_whole_words(self):
        answers = ("Не пишите мне!", "просил больше не писать", "хабарласпауды сұрады", "отписался, что донесёт",
                   "просил не беспокоиться")
        contacts = "".join(f"A-{n};02.08.2027;Аттестат;{text}\n" for n, text in enumerate(answers, start=1))
        result = self.run_agent("".join(app(f"A-{n}") for n in range(1, 6)), contacts=contacts)
        self.assertEqual((excluded(result), listed(result)), ({"Просили не писать": 3}, ["A-4", "A-5"]))
        finding = next(f for f in result.findings if f.title.startswith("Просили не писать"))
        self.assertIn("A-1: «не пишите», строка 2 журнала", finding.evidence)

    def test_touch_without_date_is_reported(self):
        result = self.run_agent(app("A-1"), contacts="A-1;;Аттестат;не ответил\n")
        self.assertEqual((listed(result), problems(result)), ([], {("Касания.csv", 2): "Дата касания не указана"}))

    def test_marks_in_other_words(self):
        marks = ("+", "сдано", "✓", "иә", "-", "—")
        steps = "".join(f"A-{n};Аттестат;{mark};\n" for n, mark in enumerate(marks, start=1))
        result = self.run_agent("".join(app(f"A-{n}") for n in range(1, 7)), steps)
        waiting = {r[0]: r[1] for r in result.tables[0].rows}
        self.assertEqual([waiting[f"A-{n}"] for n in range(1, 7)], ["Договор"] * 4 + ["Аттестат"] * 2)
        self.assertEqual(problems(result), {})

    def test_unclear_mark_gets_no_message(self):
        result = self.run_agent(app("A-1"), "A-1;Аттестат;частично;\n")
        self.assertEqual((result.tables[0].rows[0][5], result.drafts), ("Проверить отметку о шаге", []))

    def test_merged_ids_get_no_message(self):
        """В объединённых ячейках ID стоит только в первой строке: договор может быть уже подписан."""
        result = self.run_agent(app("A-1"), "A-1;Аттестат;да;02.08.2027\n;Договор;да;03.08.2027\n")
        self.assertEqual((result.tables[0].rows[0][1], result.tables[0].rows[0][5]),
                         ("Договор", "Проверить отметку о шаге"))
        self.assertEqual((result.drafts, problems(result)), ([], {("Шаги.csv", 3): "Не указан ID заявки"}))

    def test_deadline_year_is_ignored(self):
        """Excel дописывает к «15.08» год, когда список составляли. Срок от этого не меняется."""
        result = self.run_agent(app("A-1"), checklist=CHECKLIST.replace("15.08", "15.08.2026"))
        self.assertEqual(result.tables[0].rows[0][3], dt.date(2027, 8, 15))

    def test_level_without_steps_is_not_ready(self):
        checklist = CHECKLIST.replace(";все;да", ";бакалавриат;да")
        result = self.run_agent(app("A-1") + app("A-2", level="докторантура"), checklist=checklist)
        self.assertEqual(excluded(result), {"Данные под вопросом": 1})
        self.assertIn("нет обязательных шагов для уровня «докторантура»", problems(result)["Заявки.csv", 3])
        self.assertFalse([f for f in result.findings if "Все шаги закрыты" in f.title])

    def test_step_of_another_level_is_reported(self):
        steps = "A-1;Диплом о высшем образовании;да;02.08.2027\n"
        result = self.run_agent(app("A-1"), steps, checklist=None)
        self.assertIn("не относится к уровню «бакалавриат»", problems(result)["Шаги.csv", 2])

    def test_foreign_id_is_reported_once_and_rows_are_not_repeated(self):
        steps = "A-1;Аттестат;нет;\n" + "B-7;Аттестат;да;\nB-7;Договор;да;\n"
        result = self.run_agent(app("A-1", applied="вчера"), steps)
        self.assertEqual(len(problems(result)), 2)
        finding = next(f for f in result.findings if "Выгрузку" in f.title)
        self.assertEqual(finding.title, "Выгрузку нужно поправить: 3\u00a0замечания")
        self.assertEqual(finding.source, "«Заявки.csv», строка 2; «Шаги.csv», строка 3")

    def test_summary_counts_steps_among_all_unfinished(self):
        """В списке одна заявка, но аттестат не закрыт у двух: второй писали вчера."""
        result = self.run_agent(app("A-1") + app("A-2"), contacts="A-2;09.08.2027;Аттестат;не ответил\n")
        self.assertEqual(result.summary, "Незавершённых заявок: 2 из 2. Сегодня стоит помочь по 1\u00a0заявке. "
                                         "Чаще всего не закрыт шаг «Аттестат»: 2 из 2.")

    def test_all_applications_are_in_file_with_reason(self):
        apps = app("A-1") + app("A-2", status="зачислен") + app("A-3", applied="01.06.2026")
        sheet = openpyxl.load_workbook(self.run_agent(apps).files[0])["Все заявки"]
        rows = {r[0]: r for r in sheet.iter_rows(values_only=True)}
        self.assertEqual((rows["A-2"][-1], rows["A-3"][-1]), ("вне воронки: зачислены", "вне воронки: прошлый набор"))
        self.assertEqual(rows["A-1"][7], dt.datetime(2027, 8, 15), "дата в файле — дата, а не текст")


class AiTest(Case):
    OLD = "[имя], нужен аттестат до {срок}"

    def ask(self, answer):
        ai = AI(mode="local", external=False)
        with mock.patch.object(AI, "_local", return_value=json.dumps(answer)) as call:
            return self.run_agent(app("A-77"), steps="A-77;Аттестат;нет;\n", ai=ai), call

    def test_good_answer_is_only_a_proposal(self):
        result, call = self.ask({"texts": [{"id": "2-русский", "text": "[имя], ждём аттестат до {срок}"}]})
        self.assertEqual([d.kind for d in result.drafts], ["message", "document"])
        self.assertEqual(result.drafts[0].body, "[имя], нужен аттестат до 15.08.2027")
        self.assertIn("ждём аттестат", result.drafts[1].body)
        self.assertNotIn("A-77", call.call_args.args[1], "данные заявок в модель не уходят")

    def test_contradicting_answers_are_dropped(self):
        for text in ("[имя], ждём аттестат до 20.08", "нужен аттестат до {срок}", "[имя], ждём договор до {срок}",
                     "[имя], аттестат {срок} дейін керек қой", self.OLD + ", обещаем грант", "",
                     "[имя], аттестат 2 до {срок}"):
            with self.subTest(text):
                result, _ = self.ask({"texts": [{"id": "2-русский", "text": text}]})
                self.assertEqual([d.kind for d in result.drafts], ["message"])
        unknown = {"texts": [{"id": "99-русский", "text": "а"}]}
        for broken in ([], {"texts": None}, {"texts": ["x", {"id": 1}]}, unknown):
            self.assertEqual(len(self.ask(broken)[0].drafts), 1)

    def test_external_model_is_never_called(self):
        with mock.patch.object(AI, "_claude") as call:
            self.run_agent(app("A-1"), ai=AI(mode="claude", external=module.AGENT.manifest.data == "open"))
        call.assert_not_called()


class DemoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runner = temp_runner({"enrollment_navigator": module.AGENT})
        cls.run_id = cls.runner.demo("enrollment_navigator", "тест")
        cls.result = cls.runner.result(cls.run_id)

    @classmethod
    def tearDownClass(cls):
        cls.runner.close()

    def test_screen(self):
        self.assertEqual(sum(b["value"] for b in self.result["charts"][0]["bars"]), demo.COUNT)
        rows = {r[0]: r for r in self.result["tables"][0]["rows"]}
        self.assertEqual(rows["A-1001"][1:4], ["Аттестат или диплом", 9, "15.08.2027"])
        self.assertEqual((rows["A-1002"][5], rows["A-1003"][5]), (rules.LATE, rules.CALL))
        self.assertTrue(any(d["body"].startswith("Сәлеметсіз бе") and "A-1001" in d["addressee"]
                            for d in self.result["drafts"]))
        self.assertLessEqual(len(self.result["drafts"]), 6)
        self.assertLessEqual(len(self.result["findings"]), 15)
        self.assertTrue(all(len(t["columns"]) <= 7 for t in self.result["tables"]))
        self.assertIn("не прогноз", self.result["metrics"][-1]["note"])
        self.assertLessEqual(len(self.result["summary"]), 260)                     # эти тексты идут на слайд
        self.assertLessEqual(max(len(m["label"]) for m in self.result["metrics"]), 28)
        self.assertLessEqual(max(len(b["label"]) for c in self.result["charts"] for b in c["bars"]), 45)

    def test_brief_repeats_screen_numbers(self):
        path = self.runner.run_dir(self.run_id) / "out" / "Сводка для руководства.docx"
        text = "\n".join(b.text for b in read_blocks(path))
        self.assertIn(self.result["summary"], text)
        self.assertIn("Это не прогноз", text)

    def test_row_disappears_after_step_is_closed(self):
        folder = self.runner.run_dir(self.run_id) / "in"
        table = folder / "Выполненные шаги.xlsx"
        book = openpyxl.load_workbook(table)
        row = next(r for r in book.active.iter_rows() if r[0].value == "A-1001" and r[2].value == "нет")
        row[2].value, row[3].value = "да", demo.TODAY
        copy = folder / "После отметки.xlsx"
        book.save(copy)
        files = {"applications": [folder / "Заявки.xlsx"], "steps": [copy],
                 "contacts": [folder / "Журнал касаний.xlsx"], "checklist": [folder / "Список шагов вуза.xlsx"]}
        run_id, _ = self.runner.prepare()
        self.runner.start(run_id, "enrollment_navigator", files, module.AGENT.demo_params(), "тест", demo=True,
                          wait=True)
        result = self.runner.result(run_id)
        self.assertNotIn("A-1001", [r[0] for r in result["tables"][0]["rows"]])
        self.assertNotIn("A-1001", ", ".join(d["addressee"] for d in result["drafts"]))

    def test_demo_has_no_personal_data(self):
        with TemporaryDirectory() as tmp:
            for paths in demo.files(Path(tmp), module.HERE / "steps.csv").values():
                reading.refuse_personal_data(paths[0], first_row=4)


if __name__ == "__main__":
    unittest.main()
