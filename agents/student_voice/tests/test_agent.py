"""Тесты «Голоса студента»: темы, защита ответов, сравнение с прошлым опросом, меры, ИИ."""

import datetime as dt
import itertools
import json
import random
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

import openpyxl

from agents.student_voice import demo, rules, survey
from agents.student_voice.agent import AGENT
from kuam_core.ai import AI
from kuam_core.contract import Context, InputError
from kuam_core.docs import read_text
from kuam_core.norms import Norms
from kuam_core.runner import check_params, temp_runner

HERE = Path(survey.__file__).parent
SUMMARY = ("Анкет: 400. Найдено тем: 7, чаще всего пишут о теме «Расписание» (65\u00a0студентов). Решения пока нет "
           "по темам: «Общежитие», «Обратная связь по заданиям», «Спортзал».")
NORMS_HEAD = "Ключ;Правило;Значение;Источник\n"
THEMES = survey.read_themes(None)
GUARD = survey.read_guard(None, THEMES, ["Выдумкин", "Небылова"])


def write(name: str, text: str, encoding: str = "utf-8") -> Path:
    path = Path(tempfile.mkdtemp()) / name
    path.write_bytes(text.encode(encoding))
    return path


def run(files: dict, norms: str = "", ai: AI | None = None, **params):
    """Запуск агента на файлах. norms — строки, которыми вуз заменил значения из репозитория."""
    out = Path(tempfile.mkdtemp())
    override = write("student_voice.csv", NORMS_HEAD + norms).parent if norms else None
    ctx = Context(out, demo.TODAY, ai or AI(mode="off"), norms=Norms.load(HERE, override))
    result = AGENT.run({k: v if isinstance(v, list) else [v] for k, v in files.items()},
                       check_params(AGENT.manifest.params, params), ctx)
    result.check()
    return result


def table(result, title: str) -> list[list]:
    return next(t.rows for t in result.tables if t.title == title)


def everything(result) -> str:
    """Весь текст результата: экран и содержимое всех файлов."""
    texts = [json.dumps(result.to_dict(), ensure_ascii=False, default=str)]
    for path in result.files:
        if path.suffix == ".docx":
            texts.append(read_text(path))
        else:
            texts += [str(c) for sheet in openpyxl.load_workbook(path) for row in sheet.iter_rows(values_only=True)
                      for c in row if c is not None]
    return "\n".join(texts)


def book(rows: list[list], merged: tuple = ()) -> Path:
    path, workbook = Path(tempfile.mkdtemp()) / "анкеты.xlsx", openpyxl.Workbook()
    for row in rows:
        workbook.active.append(row)
    for cells in merged:
        workbook.active.merge_cells(cells)
    workbook.save(path)
    return path


def kinds(result) -> dict[str, str]:
    """Колонка → как агент её понял."""
    return {row[1]: row[2] for row in table(result, "Как агент понял анкету")}


def signs(text: str) -> tuple:
    return rules.signals(text, rules.clean(text, GUARD).reasons, GUARD)


def form(rows: list[str], header: str = "Отметка времени;Факультет;Оценка [Питание];Что улучшить?") -> Path:
    return write("анкеты.csv", "\n".join([header, *rows]))


def answers(texts: list[str], faculty: str = "Экономики", score: int = 4, day: int = 1) -> list[str]:
    return [f"{day:02d}.10.2026 10:{n // 60:02d}:{n % 60:02d};{faculty};{score};{t}" for n, t in enumerate(texts)]


class DemoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = demo.files(Path(tempfile.mkdtemp()))
        cls.result = run(cls.files)

    def test_runs_in_panel(self):
        runner = temp_runner({"student_voice": AGENT})
        self.addCleanup(runner.close)
        result = runner.result(runner.demo("student_voice", "тест"))
        self.assertEqual([m["value"] for m in result["metrics"]], ["400", "3", "9 %", "2"])
        self.assertEqual(result["files"], [
            "Отчёт по темам.docx", "Темы, динамика и меры.xlsx", "Проект страницы для сайта.docx",
            "Закрытый список — только уполномоченному.xlsx"])
        self.assertEqual(result["summary"], SUMMARY)

    def test_texts_fit_the_slide(self):
        self.assertLessEqual(len(self.result.summary), 260)
        self.assertLessEqual(max(len(m.label) for m in self.result.metrics), 28)
        self.assertLessEqual(max(len(b.label) for c in self.result.charts for b in c.bars), 45)

    def test_seven_themes_match_reference(self):
        """Эталон посчитан по списку ANSWERS: русские + казахские + ответы о двух темах + особые ответы."""
        found = {row[0]: row[1] for row in table(self.result, "Темы и меры")}
        self.assertEqual(found, {
            "Расписание": 30 + 34 + 1, "Общежитие": 21 + 27 + 10 + 1, "Интернет и Wi-Fi": 22 + 26 + 10,
            "Столовая": 26 + 28, "Обратная связь по заданиям": 22 + 20, "Библиотека": 13 + 16 + 1,
            "Спортзал": 11 + 12, "Нет замечаний": 12 + 14})

    def test_recognised_and_not_add_up_for_each_language(self):
        rows = table(self.result, "Сколько ответов распознано")
        self.assertEqual([r[:4] for r in rows], [["казахский", 209, 183, 26], ["русский", 174, 164, 10],
                                                 ["всего", 383, 347, 36]])
        self.assertEqual([str(r[4]) for r in rows], ["12.4", "5.7", "9.4"])       # 26/209, 10/174, 36/383

    def test_dynamics(self):
        rows = {r[0]: r for r in table(self.result, "Темы и меры")}
        self.assertEqual([str(v) for v in rows["Общежитие"][2:5]], ["15.4", "10.0", "5.4"])   # 59/383, 36/361
        self.assertIn("пишут чаще", next(f.title for f in self.result.findings if "Общежитие" in f.title))
        scores = {r[0]: r for r in table(self.result, "Оценки по шкале 1–5")}
        self.assertEqual([str(v) for v in scores["Питание в столовой"][1:]], ["400", "3.15", "380", "3.45", "-0.30"])
        self.assertEqual(scores["Спортивный зал"][3:], ["—", "—", "не сравнивается"])
        self.assertEqual([f.title for f in self.result.findings if "снизилась" in f.title],
                         ["Средняя оценка снизилась: «Питание в столовой»"])

    def test_group_of_four_is_hidden_and_of_five_is_shown(self):
        sizes = {r[1]: r[2:] for r in table(self.result, "Оценки по группам")}
        self.assertEqual(set(sizes["Подготовительное отделение"]), {"скрыто"})
        self.assertEqual(set(sizes["Факультет искусств"]), {"скрыто"}, "иначе 400 минус остальные даёт 4")
        self.assertEqual(sizes["5"][0], 5)
        self.assertNotIn("скрыто", sizes["5"])

    def test_no_hidden_cell_can_be_subtracted_in_workbook(self):
        totals = {r[0]: r[1] for r in table(self.result, "Темы и меры")}
        sheet = openpyxl.load_workbook(self.result.files[1])["Темы по группам"]
        cells: dict[tuple, list] = {}
        for cut, _, theme, value in sheet.iter_rows(min_row=6, values_only=True):
            cells.setdefault((cut, theme), []).append(value)
        self.assertEqual(len(cells), 3 * 8)
        for (cut, theme), values in cells.items():
            hidden = values.count("скрыто")
            if hidden:
                together = totals[theme] - sum(v for v in values if v != "скрыто")
                self.assertGreaterEqual(hidden, 2, (cut, theme))
                self.assertGreaterEqual(together, 5, (cut, theme))
            self.assertFalse([v for v in values if v != "скрыто" and 0 < v < 5], (cut, theme))

    def test_no_names_anywhere(self):
        text = everything(self.result).lower()
        for secret in ("выдумкин", "небылов", "сочинялов", "s0404", "@student.example"):
            self.assertNotIn(secret, text)

    def test_closed_answers_only_in_closed_file(self):
        closed = self.result.files.pop()
        self.assertEqual(self.result.restricted, [closed])
        try:
            self.assertNotIn("отбирают деньги", everything(self.result))
            self.assertNotIn("оскорбляет", everything(self.result))
        finally:
            self.result.files.append(closed)
        rows = [r for r in openpyxl.load_workbook(closed).active.iter_rows(min_row=6, values_only=True)]
        self.assertEqual(sorted(r[1] for r in rows), ["жалоба на сотрудника", "угроза безопасности"])
        self.assertEqual({r[2] for r in rows}, {"10.2026"}, "время сокращено до месяца")
        self.assertIn("Преподаватель [скрыто] кричит", str(rows))

    def test_page_has_only_allowed_measures(self):
        pages = [d for d in self.result.drafts if d.kind == "document"]
        self.assertEqual([p.body.count("\nМы ") for p in pages], [3, 0])
        self.assertEqual(pages[1].body.count("\nБіз "), 3)
        for page in pages:
            self.assertNotIn("поставщик", page.body)            # публиковать: нет
            self.assertNotIn("Столовая", page.body)
            self.assertNotIn("Общежитие", page.body)            # решения нет
        self.assertIn("назвали 65\u00a0студентов.\nМы сделали: расписание публикуется", pages[0].body)
        self.assertIn("Срок: 01.02.2027", pages[0].body)
        self.assertEqual([d.addressee for d in self.result.drafts if "Предложить" in d.title],
                         ["Дирекция общежитий", "Учебно-методический отдел", "Спортивный клуб"])


