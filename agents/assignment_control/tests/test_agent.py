"""Контроль поручений: показ, расчёт сроков, разбор протоколов на двух языках, реестр, ИИ и неудобные файлы."""

import datetime as dt
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import docx
import openpyxl

from agents.assignment_control import agent as module
from agents.assignment_control import demo
from agents.assignment_control.dates import WorkCalendar, find_deadline
from agents.assignment_control.protocol import Point, read_point
from agents.assignment_control.rules import (BAD_DUE, DONE, LATE, NO_DUE, NO_MAIN, NO_OWNER, NO_RESULT, PROVED, SOON,
                                             STATES, UNPROVED, Record, is_vague, state)
from kuam_core.ai import AI
from kuam_core.contract import Context, InputError, Table
from kuam_core.docs import Block, read_blocks, read_text
from kuam_core.export import save_docx, save_xlsx
from kuam_core.norms import Norms
from kuam_core.runner import check_params, temp_runner
from kuam_core.tables import read_table

FOLDER = Path(module.__file__).parent
BASE = dt.date(2027, 1, 11)                          # понедельник
HOLIDAYS = "01.01, 02.01, 08.03, 15.03, 21.03, 22.03, 23.03, 01.05, 07.05, 09.05, 06.07, 25.10, 16.12"
CALENDAR = WorkCalendar("сб, вс", HOLIDAYS, "07.01")
DIRECTORY = module.read_positions(FOLDER / "positions.csv")
VAGUE = ["усилить", "активизировать", "принять меры", "күшейту"]
HEAD = "Протокол;Дата протокола;Пункт;Поручение;Ответственный;Срок;Статус;Подтверждение\n"


def day(text: str) -> dt.date:
    return dt.datetime.strptime(text, "%d.%m.%Y").date()


def due(text: str, base=BASE, field=False, calendar=CALENDAR):
    return find_deadline(text, base, calendar, field)


def point(text: str) -> Record:
    return read_point(Point("1", text, "абзац 1"), DIRECTORY, CALENDAR, BASE, VAGUE)


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def file(self, name: str, text: str, encoding: str = "utf-8") -> Path:
        path = self.dir / name
        path.write_bytes(text.encode(encoding))
        return path

    def run_agent(self, today=demo.TODAY, params=None, ai=None, own_norms=None, **inputs):
        out = Path(tempfile.mkdtemp(dir=self.dir))
        ctx = Context(out, today, ai or AI(mode="off"), norms=Norms.load(FOLDER, own_norms))
        files = {key: value if isinstance(value, list) else [value] for key, value in inputs.items()}
        result = module.AGENT.run(files, check_params(module.AGENT.manifest.params, params or {}), ctx)
        result.check()
        return result

    def registry_of(self, result) -> list[dict]:
        return read_table(result.files[0], module.REGISTRY)


class DemoTest(Case):
    def test_demo_is_complete_and_works_without_ai(self):
        runner = temp_runner({"assignment_control": module.AGENT})
        self.addCleanup(runner.close)
        with mock.patch.dict(os.environ, {"KUAM_AI": "local", "KUAM_AI_MODEL": "test"}), \
                mock.patch.object(AI, "_local") as local, mock.patch.object(AI, "_claude") as claude:
            run_id = runner.demo("assignment_control", "тест")
        local.assert_not_called()
        claude.assert_not_called()
        self.assertEqual(runner.store.run(run_id)["error"] or "", "")
        result = runner.result(run_id)
        rows = {r[0]: r for r in result["tables"][0]["rows"]}
        self.assertEqual(list(rows), [f"№ 3, п. {n}" for n in range(1, 13)])
        self.assertEqual({place: r[6] for place, r in rows.items() if r[6] != "—"},
                         {"№ 3, п. 5": NO_RESULT, "№ 3, п. 7": NO_DUE, "№ 3, п. 9": NO_MAIN})
        self.assertEqual([rows[f"№ 3, п. {n}"][3] for n in range(1, 13)],
                         ["15.01.2027", "18.01.2027", "21.01.2027", "22.01.2027", "29.01.2027", "25.01.2027", "—",
                          "25.01.2027",
                          "01.03.2027", "11.02.2027", "25.01.2027", "31.01.2027"])
        # 22 записи: срок прошёл 2, близко 3, без срока 1, в работе 10, без подтверждения 1, подтверждены 4, снята 1
        self.assertEqual({b["label"].lower(): b["value"] for b in result["charts"][0]["bars"]},
                         dict(zip(STATES, (2, 3, 1, 10, 1, 4, 1))))
        self.assertEqual([m["value"] for m in result["metrics"]], ["16", "2", "3", "3"])
        self.assertEqual([d["kind"] for d in result["drafts"]], ["record"] + ["message"] * 5)
        self.assertEqual(result["files"], ["Реестр поручений.xlsx", "Сводка для ректора.docx"])

        out = runner.run_dir(run_id) / "out"
        everything = json.dumps(result, ensure_ascii=False) + read_text(out / "Сводка для ректора.docx")
        self.assertNotIn("Образцов", everything, "фамилия из протокола заменена")
        self.assertEqual(len(read_table(out / "Реестр поручений.xlsx", module.REGISTRY)), 22)

    def test_nothing_is_measured_per_person(self):
        result = self.run_agent(protocol=demo.protocol(self.dir), registry=demo.registry(self.dir))
        owners = {r["owner"] for r in self.registry_of(result) if r["owner"]}
        shown = [m.label + m.note for m in result.metrics] + [b.label for c in result.charts for b in c.bars] + \
                [d.title for d in result.drafts] + [result.summary]
        self.assertFalse([(o, s) for o in owners for s in shown if o in s])
        self.assertTrue(all(b.label.lower() in STATES for c in result.charts for b in c.bars))
        self.assertNotIn("%", " ".join(shown))

    def test_second_upload_adds_nothing(self):
        protocol = demo.protocol(self.dir)
        first = self.run_agent(protocol=protocol, registry=demo.registry(self.dir))
        second = self.run_agent(protocol=protocol, registry=first.files[0])
        self.assertEqual(len(self.registry_of(second)), 22)
        self.assertIn("все уже есть в реестре", second.summary)
        self.assertEqual([m.value for m in second.metrics], ["16", "2", "3", "3"], "вопросы не потерялись")
        self.assertEqual([d.kind for d in second.drafts if d.kind == "record"], [])
        self.assertIn("11.01.2027 + 5 рабочих дней = 18.01.2027", self.registry_of(second)[11]["how"], "расчёт сохранён")
        self.assertEqual(len(self.registry_of(self.run_agent(protocol=[protocol, protocol]))), 12)


