"""Тесты досье аккредитации. Эталоны показа посчитаны отдельным скриптом по самим файлам, без кода агента."""

import datetime as dt
import tempfile
import unittest
from pathlib import Path

import docx
import openpyxl

from agents.accreditation_file import agent as module
from agents.accreditation_file import demo, rules
from agents.accreditation_file.rules import DONE, EMPTY, OPEN, PARTLY, PLAN, READY, RESULT, UNCLEAR, WORK
from kuam_core.ai import AI
from kuam_core.contract import Context, InputError
from kuam_core.norms import Norms
from kuam_core.runner import check_params

FOLDER = Path(module.__file__).parent
RECS = "Номер рекомендации;Стандарт;Рекомендация;Ответственное подразделение;Срок;Статус;Дата рекомендации\n"
DOCS = "Номер рекомендации;Документ;Вид документа;Дата документа;Номер документа;Где лежит\n"
TODAY, VISIT = dt.date(2027, 1, 25), "2027-04-28"
REPORT = "Отчёт;отчёт;01.10.2026;5;СЭД\n"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def write(self, name: str, text: str, encoding: str = "utf-8") -> Path:
        path = self.dir / name
        path.write_bytes(text.encode(encoding))
        return path

    def book(self, name: str, rows: list[list], merge: tuple[str, ...] = (), extra: str = "") -> Path:
        book = openpyxl.Workbook()
        for row in rows:
            book.active.append(row)
        for area in merge:
            book.active.merge_cells(area)
        if extra:
            book.create_sheet(extra).append(["черновик"])
        book.save(self.dir / name)
        return self.dir / name

    def start(self, recs, docs, files=(), norms=None, **params):
        recs = recs if isinstance(recs, Path) else self.write("рекомендации.csv", RECS + recs)
        docs = docs if isinstance(docs, Path) else self.write("документы.csv", DOCS + docs)
        inputs = {"recommendations": [recs], "evidence": [docs]}
        if files:
            inputs["files"] = list(files)
        self.out = Path(tempfile.mkdtemp(dir=self.dir))
        ctx = Context(self.out, TODAY, AI(mode="off"), norms=norms or Norms.load(FOLDER))
        result = module.AGENT.run(inputs, check_params(module.AGENT.manifest.params, {"visit": VISIT, **params}), ctx)
        result.check()
        return result

    def states(self, result) -> dict[str, str]:
        rows = openpyxl.load_workbook(self.out / "Что собрать к визиту.xlsx")["Все рекомендации"].iter_rows(values_only=True)
        rows = list(rows)
        head = next(i for i, r in enumerate(rows) if r[0] == "Рекомендация")
        return {f"{r[0]}": r[6] for r in rows[head + 1:]}

    @staticmethod
    def titles(result, severity: str = "") -> list[str]:
        return [f.title for f in result.findings if severity in ("", f.severity)]


class DemoTest(Base):
    def run_demo(self):
        self.out = self.dir
        ctx = Context(self.dir, demo.TODAY, AI(mode="off"), norms=Norms.load(FOLDER))
        source = self.dir / "in"
        source.mkdir()
        result = module.AGENT.run(module.AGENT.demo_inputs(source),
                                  check_params(module.AGENT.manifest.params, module.AGENT.demo_params()), ctx)
        result.check()
        return result

    def test_numbers(self):
        result = self.run_demo()
        self.assertEqual([m.value for m in result.metrics], ["15", "7", "2", "5"])
        self.assertIn("подтверждено 15 из 24\u00a0рекомендаций", result.summary)
        self.assertEqual([b.text for b in result.charts[1].bars],
                         ["3 из 4", "2 из 4", "3 из 4", "1 из 3", "2 из 3", "2 из 3", "2 из 3"])
        self.assertEqual(result.tables[0].rows[-1], ["Всего", 24, 15, 7, 2])

    def test_only_planted_problems_are_reported(self):
        result = self.run_demo()
        self.assertEqual(self.titles(result, "high"), [
            "Рек. 2.2: отмечена выполненной, документа в перечне нет",
            "Рек. 3.1: отмечена выполненной, документа о результате в перечне нет",
            "Рек. 4.2: документ датирован раньше самой рекомендации",
            "Рек. 6.3: срок прошёл 25\u00a0дней назад"])
        self.assertEqual(self.titles(result, "medium"), [
            "Рек. 2.3: не хватает самого файла", "Рек. 5.1: подтверждение устареет к визиту",
            "Рек. 7.2: срок наступает перед самым визитом", "Один документ закрывает 5\u00a0рекомендаций",
            "Рекомендации 8.4 нет в перечне"])
        self.assertEqual(self.titles(result, "low"), [])

    def test_files_open_and_hold_everything(self):
        result = self.run_demo()
        self.assertEqual([p.name for p in result.files], ["Досье по стандартам.docx", "Что собрать к визиту.xlsx",
                                                          "Поручения подразделениям.docx"])
        dossier = docx.Document(self.dir / "Досье по стандартам.docx")
        self.assertEqual(len(dossier.tables), 8, "сводка и семь стандартов")
        self.assertEqual(sum(len(t.rows) - 1 for t in dossier.tables[1:]), 24)
        book = openpyxl.load_workbook(self.dir / "Что собрать к визиту.xlsx")
        self.assertEqual(book.sheetnames, ["Что собрать", "Все рекомендации", "Документы", "Не разобрано"])
        self.assertEqual(book["Что собрать"].max_row, 5 + 9)
        self.assertEqual(book["Документы"].max_row, 4 + 21)

    def test_tasks(self):
        result = self.run_demo()
        self.assertEqual(len(result.drafts), 6)
        first = result.drafts[0]
        self.assertEqual(first.addressee, "Учебно-методический отдел")
        self.assertIn("до 29.03.2027", first.body)
        self.assertIn("2.2", first.body)
        self.assertIn("2.3", first.body)
        self.assertTrue(any("6 поручений из 8" in n for n in result.notes))
        text = "\n".join(p.text for p in docx.Document(self.dir / "Поручения подразделениям.docx").paragraphs)
        self.assertIn("Международный отдел", text)