class ProtectionTest(unittest.TestCase):
    def test_border(self):
        self.assertEqual(rules.protect({"А": 4, "Б": 20, "В": 30}, 5), {"А", "Б"})
        self.assertEqual(rules.protect({"А": 5, "Б": 20, "В": 30}, 5), frozenset())
        self.assertEqual(rules.protect({"А": 1, "Б": 2, "В": 9, "Г": 30}, 5), {"А", "Б", "В"}, "1 + 2 меньше порога")
        self.assertEqual(rules.protect({"А": 4, "Б": 300}, 5), {"А", "Б"})

    def test_hidden_value_is_never_unique(self):
        """Перебор: по итогу и видимым группам у каждой скрытой остаётся больше одного возможного значения."""
        rng = random.Random(7)
        for _ in range(300):
            counts = {name: rng.choice([0, 1, 2, 3, 4, 5, 6, 9]) for name in "АБВГ"[:rng.randint(2, 4)]}
            if sum(counts.values()) < 5:
                continue
            hidden = sorted(rules.protect(counts, 5))
            together = sum(counts[g] for g in hidden)
            options = [v for v in itertools.product(range(together + 1), repeat=len(hidden)) if sum(v) == together]
            for i, name in enumerate(hidden):
                self.assertGreater(len({v[i] for v in options}), 1, (counts, name))

    def test_threshold_comes_from_norms_and_never_below_five(self):
        rows = answers(["столовая"] * 5, "Права") + answers(["столовая"] * 8, "Экономики", day=2) \
            + answers(["столовая"] * 9, "Истории", day=3)
        sizes = lambda result: {r[1]: r[2] for r in table(result, "Оценки по группам")}
        path = form(rows)
        self.assertEqual(sizes(run({"survey": path})), {"Истории": 9, "Права": 5, "Экономики": 8})
        raised = {"Истории": 9, "Права": "скрыто", "Экономики": "скрыто"}
        self.assertEqual(sizes(run({"survey": path}, "min_group;Порог;6;Приказ\n")), raised)
        self.assertEqual(sizes(run({"survey": path}, min_group="6")), raised)
        with self.assertRaisesRegex(InputError, "не меньше 5"):
            run({"survey": path}, "min_group;Порог;3;Приказ\n")
        with self.assertRaisesRegex(InputError, "допустимо от 5"):
            run({"survey": path}, min_group="4")

    def test_rare_theme_is_not_named(self):
        """Распознано 10, столовая — 6: рядом с названием темы «меньше 5» вычислялось бы как 4."""
        result = run({"survey": form(answers(["библиотека закрыта"] * 4 + ["столовая дорогая"] * 6))})
        self.assertEqual([r[:2] for r in table(result, "Темы и меры")], [["Столовая", 6]])
        self.assertNotIn("библиотека", everything(result).lower())
        self.assertIn("Скрыто тем: 1.", result.tables[0].note)

    def test_program_cannot_be_subtracted_from_its_faculty(self):
        """Экономика 30 = Учёт 26 + Финансы 4: видимый «Учёт» выдал бы четверых."""
        groups = [("Экономика", "Учёт")] * 26 + [("Экономика", "Финансы")] * 4 + [("Право", "Юриспруденция")] * 20 \
            + [("Агрономия", "Агрохимия")] * 10
        rows = [f"01.10.2026 10:{n:02d}:00;{f};{p};4" for n, (f, p) in enumerate(groups)]
        marks = write("разметка.csv", "Заголовок;Вид\nПрограмма;разрез\n")
        result = run({"survey": form(rows, "Отметка времени;Факультет;Программа;Оценка [Питание]"), "questions": marks})
        self.assertEqual({r[1]: r[2] for r in table(result, "Оценки по группам")}, {
            "Агрономия": 10, "Право": 20, "Экономика": 30,
            "Агрохимия": 10, "Юриспруденция": 20, "Учёт": "скрыто", "Финансы": "скрыто"})

    def test_nested_cuts_never_leave_one_hidden_cell(self):
        rng = random.Random(11)
        for _ in range(200):
            people, number = {"Ф": {}, "П": {}}, 0
            for f in "АБВ"[:rng.randint(2, 3)]:
                for p in "123"[:rng.randint(1, 3)]:
                    rows = set(range(number, number := number + rng.choice([1, 2, 4, 5, 6, 9, 20])))
                    people["П"][f + p] = rows
                    people["Ф"][f] = people["Ф"].get(f, set()) | rows
            everyone = set(range(number))
            hidden = rules.protect_all(people, rules.sums(people), everyone, 5)
            for f, rows in people["Ф"].items():
                inside = [p for p in people["П"] if p[0] == f]
                closed = [p for p in inside if ("П", p) in hidden]
                if ("Ф", f) in hidden:
                    self.assertTrue(closed, (people, "факультет складывается из программ"))
                elif closed:
                    self.assertGreater(len(closed), 1, people)
                    self.assertGreaterEqual(sum(len(people["П"][p]) for p in closed), 5, people)
            for cut, name in ((c, g) for c in people for g, rows in people[c].items() if len(rows) < 5):
                self.assertIn((cut, name), hidden)