class DeadlineTest(unittest.TestCase):
    def test_five_working_days(self):
        found = due("Подготовить отчёт в течение 5 рабочих дней")
        self.assertEqual(found.date, day("18.01.2027"))
        self.assertIn("11.01.2027 + 5\u00a0рабочих дней = 18.01.2027", found.how)
        extra = WorkCalendar("сб, вс", HOLIDAYS, "07.01", "14.01.2027")
        self.assertEqual(due("в течение 5 рабочих дней", calendar=extra).date, day("19.01.2027"))

    def test_russian_and_kazakh_forms(self):
        cases = {
            "до 15 января 2027 г.": "15.01.2027", "до «15» января 2027 года": "15.01.2027",
            "не позднее 15.01.2027": "15.01.2027",
            "Срок: 15.01.27": "15.01.2027", "до 17:00 15 января 2027 г.": "15.01.2027", "к 1 сентября": "01.09.2027",
            "до 10 января": "10.01.2028", "с 15 по 20 января 2027 г.": "20.01.2027", "до 20.01": "20.01.2027",
            "до 2027-01-20": "20.01.2027", "в течение пяти рабочих дней": "18.01.2027",
            "в пятидневный срок": "16.01.2027",
            "в течение 3 (трёх) рабочих дней": "14.01.2027", "в 10-ти дневный срок": "21.01.2027",
            "в недельный срок": "18.01.2027",
            "в двухнедельный срок": "25.01.2027", "в течение месяца": "11.02.2027", "в течение 2 месяцев": "11.03.2027",
            "в течение полугода": "11.07.2027", "до конца января": "31.01.2027", "до конца квартала": "31.03.2027",
            "до конца 2027 года": "31.12.2027",
            "в течение 3 рабочих дней со дня подписания протокола": "14.01.2027",
            "не позднее 3-х рабочих дней": "14.01.2027",
            "по приказу от 05.12.2026 № 45 подготовить план до 20.01.2027": "20.01.2027",
            "2027 жылғы 15 қаңтарға дейін": "15.01.2027", "2027 ж. 15 қаңтардан кешіктірмей": "15.01.2027",
            "15 қаңтарға дейін": "15.01.2027", "15.01.2027 ж. дейін": "15.01.2027",
            "Мерзімі: 2027 жылғы 1 қыркүйек": "01.09.2027",
            "5 жұмыс күні ішінде": "18.01.2027", "бес жұмыс күні ішінде": "18.01.2027",
            "10 (он) жұмыс күні ішінде": "25.01.2027",
            "бір апта ішінде": "18.01.2027", "екі апталық мерзімде": "25.01.2027", "бір ай ішінде": "11.02.2027",
            "қаңтар айының соңына дейін": "31.01.2027", "жылдың соңына дейін": "31.12.2027"}
        for text, expected in cases.items():
            with self.subTest(text):
                self.assertEqual(due(text).date, day(expected), due(text))

    def test_short_values_in_the_deadline_column(self):
        for text, expected in {"15.01.2027": "15.01.2027", "20 января": "20.01.2027", "5 рабочих дней": "18.01.2027",
                               "неделя": "18.01.2027", "5 жұмыс күні": "18.01.2027"}.items():
            with self.subTest(text):
                self.assertEqual(due(text, field=True).date, day(expected))

    def test_unclear_deadline_is_a_question_and_never_a_guess(self):
        cases = {"до 1S.01.2027": "не читается", "до «__» января 2027 г.": "не читается",
                 "до 31.02.2027": "нет в календаре",
                 "до 32 января 2027 г.": "нет в календаре", "срочно": "срочно", "в кратчайшие сроки": "вместо даты",
                 "ежемесячно": "постоянное", "до 31 числа каждого месяца": "постоянное",
                 "ежеквартально, до 5 числа": "постоянное", "каждый понедельник": "постоянное",
                 "до конца весеннего семестра": "«до конца весеннего семестра»",
                 "семестр соңына дейін": "«семестр соңына дейін»", "в течение квартала": "вместо даты",
                 "к началу учебного года руководителю отдела обновить план": "«к началу учебного года»",
                 "Дежурить на праздники 21-23 марта": "не сказано", "в январе 2027 г.": "вместо даты",
                 "до начала учебного года": "вместо даты",
                 "на следующее заседание": "вместо даты", "не позднее 3 дней до начала сессии": "не от даты протокола",
                 "до 15.01.2027, затем до 25.01.2027": "несколько дат", "до 15 января 2026 г.": "раньше даты протокола",
                 "до 15.01.2207": "опечатку",
                 "в течение 3 рабочих дней со дня получения письма": "не от даты протокола",
                 "бұйрық шыққан күннен бастап 3 жұмыс күні ішінде": "не от даты протокола",
                 "тұрақты түрде": "постоянное", "Провести 20 января 2027 г. собрание": "не сказано"}
        for text, reason in cases.items():
            with self.subTest(text):
                self.assertIsNone(due(text).date)
                self.assertIn(reason, due(text).problem)
        self.assertEqual(due("Создать постоянно действующую комиссию").problem, "")
        self.assertEqual(due("Повысить средний балл до 3.05 и набор до 500 человек").problem, "")
        self.assertIn("неизвестна", due("в течение 5 дней", base=None).problem)

    def test_holidays_and_transfers(self):
        self.assertEqual(CALENDAR.add(day("05.03.2027"), 5, "work"), day("16.03.2027"), "8 и 15 марта — праздники")
        self.assertEqual(CALENDAR.add(day("19.03.2027"), 3, "work"), day("29.03.2027"),
                         "21 марта — воскресенье, отдых 24-го")
        self.assertEqual(CALENDAR.add(day("31.01.2027"), 1, "month"), day("28.02.2027"))
        self.assertIn("нерабочий день, следующий рабочий — 01.02.2027", due("до 31.01.2027").how)