class RulesTest(unittest.TestCase):
    RULES = rules.Rules(TODAY, dt.date(2027, 4, 28), 12, 30)

    def check(self, day, issued=dt.date(2025, 5, 20), kind=RESULT):
        rec = rules.Rec(1, "1", "С", "Т", issued=issued)
        return list(rules.check_doc(rules.Doc(1, "Д", kind, "", day), rec, self.RULES).issues)

    def test_date_borders(self):
        self.assertEqual(self.check(dt.date(2026, 4, 28)), [], "ровно 12 месяцев — ещё свежий")
        self.assertEqual(self.check(dt.date(2026, 4, 27)), ["old"])
        self.assertEqual(self.check(dt.date(2025, 5, 19)), ["early"])
        self.assertEqual(self.check(dt.date(2026, 5, 20), dt.date(2026, 5, 20)), [], "в день рекомендации — подходит")
        self.assertEqual(self.check(TODAY), [])
        self.assertEqual(self.check(TODAY + dt.timedelta(1)), ["future"])
        self.assertEqual(self.check(None), ["no_date"])
        self.assertEqual(self.check(dt.date(2026, 5, 19), None), [], "даты рекомендации нет — не придираемся")

    def test_plan_is_never_a_proof(self):
        self.assertEqual(self.check(dt.date(2026, 10, 1), kind=PLAN), ["plan"])
        self.assertEqual(self.check(dt.date(2025, 6, 1), kind=PLAN), ["plan"], "возраст плана не важен")

    def test_months(self):
        self.assertEqual(rules.add_months(dt.date(2027, 3, 31), -1), dt.date(2027, 2, 28))
        self.assertEqual(rules.add_months(dt.date(2027, 1, 15), -12), dt.date(2026, 1, 15))
        self.assertEqual(rules.add_months(dt.date(2028, 2, 29), -12), dt.date(2027, 2, 28))

    def test_status_words(self):
        for text, status in (("Выполнено", DONE), ("исполнена полностью", DONE), ("100 %", DONE), ("Орындалды", DONE),
                             ("План выполнен", DONE), ("Выполнено частично", WORK), ("выполнено на 60%", WORK),
                             ("будет выполнено до мая", WORK), ("Орындалуда", WORK), ("Не выполнено", OPEN),
                             ("не реализована", OPEN), ("запланировано", OPEN), ("орындалмады", OPEN), ("0%", OPEN),
                             ("см. протокол", UNCLEAR), ("", UNCLEAR), (None, UNCLEAR), (1, UNCLEAR)):
            self.assertEqual(rules.read_status(text), status, text)

    def test_kind_words(self):
        norms = Norms.load(FOLDER)
        plans, results = (norms.text(k).split(", ") for k in ("plan_words", "result_words"))
        for texts, kind in ((["Отчёт о выполнении плана"], RESULT), (["План-отчёт"], PLAN), (["выписка из приказа"], PLAN),
                            (["", "Протокол № 5 заседания"], RESULT), (["скриншоты"], RESULT), (["есеп"], RESULT),
                            (["Бұйрық"], PLAN), (["активность"], ""), (["ЛНА", "Отчёт по практике"], RESULT), ([""], "")):
            self.assertEqual(rules.read_kind(texts, plans, results), kind, texts)

    def test_numbers_in_a_cell(self):
        known = {"1", "3", "1.1", "1.3", "2.1"}
        for cell, expected in (("Рек. № 1.1", ["1.1"]), ("1,3", ["1.3"]), ("1.1, 2.1", ["1.1", "2.1"]),
                               ("1.1;1.3 и 2.1", ["1.1", "1.3", "2.1"]), ("1.1,2.1", ["1.1", "2.1"]), (3, ["3"]), (2.1, ["2.1"]),
                               ("9.9", ["9.9"]), ("1.1\n9.9", ["1.1", "9.9"]), ("", []), (None, [])):
            self.assertEqual(rules.split_numbers(cell, known), expected, cell)