class NamesTest(unittest.TestCase):
    def test_names_in_any_form(self):
        cases = ["Преподаватель Выдумкин ушёл", "выдумкину надо отдохнуть", "Небыловой спасибо",
                 "ұстазым Выдумкиннің сабағы", "ПРЕПОДАВАТЕЛЬ ВЫДУМКИН ХАМИТ", "Наш Выдумкин Иван Иванович",
                 "Пишите vydumkin@mail.example", "t.me/vydumkin"]
        for text in cases:
            with self.subTest(text):
                cleaned = rules.clean(text, GUARD)
                self.assertNotRegex(cleaned.text.lower(), "выдумк|небыл|vydumkin")
                self.assertTrue(cleaned.reasons)

    def test_unknown_names_are_found_by_form(self):
        for text in ("Данияр Сочинялов помог", "Айгүл апай жақсы", "препод сочинялов опоздал",
                     "Спасибо Ивану Петровичу"):
            with self.subTest(text):
                self.assertRegex(rules.clean(text, GUARD).text, r"\[скрыто\]")

    def test_ordinary_answers_stay_quotable(self):
        for text in ("Наша Столовая грязная", "В Moodle нет заданий", "Хочу Wi-Fi в ЖОО",
                     "Менің ойымша, кітапхана кеш жабылсын"):
            with self.subTest(text):
                self.assertEqual(rules.clean(text, GUARD), rules.Clean(text))

    def test_unknown_name_at_the_start_or_in_capitals_is_not_quoted(self):
        for text in ("Нурлан плохо кормит в столовой", "гульнара груба в столовой", "ТИМУР ОРЁТ В СТОЛОВОЙ",
                     "Ли плохо кормит в столовой", "ЕЖИН ОРЁТ В СТОЛОВОЙ", "Про столовую: telegram vasya2005"):
            with self.subTest(text):
                names = write("ф.csv", "Фамилия\nЛи\n")
                self.assertNotIn(text, everything(run({"survey": form(answers([text] * 6)), "names": names})))

    def test_verb_that_looks_like_a_known_name(self):
        """«болатын» — «был бы», а не имя Болат в родительном падеже."""
        guard = survey.read_guard(None, THEMES, ["Болат"])
        self.assertEqual(rules.clean("Асханадағы тамақ жақсы болатын", guard).text, "Асханадағы тамақ жақсы болатын")
        self.assertIn("[скрыто]", rules.clean("Асханада Болаттың кезегі ұзақ", guard).text)

    def test_lowercase_surname_is_not_quoted(self):
        result = run({"survey": form(answers(["сочинялов кормит в столовой"] * 6))})
        self.assertNotIn("сочинялов", everything(result))

    def test_names_from_the_form_itself(self):
        header = "Отметка времени;ФИО;Факультет;Что улучшить?"
        rows = [f"0{n}.10.2026;{'Арман Сказочный' if n == 1 else 'Аноним'};Права;арман шумит в общежитии, "
                "сказочного тоже" for n in range(1, 7)]
        result = run({"survey": form(rows, header)})
        self.assertNotIn("сказочн", everything(result).lower())
        self.assertEqual(table(result, "Как агент понял анкету")[1][2], "имя или контакт")

    def test_scores_of_a_person_are_not_counted(self):
        header = "Отметка времени;Преподаватель;Оцените преподавателя Выдумкина;Оценка [Питание]"
        result = run({"survey": form([f"0{n}.10.2026;Выдумкин;5;4" for n in range(1, 8)], header)})
        self.assertEqual([r[0] for r in table(result, "Оценки по шкале 1–5")], ["Питание"])
        self.assertNotIn("выдумкин", everything(result).lower())
        header = header.replace("Преподаватель;", "Ваш преподаватель;", 1)
        marked = write("разметка.csv", "Заголовок колонки;Вид\nВаш преподаватель;разрез\n")
        result = run({"survey": form([f"0{n}.10.2026;Выдумкин;5;4" for n in range(1, 8)], header), "questions": marked})
        self.assertEqual(table(result, "Оценки по группам"), [], "разметкой имя в разрез не превратить")


    def test_question_about_one_staff_member_is_not_scored(self):
        header = ("Отметка времени;Оцените преподавателей [Сочинялов Данияр];Оцените работу куратора;Оценка [Питание];"
                  "Аты-жөніңіз")
        rows = [f"01.10.2026 10:0{n}:00;2;3;4;Асан Ойдан" for n in range(6)]
        result = run({"survey": form(rows, header)})
        self.assertEqual([r[:3] for r in table(result, "Оценки по шкале 1–5")], [["Питание", 6, 4]])
        self.assertIn("Пропущено вопросов о конкретных сотрудниках: 2.", " ".join(result.notes))
        self.assertNotIn("сочинялов", everything(result).lower())
        self.assertEqual(kinds(result)["Аты-жөніңіз"], "имя или контакт")