class StateTest(unittest.TestCase):
    def of(self, date: str, by_workdays=False, **fields) -> str:
        return state(Record("т", due=day(date), **fields), demo.TODAY, 3, CALENDAR, by_workdays)

    def test_threshold_borders(self):
        self.assertEqual([self.of(d) for d in ("17.01.2027", "18.01.2027", "21.01.2027", "22.01.2027")],
                         [LATE, SOON, SOON, "в работе"])
        friday = Record("т", due=day("20.01.2027"))
        self.assertEqual(state(friday, day("15.01.2027"), 3, CALENDAR, False), "в работе")
        self.assertEqual(state(friday, day("15.01.2027"), 3, CALENDAR, True), SOON,
                         "рабочих дней три: 18, 19 и 20 января")

    def test_done_needs_proof(self):
        self.assertEqual(self.of("17.01.2027", status=DONE), UNPROVED)
        self.assertEqual(self.of("17.01.2027", status=DONE, proof="—"), UNPROVED)
        self.assertEqual(self.of("17.01.2027", status=DONE, proof="Акт № 1"), PROVED)

    def test_new_deadline_needs_basis(self):
        self.assertEqual(self.of("17.01.2027", new_due=day("30.01.2027")), LATE)
        self.assertEqual(self.of("17.01.2027", new_due=day("30.01.2027"), reason="Резолюция"), "в работе")