class MessyFilesTest(Base):
    def test_no_document_and_calm_work_in_progress(self):
        result = self.start("1;С1;А;УМО;01.09.2026;выполнено;20.05.2025\n2;С1;Б;УМО;01.03.2027;в работе;20.05.2025\n",
                            "2;План;план;01.09.2026;1;СЭД\n")
        self.assertEqual(self.states(result), {"1": EMPTY, "2": PARTLY})
        self.assertEqual(self.titles(result), ["Рек. 1: отмечена выполненной, документа в перечне нет"], "план в начале работы — норма")

    def test_proof_wins_over_other_documents(self):
        """Кроме отчёта в перечне есть приказ и старый документ: рекомендация всё равно подтверждена."""
        result = self.start("1;С1;А;УМО;01.09.2026;выполнено;20.05.2025\n",
                            f"1;Приказ;приказ;01.09.2025;1;СЭД\n1;Справка;справка;01.09.2025;2;СЭД\n1;{REPORT}")
        self.assertEqual(self.states(result), {"1": READY})
        self.assertEqual(self.titles(result), [])

    def test_deadlines(self):
        result = self.start("1;С;А;УМО;24.01.2027;в работе;\n2;С;Б;УМО;25.01.2027;в работе;\n3;С;В;УМО;29.03.2027;в работе;\n"
                            "4;С;Г;УМО;30.03.2027;в работе;\n5;С;Д;УМО;29.04.2027;в работе;\n6;С;Е;УМО;постоянно;в работе;\n"
                            "7;С;Ж;УМО;01.09.2026;в работе;\n", f"7;{REPORT}")
        self.assertEqual(self.titles(result), [
            "Рек. 1: срок прошёл 1\u00a0день назад", "Рек. 4: срок наступает перед самым визитом",
            "Рек. 5: срок наступает после визита",
            "Рек. 7: документ о результате есть, а статус «в работе»", "Срок без точной даты: 1"])

    def test_one_document_for_many(self):
        recs = "".join(f"{n};С;Т{n};УМО;01.09.2026;выполнено;\n" for n in range(1, 5))
        three = self.start(recs, f"1, 2, 3;{REPORT}4;Акт;акт;02.10.2026;6;СЭД\n")
        self.assertEqual(self.titles(three), [], "три рекомендации на документ — без вопросов")
        four = self.start(recs, "".join(f"{n};{REPORT}" for n in range(1, 5)))
        self.assertEqual(self.titles(four), ["Один документ закрывает 4\u00a0рекомендации"], "и когда строк четыре")
        plan = self.start(recs.replace("выполнено", "в работе").replace("2026", "2027"),
                          "1, 2, 3, 4;План мероприятий;план;01.10.2026;5;СЭД\n")
        self.assertFalse([t for t in self.titles(plan) if "Один документ" in t], "общий план — обычное дело")

    def test_kazakh_headers_order_and_merged_cells(self):
        recs = self.book("ұсыныстар.xlsx", [
            ["Сыртқы сарапшылардың ұсыныстары"], ["Күйі", "Мерзімі", "Жауапты бөлімше", "Ұсыныс", "Стандарт", "Ұсыныс нөмірі"],
            ["Орындалды", "1 қыркүйек 2026 ж.", "Кітапхана", "Қорды толықтыру", 1, 1.1],
            ["Орындалуда", dt.datetime(2027, 2, 1), "Кітапхана", "Сауалнама жүргізу", None, 1.2]], merge=("E3:E4",))
        docs = self.book("құжаттар.xlsx", [
            ["Құжат", "Түрі", "Күні", "Ұсыныс нөмірі"], ["Қор туралы есеп", "есеп", "2026-10-05", 1.1],
            ["Сауалнама", "хаттама", "05.10.2026 ж.", None]], merge=("D2:D3",), extra="Черновик")
        result = self.start(recs, docs)
        self.assertEqual(self.states(result), {"1.1": READY, "1.2": EMPTY})
        self.assertEqual(result.tables[0].rows[0][:2], ["1", 2])
        self.assertEqual(self.titles(result), ["Не указано, где лежит документ: 2"])

    def test_number_sign_in_headers(self):
        """«№ рекомендации» и «Рекомендации» ядро приводит к одному слову."""
        body = "{};УМО;01.09.2026;выполнено\n"
        for head, row in (("№ п/п;Рекомендации;Подразделение;Срок;Статус\n", "1;Обновить фонд"),
                          ("№;Рекомендации ВЭК;Подразделение;Срок;Статус\n", "1;Обновить фонд"),
                          ("№ п/п;№ рекомендации;Рекомендация;Подразделение;Срок;Статус\n", "7;1;Обновить фонд")):
            result = self.start(self.write("р.csv", head + body.format(row)), f"1;{REPORT}")
            self.assertEqual(self.states(result), {"1": READY}, head)

    def test_section_rows_give_the_standard(self):
        recs = self.book("р.xlsx", [["№", "Рекомендация", "Ответственный", "Срок", "Статус"], ["Стандарт 1. Политика"],
                                    [1, "А", "УМО", "01.09.2026", "выполнено"], ["Стандарт 2. Программы"],
                                    [2, "Б", "УМО", "01.09.2026", "выполнено"], ["Итого", 2]])
        result = self.start(recs, f"1;{REPORT}2;{REPORT}")
        self.assertEqual([r[:3] for r in result.tables[0].rows],
                         [["Стандарт 1. Политика", 1, 1], ["Стандарт 2. Программы", 1, 1], ["Всего", 2, 2]])

    def test_numbers_restart_in_every_standard(self):
        recs = "1;Стандарт 1;А;УМО;01.09.2026;выполнено;\n1;Стандарт 2;Б;УМО;01.09.2026;выполнено;\n"
        vague = self.start(recs, f"1;{REPORT}")
        self.assertEqual(self.titles(vague, "high"), [], "документ есть, но неясно чей: это не «документа нет»")
        self.assertIn("Номер 1 есть у нескольких рекомендаций", self.titles(vague, "medium"))
        exact = self.start(recs, self.write("д.csv", "Стандарт;" + DOCS + f"2;1;{REPORT}"))
        self.assertIn("Рек. 1 (стандарт 1): отмечена выполненной, документа в перечне нет", self.titles(exact, "high"))
        composite = self.start(recs, f"1.1;{REPORT}2.1;Акт;акт;02.10.2026;6;СЭД\n")
        self.assertEqual(composite.metrics[0].value, "2", "«2.1» — стандарт 2, рекомендация 1")

    def test_doubtful_rows_are_shown(self):
        result = self.start("1;С;А;УМО;01.09.2026;выполнено;\n;С;;УМО;01.09.2026;выполнено;\n;С;Без номера;;;;\n",
                            f"1;{REPORT}1;{REPORT}1;;;;;\n;{REPORT}"
                            "1;Письмо;письмо;осень 2026;3;СЭД\n01.02.2026;Акт;акт;02.10.2026;6;СЭД\n")
        why = [row[2] for row in next(t for t in result.tables if "не разобрал" in t.title).rows]
        self.assertEqual(why, ["не указан номер рекомендации", "рекомендации 01.02.2026 нет в перечне",
                               "Нет ни номера, ни текста рекомендации"])
        self.assertTrue(any("Excel мог превратить" in f.detail for f in result.findings))
        self.assertTrue(any("Повторы строк в перечне документов: 1" in n for n in result.notes))
        self.assertTrue(any("ещё не вписан: 4" in n for n in result.notes))
        self.assertIn("Рекомендации без номера: 1", self.titles(result))
        self.assertIn("Статус не указан или непонятен: 1", self.titles(result))

    def test_unknown_kind_and_date_go_to_a_human(self):
        result = self.start("1;С;А;УМО;01.09.2026;выполнено;\n2;С;Б;УМО;01.09.2026;выполнено;\n",
                            "1;Письмо;письмо;01.10.2026;3;СЭД\n2;Отчёт;отчёт;осень 2026;4;СЭД\n")
        self.assertEqual({f.severity for f in result.findings}, {"low"})
        self.assertTrue(all("проверить человеку" in t for t in self.titles(result)))
        self.assertIn("«осень 2026»", result.findings[1].evidence)

    def test_files(self):
        found, empty, other = (self.dir / n for n in ("Отчёт_за_год.pdf", "Акт.docx", "Лишний.png"))
        found.write_bytes(b"x"), empty.write_bytes(b""), other.write_bytes(b"x")
        result = self.start("1;С;А;УМО;01.09.2026;выполнено;\n2;С;Б;УМО;01.09.2026;выполнено;\n3;С;В;УМО;01.09.2026;выполнено;\n",
                            "1;Отчёт;отчёт;01.10.2026;5;D:\\Аккредитация\\Отчёт за год.PDF\n2;Акт;акт;02.10.2026;6;Акт.docx\n"
                            "3;Справка;справка;03.10.2026;7;папка 4, Справка.pdf\n", files=(found, empty, other))
        self.assertEqual(self.states(result), {"1": READY, "2": PARTLY, "3": PARTLY})
        self.assertEqual(self.titles(result), ["Рек. 2: не хватает самого файла", "Рек. 3: не хватает самого файла",
                                               "Файла нет в перечне документов: 1"])
        self.assertIn("файл «Акт.docx» пустой", result.findings[0].evidence)
        self.assertIn("файла «Справка.pdf» нет среди загруженных", result.findings[1].evidence)

    def test_several_files_in_one_cell(self):
        paths = [self.dir / n for n in ("Акт 1.pdf", "Опрос, осень.pdf")]
        for path in paths:
            path.write_bytes(b"x")
        recs = "".join(f"{n};С;Т{n};УМО;01.09.2026;выполнено;\n" for n in (1, 2, 3))
        result = self.start(recs, '1;Акты;акт;01.10.2026;1;"Акт 1.pdf; Акт 2.pdf"\n2;Опрос;отчёт;01.10.2026;2;"Опрос, осень.pdf"\n'
                                  "3;Акт;акт;01.10.2026;11;Акт 11.pdf\n", files=paths)
        self.assertEqual(self.states(result), {"1": PARTLY, "2": READY, "3": PARTLY})
        self.assertIn("файла «Акт 2.pdf» нет", result.findings[0].evidence)

    def test_issued_param_and_note_without_it(self):
        recs, docs = "1;С;А;УМО;01.09.2026;выполнено;\n", f"1;{REPORT}"
        self.assertTrue(any("нет даты" in n for n in self.start(recs, docs).notes))
        late = self.start(recs, docs, issued="2026-11-01")
        self.assertEqual(self.titles(late), ["Рек. 1: документ датирован раньше самой рекомендации"])

    def test_bad_input_is_explained(self):
        good = "1;С;А;УМО;01.09.2026;выполнено;\n"
        for recs, docs, params, words in (
                ("", f"1;{REPORT}", {}, "нет строк с данными"), (good, "", {}, "нет строк с данными"),
                (self.write("a.csv", "Номер;Текст\n1;2\n"), f"1;{REPORT}", {}, "не найдены колонки"),
                (self.write("b.xlsx", "не таблица"), f"1;{REPORT}", {}, "b.xlsx"),
                (good, f"1;{REPORT}", {"visit": ""}, "дату визита"), (good, f"1;{REPORT}", {"visit": "2027-01-24"}, "прошла")):
            with self.assertRaises(InputError) as caught:
                self.start(recs, docs, **params)
            self.assertIn(words, str(caught.exception))

    def test_own_norms(self):
        folder = self.dir / "norms"
        folder.mkdir()
        (folder / "accreditation_file.csv").write_text(
            "Ключ;Правило;Значение;Источник\nevidence_months;Свежесть;36;Правило вуза\n", encoding="utf-8")
        recs, docs = "1;С;А;УМО;01.09.2026;выполнено;\n", "1;Отчёт;отчёт;01.10.2024;5;СЭД\n"
        self.assertEqual(self.states(self.start(recs, docs)), {"1": PARTLY})
        self.assertEqual(self.states(self.start(recs, docs, norms=Norms.load(FOLDER, folder))), {"1": READY})

    def test_visit_is_close(self):
        result = self.start("1;С;А;УМО;01.09.2026;выполнено;\n", f"2;{REPORT}", visit="2027-02-01")
        self.assertIn("чем раньше, тем лучше", result.drafts[0].body)

    def test_nothing_to_collect(self):
        result = self.start("1;С;А;УМО;01.09.2026;выполнено;\n", f"1;{REPORT}")
        self.assertEqual((result.findings, result.drafts, len(result.files)), ([], [], 2))
        self.assertEqual(result.summary, "К визиту 28.04.2027 документами подтверждено 1 из 1\u00a0рекомендации.")