class SignalsTest(unittest.TestCase):
    def test_open_threats_are_found(self):
        for text in ("Хочу умереть", "Одногруппник обещал меня убить", "Меня изнасиловали", "Старшекурсник ударил меня",
                     "Меня буллят в группе", "Сосед ходит с ножом", "Өлгім келеді", "Мені ұрады", "Мені зорлады",
                     "пышақпен жүреді", "олтиремин деп коркытады"):
            with self.subTest(text):
                self.assertIn("угроза безопасности", signs(text))

    def test_complaints_about_a_person_are_found(self):
        for text in ("Деньги за зачёт берёт преподаватель", "Преподу надо платить за экзамен", "Вахтёр грубит",
                     "Мұғалім пара алады", "Преподаватель не приходит на пары"):
            with self.subTest(text):
                self.assertIn("жалоба на сотрудника", signs(text))

    def test_ordinary_words_are_not_signals(self):
        for text in ("Цены в столовой бьют по карману", "Расписание как карусель", "Қорқыт ата күні керек",
                     "Кітапханашы кітап қорларын жаңартсын", "Пара алгебры у преподавателя перенесена",
                     "Нагрузка убивает желание учиться", "Хочу жить в общежитии"):
            with self.subTest(text):
                self.assertEqual(signs(text), ())


class ThemesTest(unittest.TestCase):
    def test_two_languages_and_russian_keyboard(self):
        cases = {"китапхана жабык": "Библиотека", "Кітапханада орын жоқ": "Библиотека",
                 "вайфай не ловит": "Интернет и Wi-Fi", "кері байланыс керек": "Обратная связь по заданиям",
                 "Обратная связь нужна": "Обратная связь по заданиям"}
        for text, theme in cases.items():
            with self.subTest(text):
                self.assertEqual(rules.find_themes(text, THEMES), {theme})
        self.assertEqual(rules.find_themes("Нет, всё устраивает!", THEMES), {"Нет замечаний"})
        self.assertEqual(rules.find_themes("нет столько денег", THEMES), frozenset())
        self.assertEqual(rules.find_themes("Асханада баға қымбат", THEMES), {"Столовая"}, "баға — и оценка, и цена")

    def test_one_student_counts_once_in_theme(self):
        header = "Отметка времени;Что улучшить?;Комментарий"
        rows = [f"0{n}.10.2026;столовая;ещё раз о столовой" for n in range(1, 8)]
        result = run({"survey": form(rows, header)})
        self.assertEqual(table(result, "Темы и меры")[0][1], 7)
        self.assertEqual(table(result, "Сколько ответов распознано")[-1][1:4], [14, 14, 0])

    def test_own_dictionary_replaces_built_in(self):
        own = write("темы.csv", "Тема;Тема на казахском;Слова на русском;Слова на казахском;Подразделение\n"
                                "Парковка;Автотұрақ;парковк*;автотұрақ*;Хозяйственный отдел\n")
        result = run({"survey": form(answers(["Нужна парковка"] * 6 + ["столовая"] * 5)), "themes": own})
        self.assertEqual([r[:2] for r in table(result, "Темы и меры")], [["Парковка", 6]])

    def test_dictionary_gap_is_reported_by_norm(self):
        path = form(answers(["столовая"] * 17 + ["кулеры с водой"] * 3))
        self.assertTrue(any("нераспознанных" in f.title for f in run({"survey": path}).findings), "3 из 20 — это 15 %")
        raised = run({"survey": path}, "unrecognized_share;Доля;16;Приказ\n")
        self.assertFalse(any("нераспознанных" in f.title for f in raised.findings))


class PreviousTest(unittest.TestCase):
    def test_only_same_questions_are_compared(self):
        now = form([f"0{n}.10.2026;столовая;интернет;4;5" for n in range(1, 9)],
                   "Отметка времени;Что улучшить?;Комментарий о сервисах;Оценка [Питание];Оценка [Интернет]")
        old = form([f"0{n}.04.2026;{'столовая' if n < 6 else 'кулеры'};3" for n in range(1, 9)],
                   "Отметка времени;Что улучшить?;Оценка [Питание]")
        result = run({"survey": now, "previous": old})
        rows = {r[0]: r for r in table(result, "Темы и меры")}
        self.assertEqual([str(v) for v in rows["Столовая"][2:5]], ["100.0", "62.5", "37.5"])         # 8/8 и 5/8
        self.assertEqual([str(v) for v in rows["Интернет и Wi-Fi"][2:5]], ["100.0", "0.0", "0.0"])
        self.assertEqual([r[-1] for r in table(result, "Оценки по шкале 1–5")][1], "не сравнивается")

    def test_growth_border_comes_from_norms(self):
        now = form(answers(["столовая"] * 12 + ["кулеры"] * 8))
        old = form(answers(["столовая"] * 11 + ["кулеры"] * 9))                    # 60 % против 55 %
        grew = lambda norms="": any("чаще" in f.title for f in run({"survey": now, "previous": old}, norms).findings)
        self.assertTrue(grew())
        self.assertFalse(grew("change_points;Изменение;5,1;Приказ\n"))