class PointTest(unittest.TestCase):
    def test_owner_deadline_and_task(self):
        cases = (
            ("Начальнику отдела закупок провести инвентаризацию до 20.01.2027.", "Начальник отдела закупок",
             "Провести инвентаризацию"),
            ("До 20.01.2027 деканам представить планы.", "Деканы", "Представить планы"),
            ("Поручить декану факультета экономики подготовить смету до 20.01.2027.", "Декан факультета экономики",
             "Подготовить смету"),
            ("Подготовить смету до 20.01.2027 (отв. декан педагогического факультета).",
             "Декан педагогического факультета",
             "Подготовить смету"),
            ("Подготовить смету. Исполнитель: главный бухгалтер. Контроль: первый проректор. "
             "Срок – до 20 января 2027 г.",
             "Главный бухгалтер", "Подготовить смету"),
            ("Подготовить смету до 20 января 2027 г. — начальник АХО",
             "Начальник административно-хозяйственного отдела",
             "Подготовить смету"),
            ("Проректору по УР совместно с деканами обновить график до 20.01.2027.", "Проректор по учебной работе",
             "Совместно с деканами обновить график"),
            ("Проректору по УР (свод), деканам факультетов сдать отчёт до 20.01.2027.", "Проректор по учебной работе",
             "Сдать отчёт. Соисполнители: Деканы факультетов"),
            ("Сатып алу бөлімінің басшысына тізімді 20 қаңтарға дейін дайындау тапсырылсын.",
             "Сатып алу бөлімінің басшысы",
             "Тізімді дайындау тапсырылсын"),
            ("И.о. декана (Образцов О. О.) подготовить смету в срок до 20 января т.г.", "Декан", "Подготовить смету"),
            ("Директору центра карьеры (Образцов О. О.) подготовить смету до 20.01.2027", "Директор центра карьеры",
             "Подготовить смету"),
            ("Барлық факультет декандары 2027 жылғы 20 қаңтарға дейін тізімді тапсырсын.", "Деканы факультетов",
             "Тізімді тапсырсын"),
            ("Цифрландыру департаменті тізімді тапсырсын, мерзімі: 20.01.2027 ж.", "Цифрландыру департаменті",
             "Тізімді тапсырсын"),
            ("Тізімді дайындау. Жауапты: оқу ісі жөніндегі проректор. Мерзімі: 2027 жылғы 20 қаңтар.",
             "Проректор по учебной работе",
             "Тізімді дайындау"),
            ("2027 жылғы 20 қаңтарға дейін кітапхана директоры тізімді ұсынсын.", "Директор научной библиотеки",
             "Тізімді ұсынсын"),
            ("Сдать отчёт. Ответственные: проректор по УР (созыв), деканы факультетов. Срок: 20.01.2027",
             "Проректор по учебной работе", "Сдать отчёт. Соисполнители: Деканы факультетов"),
            ("Сдать отчёт до 20.01.2027. Исполнитель – отдел кадров, контроль – первый проректор.", "Отдел кадров",
             "Сдать отчёт"),
            ("Секретарь ректората готовит повестку до 20.01.2027.", "Секретарь ректората", "Готовит повестку"),
            ("Проректорам сдать отчёт до 20.01.2027.", "Проректоры", "Сдать отчёт"),
            ("Сдать отчёт. Отв: декан; срок: 20.01.2027", "Декан", "Сдать отчёт"),
            ("Факультет декандары 2027 жылғы 20 қаңтарға дейін анықтаманы оқу бөліміне тапсырсын.", "Деканы факультетов",
             "Анықтаманы оқу бөліміне тапсырсын"),
            ("Оқу бөлімінің басшысы (жауапты – А.Б. Үлгілі) есепті 20.01.2027 ж. дейін дайындасын.",
             "Начальник учебного отдела", "Есепті дайындасын"))
        for text, owner, task in cases:
            with self.subTest(text):
                rec = point(text)
                self.assertEqual((rec.owner, rec.task, rec.due, rec.doubts), (owner, task, day("20.01.2027"), {}))

    def test_gaps(self):
        cases = {"Усилить работу с сайтом до 20.01.2027. Отв.: ректор": {NO_RESULT},
                 "Сайтпен жұмысты күшейту. Жауапты: ректор. Мерзімі: 20.01.2027": {NO_RESULT},
                 "Деканам и начальнику учебного отдела сверить списки до 20.01.2027": {NO_MAIN},
                 "Бас бухгалтер мен кадр бөлімінің басшысы 20.01.2027 ж. дейін есеп дайындасын": {NO_MAIN},
                 "Подготовить отчёт": {NO_OWNER, NO_DUE}, "Ректору подготовить отчёт до 1S.01.2027": {BAD_DUE}}
        for text, labels in cases.items():
            with self.subTest(text):
                self.assertEqual(set(point(text).doubts), labels)
        self.assertFalse(is_vague("Усилить охрану и представить отчёт", VAGUE), "есть проверяемое действие")
        self.assertFalse(is_vague("Активизировать запись, довести её до 90 %", VAGUE), "есть показатель")

    def test_surnames_are_replaced(self):
        for text in ("Образцову О. О. подготовить отчёт до 20.01.2027", "Подготовить отчёт. Ответственный: Образцов",
                     "Образцова Анна Петровна готовит отчёт", "Проректору О. О. Образцову подготовить отчёт",
                     "Образцовой Анне Петровне сдать отчёт", "Анне Образцовне сдать отчёт",
                     "Сдать отчёт. Ответственный: Образцова Анна", "Сдать отчёт. Ответственный: Анна Образцова"):
            with self.subTest(text):
                rec = point(text)
                self.assertNotRegex(rec.quote + rec.task + rec.owner, "Образцов|Анн")
        self.assertIn("нужна должность", point("Образцову О. О. подготовить отчёт").doubts[NO_OWNER])
        own = module.Directory([("Проректор по науке", "Образцов О. О. | проректор по НР")])
        rec = read_point(Point("1", "Образцову О. О. подготовить отчёт", ""), own, CALENDAR, BASE, VAGUE)
        self.assertEqual(rec.owner, "Проректор по науке")