R_HEAD = ["№", "Стандарт", "Рекомендация", "Ответственное подразделение", "Срок", "Статус", "Дата рекомендации"]
D_HEAD = ["№ рекомендации", "Документ", "Вид документа", "Дата документа", "Номер документа", "Где лежит"]


def rec(number, text="Обновить фонд", standard="Стандарт 1. Политика", owner="Библиотека", due=dt.datetime(2026, 12, 1),
        status="выполнено"):
    return [number, standard, text, owner, due, status, dt.datetime(2025, 5, 20)]


def proof(number, title="Отчёт о работе", kind="отчёт", date=dt.datetime(2026, 10, 1), doc_number="5", place="СЭД"):
    return [number, title, kind, date, doc_number, place]


class OrdinaryFilesTest(Base):
    """Находки независимой проверки: обычные файлы отделов, на которых вывод был неверным."""

    def go(self, recs, docs, merge=(), **more):
        return self.start(self.book("рек.xlsx", recs, merge), self.book("док.xlsx", docs), **more)

    def test_statuses_that_only_look_done(self):
        for text, status in (("в стадии выполнения", WORK), ("на стадии исполнения", WORK), ("подлежит выполнению", OPEN),
                             ("срок исполнения не наступил", OPEN), ("Невыполнено", OPEN), ("выполнено на 50-60%", WORK),
                             ("выполнено 2 из 5", WORK), ("Выполнено 5 из 5", DONE), ("100.0%", DONE),
                             ("Жартылай орындалды", WORK), ("Орындалу үстінде", WORK), ("Просрочено", WORK),
                             ("Выполнено с опозданием", DONE), ("Снято с контроля", DONE), ("выполнение", UNCLEAR)):
            self.assertEqual(rules.read_status(text), status, text)

    def test_due_in_words(self):
        for text, day in (("до 30.06.2026", (2026, 6, 30)), ("сентябрь 2026 г.", (2026, 9, 30)),
                          ("IV квартал 2026", (2026, 12, 31)), ("01.09.2026-30.12.2026", (2026, 12, 30)),
                          ("2026 жылғы 15 желтоқсан", (2026, 12, 15)), ("2026 жылғы желтоқсан", (2026, 12, 31)),
                          ("31.12.2026 г.", (2026, 12, 31))):
            self.assertEqual(rules.read_due(text)[0], dt.date(*day), text)
        for text in ("постоянно", "до сентября 2026", "2026-2027 учебный год", "", None):
            self.assertIsNone(rules.read_due(text)[0], text)
        self.assertIsNone(rules.read_date("18.06.2026 и 20.06.2026")[0], "две даты документа: выбирает человек")

    def test_numbers_written_with_text_and_ranges(self):
        known = {"1.1", "1.2", "1.3", "2.1"}
        for cell, expected in (("1.1 Закрепить участие студентов и работодателей", ["1.1"]), ("1.1–1.3", ["1.1", "1.2", "1.3"]),
                               ("1.2)", ["1.2"]), ("п. 1.3", ["1.3"]), ("1.1 Текст; 1.2 Текст", ["1.1", "1.2"]),
                               ("1.1 Текст; 3 модуля", ["1.1"]), ("1.1 (частично)", ["1.1"]), (dt.datetime(2026, 2, 1), ["1.2"]), ("А-7", ["А-7"])):
            self.assertEqual(rules.split_numbers(cell, known), expected, cell)

    def test_one_recommendation_in_several_rows(self):
        """Обычный план: рекомендация объединена на три строки, в каждой своё мероприятие и исполнитель."""
        head = ["№", "Рекомендации ВЭК", "Мероприятия", "Ответственные", "Сроки", "Отметка о выполнении"]
        rows = [head, [1, "Обновить фонд", "Провести анализ", "Библиотека", "30.06.2026", "Выполнено"],
                [None, None, "Закупить книги", "Бухгалтерия", "30.12.2026", "Выполнено"],
                [2, "Б", "Опрос", "УМО", "30.12.2026", "Выполнено"]]
        result = self.go(rows, [D_HEAD, proof(1), proof(2, "Протокол", "протокол")], ("A2:A3", "B2:B3"))
        self.assertEqual((result.metrics[0].value, self.titles(result)), ("2", []))
        self.assertTrue(any("посчитаны один раз: 1." in n for n in result.notes))
        dossier = "\n".join(c.text for t in docx.Document(self.out / "Досье по стандартам.docx").tables
                            for row in t.rows for c in row.cells)
        self.assertNotIn("Провести анализ", dossier, "мероприятие из плана — не «что сделано»")
        rows[2][4:] = ["31.12.2026", "в работе"]
        late = self.go(rows, [D_HEAD, proof(1, "План", "план"), proof(2)], ("A2:A3", "B2:B3"))
        self.assertEqual(self.titles(late), ["Рек. 1: срок прошёл 25\u00a0дней назад"])
        self.assertIn("строки 2, 3", late.findings[0].source)

    def test_excel_spoils_numbers(self):
        dated = self.go([R_HEAD, rec(dt.datetime(2026, 2, 1)), rec("1.13", "Б")],
                        [D_HEAD, proof("1.2"), proof("1.13", "Акт", "акт")])
        self.assertEqual((self.states(dated), self.titles(dated)), ({"1.2": READY, "1.13": READY}, []))
        self.assertTrue(any("превратил номера рекомендаций в даты" in n for n in dated.notes))
        short = self.go([R_HEAD, rec("1.1"), rec("1.10", "Опрос")], [D_HEAD, proof(1.1), proof(1.1, "Справка", "справка")])
        self.assertEqual(self.states(short), {"1.1": PARTLY, "1.10": PARTLY}, "1.1 числом может быть и 1.10")
        self.assertTrue(all("Уточнить, к какой" in f.action for f in short.findings))
        text = self.go([R_HEAD, rec("1.1"), rec("1.10", "Опрос")],
                       [D_HEAD, proof(1.1), proof("1.10", "Справка", "справка")])
        self.assertEqual(self.titles(text), [], "1.10 записан текстом, значит 1.1 — это 1.1")

    def test_restarted_numbers_with_unequal_standards(self):
        second = "Стандарт 2. Программы"
        recs = [R_HEAD, rec(1), rec(2, "Б"), rec(3, "В"), rec(1, "Г", second), rec(2, "Д", second)]
        composite = self.go(recs, [D_HEAD, *[proof(n, f"Отчёт {n}") for n in ("1.1", "1.2", "1.3", "2.1", "2.2")]])
        self.assertEqual((composite.metrics[0].value, self.titles(composite)), ("5", []))
        self.assertEqual(rules.split_numbers("1, 2", {"1", "2", "1.2"}), ["1", "2"], "а не стандарт 1, рекомендация 2")
        sections = self.go(recs, [D_HEAD, ["Стандарт 1. Политика"], proof(1), proof(2, "Акт"), proof(3, "Опрос"), [second],
                                  proof(1, "Протокол", "протокол"), proof(2, "Справка", "справка"), ["Начальник отдела качества"]])
        self.assertEqual((sections.metrics[0].value, self.titles(sections)), ("5", []))

    def test_number_only_inside_the_text(self):
        result = self.go([["№ п/п", *R_HEAD[1:]], rec(1, "1.1. Закрепить участие"), rec(2, "1.2. Проводить аудит")],
                         [D_HEAD, proof("1.1"), proof("1.2", "Акт", "акт")])
        self.assertEqual(self.titles(result), [])

    def test_text_column_stands_before_the_number(self):
        recs = [["Рекомендации", "№ рекомендации", "Подразделение", "Срок", "Статус"],
                ["Обновить фонд", "1.1", "Библиотека", "01.12.2026", "выполнено"]]
        docs = [["Рекомендации", "№ рекомендации", "Документ", "Дата", "Где лежит"],
                ["Обновить фонд", "1.1", "Отчёт", "01.10.2026", "СЭД"]]
        self.assertEqual(self.states(self.go(recs, docs)), {"1.1": READY})

    def test_policy_does_not_get_old_and_curriculum_is_a_result(self):
        old = dt.datetime(2025, 11, 1)
        result = self.go([R_HEAD, *[rec(str(n), f"Т{n}") for n in range(1, 5)]],
                         [D_HEAD, proof("1", "Положение о внутреннем контроле", "положение", old),
                          proof("2", "Учебный план ОП «Право»", "учебный план", old), proof("3", "План работы", "план"),
                          proof("4", "Отчёт о реализации политики", "", old)])
        self.assertEqual(self.states(result), {"1": READY, "2": READY, "3": PARTLY, "4": PARTLY})
        self.assertIn("Рек. 4: подтверждение устареет к визиту", self.titles(result))

    def test_kind_and_date_inside_the_title(self):
        result = self.go([R_HEAD, *[rec(str(n), f"Т{n}") for n in range(1, 5)]],
                         [D_HEAD, proof("1", "Протокол № 5 от 18.06.2026", "", None, ""), proof("2", "Комплект", "приказ, протокол"),
                          proof("3", "Отчёт об исполнении приказа от 01.02.2024", "", None),
                          proof("4", "Акт", "акт", "№ 7 от 18.06.2026", "")])
        self.assertEqual(self.states(result), {"1": READY, "2": READY, "3": PARTLY, "4": READY})
        self.assertEqual(self.titles(result), ["Рек. 3: у документа нет понятной даты, проверить человеку"])
        dossier = "\n".join(c.text for c in docx.Document(self.out / "Досье по стандартам.docx").tables[1].columns[3].cells)
        self.assertIn("«Протокол № 5 от 18.06.2026». Где: СЭД", dossier, "номер и дата не повторяются")

    def test_agency_name_in_the_header_and_name_of_the_plan(self):
        recs = [["№", "Рекомендации ВЭК НААР", "Ответственные исполнители", "Срок исполнения", "Статус исполнения"],
                [1, "Оснастить кабинет", "АХЧ", "01.12.2026", "Выполнено"]]
        result = self.go(recs, [D_HEAD, proof(1, "Заявка на оборудование", "заявка")])
        self.assertEqual(self.titles(result), ["Рек. 1: отмечена выполненной, документа о результате в перечне нет"])
        self.assertIn("это заявка, а не документ о результате", result.findings[0].evidence)
        self.assertIn("сейчас есть только заявка", result.findings[0].action)
        scan = self.go(recs, [D_HEAD, proof(1, "План закупки", "скан-копия")])
        self.assertIn("это план или приказ, а не", scan.findings[0].evidence)

    def test_label_quotes(self):
        for title, label in (("Раздел сайта «Аккредитация»", "«Раздел сайта «Аккредитация»"), ("Отчёт", "«Отчёт»"),
                             ("«Отчёт»", "«Отчёт»")):
            self.assertEqual(rules.Doc(1, title).label, label)
        self.assertEqual(rules.Doc(1, "Акт", number="б/н").label, "«Акт» б/н")

    def test_nothing_matched_is_an_input_error(self):
        with self.assertRaises(InputError) as caught:
            self.go([R_HEAD, *[rec(str(n), f"Т{n}") for n in range(1, 5)]],
                    [D_HEAD, *[proof(f"А-{n}") for n in range(1, 5)]])
        self.assertIn("1, 2, 3", str(caught.exception))
        self.assertIn("А-1, А-2, А-3", str(caught.exception))

    def test_totals_signatures_and_dashes(self):
        result = self.go([["План устранения замечаний"], [], R_HEAD, rec("1"), [None], rec("2", "Б", status="в работе",
                                                                                         due=dt.datetime(2027, 3, 1)),
                          ["ИТОГО", None, 2], ["Начальник отдела", None, None, "Ахметова А."]],
                         [D_HEAD, proof("1"), ["2", "—", "—", "—", "-", "нет"], ["Всего документов:", 1]])
        self.assertEqual((self.states(result), self.titles(result)), ({"1": READY, "2": EMPTY}, []))

    def test_standard_only_in_the_first_row(self):
        second = "Стандарт 2. Программы"
        result = self.go([R_HEAD, rec("1.1"), rec("1.2", "Б", None), rec("2.1", "В", second), rec("3.1", "Г", None)],
                         [D_HEAD, *[proof(n, f"Отчёт {n}") for n in ("1.1", "1.2", "2.1", "3.1")]])
        self.assertEqual([r[:2] for r in result.tables[0].rows], [["Стандарт 1. Политика", 2], [second, 1],
                                                                  ["Стандарт не указан", 1], ["Всего", 4]])

    def test_site_page_is_not_a_missing_file(self):
        file = self.dir / "Акт.pdf"
        file.write_bytes(b"x")
        result = self.go([R_HEAD, rec("1"), rec("2", "Б")], [D_HEAD, proof("1", place="https://univer.example/otchet.pdf"),
                                                            proof("2", "Акт", "акт", place="Акт.pdf")], files=(file,))
        self.assertEqual(self.titles(result), [])

    def test_date_of_the_next_visit_is_not_the_date_of_the_recommendation(self):
        rows = [[*R_HEAD[:6], "Дата визита"], [*rec("1")[:6], dt.datetime(2027, 4, 28)]]
        self.assertEqual(self.states(self.go(rows, [D_HEAD, proof("1")])), {"1": READY})
        with self.assertRaises(InputError):
            self.go([R_HEAD, rec("1")], [D_HEAD, proof("1")], issued="2028-01-01")

    def test_close_visit_never_asks_for_a_past_date(self):
        result = self.go([R_HEAD, rec("1", status="в работе", due=dt.datetime(2027, 1, 30))], [D_HEAD, proof("1", "План", "план")],
                         visit="2027-02-04")
        self.assertNotIn("05.01.2027", result.findings[0].action)

    def test_long_list_keeps_every_finding_in_the_file(self):
        recs = [R_HEAD, *[rec(f"2.{n}", f"Т{n}") for n in range(1, 31)]]
        result = self.go(recs, [D_HEAD, proof("2.1"), *[proof(None, f"Отчёт {n}") for n in range(5)]])
        book = openpyxl.load_workbook(self.out / "Что собрать к визиту.xlsx")
        self.assertEqual((len(result.findings), book["Замечания"].max_row), (20, 5 + 30))
        self.assertTrue(any("из 30" in n and "лист «Замечания»" in n for n in result.notes))

    def test_quality_department_does_not_write_to_itself(self):
        draft = self.go([R_HEAD, rec("1", owner="Отдел качества")], [D_HEAD, proof("9")]).drafts[0]
        self.assertIn("Нужно собрать до 29.03.2027", draft.body)
        self.assertNotIn("передать в отдел", draft.body)

    def test_clean_files_have_no_findings(self):
        kk = [["Р/с №", "Сарапшылардың ұсыныстары", "Жауапты бөлімше", "Орындау мерзімі", "Орындалу мәртебесі", "Ұсыныс күні"],
              [1, "Ережені бекіту", "Сапа бөлімі", "2025 жылғы 30 желтоқсан", "Орындалды", "2025 жылғы 20 мамыр"]]
        kk_docs = [["Ұсыныстың нөмірі", "Құжаттың атауы", "Құжаттың түрі", "Құжаттың күні", "Сақтау орны"],
                   [1, "Сапа туралы ереже", "ереже", "2025 жылғы 25 желтоқсан", "СЭД"]]
        plan = [["План мероприятий по реализации рекомендаций ВЭК"],
                ["№ п/п", "Рекомендации ВЭК", "Мероприятия", "Ответственные", "Сроки исполнения", "Отметка о выполнении"],
                [1, "Обновить фонд", "Закупить", "Библиотека", "до 30.06.2026", "Выполнено"],
                [2, "Обновить учебные планы", "Пересмотреть", "УМО", "август 2026", "Выполнено"],
                [3, "Утвердить политику", "Принять", "Отдел качества", "30.12.2025", "Выполнено"]]
        plan_docs = [["№ рекомендации", "Подтверждающий документ", "Дата", "Место хранения"],
                     [1, "Акт приёма книг № 3", "15.06.2026", "Библиотека, папка 2"],
                     [2, "Учебный план на 2026-2027 учебный год", "28.08.2026", "СЭД"],
                     [3, "Политика в области качества", "25.12.2025", "Сайт"]]
        work = [R_HEAD, rec("1", status="в работе", due=dt.datetime(2027, 3, 1)), rec("2", "Б", status="не начато",
                                                                                     due=dt.datetime(2027, 3, 29)), rec("3", "В")]
        simple = [R_HEAD, *[rec(f"1.{n}", f"Т{n}") for n in range(1, 12)]]
        for name, recs, docs in (
                ("простой", simple, [D_HEAD, *[proof(f"1.{n}", f"Отчёт {n}") for n in range(1, 12)]]),
                ("план мероприятий", plan, plan_docs), ("казахский", kk, kk_docs),
                ("в работе", work, [D_HEAD, proof("1", "План", "план"), proof("3", "Справка", "справка")]),
                ("два номера в ячейке", simple[:4], [D_HEAD, proof("1.1; 1.2"), proof(1.3, "Протокол кафедры № 4 от 12.11.2026", "",
                                                                                     None, "", "Дело 02-14")])):
            self.assertEqual(self.titles(self.go(recs, docs)), [], name)



if __name__ == "__main__":
    unittest.main()