class MeasuresTest(unittest.TestCase):
    HEAD = "Тема;Что решено;Срок;Статус;Можно публиковать\n"

    def page(self, row: str) -> tuple[list, str]:
        result = run({"survey": form(answers(["столовая дорогая"] * 6)), "actions": write("меры.csv", self.HEAD + row)})
        return [d for d in result.drafts if d.kind == "document"], str([f.evidence for f in result.findings])

    def test_what_gets_on_the_page(self):
        cases = {"Столовая;новое меню;;выполнено;да\n": "", "Столовая;новое меню;;выполнено;нет\n": "",
                 "Столовая;;;выполнено;да\n": "не заполнено", "Кафе;новое меню;;выполнено;да\n": "нет в словаре",
                 "Столовая;новое меню;01.11.2026;в работе;да\n": "прошёл",
                 "Столовая;меню;;выполнено;может\n": "«да» или «нет»",
                 "Столовая;меню исправит Выдумкин;;выполнено;да\n": "похожее на имя",
                 "Библиотека;открыта дольше;;выполнено;да\n": ""}
        for number, (row, problem) in enumerate(cases.items()):
            with self.subTest(row):
                pages, evidence = self.page(row)
                self.assertEqual(bool(pages), number == 0)
                self.assertIn(problem, evidence)
                self.assertNotIn("Выдумкин", evidence)

    def test_unfinished_measure_is_not_called_done(self):
        did = {"выполнено": "Мы сделали", "исполнено": "Мы сделали", "готово": "Мы сделали",
               "выполнено частично": "Мы решили", "завершается": "Мы решили", "выполнение в процессе": "Мы решили",
               "": "Мы решили"}
        for status, words in did.items():
            with self.subTest(status):
                pages, _ = self.page(f"Столовая;новое меню;;{status};да\n")
                self.assertIn(f"{words}: новое меню.", pages[0].body)
        self.assertEqual(self.page("Столовая;новое меню;;отменено;да\n")[0], [], "отменённую меру не публикуют")

    def test_several_measures_share_one_theme(self):
        pages, _ = self.page("Столовая;новое меню;46423;в работе;да\nСтоловая;касса;;выполнено;да\n")
        self.assertEqual(pages[0].body, "Спасибо всем, кто ответил. Анкет: 6 (октябрь 2026).\n\n"
                         "Вы сказали: тему «Столовая» назвали 6\u00a0студентов.\n"
                         "Мы решили: новое меню. Срок: 05.02.2027.\nМы сделали: касса.",
                         "46423 — это 05.02.2027 в Excel")

    def test_name_in_any_column_of_measures_is_hidden(self):
        path = write("Меры Сочинялова.csv", self.HEAD + "Столовая;меню;спросить Сочинялова;у Сочинялова;да\n")
        result = run({"survey": form(answers(["столовая дорогая"] * 6)), "actions": path})
        self.assertNotIn("сочинялов", everything(result).lower())
        self.assertFalse([d for d in result.drafts if d.kind == "document"])

    def test_without_measures_table_nothing_is_claimed(self):
        result = run({"survey": form(answers(["столовая дорогая"] * 6))})
        self.assertEqual([d.title for d in result.drafts], ["Заполнить таблицу мер по темам студентов"])
        self.assertEqual(result.metrics[1].value, "—")
        self.assertIn("Таблица мер не приложена", " ".join(result.notes))