class DocumentTest(Case):
    TOP = "ПРОТОКОЛ № 7 заседания ректората\nот 11 января 2027 года\nПОВЕСТКА ДНЯ:\n1. О сессии.\n"

    def rows(self, path, **kwargs):
        result = self.run_agent(protocol=path, **kwargs)
        found = {str(r["point"]): (r["owner"], r["due"] and r["due"].date(), r["doubts"])
                 for r in self.registry_of(result)}
        return found, result

    def test_points_in_one_paragraph(self):
        text = (self.TOP + "Ректорат РЕШИЛ: 1. Проректору по УР до 26 февраля 2027 года сдать отчёт. 2. Деканам в срок до "
                "19.02.2027 г. обновить силлабусы. 3. Начальнику отдела кадров ежемесячно представлять сведения. "
                "4. Главному бухгалтеру: 4.1. в десятидневный срок подготовить справку; 4.2. До 1 марта рассчитать смету.\n")
        self.assertEqual({n: (owner, date) for n, (owner, date, _) in self.rows(self.file("п.txt", text))[0].items()},
                         {"1": ("Проректор по учебной работе", day("26.02.2027")), "2": ("Деканы", day("19.02.2027")),
                          "3": ("Начальник отдела кадров", None), "4.1": ("Главный бухгалтер", day("21.01.2027")),
                          "4.2": ("Главный бухгалтер", day("01.03.2027"))})

    def test_pdf_lines(self):
        def blocks(*lines):
            return mock.patch.object(module, "read_blocks", return_value=[Block(text, "с. 1") for text in lines])

        head = ("ПРОТОКОЛ № 7 от 11.01.2027", "РЕШИЛИ:")
        with blocks(*head, "1. Деканам до 20 января 2027 года сдать", "отчёт. 2. Ректору до 22.01.2027 принять", "отчёт."):
            self.assertEqual({n: date for n, (_, date, _) in self.rows(self.dir / "п.pdf")[0].items()},
                             {"1": day("20.01.2027"), "2": day("22.01.2027")})
        with blocks(*head, "№ Мероприятие Исполнители", "Сдать отчёт Декан"), self.assertRaisesRegex(InputError, "DOCX"):
            self.rows(self.dir / "п.pdf")

    def test_only_real_signatures_and_headings_end_the_section(self):
        text = self.TOP + """Р Е Ш И Л И:
1. Деканам представить список студентов, которые
выступили на конференции, до 20.01.2027.
2. Подписать договор до 21.01.2027. Отв.: ректор.
3. Приложения к плану обновить до 22.01.2027. Отв.: декан.
4. Председателю профкома согласовать график до 23.01.2027.
Председатель ректората О. О. Образцов
ПО ВТОРОМУ ВОПРОСУ СЛУШАЛИ: доклад
ПОСТАНОВИЛИ ЕДИНОГЛАСНО:
5. Хатшыға үзінділерді 24 қаңтарға дейін тарату тапсырылсын.
6. Қосымша емтихан кестесін 25 қаңтарға дейін бекіту. Жауапты: декан.
Секретарь ____________
"""
        self.assertEqual([(n, date) for n, (_, date, _) in self.rows(self.file("п.txt", text))[0].items()],
                         [(str(n), day(f"{19 + n}.01.2027")) for n in range(1, 7)])

    def test_nested_points_and_date_next_to_number(self):
        text = """ПРОТОКОЛ
заседания ректората
31.12.2026        № 7
РЕШИЛИ:
1. О приёмной кампании.
1.1. Начальнику пресс-службы в месячный срок подготовить буклеты.
2. До 15 января:
а) деканам представить списки;
б) главному бухгалтеру рассчитать стоимость.
"""
        self.assertEqual(self.rows(self.file("п.txt", text))[0],
                         {"1.1": ("Начальник пресс-службы", day("31.01.2027"), None),
                          "2.а": ("Деканы", day("15.01.2027"), None),
                          "2.б": ("Главный бухгалтер", day("15.01.2027"), None)})

    def test_two_questions_subpoints_wraps_and_decisions(self):
        text = self.TOP + """СЛУШАЛИ: Образцова О. О.
РЕШИЛИ:
1. Принять к сведению информацию о ходе сессии.
2. Деканам факультетов до 20 января 2027 г.:
2.1. Представить отчёт о сессии.
2.2. Проверить ведомости в срок до
15.01.2027 включительно.
СЛУШАЛИ: о сайте
ПОСТАНОВИЛИ:
1. Начальнику пресс-службы обновить раздел новостей до 25.01.2027.
2. Контроль за исполнением решения возложить на первого проректора.
3. Срок исполнения пункта 3 протокола № 41 продлить до 1 февраля 2027 года.
Председатель ________
"""
        rows, result = self.rows(self.file("протокол.txt", text, "cp1251"))
        self.assertEqual(rows, {"2.1": ("Деканы факультетов", day("20.01.2027"), None),
                                "2.2": ("Деканы факультетов", day("15.01.2027"), None),
                                "1 (вопрос 2)": ("Начальник пресс-службы", day("25.01.2027"), None)})
        decisions = next(t for t in result.tables if t.title == "Решения без поручения")
        self.assertEqual([r[0] for r in decisions.rows], ["№ 7, п. 1", "№ 7, п. 2 (вопрос 2)", "№ 7, п. 3"])

    def test_same_numbers_in_two_questions_do_not_collide(self):
        text = (self.TOP + "РЕШИЛИ:\n1. Деканам сдать отчёт до 20.01.2027.\nСЛУШАЛИ: о сайте\n"
                "РЕШИЛИ:\n1. Ректору принять отчёт до 22.01.2027.\n")
        path = self.file("п.txt", text)
        rows, first = self.rows(path)
        self.assertEqual(set(rows), {"1", "1 (вопрос 2)"})
        self.assertEqual(len(self.registry_of(self.run_agent(protocol=path, registry=first.files[0]))), 2)

    def test_word_numbering_without_digits_in_text(self):
        path = save_docx(self.dir / "п.docx", "Протокол № 7 от 11.01.2027", [("РЕШИЛИ:", [
            "Деканам сдать отчёт.", "Срок: 20.01.2027", "Ректору принять отчёт до 22.01.2027."])])
        self.assertEqual(self.rows(path)[0], {"1": ("Деканы", day("20.01.2027"), None),
                                              "2": ("Ректор", day("22.01.2027"), None)})

    def test_decision_table(self):
        table = Table("", ["№ п/п", "Поручение", "Ответственный", "Срок исполнения"], [
            ["1", "Подготовить отчёт", "Проректор по УР Образцов О. О.", "20.01.2027"],
            ["2", "Обновить сайт", "", "5 рабочих дней"],
            ["3", "", "Декан", "20.01.2027"]])
        path = save_docx(self.dir / "лист.docx", "Лист решений ректората № 7 от 11.01.2027", [("", [table])])
        rows, result = self.rows(path)
        self.assertEqual(rows, {"1": ("Проректор по учебной работе", day("20.01.2027"), None),
                                "2": (None, day("18.01.2027"), NO_OWNER)})
        self.assertIn("таблица 1, строка 4", str(next(t for t in result.tables if "не разобрал" in t.title).rows))

    def test_decision_list_in_two_tables(self):
        path, document = self.dir / "лист.docx", docx.Document()
        for text in ("ЛИСТ РЕШЕНИЙ", "к протоколу заседания ректората № 7 от 11.01.2027 г."):
            document.add_paragraph(text)
        for rows in ([["№", "Мероприятие", "Исполнители", "Срок"], ["3", "Сдать отчёт", "Декан", "31 апреля 2027 г."]],
                     [["4", "Обновить план", "Декан", "до конца семестра"], ["5", "Принять отчёт", "Ректор", "25.01.2027"]]):
            table = document.add_table(rows=0, cols=4)
            for row in rows:
                for cell, text in zip(table.add_row().cells, row):
                    cell.text = text
            document.add_paragraph()
        document.save(str(path))
        rows, result = self.rows(path)
        self.assertEqual({n: date for n, (_, date, _) in rows.items()}, {"3": None, "4": None, "5": day("25.01.2027")})
        self.assertIn("нет в календаре", rows["3"][2])
        self.assertFalse([t for t in result.tables if "не разобрал" in t.title])

    def test_decision_without_task_and_task_with_word_approve(self):
        text = self.TOP + ("РЕШИЛИ:\n1. Разработать и утвердить положение.\n2. Утвердить план.\n"
                           "3. Орындалуын бақылау бірінші проректорға жүктелсін.\n"
                           "4. Бірінші проректордың ақпараты назарға алынсын.\n")
        rows, result = self.rows(self.file("п.txt", text))
        self.assertEqual(set(rows), {"1"})
        self.assertEqual([r[0] for r in result.tables[1].rows], ["№ 7, п. 2", "№ 7, п. 3", "№ 7, п. 4"])

    def test_kazakh_protocol(self):
        text = ("№ 7 ХАТТАМА\nректорат отырысы\n2027 жылғы 11 қаңтар\nКҮН ТӘРТІБІ:\n1. Сессия туралы.\n"
                "ТЫҢДАЛДЫ: есеп\nШЕШТІ:\n"
                "1. Факультет декандарына есепті бір апта ішінде тапсыру жүктелсін.\n"
                "2. Есепті назарға алу.\n"
                "3. Кітапхана директорына тізімді 2027 жылғы 20 қаңтарға дейін дайындау тапсырылсын.\nТөраға ____\n")
        self.assertEqual(self.rows(self.file("хаттама.txt", text))[0],
                         {"1": ("Деканы факультетов", day("18.01.2027"), None),
                          "3": ("Директор научной библиотеки", day("20.01.2027"), None)})

    def test_unreadable_date_is_asked_not_lost(self):
        path = self.file("п.txt", self.TOP + "РЕШИЛИ:\n1. Деканам сдать отчёт до 2O.01.2O27.\n")
        rows, result = self.rows(path)
        self.assertIn(BAD_DUE, rows["1"][2])
        self.assertIn("2O.01.2O27", result.findings[0].detail)
        self.assertIn("Какая точная дата", next(d for d in result.drafts if d.kind == "message").body)

    def test_protocol_without_date_number_or_decisions(self):
        body = "РЕШИЛИ:\n1. Деканам сдать отчёт в течение 5 дней.\n2. Ректору принять отчёт до 20.01.2027.\n"
        rows, result = self.rows(self.file("а.txt", "Протокол № 7\n" + body))
        self.assertIn("дата протокола неизвестна", rows["1"][2])
        self.assertEqual(rows["2"][1], day("20.01.2027"))
        self.assertTrue(any("нет даты протокола" in n for n in result.notes))
        for name, text, message in (("б.txt", body, "номер протокола"), ("в.txt", self.TOP, "не найдены пункты"),
                                    ("г.txt", "", "нет текста")):
            with self.subTest(name), self.assertRaisesRegex(InputError, message):
                self.run_agent(protocol=self.file(name, text))

    def test_demo_file_has_no_hidden_text(self):
        self.assertTrue(all(b.text for b in read_blocks(demo.protocol(self.dir))))


