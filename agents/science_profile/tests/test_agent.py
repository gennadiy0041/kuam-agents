"""Тесты научного профиля. Эталонные числа посчитаны вручную по составу демонстрации и по коротким таблицам."""

import json
import os
import shutil
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest import mock

import openpyxl

from agents.science_profile import demo, exports, rules
from agents.science_profile.agent import AGENT
from kuam_core.ai import AI
from kuam_core.contract import InputError
from kuam_core.docs import read_text
from kuam_core.runner import temp_runner

HEAD = "Название;Авторы;Год;DOI;Аффилиация;Организация в базе;Источник;ORCID;Ссылка\n"
NAMES = "Вариант;Язык;Действует;Официальное\nExample University;англ;да;да\nПример университет;рус;да;да\n" \
    "Example State University;англ;нет;нет\n"
PEOPLE = ("Код автора;ФИО на русском;ФИО на казахском;ФИО латиницей и варианты;Кафедра;ORCID;Работает с;Работает по\n"
          "A1;Примеров Илья Олегович;;Primerov Ilya;Биология;0000-0000-0000-0001;01.09.2020;31.08.2024\n"
          "A2;Жақсыбеков Сынақ Үлгіұлы;;Zhaksybekov Synak;Биология;;;\n")
OURS = "Example University, Model City"
ORCID = "0000-0000-0000-0001"