class FilesTest(unittest.TestCase):
    def test_bad_files_are_explained(self):
        cases = {"": "пустой", "Факультет;Что улучшить?\n": "не найдены ни оценки",
                 "Факультет;Курс\n" + "ИТ;1\n" * 8: "не найдены",
                 "Факультет;Что улучшить?\n" + "ИТ;столовая\n" * 4: "меньше наименьшей группы"}
        for text, message in cases.items():
            with self.subTest(text), self.assertRaisesRegex(InputError, message):
                run({"survey": write("анкеты.csv", text)})
        with self.assertRaisesRegex(InputError, "«шкала», «открытый»"):
            run({"survey": form(answers(["столовая"] * 6)),
                 "questions": write("р.csv", "Заголовок;Вид\nКурс;непонятно\n")})

    def test_total_row_repeats_and_wrong_scores_are_shown(self):
        rows = answers(["столовая"] * 6) + answers(["столовая"]) + ["02.10.2026;ИТ;9;столовая", "Итого;;4,1;"]
        result = run({"survey": form(rows)})
        self.assertEqual(result.metrics[0].value, "7")
        sheet = openpyxl.load_workbook(result.files[1])["Не разобрано"]
        shown = [r[1:4] for r in sheet.iter_rows(min_row=5, values_only=True)]
        self.assertEqual([r[0] for r in shown], [10, 8, 9])
        self.assertIn("повтор строки 2", shown[1][2])
        self.assertEqual(shown[2][1], "Питание")

    def test_scores_without_open_answers(self):
        result = run({"survey": form([f"01.10.2026 10:0{n}:00;ИТ;4" for n in range(6)],
                                     "Отметка времени;Факультет;Оценка [Питание]")})
        self.assertEqual(result.summary, "Анкет: 6. Открытых ответов нет, посчитаны только оценки.")

    def test_service_rows_are_not_forms(self):
        header = "Отметка времени;Факультет;Оценка [Питание];Что улучшить?"
        rows = answers(["столовая"] * 6)
        rows = rows[:3] + [header] + rows[3:] + ["ИТОГО 6 анкет;;;", "Проверил: методист;;;"]
        result = run({"survey": form(rows, header)})
        self.assertEqual(result.metrics[0].value, "6")
        self.assertIn("Проверить строки: 3", [f.title for f in result.findings])

    def test_same_answers_on_one_day_are_different_students(self):
        rows = ["01.10.2026;ИТ;4;столовая"] * 6
        self.assertEqual(run({"survey": form(rows)}).metrics[0].value, "6", "без часов повтор не доказан")

    def test_header_in_two_rows(self):
        rows = [["Отметка времени", "Факультет", "Оцените от 1 до 5", None, "Ваши предложения"],
                [None, None, "Питание", "Интернет", None]]
        rows += [[dt.datetime(2026, 10, 1, 9, n), "ИТ", 4, 2, "столовая"] for n in range(7)]
        result = run({"survey": book(rows, ("A1:A2", "B1:B2", "C1:D1", "E1:E2"))})
        self.assertEqual(result.metrics[0].value, "7")
        self.assertEqual([r[:3] for r in table(result, "Оценки по шкале 1–5")], [["Питание", 7, 4], ["Интернет", 7, 2]])

    def test_merged_faculty_belongs_to_every_row(self):
        rows = [["Отметка времени", "Факультет", "Что улучшить?"]]
        rows += [[dt.datetime(2026, 10, 1, 9, n), "ИТ" if n == 0 else None, "столовая"] for n in range(8)]
        result = run({"survey": book(rows, ("B2:B9",))})
        self.assertNotIn("«Факультет»: пусто", str([f.evidence for f in result.findings]))

    def test_empty_faculty_is_reported(self):
        rows = [["Отметка времени", "Факультет", "Что улучшить?"]]
        rows += [[dt.datetime(2026, 10, 1, 9, n), "ИТ" if n == 0 else None, "столовая"] for n in range(8)]
        result = run({"survey": book(rows)})
        self.assertIn("«Факультет»: пусто в 7 строках из 8", str([f.evidence for f in result.findings]))

    def test_answer_split_by_separator_is_reported(self):
        result = run({"survey": form(answers(["столовая"] * 6 + ["столовая; буфет"]))})
        self.assertIn("строка 8: значений больше, чем заголовков", str([f.evidence for f in result.findings]))

    def test_kazakh_headers(self):
        header = "Уақыт белгісі;Факультетіңіз;Нешінші курста оқисыз?;Асхананы бағалаңыз;Нені жақсарту керек?"
        result = run({"survey": form([f"01.10.2026 10:0{n}:00;Экономика;2;3;асхана" for n in range(6)], header)})
        self.assertEqual(list(kinds(result).values()), ["время", "разрез", "разрез", "шкала 1–5", "открытый ответ"])

    def test_ready_options_are_not_open_answers(self):
        header = "Отметка времени;Год обучения;Насколько вы согласны, что расписание удобное?;Оцените столовую"
        options = ("Полностью согласен", "Скорее не согласен", "Затрудняюсь ответить")
        rows = [f"01.10.2026 10:{n:02d}:00;{1 + n % 2};{options[n % 3]};{('5 баллов', '4 (хорошо)')[n % 2]}"
                for n in range(24)]
        result = run({"survey": form(rows, header)})
        self.assertEqual(list(kinds(result).values()), ["время", "разрез", "не используется", "шкала 1–5"])
        self.assertEqual([str(v) for v in table(result, "Оценки по шкале 1–5")[0][1:3]], ["24", "4.50"])
        self.assertEqual(table(result, "Сколько ответов распознано"), [])

    def test_period_from_any_kind_of_time(self):
        cases = {"американские даты": [f"10/{n}/2026 9:15:00" for n in range(9, 16)],
                 "числа Excel": [f"{46310 + n},4" for n in range(7)]}                 # 46310 — это 15.10.2026
        for name, times in cases.items():
            with self.subTest(name):
                result = run({"survey": form([f"{t};столовая" for t in times], "Дата и время;Что улучшить?")})
                self.assertIn("Период: октябрь 2026.", read_text(result.files[0]))

    def test_free_answers_never_become_groups(self):
        header = "Отметка времени;Что улучшить на факультете?;Оценка [Питание]"
        rows = [f"0{n}.10.2026;{'в столовой очередь' if n < 7 else 'всего хватает'};4.5" for n in range(1, 9)]
        result = run({"survey": form(rows, header)})
        self.assertEqual(table(result, "Оценки по группам"), [])
        self.assertEqual(table(result, "Как агент понял анкету")[1][2], "открытый ответ")
        self.assertEqual(table(result, "Оценки по шкале 1–5"), [], "4.5 — не оценка от 1 до 5")
        marks = write("разметка.csv", "Заголовок;Вид\nГде живёте;разрез\n")
        many = form([f"01.10.2026 10:00:{n};дом {n};4" for n in range(51)],
                    "Отметка времени;Где живёте;Оценка [Питание]")
        with self.assertRaisesRegex(InputError, "Это не разрез"):
            run({"survey": many, "questions": marks})

    def test_windows_encoding_and_google_time(self):
        rows = [f"2026/10/1{n} 2:23:11 PM GMT+5,Права,столовая" for n in range(6)]
        path = write("a.csv", "\n".join(["Timestamp,Ваш факультет,Комментарии", *rows]), "cp1251")
        result = run({"survey": path})
        self.assertEqual(table(result, "Темы и меры")[0][:2], ["Столовая", 6])
        self.assertIn("Период: октябрь 2026.", read_text(result.files[0]))

    def test_marks_fix_unknown_column(self):
        rows = [f"0{n}.10.2026;Очно;4" for n in range(1, 8)]
        path = form(rows, "Отметка времени;Как учитесь;Оценка [Питание]")
        self.assertTrue(any("Не использованы колонки" in f.title for f in run({"survey": path}).findings))
        marks = write("разметка.csv", "Заголовок колонки;Вид;Короткое название\n"
                                      "Как учитесь;разрез;Форма\nГород;разрез;\n")
        result = run({"survey": path, "questions": marks})
        self.assertEqual(table(result, "Оценки по группам")[0][:3], ["Форма", "Очно", 7])
        self.assertIn("такой колонки в анкете нет", str([f.evidence for f in result.findings]))