class RegistryTest(Case):
    def test_awkward_registry(self):
        text = ("Реестр за январь;;;;;;;\n" + HEAD.replace("Статус", "Статус;Комментарий") +
                "№ 5;11.01.2027;п. 1;Сдать отчёт;Декан;15 января 2027 г.;в работе;лишнее;\n"
                "5;11.01.2027;1.;Сдать отчёт;Декан;20.01.2027;в работе;;\n"
                "5;11.01.2027;2;Обновить сайт;Образцов О. О.;скоро;ждём;;\n"
                "5;11.01.2027;3;;Декан;20.01.2027;в работе;;\n"
                "Итого: 4;;;;;;;;\n")
        result = self.run_agent(registry=self.file("реестр.csv", text, "cp1251"))
        self.assertEqual(result.metrics[0].value, "3")
        self.assertEqual([m.value for m in result.metrics[1:3]], ["1", "1"])
        titles = " | ".join(f.title for f in result.findings)
        for part in ("Пункт записан дважды", "статус не распознан", "срок неясен", "нет ответственного"):
            self.assertIn(part, titles)
        self.assertNotIn("Образцов", str(result.to_dict()))
        self.assertIn("строка 6", str(result.tables[-1].rows), "строка без текста поручения показана")
        self.assertNotIn("Итого", str(result.tables))

    def test_total_row_is_skipped_but_final_report_is_not(self):
        text = HEAD + "5;11.01.2027;1;Итоговый отчёт о сессии;Декан;;в работе;\nИтого поручений: 1;;;;;;;\n"
        self.assertEqual([r["task"] for r in self.registry_of(self.run_agent(registry=self.file("р.csv", text)))],
                         ["Итоговый отчёт о сессии"])

    def test_merged_cells_and_dates_as_excel_numbers(self):
        book = openpyxl.Workbook()
        sheet = book.active
        for row in (["Реестр поручений"], ["Р/с №", "Хаттама №", "Хаттама күні", "Тармақ", "Тапсырма", "Жауапты орындаушы",
                                           "Орындау мерзімі", "Орындалуы"],
                    [1, 3, 46398, 1, "График", "Декан", 46402, "орындалуда"],               # 11.01.2027 и 15.01.2027
                    [2, None, None, 2, "Кабинет", "Декан", None, "исполнено 14.01.2027"]):
            sheet.append(row)
        for area in ("A1:H1", "B3:B4", "C3:C4", "G3:G4"):
            sheet.merge_cells(area)
        book.save(self.dir / "р.xlsx")
        rows = self.registry_of(self.run_agent(registry=self.dir / "р.xlsx", protocol=demo.protocol(self.dir)))
        self.assertEqual(len(rows), 12, "пункты 1 и 2 узнаны, повторов нет")
        self.assertEqual([(r["date"].date(), r["due"].date()) for r in rows[:2]], [(BASE, day("15.01.2027"))] * 2)
        self.assertEqual((rows[1]["status"], rows[1]["done"].date()), ("исполнено 14.01.2027", day("14.01.2027")))

    def test_protocol_number_and_date_in_one_cell(self):
        for text in ("Протокол № 3 от 11 января 2027 года", "№3 от 11.01.2027 г.", "3 (11.01.2027)",
                     "Протокол заседания ректората № 3 от 11.01.27"):
            with self.subTest(text):
                self.assertEqual(module.protocol_number(text), ("3", BASE))
        self.assertEqual(module.protocol_number("5/1-УС"), ("5/1-УС", None))

    def test_unknown_status_is_a_question_and_no_reminder(self):
        text = HEAD + ("5;11.01.2027;1;Сдать отчёт;Декан;15.01.2027;Исполнено, акт № 5;\n"
                       "5;11.01.2027;2;Обновить сайт;Декан;15.01.2027;Исполнено Образцовым О. О.;Акт\n"
                       "5;11.01.2027;3;Проверить договор;Декан;15.01.2027;не выполнено;\n")
        result = self.run_agent(registry=self.file("р.csv", text))
        rows = self.registry_of(result)
        self.assertEqual([r["status"] for r in rows], ["Исполнено, акт № 5", "Исполнено [ФИО]", "не выполнено"])
        self.assertIn("записано «Исполнено, акт № 5»", result.drafts[0].body)
        self.assertNotIn("Сдать отчёт", result.drafts[1].body)
        self.assertEqual([m.value for m in result.metrics], ["2", "2", "0", "1"])
        self.assertNotIn("Образцов", str(result.to_dict()))
        text = text.replace("Исполнено, акт № 5;", "исполнено;акт № 5")
        self.assertEqual(self.run_agent(registry=self.file("р.csv", text)).metrics[3].value, "0", "вопрос закрыт ответом")

    def test_deadline_on_day_off_is_explained(self):
        found = self.run_agent(registry=demo.registry(self.dir)).findings[0]
        self.assertIn("17.01.2027, сегодня 18.01.2027", found.evidence)
        self.assertIn("воскресенье, нерабочий день, следующий рабочий — 18.01.2027", found.evidence)

    def test_long_letter_says_what_is_left_out(self):
        rows = "".join(f"5;11.01.2027;{n};Дело {n};Декан;15.01.2027;в работе;\n" for n in range(1, 31))
        body = self.run_agent(registry=self.file("р.csv", HEAD + rows)).drafts[0].body
        self.assertIn("и ещё 10\u00a0поручений", body)
        self.assertEqual(body.count("срок прошёл"), 20)

    def test_empty_and_wrong_files_are_explained(self):
        for text, message in (("", "пустой"), (HEAD, "нет строк"),
                              ("Протокол;Пункт\n5;1\n", "Поручение, Ответственный, Срок")):
            with self.subTest(message), self.assertRaisesRegex(InputError, message):
                self.run_agent(registry=self.file("р.csv", text))
        with self.assertRaisesRegex(InputError, "хотя бы один файл"):
            self.run_agent()
        for name in ("битый.docx", "битый.pdf"):
            with self.subTest(name), self.assertRaises(InputError):
                self.run_agent(protocol=self.file(name, "это не документ"))

    def test_registry_with_three_columns(self):
        text = "Поручение;Ответственный;Срок\nСдать отчёт;Декан;20.01.2027\nСдать отчёт;Декан;20.01.2027\n"
        result = self.run_agent(registry=self.file("р.csv", text, "cp1251"))
        self.assertEqual([m.value for m in result.metrics], ["2", "0", "2", "0"])
        self.assertTrue(any("на повторы они не проверены" in n for n in result.notes))

    def test_same_number_next_year_is_another_protocol(self):
        registry = self.file("р.csv", HEAD + "3;12.01.2026;1;Старое;Декан;20.01.2026;исполнено;Акт\n")
        self.assertEqual(len(self.registry_of(self.run_agent(protocol=demo.protocol(self.dir), registry=registry))), 13)

    def test_answers_written_to_the_registry_close_questions(self):
        first = self.run_agent(protocol=demo.protocol(self.dir))
        rows = [[r[c.key] for c in module.REGISTRY] for r in self.registry_of(first)]
        rows[6][6] = dt.date(2027, 2, 15)                      # п. 7: назначен срок
        rows[8][5] = "Проректор по научной работе"             # п. 9: назван главный
        rows[4][12] = ""                                       # п. 5: вопрос снят
        path = save_xlsx(self.dir / "р.xlsx", [Table("Р", [c.title for c in module.REGISTRY], rows)])
        self.assertEqual(self.run_agent(registry=path).metrics[3].value, "0")

    def test_different_deadlines_are_compared(self):
        registry = self.file("р.csv", HEAD + "3;11.01.2027;1;График;Проректор по УР;29.01.2027;в работе;\n")
        result = self.run_agent(protocol=demo.protocol(self.dir), registry=registry)
        found = next(f for f in result.findings if "расходится" in f.title)
        self.assertIn("В реестре: 29.01.2027. В протоколе: 15.01.2027", found.evidence)
        self.assertEqual(self.registry_of(result)[0]["due"].date(), day("29.01.2027"), "запись реестра не изменена")

    def test_long_registry_is_cut_on_screen_only(self):
        rows = "".join(f"{n};01.12.2026;1;Сдать отчёт {n};Должность {n};10.01.2027;в работе;\n" for n in range(1, 61))
        result = self.run_agent(registry=self.file("р.csv", HEAD + rows))
        self.assertEqual((len(result.findings), len(result.drafts), len(result.tables[0].rows)), (15, 4, 40))
        self.assertEqual(len(self.registry_of(result)), 60)
        self.assertTrue(any("15 замечаний из 60" in n for n in result.notes))
        self.assertTrue(any("4 напоминания из 60" in n for n in result.notes))

    def test_own_norms_change_the_result(self):
        head = "Ключ;Правило;Значение;Источник\n"
        (self.dir / "assignment_control.csv").write_text(
            head + "weekend;Выходные;вс;Правила распорядка\nvague;Слова;улучшить;Приказ вуза\n", encoding="utf-8")
        result = self.run_agent(protocol=demo.protocol(self.dir), own_norms=self.dir)
        rows = {r[0]: r for r in result.tables[0].rows}
        self.assertEqual(rows["№ 3, п. 2"][3], day("16.01.2027"), "суббота стала рабочим днём")
        self.assertEqual(rows["№ 3, п. 5"][6], "—", "«усилить» больше не в списке")

    def test_params_and_own_positions(self):
        for params, message in (({"soon": "2,5"}, "целое число"), ({"ai": "может быть"}, "«да» или «нет»"),
                                ({"days_off": "Курбан-айт"}, "ДД.ММ.ГГГГ")):
            with self.subTest(message), self.assertRaisesRegex(InputError, message):
                self.run_agent(registry=demo.registry(self.dir), params=params)
        positions = self.file("д.csv", "Должность;Варианты\nСтаршина;старшина курса\n")
        result = self.run_agent(protocol=demo.protocol(self.dir), positions=positions)
        self.assertEqual(result.metrics[3].value, "12")
        self.assertEqual(self.registry_of(result)[4]["owner"], "Начальник пресс-службы",
                         "графа «Ответственный» берётся как есть")
        self.assertTrue(any("Нет в справочнике" in n for n in result.notes))