class Case(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("KUAM_AI", None)
        self.runner = temp_runner({"science_profile": AGENT})
        self.addCleanup(self.runner.close)
        self.dir = Path(tempfile.mkdtemp(prefix="kuam-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def write(self, name: str, text: str, encoding: str = "utf-8") -> Path:
        path = self.dir / name
        path.write_bytes(text.encode(encoding))
        return path

    def book(self, name: str, rows: list[list]) -> Path:
        book = openpyxl.Workbook()
        for row in rows:
            book.active.append(row)
        book.save(self.dir / name)
        return self.dir / name

    def files(self, rows: str, people: str = PEOPLE, **more: str) -> dict:
        found = {"publications": [self.write("выгрузка.csv", HEAD + rows)],
                 "org_names": [self.write("названия.csv", NAMES)]}
        if people:
            found["authors"] = [self.write("авторы.csv", people)]
        return found | {key: [self.write(f"{key}.csv", text)] for key, text in more.items()}

    def run_id(self, files: dict, params: dict | None = None) -> str:
        run_id, _ = self.runner.prepare()
        self.runner.start(run_id, "science_profile", files, params or {}, "тест", wait=True)
        return run_id

    def run_agent(self, files: dict, params: dict | None = None) -> dict:
        run_id = self.run_id(files, params)
        self.assertEqual(self.runner.store.run(run_id)["error"] or "", "")
        return self.runner.result(run_id)

    def error(self, files: dict) -> str:
        return self.runner.store.run(self.run_id(files))["error"]

    def out(self, run_id: str) -> Path:
        return self.runner.run_dir(run_id) / "out"


def sheet(path: Path, number: int = 0) -> tuple[list, list[list]]:
    """Заголовки и строки листа: над таблицей ядро пишет её название."""
    rows = [list(r) for r in openpyxl.load_workbook(path).worksheets[number].iter_rows(values_only=True)]
    top = next(i for i, r in enumerate(rows) if sum(c is not None for c in r) > 1)
    return rows[top], rows[top + 1:]


def table(result: dict, title: str) -> list[list]:
    return next((t["rows"] for t in result["tables"] if t["title"] == title), [])


def metrics(result: dict) -> list[str]:
    return [m["value"] for m in result["metrics"]]


def states(result: dict) -> dict[str, int]:
    return {b["label"]: b["value"] for b in result["charts"][0]["bars"]}


class DemoTest(Case):
    """Условия приёмки на показе."""

    def setUp(self):
        super().setUp()
        with mock.patch("socket.socket.connect", side_effect=AssertionError("агент обратился в сеть")):
            self.id = self.runner.demo("science_profile", "тест")
        self.assertEqual(self.runner.store.run(self.id)["error"] or "", "")
        self.result = self.runner.result(self.id)

    def test_repeats_are_removed(self):
        self.assertEqual(metrics(self.result), ["68", "15", "35", "3"])
        self.assertEqual(self.result["metrics"][0]["note"], "записей 80, повторов 12")
        # 60 работ OpenAlex: 15 ошибок, 35 верных, 5 без вуза, 3 однофамильца, 1 чужая, 1 «не моя»; 8 только в Scopus.
        self.assertEqual(states(self.result), {
            rules.OK: 35, rules.FIX: 15, rules.PUBLISHER: 5, rules.CHECK: 1, rules.UNKNOWN: 8,
            rules.PENDING: 3, rules.FOREIGN: 1})
        _, rows = sheet(self.out(self.id) / "Реестр публикаций.xlsx")
        self.assertEqual((len(rows), len({r[0] for r in rows})), (68, 68))

    def test_all_wrong_links_have_proof(self):
        planted = {(title, text, org or "не указана") for title, text, org in
                   ((w["title"], w["text"], w["org"]) for w in demo.works()[:15])}
        rows = table(self.result, "Заявки на исправление")
        self.assertEqual({(r[0], r[3], r[4]) for r in rows}, planted)
        self.assertTrue(all(r[5].startswith("https://openalex.org/W") for r in rows))
        _, saved = sheet(self.out(self.id) / "Заявки на исправление.xlsx")
        self.assertEqual(len(saved), 15)
        text = read_text(self.out(self.id) / "Заявки на исправление.docx")
        self.assertTrue(all(title in text and string in text for title, string, _ in planted))
        draft = self.result["drafts"][0]
        body = draft["body"]
        self.assertEqual((draft["kind"], body.count("Affiliation string"), body.count("/W000")), ("document", 6, 15))

    def test_namesakes_wait_for_answer(self):
        namesakes = {demo.works()[i]["title"] for i in demo.HOMONYMS}
        self.assertEqual({r[0] for r in table(self.result, "Подтвердить у авторов")}, namesakes)
        self.assertEqual([d["kind"] for d in self.result["drafts"]], ["document"] * 2 + ["message"] * 3)
        drafts = json.dumps(self.result["drafts"], ensure_ascii=False)
        for names in demo.AUTHORS:
            self.assertNotIn(names[0].split()[0], drafts + self.result["summary"], "в черновике код автора, а не имя")
        header, rows = sheet(self.out(self.id) / "Реестр публикаций.xlsx")
        waiting = [r for r in rows if r[1] in namesakes]
        self.assertEqual([r[header.index("Состояние")] for r in waiting], [rules.PENDING] * 3)
        self.assertEqual([r[header.index("Кафедра")] for r in waiting], [None] * 3)

    def test_no_totals_or_sorting_by_person(self):
        personal = {"Автор", "Авторы", "Код автора", "Кого спросить", "ФИО"}
        for path in self.out(self.id).glob("*.xlsx"):
            for number in range(len(openpyxl.load_workbook(path).worksheets)):
                header, rows = sheet(path, number)
                totals = {"Работ", "Всего", "Итого", "Место", "Балл"}
                self.assertFalse(personal & set(header) and totals & set(header), path)
        header, rows = sheet(self.out(self.id) / "Реестр публикаций.xlsx")
        self.assertEqual([(-r[2], r[1].lower()) for r in rows], sorted((-r[2], r[1].lower()) for r in rows))
        header, rows = sheet(self.out(self.id) / "Ответы авторов.xlsx")
        codes = [r[header.index("Код автора")] for r in rows]
        self.assertNotIn(codes, (sorted(codes), sorted(codes, reverse=True)))
        everything = json.dumps(self.result, ensure_ascii=False).lower()
        for word in ("хирш", "рейтинг", "лучш"):
            self.assertNotIn(word, everything)

    def test_departments_spellings_registry(self):
        rows = {r[0]: r[1:] for r in table(self.result, "По кафедрам")}
        self.assertEqual(rows["Агрономия"], [18, 12, 6, 0, 0])       # работы 0–5, 20–25, 40–45
        self.assertEqual(rows["Педагогика"], [9, 4, 0, 0, 5])        # 18, 19, 38, 39 и пять из Scopus
        self.assertEqual(rows["Кафедры, где меньше 3 авторов"][0], "не показано")
        _, spelling = sheet(self.out(self.id) / "Реестр публикаций.xlsx", 4)
        self.assertEqual({r[0]: r[3] for r in spelling}, {
            "Example University": 40, "Университет «Пример»": 0, "«Үлгі» университеті": 0, "University of Example": 8,
            "Primer University": 5, "Example State University": 5})
        kinds = [r[0] for r in table(self.result, "Сверка с внутренним реестром")]
        self.assertEqual((kinds.count("есть в базе, нет в реестре"), kinds.count("есть в реестре, нет в выгрузках")),
                         (7, 3))
        memo = read_text(self.out(self.id) / "Памятка о названии вуза.docx")
        for part in ("Қазақша", "«Үлгі» университеті", "Русский", "Университет «Пример»", "English",
                     "Example University"):
            self.assertIn(part, memo)


class RulesTest(unittest.TestCase):
    def test_doi_forms(self):
        for text in ("10.1000/ABC.1", "https://doi.org/10.1000/abc.1", "doi:10.1000/Abc.1", "DOI: 10.1000/abc.1.",
                     "http://dx.doi.org/10.1000%2Fabc.1"):
            self.assertEqual(rules.clean_doi(text), "10.1000/abc.1", text)
        self.assertEqual(rules.clean_doi("10.1000/(sici)1-2(3)"), "10.1000/(sici)1-2(3)")
        self.assertEqual(rules.clean_doi("10.1000/(SICI)19:1<77::AID-X7>3.0"), "10.1000/(sici)19:1<77::aid-x7>3.0")
        self.assertEqual(rules.clean_doi("10.1000/abc\u200b"), "10.1000/abc")
        self.assertEqual((rules.clean_doi("нет"), rules.clean_doi("")), ("", ""))

    def test_similarity_threshold_is_inclusive(self):
        self.assertEqual(rules.likeness("abcdefghij", "abcdefghiz"), 90)            # 2·9 / (10 + 10)
        self.assertTrue(rules.alike("abcdefghij", "abcdefghiz", Fraction(90)))
        self.assertFalse(rules.alike("abcdefghij", "abcdefghiz", Fraction("90.1")))
        self.assertFalse(rules.same_title("Почвы степи, часть 1", "Почвы степи, часть 2", Fraction(90)))
        title = "Влияние {} удобрений на урожайность яровой пшеницы в условиях степной зоны"
        self.assertGreater(rules.likeness(title.format("калийных"), title.format("азотных")), 90)
        self.assertFalse(rules.same_title(title.format("калийных"), title.format("азотных"), Fraction(90)))
        self.assertTrue(rules.same_title(title.format("калийных"), title.format("калийныx"), Fraction(90)))

    def test_names_in_three_alphabets(self):
        people = [rules.Person("A1", "Жақсыбеков Сынақ Үлгіұлы"), rules.Person("A2", "Примеров Илья Олегович"),
                  rules.Person("A3", "Ермеков Юрий", latin=("Yury Yermekov",)), rules.Person("A4", "КИМ Алексей"),
                  rules.Person("A5", "Абаев Арман", latin=("A. Abayev",))]
        finder = rules.Finder(people, Fraction(85))
        for seen, code in {"Zhaksybekov, Synak": "A1", "S. Jaksybekov": "A1", "Жаксыбеков С.У.": "A1",
                           "Ilya Primerov": "A2", "Primerov I.O.": "A2", "PRIMEROV, ILYA": "A2", "Primerov IO": "A2",
                           "Ermekov Yu.": "A3", "Kim A.": "A4", "A. Abayev": "A5", "PRIMEROV IO": "A2"}.items():
            self.assertEqual([p.code for p in finder.find(seen)], [code], seen)
        for seen in ("Primerova I.", "Primerov P.", "Primerov", "Ilya Oleg", "Primerov Ilya Petrovich", ""):
            self.assertEqual(finder.find(seen), [], seen)

    def test_name_inside_other_name(self):
        names = [rules.OrgName("Example University")]
        self.assertTrue(rules.is_ours("Example University (Kazakhstan)", names))
        self.assertFalse(rules.is_ours("Example University Hospital", names))
        self.assertIsNone(rules.find_name("Counterexample University, Model City", names))

    def test_longer_name_is_another_university(self):
        name = rules.OrgName("Example University")
        other = [{"western", "example", "university"}]
        for text, expected in {"Western Example University, City": "Western Example University",
                               "Example University named after A. Sample": "Example University named after A. Sample",
                               "Example University of Science": "Example University of Science",
                               "А. Үлгі атындағы Example University": "А. Үлгі атындағы Example University",
                               "The Example University, Western Region": "", "Faculty of Law of Example University": "",
                               "Example University School of Medicine": ""}.items():
            self.assertEqual(rules.longer_name(text, name, [], other), expected, text)
        self.assertTrue(rules.longer_name("B. Sample Example University", name, ["Sample University"], []))
        self.assertFalse(rules.longer_name("Biology, Example University", name, ["Institute of Biology"], []))


class ScienceProfileTest(Case):
    def test_one_doi_in_three_forms_is_one_work(self):
        rows = "".join(f"Работа;Primerov I.;2023;{doi};{OURS};Example University;OpenAlex;;\n" for doi in (
            "https://doi.org/10.0000/Abc", "doi:10.0000/abc", "10.0000/ABC"))
        self.assertEqual(metrics(self.run_agent(self.files(rows)))[:3], ["1", "0", "1"])

    def test_repeats_without_doi(self):
        first = f"Почвы степной зоны;Primerov Ilya;2023;;{OURS};Example University;OpenAlex;;\n"
        cases = {"ПОЧВЫ степной зоны.;Примеров И.О.;2023": "1", "Почвы степной зоны;Obraztsova A.;2023": "2",
                 "Почвы степной зоны;Primerov Ilya;2022": "2", "Почва степной зоны;Primerov Ilya;2023": "1"}
        for second, works in cases.items():
            with self.subTest(second):
                files = self.files(first + second + f";;{OURS};Example University;Scopus;;\n")
                self.assertEqual(metrics(self.run_agent(files))[0], works)
        note = table(self.run_agent(files), "Строки, которые нужно уточнить")[-1]
        self.assertEqual((note[1], "но названия различаются" in note[2]), ("Почва степной зоны", True))
        # «почвы» и «почва»: совпали 17 букв из 18, это 94,4 %. Порог 95 % разделяет работы.
        self.assertEqual(metrics(self.run_agent(files, {"title_min": "95"}))[0], "2")

    def test_refused_work_is_not_offered_again(self):
        rows = "Чужая;Primerov I.;2023;10.0000/a;Other Institute;Other Institute;OpenAlex;;\n"
        run_id = self.run_id(self.files(rows))
        first = self.runner.result(run_id)
        self.assertEqual((metrics(first)[3], [d["kind"] for d in first["drafts"]].count("message")), ("1", 1))
        path = self.dir / "Ответы авторов.xlsx"
        shutil.copy(self.out(run_id) / path.name, path)
        book = openpyxl.load_workbook(path)                          # сотрудник вписал ответ в файл агента
        page = book.active
        head = next(r for r in page.iter_rows() if any(c.value == "Решение" for c in r))
        column = next(c.column for c in head if c.value == "Решение")
        page.cell(head[0].row + 1, column).value = "Не моя"
        book.save(path)
        run_id = self.run_id(self.files(rows) | {"decisions": [path]})
        second = self.runner.result(run_id)
        self.assertEqual((metrics(second)[3], states(second)), ("0", {rules.FOREIGN: 1}))
        self.assertNotIn("message", [d["kind"] for d in second["drafts"]])
        header, saved = sheet(self.out(run_id) / path.name)
        self.assertEqual([r[header.index("Решение")] for r in saved], ["не моя"], "ответ сохраняется в новом файле")

    def test_refused_work_gives_no_request(self):
        rows = f"Чужая;Primerov I.;2023;10.0000/a;{OURS};Other Institute;OpenAlex;;\n"
        self.assertEqual(metrics(self.run_agent(self.files(rows)))[1], "1")
        answer = "ID или DOI;Код автора;Решение;Дата\nhttps://doi.org/10.0000/A;A1;{};01.02.2026\n"
        self.assertEqual(states(self.run_agent(self.files(rows, decisions=answer.format("не моя")))), {rules.CHECK: 1})
        self.assertEqual(states(self.run_agent(self.files(rows, decisions=answer.format("моя")))), {rules.FIX: 1})

    def test_later_answer_wins(self):
        rows = "Статья;Primerov I.;2023;10.0000/a;Other Institute;Other Institute;OpenAlex;;\n"
        answers = "ID или DOI;Код автора;Решение;Дата\n10.0000/a;A1;моя;05.03.2026\n10.0000/a;A1;не моя;01.02.2026\n" \
                  "10.0000/a;A9;моя;\n10.0000/a;A2;может быть;\n"
        result = self.run_agent(self.files(rows, decisions=answers))
        self.assertEqual(states(result), {rules.PUBLISHER: 1})
        self.assertEqual([r[2][:12] for r in table(result, "Строки, которые нужно уточнить")],
                         ["решение не р", "код автора н"])

    def test_later_answer_wins_under_another_number(self):
        head = "ID;" + HEAD
        rows = "https://openalex.org/W0000000001;Статья;Primerov I.;2023;10.0000/a;Other;Other;OpenAlex;;\n"
        for first, second in (("10.0000/a", "W0000000001"), ("W0000000001", "10.0000/a")):
            answers = f"ID или DOI;Код автора;Решение;Дата\n{first};A1;моя;01.02.2026\n{second};A1;не моя;05.03.2026\n"
            files = self.files("", decisions=answers) | {"publications": [self.write("w.csv", head + rows)]}
            self.assertEqual(states(self.run_agent(files)), {rules.FOREIGN: 1}, first)

    def test_neighbour_university_gives_no_request(self):
        names = "Вариант;Язык\nModel City University named after A. Primer;англ\nModel City University;англ\n"
        rows = ("Сосед;Dummy A.;2023;10.0000/1;B. Sample Model City University, Model City;"
                "B. Sample Model City University;OpenAlex;;\n"
                "Сосед без базы;Dummy A.;2023;10.0000/2;B. Sample Model City University;;OpenAlex;;\n"
                "Другое имя;Dummy A.;2023;10.0000/3;Model City University named after B. Sample;Sample;OpenAlex;;\n"
                "Наша;Dummy A.;2023;10.0000/4;Faculty of Law, Model City University, Model City;"
                "B. Sample Model City University;OpenAlex;;\n"
                "Наша полностью;Dummy A.;2023;10.0000/5;Model City University named after A. Primer;"
                "Model City University;OpenAlex;;\n")
        result = self.run_agent(self.files(rows) | {"org_names": [self.write("имена.csv", names)]})
        self.assertEqual(states(result), {rules.CHECK: 3, rules.FIX: 1, rules.OK: 1})
        self.assertEqual([r[0] for r in table(result, "Заявки на исправление")], ["Наша"])

    def test_request_does_not_guess_organisation_of_the_author(self):
        """Строк и организаций поровну, но у первой строки организации нет: по номеру места вышла бы чужая."""
        row = f"Статья;Dummy A.|Primerov I.|Third C.;2023;10.0000/a;{{}}{OURS}|Lab;{{}};OpenAlex;;\n"
        result = self.run_agent(self.files(row.format("", "First Institute|Second Institute")))
        self.assertEqual(table(result, "Заявки на исправление")[0][4], "First Institute; Second Institute")
        self.assertIn("не привязаны к вузу", str(result["findings"]))
        result = self.run_agent(self.files(row.format("Lab|", "First Institute|Second Institute|Third Institute")))
        self.assertEqual(table(result, "Заявки на исправление")[0][4], "Second Institute")

    def test_several_organisations_of_one_author(self):
        rows = f"Статья;Primerov I.;2023;10.0000/a;{OURS};Other Institute; Example University;OpenAlex;;\n"
        rows = rows.replace("Other Institute; Example University", '"Other Institute; Example University"')
        self.assertEqual(states(self.run_agent(self.files(rows))), {rules.OK: 1})
        rows = (f"Статья;Primerov I.;2023;10.0000/a;{OURS};"
                '"[[""First Institute""], [""Second Institute""]]";OpenAlex;;\n')
        self.assertEqual(table(self.run_agent(self.files(rows)), "Заявки на исправление")[0][4],
                         "First Institute; Second Institute")

    def test_letter_hides_email_but_file_keeps_exact_string(self):
        text = f"{OURS}. Electronic address: author@mail.example"
        run_id = self.run_id(self.files(f"Статья;Dummy A.;2023;10.0000/a;{text};;OpenAlex;;\n"))
        drafts = json.dumps(self.runner.result(run_id)["drafts"], ensure_ascii=False)
        self.assertTrue("[e-mail]" in drafts and "@" not in drafts)
        self.assertEqual(sheet(self.out(run_id) / "Заявки на исправление.xlsx")[1][0][3], text)

    def test_registry_with_another_year(self):
        rows = f"Почвы степи;Primerov I.;2022;10.0000/a;{OURS};Example University;OpenAlex;;\n" \
               "Без строки;Dummy A.;2022;10.0000/b;;Example University;OpenAlex;;\n"
        result = self.run_agent(self.files(rows, registry="Название;Год;DOI\nПочвы степи;2023;-\n"))
        self.assertEqual([r[:2] for r in table(result, "Сверка с внутренним реестром")],
                         [["есть в базе, нет в реестре", "Без строки"]])
        self.assertIn("год в реестре — 2023, в базе — 2022", table(result, "Строки, которые нужно уточнить")[0][2])

    def test_unchecked_is_not_called_good(self):
        rows = f"Статья;Dummy A.;2023;10.0000/a;{OURS};Scopus\n"
        files = self.files("", people="") | {"publications": [
            self.write("s.csv", "Название;Авторы;Год;DOI;Аффилиация;Источник\n" + rows)]}
        result = self.run_agent(files)
        self.assertIn("не проверена", result["summary"])
        self.assertEqual([(m["note"], m["tone"]) for m in result["metrics"][1:]],
                         [("не проверялось", "neutral")] * 2 + [("список авторов не загружен", "neutral")])

    def test_all_works_are_older_than_start_year(self):
        result = self.run_agent(self.files(f"Статья;Dummy A.;1999;10.0000/a;{OURS};;OpenAlex;;\n"))
        self.assertEqual(result["summary"],
                         "Работ без повторов — 0. Все записи в выгрузках раньше выбранного года начала.")
        self.assertIn("Записей раньше выбранного года: 1", str(result["notes"]))

    def test_all_repeated_titles_are_counted(self):
        rows = "".join(f"Тема {t};{a};2023;;{OURS};;OpenAlex;;\n" for t in "абвг" for a in ("Dummy A.", "Sample B."))
        run_id = self.run_id(self.files(rows))
        found = self.runner.result(run_id)["findings"][-1]
        self.assertEqual((found["title"], found["evidence"][-7:]),
                         ("Одинаковые названия у разных записей: 4", "и ещё 1"))
        _, saved = sheet(self.out(run_id) / "Реестр публикаций.xlsx")
        self.assertEqual(len({r[0] for r in saved}), 8, "у работ разных авторов номера разные")

    def test_no_request_when_article_does_not_name_university(self):
        rows = (f"Один;Ilya Primerov;2023;10.0000/a;Other Institute;Third Institute;OpenAlex;{ORCID};\n"
                f"Два;Ilya Primerov;2019;10.0000/b;Other Institute;Third Institute;OpenAlex;{ORCID};\n"
                f"Три;Ilya Primerov;2023;10.0000/c;;Third Institute;OpenAlex;{ORCID};\n")
        result = self.run_agent(self.files(rows))
        self.assertEqual(states(result), {rules.PUBLISHER: 1, rules.UNKNOWN: 1, rules.FOREIGN: 1})
        self.assertNotIn("raw affiliation strings", str(result["notes"]), "строки в выгрузке есть, пуста одна ячейка")
        self.assertEqual((metrics(result)[1], table(result, "Заявки на исправление")), ("0", []))
        self.assertFalse([name for name in result["files"] if "Заявки" in name])
        self.assertIn("издатель", str(result["findings"]))

    def test_second_run_marks_old_requests(self):
        row = "{0};Primerov Ilya;2023;10.0000/{0};" + OURS + ";;OpenAlex;" + ORCID + ";\n"
        first = self.run_agent(self.files(row.format("a")))
        self.assertEqual(first["metrics"][1]["note"], "новых заявок 1")
        state = self.runner.state_dir("science_profile") / "заявки.json"
        self.assertNotIn("10.0000", state.read_text(encoding="utf-8"))
        state.write_text(state.read_text(encoding="utf-8").replace(first_day(state), "2026-01-15"), encoding="utf-8")
        second = self.run_agent(self.files(row.format("a") + row.format("b")))
        self.assertEqual([(r[0], r[6]) for r in table(second, "Заявки на исправление")],
                         [("a", "готовилась 15.01.2026"), ("b", "новая")])
        self.assertEqual(second["drafts"][0]["body"].count("doi.org"), 1, "в черновике только новая заявка")
        state.write_text("сбой", encoding="utf-8")
        self.assertEqual(self.run_agent(self.files(row.format("a")))["metrics"][1]["note"], "новых заявок 1")

    def test_works_with_two_files_and_says_what_is_missing(self):
        rows = f"Статья;Ilya Primerov;2023;10.0000/a;{OURS};Third Institute;OpenAlex;;\n"
        result = self.run_agent(self.files(rows, people=""))
        self.assertEqual(metrics(result), ["1", "1", "0", "0"])
        self.assertEqual(result["findings"][0]["title"], "Ни одна работа не привязана к вузу")
        notes = " ".join(result["notes"])
        for part in ("Список авторов не загружен", "реестр не загружен"):
            self.assertIn(part, notes)
        self.assertEqual(table(result, "По кафедрам"), [])
        files = self.files("Статья;Ilya Primerov;2023;;Third Institute;Third Institute;OpenAlex;;\n", people="")
        self.assertEqual(states(self.run_agent(files)), {rules.UNKNOWN: 1}, "без списка авторов «чужая» сказать нельзя")
        files = self.files("Статья;Ilya Primerov;2023;;;Example University;OpenAlex;;\n", people="")
        self.assertIn("raw affiliation strings", str(self.run_agent(files)["notes"]))

    def test_many_works_and_questions_stay_readable(self):
        rows = "".join(f"Тема {i};Primerov I.;2023;10.0000/{i};{OURS};Third Institute;OpenAlex;;\n" for i in range(30))
        run_id = self.run_id(self.files(rows))
        result = self.runner.result(run_id)
        self.assertEqual((metrics(result)[1], metrics(result)[3]), ("30", "30"))
        self.assertEqual((len(table(result, "Заявки на исправление")), len(result["findings"])), (20, 6))
        body = result["drafts"][0]["body"]
        self.assertEqual((body.count("https://"), "and 5 more works" in body), (25, True))
        self.assertEqual(len(sheet(self.out(run_id) / "Заявки на исправление.xlsx")[1]), 30)

    def test_university_changes_norms(self):
        folder = self.runner.data_dir / "norms"
        folder.mkdir()
        (folder / "science_profile.csv").write_text(
            "Ключ;Правило;Значение;Источник\nmin_authors;Авторов на кафедре;2;Положение вуза\n"
            "request_openalex;Куда писать;через библиотеку;Положение вуза\n", encoding="utf-8")
        result = self.run_agent(demo.files(self.dir))
        self.assertEqual({r[0]: r[1] for r in table(result, "По кафедрам")}["Экономика"], 2)
        self.assertIn("через библиотеку", result["drafts"][0]["body"])

    def test_similar_spelling_goes_to_check(self):
        rows = f"Статья;Ilya Primerov;2023;10.0000/a;Exampel University, Model City;;OpenAlex;{ORCID};\n"
        result = self.run_agent(self.files(rows))
        self.assertEqual(states(result), {rules.CHECK: 1})
        self.assertIn("«Exampel University» похоже", result["findings"][0]["evidence"])

    def ask(self, answer) -> tuple[dict, str]:
        rows = f"Статья;Ilya Primerov;2023;10.0000/a;Primerov Ilya, Ex. Univ., Model City;;OpenAlex;{ORCID};\n"
        with mock.patch.dict(os.environ, {"KUAM_AI": "local", "KUAM_AI_MODEL": "test"}), \
                mock.patch.object(AI, "_local", return_value=json.dumps(answer)) as call:
            result = self.run_agent(self.files(rows))
        return result, call.call_args.args[1]

    def test_ai_only_suggests(self):
        result, sent = self.ask({"matches": [{"id": 1, "quote": "Ex. Univ."}]})
        self.assertEqual((states(result), metrics(result)[1]), ({rules.CHECK: 1}, "0"))
        self.assertIn("ИИ предположил, что «Ex. Univ.»", result["findings"][0]["evidence"])
        self.assertIn("Ex. Univ.", sent)
        self.assertNotIn("Primerov", sent)

    def test_ai_answer_against_data_is_refused(self):
        for item in ({"id": 1, "quote": "Example University"}, {"id": 7, "quote": "Ex. Univ."},
                     {"id": 1, "quote": ""}, "?"):
            with self.subTest(item):
                self.assertEqual(states(self.ask({"matches": [item]})[0]), {rules.PUBLISHER: 1})
        self.assertEqual(states(self.ask({"matches": None})[0]), {rules.PUBLISHER: 1})


def first_day(path: Path) -> str:
    return next(iter(json.loads(path.read_text(encoding="utf-8")).values()))


class ExportsTest(Case):
    """Настоящие названия колонок: OpenAlex, Scopus, Crossref, Web of Science."""

    def read(self, name: str, text: str) -> rules.Record:
        problems = []
        records = exports.read_publications([self.write(name, text)], problems)
        self.assertEqual((len(records), problems), (1, []))
        return records[0]

    def test_openalex_site(self):
        r = self.read("works.csv", '"id","display_name","authorships.author.display_name","authorships.author.orcid",'
                      '"authorships.raw_affiliation_strings","authorships.institutions.display_name","doi",'
                      '"primary_location.source.display_name","primary_location.source.issn_l","publication_year",'
                      '"type"\n'
                      '"https://openalex.org/W0000000001","On <i>Example</i>","Alex Dummy|Ilya Primerov",'
                      f'"|https://orcid.org/{ORCID}","Lab; Other Institute|Example University","Other Institute|",'
                      '"https://doi.org/10.0000/X","Journal","0000-0001","2023","article"\n')
        self.assertEqual((r.base, r.title, r.doi, r.journal, r.year),
                         ("OpenAlex", "On Example", "10.0000/x", "Journal", 2023))
        self.assertEqual(r.names, [("Alex Dummy", ""), ("Ilya Primerov", ORCID)])
        self.assertEqual((r.raw, r.orgs), (["Lab; Other Institute", "Example University"], ["Other Institute", ""]))
        self.assertEqual(r.link, "https://openalex.org/W0000000001")

    def test_openalex_readable_and_old_headers(self):
        r = self.read("a.csv", "Work ID,Title,Author,Source,Year,ORCID,Institution,DOI\nW0000000001,Работа,"
                      "Ilya Primerov|Alex Dummy,Journal,2023,,Example University|,\n")
        self.assertEqual((r.base, r.journal, r.orgs, r.raw), ("OpenAlex", "Journal", ["Example University", ""], []))
        r = self.read("b.csv", 'id,title,authorships.author.display_name,authorships.affiliations,publication_year\n'
                      "https://openalex.org/W0000000001,Работа,Ilya Primerov,"
                      "\"{'raw_affiliation_string': 'Lab, Example University', 'institution_ids': []}\",2023\n")
        self.assertEqual((r.raw, r.orgs), (["Lab, Example University"], None))
        r = self.read("c.csv", "id,title,authorships.author.display_name,authorships.raw_affiliation_strings,"
                      "publication_year\nhttps://openalex.org/W0000000001,Работа,Ilya Primerov,"
                      "Lab; Example University,2023\n")
        self.assertEqual(r.raw, ["Lab; Example University"], "для формы OpenAlex строка нужна дословно")

    def test_scopus(self):
        r = self.read("scopus.csv", 'Authors,Author full names,Author(s) ID,Title,Year,Source title,DOI,Link,'
                      'Affiliations,Authors with affiliations,ISSN,Document Type,Source,EID\n"Primerov I.; Dummy A.",'
                      '"Primerov, Ilya (10000000001); Dummy, Alex (10000000002)",1; 2,Работа,2023,Journal,10.0000/x,'
                      'https://scopus.example/1,"Lab, Example University; Other Institute","Primerov I., Lab",00000001,'
                      "Article,Scopus,2-s2.0-1\n")
        self.assertEqual((r.base, r.journal, r.orgs, r.kind), ("Scopus", "Journal", None, "Article"))
        self.assertEqual([n for n, _ in r.names], ["Primerov, Ilya", "Dummy, Alex"])
        self.assertEqual(r.raw, ["Lab, Example University", "Other Institute"])

    def test_crossref(self):
        author = json.dumps([{"given": "Ilya", "family": "Primerov", "ORCID": f"https://orcid.org/{ORCID}",
                              "affiliation": [{"name": "Example University; Lab"}]}, {"name": "Группа"}])
        author = author.replace('"', '""')
        r = self.read("crossref.csv", "DOI,title,author,container-title,ISSN,issued.date-parts,type,URL,source\n"
                      f"10.0000/X,\"['Работа']\",\"{author}\",\"['Journal']\",\"['0000-0001']\","
                      "\"[[2023, 3, 1]]\",journal-article,"
                      "https://doi.org/10.0000/x,Crossref\n")
        self.assertEqual((r.base, r.title, r.year, r.journal, r.issn),
                         ("Crossref", "Работа", 2023, "Journal", "0000-0001"))
        self.assertEqual((r.names, r.raw), ([("Primerov Ilya", ORCID), ("Группа", "")], ["Example University; Lab"]))

    def test_web_of_science(self):
        r = self.read("wos.csv", "Authors\tAuthor Full Names\tArticle Title\tSource Title\tDocument Type\tAddresses\t"
                      "Affiliations\tORCIDs\tISSN\tPublication Year\tDOI\tDOI Link\tUT (Unique WOS ID)\nPrimerov, I\t"
                      "Primerov, Ilya; Dummy, Alex\tРабота\tJournal\tArticle\t"
                      "[Primerov, Ilya; Dummy, Alex] Example Univ, "
                      f"Model City; [Dummy, Alex] Other Inst\tOther Institute\tPrimerov, Ilya/{ORCID}\t"
                      "0000-0001\t2023\t"
                      "10.0000/x\thttp://dx.doi.org/10.0000/x\tWOS:000000000000001\n")
        self.assertEqual((r.base, r.raw), ("Web of Science", ["Example Univ, Model City", "Other Inst"]))
        self.assertEqual((r.orgs, r.orcids), (["Other Institute"], {ORCID}))


class BadFilesTest(Case):
    GOOD = f"Статья;Primerov I.;2023;10.0000/a;{OURS};Example University;OpenAlex;;\n"

    def test_unusable_files_are_explained(self):
        for text, message in (("", "пустой"), ("Название;Цена\nСтол;1\n", "не найдены колонки"), (HEAD, "нет строк")):
            with self.subTest(message):
                files = self.files("") | {"publications": [self.write("плохой.csv", text)]}
                self.assertIn(message, self.error(files))
        files = self.files(self.GOOD) | {"org_names": [self.write("пусто.csv", "Вариант;Язык\nИтого;2\n«»;рус\n")]}
        self.assertIn("нет ни одного написания вуза", self.error(files))
        with self.assertRaises(InputError):
            self.run_id({"publications": [self.write("а.csv", HEAD)]})

    def test_strange_values_do_not_stop_the_run(self):
        author = '"[{""given"": 5}, {""name"": null}, 7]"'
        rows = f"Статья;{author};2023;;{OURS};;Crossref;;\nДругая;Ъ;2023;;'[';|;OpenAlex;;\n"
        people = PEOPLE + "A3;Ъ;;Ь; ;;;\n"
        self.assertEqual(metrics(self.run_agent(self.files(rows, people)))[0], "2")

    def test_nothing_left_after_start_year(self):
        result = self.run_agent(self.files(self.GOOD), {"start_year": "2024"})
        self.assertEqual((metrics(result), result["findings"]), (["0", "0", "0", "0"], []))
        self.assertIn("Записей раньше выбранного года: 1", " ".join(result["notes"]))

    def test_doubtful_rows_are_shown(self):
        rows = self.GOOD + (f";Primerov I.;2023;;{OURS};;OpenAlex;;\n"
                            f"Без года;Dummy A.;н/д;неверный;{OURS};;OpenAlex;;\n"
                            "Итого;;2;;;;;;\n")
        result = self.run_agent(self.files(rows))
        self.assertEqual(metrics(result)[0], "2")
        found = {(r[0], r[2].split(",")[0]) for r in table(result, "Строки, которые нужно уточнить")}
        self.assertEqual(found, {
            ("выгрузка.csv, строка 3", "нет значения «Название»"), ("выгрузка.csv, строка 4", "DOI не распознан"),
            ("выгрузка.csv, строка 4", "год не распознан"), ("выгрузка.csv, строка 5", "строка-итог")})

    def test_people_and_names_with_mistakes(self):
        people = PEOPLE + (f"A1;Повтор Кода;;;;;;\nA3;;;;;;;\nA4;Образцова Анна;;;;12-34;2021;н/в\n"
                           f"A5;Двойников Лев;;;;{ORCID};;\nИтого;5;;;;;;\n")
        problems = []
        found = exports.read_people(self.write("авторы.csv", people), problems)
        self.assertEqual([(p.code, p.orcid) for p in found], [("A1", ""), ("A2", ""), ("A4", ""), ("A5", "")])
        self.assertEqual((found[0].since, found[0].until, found[2].since, found[2].until), (2020, 2024, 2021, None))
        # Код A1, нет ФИО, ORCID неверный, ORCID чужой, итог и две пустые кафедры: у A4 и A5.
        self.assertEqual(len(problems), 7)
        names, problems = NAMES + "Second University;англ;да;да\nЕщё одно;эльф;;\nExample University;англ;;\n", []
        found = exports.read_org_names(self.write("названия.csv", names), problems)
        self.assertEqual([(n.text, n.official) for n in found[3:]], [("Second University", False), ("Ещё одно", False)])
        self.assertEqual(len(problems), 2)

    def test_encoding_extra_columns_and_early_years(self):
        text = "Отчёт;;;;\n" + "Лишняя;Название;Авторы;Год;Аффилиация;Организация в базе\n" \
            f"1;Статья;Примеров И.О.;01.03.2023;{OURS};Example University\n2;Старая;Примеров И.О.;1998;{OURS};\n"
        files = self.files("") | {"publications": [self.write("cp.csv", text, "cp1251")]}
        result = self.run_agent(files, {"start_year": "2010"})
        self.assertEqual((metrics(result)[0], table(result, "По годам")[0][0]), ("1", "2023"))
        self.assertIn("Записей раньше выбранного года: 1", " ".join(result["notes"]))
        self.assertEqual(metrics(self.run_agent(files, {"start_year": "1998"}))[0], "2", "год начала входит в период")

    def test_report_form_with_numbers_and_totals(self):
        path = self.book("отчёт.xlsx", [
            ["Список публикаций за 2023 год"], [], ["№ п/п", "Наименование публикации", "Ф.И.О. авторов", "Год издания",
                                                    "Аффилиация", "Организация в базе", "DOI"],
            [1, 2, 3, 4, 5, 6, 7],
            [1, "Почвы степи", "Примеров И.О.", "2023 г.", OURS, "Example University", "10.0000/a"],
            [], [2, "Озёра степи", "Образцова А.И.", 2023.0, OURS, "Example University", "нет"],
            ["Барлығы:", 2], ["Итого работ", "2 шт."]])
        result = self.run_agent(self.files("") | {"publications": [path]})
        self.assertEqual(metrics(result)[:3], ["2", "0", "2"])
        self.assertEqual([(r[0][-1], r[2]) for r in table(result, "Строки, которые нужно уточнить")], [
            ("4", "строка с номерами колонок, пропущена"), ("8", "строка-итог, пропущена"),
            ("9", "строка-итог, пропущена")])

    def test_article_about_total_synthesis_is_not_a_total(self):
        title = "Total synthesis of a sample alkaloid"
        rows = f"{title};Dummy A.;2023;10.0000/a;{OURS};Example University;OpenAlex;;\n"
        result = self.run_agent(self.files(rows, registry=f"Название;Год\n{title};2023\nИтого: 1;\nВсего работ;1\n"))
        self.assertEqual(table(result, "Сверка с внутренним реестром"), [])
        self.assertEqual([r[2] for r in table(result, "Строки, которые нужно уточнить")],
                         ["строка-итог, пропущена"] * 2)

    def test_kazakh_headers(self):
        files = {
            "publications": [self.book("каз.xlsx", [
                ["Р/с", "Мақала атауы", "Авторлар", "Жылы", "Аффилиациясы", "DOI"],
                [1, "Дала", "Жақсыбеков С.Ү.", 2023, "«Үлгі» университеті", "жоқ"]])],
            "org_names": [self.book("атау.xlsx", [["Атауы", "Тілі", "Қолданыста", "Ресми"],
                                                  ["«Үлгі» университеті", "қазақша", "иә", "иә"]])],
            "authors": [self.book("авт.xlsx", [["Коды", "Аты-жөні", "Кафедрасы"],
                                               ["A2", "Жақсыбеков Сынақ Үлгіұлы", "Х"]])]}
        result = self.run_agent(files)
        self.assertEqual((metrics(result)[0], metrics(result)[3]), ("1", "1"))
        self.assertEqual(table(result, "Строки, которые нужно уточнить"), [])

    def test_empty_organisation_column_in_xlsx(self):
        head = ["Название", "Авторы", "Год", "DOI", "Аффилиация", "Организация в базе", "Источник"]
        path = self.book("пусто.xlsx", [head, ["Статья", "Dummy A.", 2023, "10.0000/a", OURS, None, "OpenAlex"]])
        self.assertEqual(states(self.run_agent(self.files("") | {"publications": [path]})), {rules.FIX: 1})

    def test_several_authors_in_one_cell(self):
        for text in ("Dummy A.\nПримеров И.О.", "Примеров И.О. и др.", "Dummy A., Sample B. и Примеров И.О.",
                     "Primerov I. et al.", "Dummy, Alex and Primerov, Ilya", "Dummy A. & Primerov I."):
            with self.subTest(text):
                path = self.book("авторы статьи.xlsx", [["Название", "Авторы", "Год"], ["Статья", text, 2023]])
                self.assertEqual(metrics(self.run_agent(self.files("") | {"publications": [path]}))[3], "1")
        self.assertEqual(exports.split_names("Van der Sample, Anna Maria; Dummy, Alex", "Scopus"),
                         ["Van der Sample, Anna Maria", "Dummy, Alex"])

    def test_one_person_in_two_departments(self):
        people = PEOPLE + f"A9;Примеров Илья Олегович;;;Экономика;{ORCID};;\n"
        problems = []
        found = exports.read_people(self.write("авторы.csv", people), problems)
        self.assertEqual([(p.code, p.orcid) for p in found], [("A1", ORCID), ("A2", "")])
        self.assertIn("тот же автор", problems[0].what)

    def test_dates_as_excel_numbers(self):
        """45170 — 01.09.2023, 46100 — 19.03.2026, 45900 — 31.08.2025."""
        people = f"Код автора;ФИО на русском;ORCID;Работает с\nA1;Примеров Илья;{ORCID};45170\nA2;Образцова Анна;;\n"
        rows = f"Старая;Primerov Ilya;2022;10.0000/a;Other;Other;OpenAlex;{ORCID};\n" \
               "Чужая;Образцова А.;2023;10.0000/b;Other;Other;OpenAlex;;\n"
        answers = [["ID или DOI", "Код автора", "Решение", "Дата"], ["10.0000/b", "A2", "Жоқ", 46100],
                   ["10.0000/b", "A2", "моё", 45900]]
        files = self.files(rows, people=people) | {"decisions": [self.book("ответы.xlsx", answers)]}
        run_id = self.run_id(files)
        self.assertEqual(states(self.runner.result(run_id)), {rules.FOREIGN: 2})
        _, saved = sheet(self.out(run_id) / "Ответы авторов.xlsx")
        self.assertEqual([(r[6], f"{r[7]:%d.%m.%Y}") for r in saved], [("моя", "31.08.2025"), ("не моя", "19.03.2026")])

    def test_title_is_empty_but_doi_is_known(self):
        result = self.run_agent(self.files(f";Dummy A.;2023;10.0000/a;{OURS};;OpenAlex;;\n"))
        self.assertEqual(metrics(result)[:2], ["1", "1"])
        self.assertEqual(table(result, "Строки, которые нужно уточнить")[0][2], "нет названия, работа оставлена по DOI")

    def test_lost_kazakh_letters_are_reported(self):
        text = "Код автора;ФИО на русском\nA2;Жақсыбеков Сынақ\n".encode("cp1251", "replace").decode("cp1251")
        result = self.run_agent(self.files(self.GOOD, people=text))
        self.assertIn("вместо буквы стоит «?»", table(result, "Строки, которые нужно уточнить")[0][2])

    def test_same_file_twice(self):
        files = self.files(self.GOOD.replace("Example University;O", "Third Institute;O"))
        files["publications"].append(Path(shutil.copy(files["publications"][0], self.dir / "копия.csv")))
        result = self.run_agent(files)
        self.assertEqual((metrics(result)[:2], len(table(result, "Заявки на исправление"))), (["1", "1"], 1))


if __name__ == "__main__":
    unittest.main()