class AiTest(unittest.TestCase):
    TEXTS = ["столовая дорогая"] * 6 + ["поставьте кулеры с водой"] * 5 + ["парковка у корпуса"] \
        + ["Выдумкин забирает кулеры"]

    def ask(self, items: list[dict]):
        sent = []
        ai = AI(mode="local", external=False)
        ai._local = lambda system, user, *rest: sent.append(user) or json.dumps({"items": items})
        files = {"survey": form(answers(self.TEXTS)), "names": write("ф.csv", "Фамилия\nВыдумкин\n")}
        return run(files, ai=ai), run(files), "".join(sent)

    def test_words_are_checked_and_counted_by_code(self):
        with_ai, without, sent = self.ask([{"answer": 1, "words": "кулеры", "theme": "Столовая"},
                                           {"answer": 6, "words": "парковка", "theme": "Парковка"}])
        self.assertEqual(table(with_ai, "ИИ предлагает дополнить словарь"),
                         [["кулеры", "Столовая", 5], ["парковка", "новая: Парковка", "меньше 5"]])
        self.assertEqual(table(with_ai, "Темы и меры"), table(without, "Темы и меры"))
        self.assertEqual([m.value for m in with_ai.metrics], [m.value for m in without.metrics])
        self.assertIn("кулеры", sent)
        self.assertNotIn("Выдумкин", sent)

    def test_answer_against_data_is_rejected(self):
        with_ai, without, _ = self.ask([{"answer": 1, "words": "лифт сломан", "theme": "Столовая"},
                                        {"answer": 99, "words": "кулеры", "theme": "Столовая"},
                                        {"answer": 6, "words": "кулеры", "theme": "Столовая"},
                                        {"answer": 1, "words": "кулеры", "theme": "120 студентов"}])
        self.assertEqual([t.title for t in with_ai.tables], [t.title for t in without.tables])
        self.assertEqual(table(with_ai, "Темы и меры"), table(without, "Темы и меры"))


    def test_broken_answer_of_local_model_changes_nothing(self):
        for items in (None, "текст", [5, None, {}], [{"answer": "1", "words": "кулеры", "theme": "Столовая"}],
                      [{"answer": 1, "words": 7, "theme": None}],
                      [{"answer": 1, "words": "кулеры", "theme": "Сочинялов Данияр"}]):
            with self.subTest(items):
                with_ai, without, _ = self.ask(items)
                self.assertEqual([t.title for t in with_ai.tables], [t.title for t in without.tables])


class MathTest(unittest.TestCase):
    def test_average_is_exact(self):
        self.assertEqual(rules.average([5, 4, 4]), Fraction(13, 3))
        self.assertIsNone(rules.average([]))


if __name__ == "__main__":
    unittest.main()