class AiTest(Case):
    def ask(self, params, answer):
        ai = AI(mode="local", external=False)
        with mock.patch.dict(os.environ, {"KUAM_AI_MODEL": "test"}), \
                mock.patch.object(AI, "_local", return_value=json.dumps(answer, ensure_ascii=False)) as call:
            return self.run_agent(protocol=demo.protocol(self.dir), params=params, ai=ai), call

    def test_no_means_no_call(self):
        result, call = self.ask({"ai": "нет"}, {"items": []})
        call.assert_not_called()
        self.assertNotIn("предложил ИИ", str(result.to_dict()))

    def test_good_wording_is_offered_and_marked(self):
        text = "Обновить новости и расписание на сайте и представить список обновлённых страниц"
        result, call = self.ask({"ai": "да"}, {"items": [{"id": 1, "wording": text}]})
        self.assertNotIn("Образцов", str(call.call_args))
        self.assertIn(f"предложил ИИ, проверьте): «{text}»", str(result.drafts))
        self.assertEqual(self.registry_of(result)[4]["task"], "Усилить работу с сайтом", "сам текст не меняется")

    def test_contradicting_answers_are_dropped(self):
        for item in ({"id": 1, "wording": "Обновить сайт до 20.02.2027"},
                     {"id": 1, "wording": "Обновить 40 страниц сайта"},
                     {"id": 1, "wording": "Главному бухгалтеру обновить сайт"}, {"id": 7, "wording": "Обновить сайт"},
                     {"id": 1, "wording": "Обновлять сайт ежемесячно"}):
            with self.subTest(item):
                result, call = self.ask({"ai": "да"}, {"items": [item]})
                call.assert_called_once()
                self.assertNotIn("предложил ИИ", str(result.to_dict()))
                self.assertEqual(result.metrics[3].value, "3")


class SummaryTest(Case):
    def test_page_shows_only_what_fits(self):
        rows = [[str(n), "5", dt.date(2027, 1, 11), str(n),
                 "Подготовить сводный отчёт о готовности корпусов и лабораторий к году",
                 "Начальник административно-хозяйственного отдела", dt.date(2027, 1, 12 + n % 2 * 8), "в работе",
                 ""] for n in range(1, 41)]
        path = save_xlsx(self.dir / "р.xlsx", [Table("Р", ["№", *HEAD.strip().split(";")], rows)])
        document = docx.Document(str(self.run_agent(registry=path).files[1]))
        self.assertTrue(all(2 <= len(t.rows) <= 7 for t in document.tables))
        self.assertIn("Срок прошёл: 20, показаны", "\n".join(p.text for p in document.paragraphs))


if __name__ == "__main__":
    unittest.main()
