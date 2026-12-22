"""Тесты проверки расписания. Эталоны показа посчитаны отдельным скриптом перебором всех пар строк."""

import datetime as dt
import itertools
import json
import random
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

import openpyxl

from agents.schedule_check import agent as module
from agents.schedule_check import demo, intake, rules
from kuam_core.ai import AI
from kuam_core.contract import Context, InputError
from kuam_core.norms import Norms
from kuam_core.runner import temp_runner

FOLDER = Path(module.__file__).parent
HEAD = "День;Пара;Время;Неделя;Группа;Дисциплина;Вид занятия;Преподаватель;Аудитория\n"
ROOMS = ("Аудитория;Вместимость;Тип;Корпус\n101;30;учебная;1\n102;30;учебная;1\n103;60;лекционная;1\n"
         "110;25;компьютерный класс;1\n201;30;учебная;2\nСпортзал;60;спортивный зал;2\n")
GROUPS = "Группа;Численность\nА-1;25\nА-2;20\nБ-1;28\n"
BELLS = {1: "08:30-09:50", 2: "10:00-11:20", 3: "11:50-13:10", 4: "13:20-14:40"}


def line(day="Пн", pair=1, week="", group="А-1", subject="Физика", kind="лекция", teacher="Образцов А. Б.", room="101",
         time=None) -> str:
    time = BELLS.get(pair, "") if time is None else time
    return f"{day};{pair};{time};{week};{group};{subject};{kind};{teacher};{room}\n"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def write(self, name: str, text: str, encoding: str = "utf-8") -> Path:
        path = self.dir / name
        path.write_bytes(text.encode(encoding))
        return path

    def run_files(self, schedule: Path, rooms: str = ROOMS, groups: str = GROUPS, plan: str = ""):
        inputs = {"schedule": [schedule], "rooms": [self.write("аудитории.csv", rooms)],
                  "groups": [self.write("группы.csv", groups)]}
        if plan:
            inputs["plan"] = [self.write("план.csv", "Группа;Дисциплина;Занятий в неделю\n" + plan)]
        self.out = Path(tempfile.mkdtemp(dir=self.dir))
        result = module.AGENT.run(inputs, {}, Context(self.out, demo.TODAY, AI(mode="off"), norms=Norms.load(FOLDER)))
        result.check()
        self.assertEqual(len(result.metrics), 4)
        return result

    def check(self, *lines: str, head: str = HEAD, **files):
        return self.run_files(self.write("расписание.csv", head + "".join(lines)), **files)

    def titles(self, result, *severities) -> list[str]:
        return [f.title for f in result.findings if not severities or f.severity in severities]

    def checker(self, *lines: str) -> rules.Checker:
        norms = Norms.load(FOLDER)
        book = intake.Reader(self.write("р.csv", HEAD + "".join(lines)), self.write("а.csv", ROOMS),
                             self.write("г.csv", GROUPS), None, norms).book
        return rules.Checker(book, norms)


class Demo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runner = temp_runner()
        cls.run_id = cls.runner.demo("schedule_check", "тест")
        cls.result = cls.runner.result(cls.run_id)
        cls.out = cls.runner.run_dir(cls.run_id) / "out"

    @classmethod
    def tearDownClass(cls):
        cls.runner.close()

    def test_numbers_match_independent_count(self):
        self.assertEqual([m["value"] for m in self.result["metrics"]], ["3", "5", "5 из 5", "47 из 61"])
        self.assertIn("накладок не останется", self.result["summary"])
        days, pairs = self.result["charts"]
        self.assertEqual([b["value"] for b in days["bars"]], [16.1, 28.6, 16.1, 19.6, 23.2])
        self.assertEqual([b["value"] for b in pairs["bars"]], [20.7, 26.4, 22.9, 12.9])

    def test_only_planted_errors_are_found(self):
        found = [(f["severity"], f["source"].split(", ", 2)[2]) for f in self.result["findings"][:8]]
        self.assertEqual(found, [("high", "строки 16, 17"), ("high", "строки 25, 26"), ("high", "строки 35, 37"),
                                 ("medium", "строки 8, 9"), ("medium", "строка 42"), ("medium", "строки 28, 58"),
                                 ("low", "строки 57, 67"), ("low", "строки 62, 68")])
        self.assertIn("ПП-25: 28 + ЮР-25: 27 = 55", self.result["findings"][3]["evidence"])
        self.assertEqual(len(self.result["findings"]), 9)                      # девятое — повтор строки

    def test_files_open_and_carry_marks(self):
        fixes = openpyxl.load_workbook(self.out / "Лист правок.xlsx")
        self.assertEqual(fixes.sheetnames, ["Лист правок", "Строки для уточнения", "Загрузка аудиторий"])
        groups = openpyxl.load_workbook(self.out / "Расписание групп с отметками.xlsx")
        self.assertEqual(len(groups.sheetnames), 11)
        marked = [c.value for row in groups["ПП-25"].iter_rows() for c in row if c.value and "▲" in str(c.value)]
        self.assertEqual([v.split("\n")[0] for v in marked], ["▲ № 7", "▲ № 4", "▲ № 7"])
        clean = [c.value for row in groups["ИС-24"].iter_rows() for c in row if c.value and "▲" in str(c.value)]
        self.assertEqual(clean, [])
        self.assertEqual(4, len(self.result["drafts"]))
        json.dumps(self.result, ensure_ascii=False)


class Clashes(Base):
    def test_room_teacher_and_group(self):
        r = self.check(line(), line(group="А-2", subject="Химия", teacher="Эскизов Д. Е."))
        self.assertEqual(self.titles(r, "high"), ["Пн, 1 пара, 08:30–09:50: аудитория 101 — два занятия одновременно"])
        r = self.check(line(), line(group="А-2", subject="Химия", room="102"))
        self.assertIn("преподаватель Образцов А. Б.", self.titles(r, "high")[0])
        r = self.check(line(), line(subject="Химия", teacher="Эскизов Д. Е.", room="102"))
        self.assertIn("группа А-1", self.titles(r, "high")[0])

    def test_correct_cases_are_silent(self):
        cases = {
            "поток": (line(room="103"), line(group="А-2", room="103")),
            "поток в одной ячейке": (line(group="А-1, А-2", room="103"),),
            "числитель и знаменатель": (line(week="числитель"), line(week="знаменатель", group="А-2", subject="Химия")),
            "недели 1–8 и 9–15": (line(week="1-8"), line(week="9-15", subject="Химия")),
            "соседние пары": (line(), line(pair=2, subject="Химия")),
            "подгруппы": (line(group="А-1 (1 подгр.)", kind="лабораторная", room="110"),
                          line(group="А-1 (2 подгр.)", kind="лабораторная", room="102", teacher="Эскизов Д. Е.",
                               subject="Немецкий язык").replace("лабораторная", "практика")),
            "спортзал": (line(room="Спортзал"), line(group="А-2", room="Спортзал", teacher="Эскизов Д. Е.")),
            "онлайн": (line(room="онлайн"), line(group="А-2", room="онлайн", teacher="Эскизов Д. Е.", subject="Химия")),
            "дисциплины по выбору": (line(subject="Электив 1"), line(subject="Электив 2", teacher="Эскизов Д. Е.",
                                                                    room="102")),
            "преподаватель не назначен": (line(teacher="вакансия"), line(group="А-2", room="102", teacher="Вакансия")),
        }
        for name, lines in cases.items():
            with self.subTest(name):
                r = self.check(*lines)
                self.assertEqual([t for t in self.titles(r) if "неполно" not in t], [])

    def test_partial_overlap_by_time(self):
        head = HEAD.replace("Пара;", "")
        r = self.check(line().replace("Пн;1;", "Пн;"), "Пн;09:30–10:20;;А-2;Химия;лекция;Эскизов Д. Е.;101\n", head=head)
        self.assertEqual(len(self.titles(r, "high")), 1)
        r = self.check(line().replace("Пн;1;", "Пн;"), "Пн;09:50–10:40;;А-2;Химия;лекция;Эскизов Д. Е.;101\n", head=head)
        self.assertEqual(self.titles(r), [])

    def test_common_lesson_or_clash_is_asked(self):
        r = self.check(line(room="103"), line(group="А-2", room="103", teacher="Эскизов Д. Е."))
        self.assertEqual(self.titles(r, "high"), [])
        self.assertTrue(self.titles(r, "medium")[0].startswith("Проверить: "))
        self.assertEqual(r.metrics[0].value, "0")
        self.assertIn("1\u00a0случай нужно посмотреть", r.summary)

    def test_same_person_and_room_written_differently(self):
        r = self.check(line(teacher="доц. Образцов А.Б.", room="ауд. 101"),
                       line(group="А-2", subject="Химия", teacher="Образцов Аскар Болатович", room="101"))
        self.assertIn("аудитория 101", " ".join(self.titles(r)))
        r = self.check(line(teacher="Образцов Аскар"), line(group="А-2", subject="Химия", teacher="Образцов Арман",
                                                           room="102"))
        self.assertEqual(self.titles(r), [])                                   # тёзки по инициалам — разные люди

    def test_against_brute_force(self):
        """Случайные расписания: накладки, найденные по индексу, совпадают с перебором всех пар занятий."""
        for seed in range(30):
            pick = random.Random(seed)
            lines = [line(pick.choice(["Пн", "Вт"]), pick.randint(1, 4), pick.choice(["", "числитель", "знаменатель"]),
                          pick.choice(["А-1", "А-2", "Б-1"]), f"Дисциплина {n}", "лекция",
                          pick.choice(["Образцов А. Б.", "Эскизов Д. Е.", "Примерова В. Г."]),
                          pick.choice(["101", "102", "103"])) for n in range(14)]
            c = self.checker(*lines)
            expected = {tuple(sorted((a.rows[0], b.rows[0]))) for a, b in itertools.combinations(c.sessions, 2)
                        if a.day == b.day and a.start == b.start and a.weeks & b.weeks
                        and (a.room == b.room or a.teachers == b.teachers or a.groups == b.groups)}
            found = {tuple(sorted((a.rows[0], b.rows[0]))) for a, b, *_ in c.all_clashes()}
            self.assertEqual(found, expected)
            left = c.solve(c.issues())
            self.assertEqual(left, sum(sure for *_, sure in c.all_clashes()))
            self.assertLessEqual(left, len(expected))


class Options(Base):
    def test_every_option_is_really_free(self):
        lines = [line(), line(group="А-2", subject="Химия", teacher="Эскизов Д. Е."),
                 line(room="102", group="Б-1", subject="История", teacher="Примерова В. Г.")]
        c = self.checker(*lines)
        issues = c.issues()
        self.assertEqual(c.solve(issues), 0)
        self.assertEqual(len(issues[0].options), 3)
        for option in issues[0].options:
            fresh = self.checker(*lines)
            old = next(s for s in fresh.sessions if s.rows == option.old.rows)
            fresh.replace(old, option.new)
            self.assertEqual(fresh.all_clashes(), [])
            self.assertGreaterEqual(fresh.book.rooms[option.new.room].seats, fresh.students(option.new)[0])

    def test_first_options_do_not_fight(self):
        """Две накладки в одно время не получают одну и ту же свободную аудиторию."""
        lines = [line(), line(group="А-2", subject="Химия", teacher="Эскизов Д. Е."),
                 line(room="102", group="Б-1", subject="История", teacher="Примерова В. Г."),
                 line(room="102", group="В-1", subject="Право", teacher="Макетов Л. М.")]
        r = self.check(*lines, groups=GROUPS + "В-1;20\n")
        places = [f.action.split("вариант 2")[0] for f in r.findings if f.severity == "high"]
        self.assertEqual(len(places), 2)
        self.assertNotEqual(places[0].split("→")[1], places[1].split("→")[1])
        self.assertIn("накладок не останется", r.summary)

    def test_lab_goes_to_lab_and_flow_needs_all_seats(self):
        r = self.check(line(kind="лабораторная", group="А-2"))
        self.assertIn("→ аудитория 110", r.findings[0].action)
        r = self.check(line(group="А-1, А-2"))
        self.assertIn("мест 30, студентов 45", r.findings[0].title)
        self.assertIn("→ аудитория 103, мест 60", r.findings[0].action)
        self.assertEqual(self.titles(self.check(line(group="А-1, А-2", room="103"))), [])

    def test_seats_equal_to_students_are_enough(self):
        self.assertEqual(self.titles(self.check(line(), groups="Группа;Численность\nА-1;30\n")), [])
        self.assertEqual(len(self.titles(self.check(line(), groups="Группа;Численность\nА-1;31\n"), "medium")), 1)

    def test_one_move_closes_two_remarks(self):
        r = self.check(line(kind="лабораторная"), rooms=ROOMS.replace("101;30", "101;20"))
        self.assertIn("→ аудитория 110", r.findings[0].action)
        self.assertEqual(r.findings[1].action, "Исчезнет после правки № 1.")
        self.assertEqual(r.metrics[2].value, "2 из 2")

    def test_no_free_place_is_said_honestly(self):
        r = self.check(line(group="А-1"), rooms="Аудитория;Вместимость;Тип\n101;20;учебная\n")
        self.assertIn("Свободной аудитории на столько мест нет", r.findings[0].action)
        self.assertEqual(r.metrics[2].value, "0 из 1")


class Comfort(Base):
    def test_gap_longer_than_one_pair(self):
        # сетку пар задают занятия другой группы: агент знает, что вторая и третья пары существуют
        other = [line(pair=n, group="Б-1", subject="История", teacher="Примерова В. Г.", room="102") for n in (1, 2, 3, 4)]
        self.assertEqual(self.titles(self.check(line(), line(pair=3), *other)), [])
        r = self.check(line(), line(pair=4), *other)
        self.assertEqual(self.titles(r, "low"),
                         ["А-1: 2\u00a0свободные пары подряд, Пн, 1 пара, 08:30–09:50 → 4 пара, 13:20–14:40"])

    def test_gap_only_on_one_week(self):
        other = [line(pair=n, group="Б-1", subject="История", teacher="Примерова В. Г.", room="102") for n in (1, 2, 3, 4)]
        r = self.check(line(), line(pair=4), line(pair=2, week="числитель"), *other)
        self.assertIn("знаменатель", next(f.evidence for f in r.findings if f.severity == "low"))

    def test_buildings_short_and_long_break(self):
        r = self.check(line(), line(pair=2, room="201"))                                         # перерыв 10 минут
        self.assertIn("перерыв 10 мин, на переход нужно 20", r.findings[0].evidence)
        self.assertEqual(self.titles(self.check(line(pair=2), line(pair=3, room="201"))), [])    # перерыв 30 минут

    def test_plan_less_more_and_half(self):
        plan = "А-1;Физика;1,5\nА-1;Химия;1\nА-1;Право;1\n"
        lines = [line(), line("Вт", week="числитель"), line("Ср", subject="Химия"), line("Чт", subject="Химия")]
        r = self.check(*lines, plan=plan)
        self.assertEqual(self.titles(r), ["А-1, «Право»: в расписании 0 в неделю, по плану 1",
                                          "А-1, «Химия»: в расписании 2 в неделю, по плану 1"])

    def test_plan_with_other_name_or_unread_row_is_question(self):
        r = self.check(line(subject="Высшая математика 1"), plan="А-1;Высшая математика I;1\n")
        self.assertEqual(len(r.findings), 1)
        self.assertIn("похожее название", r.findings[0].detail)
        r = self.check(line(), line("Позавчера"), plan="А-1;Физика;2\n")
        self.assertTrue(any("Не разобраны строки 3" in f.detail for f in r.findings))


class Dirty(Base):
    def test_other_headers_and_kazakh(self):
        head = "Топ;Апта күні;Жұп;Апта;Пән;Сабақ түрі;Оқытушы;Дәрісхана\n"
        r = self.check("А-1;Дүйсенбі;1;алымы;Физика;дәріс;Образцов А. Б.;101\n",
                       "А-2;Дүйсенбі;1;апта сайын;Химия;зертханалық;Эскизов Д. Е.;101\n",
                       "А-2;сейсенбі;2;бөлімі;Химия;дәріс;Эскизов Д. Е.;101\n", head=head,
                       rooms="Дәрісхана;Орын саны;Түрі;Ғимарат\n101;30;оқу;1\n110;30;зертхана;1\n",
                       groups="Топ;Студент саны\nА-1;25\nА-2;20\n")
        self.assertEqual(self.titles(r, "high"), ["Пн, 1 пара: аудитория 101 — два занятия одновременно"])
        self.assertTrue(any("лабораторная назначена" in t for t in self.titles(r, "medium")))
        self.assertTrue(any("только номера пар" in n for n in r.notes))

    def test_excel_with_merged_days_numbers_and_times(self):
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.append(["Расписание занятий"])
        sheet.append(["День", "№ пары", "Начало", "Окончание", "Группа", "Предмет", "Преподаватель", "Ауд."])
        sheet.append(["Понедельник", 1, dt.time(8, 30), dt.time(9, 50), "А-1", "Физика", "Образцов А. Б.", 101])
        sheet.append([None, None, dt.time(8, 30), dt.time(9, 50), "А-2", "Химия", "Эскизов Д. Е.", 101.0])
        sheet.append(["Вторник", 2, dt.time(10, 0), dt.time(11, 20), "А-2", "Химия", "Эскизов Д. Е.", "101 "])
        sheet.merge_cells("A3:A4")
        sheet.merge_cells("B3:B4")
        book.create_sheet("Звонки").append(["1", "08:30"])
        path = self.dir / "расписание.xlsx"
        book.save(path)
        r = self.run_files(path)
        self.assertEqual(self.titles(r, "high"), ["Пн, 1 пара, 08:30–09:50: аудитория 101 — два занятия одновременно"])
        self.assertTrue(any("Звонки" in n for n in r.notes))

    def test_unread_rows_are_shown(self):
        r = self.check(line(), line("Пн-Вт?").replace("Пн-Вт?", "Когда-нибудь"), line(week="по согласованию"),
                       line(pair="", time=""), line(group=""), line(pair=2, time="11:20-10:00"))
        rows = {row[1]: row[2] for t in r.tables if t.title == "Строки для уточнения" for row in t.rows}
        self.assertEqual(list(rows), ["строка 3", "строка 4", "строка 5", "строка 6", "строка 7"])
        self.assertIn("Не проверено: 5\u00a0строк", r.summary)

    def test_unknown_room_and_group_are_questions(self):
        r = self.check(line(room="999", group="Я-1"), line(pair=2, room=""), line(pair=3, teacher=""))
        self.assertEqual(self.titles(r), ["Записаны неполно: 4\u00a0строки"])
        self.assertIn("аудитории «999» нет в списке", r.findings[0].evidence)

    def test_same_number_in_two_buildings(self):
        rooms = "Аудитория;Вместимость;Тип;Корпус\n101;30;учебная;1\n101;30;учебная;2\n"
        other = line(group="А-2", subject="Химия", teacher="Эскизов Д. Е.")
        r = self.check(line(), other, rooms=rooms)
        self.assertEqual(self.titles(r, "high"), [])
        self.assertIn("укажите корпус", r.findings[0].evidence)
        head = HEAD.strip() + ";Корпус\n"
        r = self.check(line().strip() + ";1\n", other.strip() + ";2\n", rooms=rooms, head=head)
        self.assertEqual(self.titles(r), [])
        r = self.check(line().strip() + ";2\n", other.strip() + ";2\n", rooms=rooms, head=head)
        self.assertEqual(len(self.titles(r, "high")), 1)

    def test_repeat_is_counted_once(self):
        r = self.check(line(), line(), plan="А-1;Физика;1\n")
        self.assertEqual(self.titles(r), ["Повторы: 1\u00a0строка повторяется"])

    def test_zero_seats_and_students(self):
        r = self.check(line(), rooms="Аудитория;Вместимость\n101;0\n", groups="Группа;Численность\nА-1;\n")
        self.assertEqual(self.titles(r), ["Записаны неполно: 2\u00a0строки"])

    def test_day_written_once_above_rows(self):
        r = self.check(line(), line("", 2), line("", 3), line("", 4), line("Вт"))
        self.assertEqual(self.titles(r), [])
        self.assertTrue(any("День недели взят из строки выше: 3" in n for n in r.notes))
        r = self.check(line(), line("", 2), line("Вт"), line("Вт", 2))
        self.assertIn("не указан день", r.findings[0].evidence)

    def test_empty_and_useless_files_are_explained(self):
        for text, words in ((HEAD, "нет строк"), ("Столбец\n1\n", "не найдены колонки"),
                            (HEAD + line("когда-нибудь"), "нет ни одной строки")):
            with self.assertRaises(InputError) as error:
                self.run_files(self.write("расписание.csv", text))
            self.assertIn(words, str(error.exception))

    def test_old_encoding(self):
        text = HEAD + line() + line(group="А-2", subject="Химия", teacher="Эскизов Д. Е.")
        self.assertEqual(len(self.titles(self.run_files(self.write("р.csv", text, "cp1251")), "high")), 1)


class Parsing(unittest.TestCase):
    def test_weeks(self):
        odd = frozenset(range(1, 16, 2))
        self.assertEqual({intake.parse_weeks(v, 15) for v in ("числ.", "нечётная", "1 неделя", 1, "верхняя", "алымы")}, {odd})
        self.assertEqual(intake.parse_weeks("чётная", 15), frozenset(range(2, 16, 2)))
        self.assertEqual(intake.parse_weeks("1–3, 5 нед.", 15), {1, 2, 3, 5})
        self.assertEqual(len(intake.parse_weeks("числитель/знаменатель", 15)), 15)
        for bad in ("1-20", "по вызову", dt.datetime(2027, 8, 1)):
            self.assertIsNone(intake.parse_weeks(bad, 15))
        self.assertEqual(rules.weeks_label(frozenset({1, 2, 3, 5}), 15), "недели 1–3, 5")
        self.assertEqual(rules.share_of_weeks(odd, 15), Fraction(1, 2))

    def test_codes(self):
        self.assertEqual(intake.code("ауд. A-101"), intake.code("А 101"))                       # латинская и русская «А»
        self.assertNotEqual(intake.code("1-101"), intake.code("11-01"))
        self.assertEqual(intake.code(101.0), "101")

    def test_clock_and_pair(self):
        self.assertEqual(intake.clocks("8.30 – 09:50"), [510, 590])
        self.assertEqual(intake.clocks(0.3541666666), [510])
        self.assertEqual([intake.parse_pair(v) for v in ("2 пара", "II", 3.0, "1-2", "20", "")],
                         [(2, 2), (2, 2), (3, 3), (1, 2), None, None])

    def test_split_people(self):
        self.assertEqual(intake.split_people("Образцов А.Б., Эскизов Д. Е."), ["Образцов А.Б.", "Эскизов Д. Е."])
        self.assertEqual(intake.split_people("Образцов, А. Б."), ["Образцов, А. Б."])


class RealFiles(Base):
    """Обычные файлы: итоги, подписи, пустые клетки, заголовки разделов, разные записи недель и времени."""

    def book(self, name, rows, merges=()):
        book = openpyxl.Workbook()
        for row in rows:
            book.active.append(row)
        for area in merges:
            book.active.merge_cells(area)
        book.save(self.dir / name)
        return self.dir / name

    def test_totals_and_signatures_are_not_data(self):
        """«Итого; 500 мест» в списке аудиторий не должно стать свободной аудиторией на 500 мест."""
        r = self.check(line(group="А-1, А-2, Б-1", room="103"), "Диспетчер ____________;;;;;;;;\n", ";;;;Итого: 1;;;;\n",
                       rooms=ROOMS + "Итого;500;;\n", groups="Группа;Численность\n2 курс;\nА-1;25\nА-2;20\nБ-1;28\nВсего;73\n",
                       plan="А-1;Физика;1\nА-2;Физика;1\nБ-1;Физика;1\nА-1;Итого;1\n;Всего;3\n")
        self.assertEqual(self.titles(r), ["Пн, 1 пара, 08:30–09:50: в аудитории 103 мест 60, студентов 73"])
        self.assertIn("Свободной аудитории на столько мест нет", r.findings[0].action)
        self.assertIn("всего 6", next(t.note for t in r.tables if t.title == "Загрузка аудиторий"))
        self.assertTrue(any("«расписание.csv», строки 3, 4" in n for n in r.notes))

    def test_printed_form_with_empty_pairs_and_day_headings(self):
        rows = [["День", "Пара", "Группа", "Дисциплина", "Преподаватель", "Аудитория"]]
        rows += [["Пн" if n == 1 else None, n, "А-1" if n == 1 else None, *(["Физика", "Образцов А. Б.", 101] if n < 3 else [])]
                 for n in range(1, 6)]
        self.assertEqual(self.titles(self.run_files(self.book("форма.xlsx", rows, ["A2:A6", "C2:C6"]))), [])
        rows = [rows[0], ["Понедельник"], ["", 1, "А-1", "Физика", "Образцов А. Б.", 101], ["Вторник"],
                ["", 1, "А-1", "Химия", "Эскизов Д. Е.", 101], ["", 2, "А-1", "Химия", "Эскизов Д. Е.", 101]]
        r = self.run_files(self.book("дни.xlsx", rows))
        self.assertEqual(self.titles(r), [])
        self.assertEqual(r.metrics[3].value, "3 из 3")

    def test_whole_group_and_its_subgroup_clash(self):
        """«Все» в графе «Подгруппа» — это вся группа, «1-я» и «1 подгр.» — одна подгруппа."""
        head = HEAD.strip() + ";Подгруппа\n"
        other = line(subject="Химия", teacher="Эскизов Д. Е.", room="102").strip()
        for first, second, count in (("все", "1", 1), ("1-я", "1 подгр.", 1), ("1", "2-я", 0), ("", "2", 1), ("1, 2", "2", 1)):
            r = self.check(line().strip() + f";{first}\n", other + f";{second}\n", head=head)
            self.assertEqual(len(self.titles(r, "high")), count, (first, second))

    def test_group_split_without_subgroups_is_not_a_clash(self):
        """Язык ведут двое в двух аудиториях: группа поделена. Переносить второе занятие на это же время нельзя."""
        rooms = "Аудитория;Вместимость\n101;13\n102;13\n"
        r = self.check(line(subject="Язык"), line(subject="Язык", teacher="Эскизов Д. Е.", room="102"), rooms=rooms)
        self.assertEqual([(f.severity, f.title) for f in r.findings], [("low", "Записаны неполно: 2\u00a0строки")])
        self.assertIn("укажите их в графе «Подгруппа»", r.findings[0].evidence)
        r = self.check(line(subject="Язык"), line(subject="Язык", teacher="Образцов А. Б.", room="102"))
        self.assertEqual(len(self.titles(r, "high")), 1)                       # преподаватель один: это накладка

    def test_groups_in_different_weeks_are_two_lessons(self):
        """А-1 ходит по числителю, А-2 по знаменателю. Накладка касается только А-2."""
        r = self.check(line(week="числитель"), line(week="знаменатель", group="А-2"),
                       line(week="з", group="А-2", subject="Химия", teacher="Эскизов Д. Е.", room="102"))
        self.assertEqual(r.metrics[3].value, "1 из 3")
        self.assertIn("строка 3: 1 пара, 08:30–09:50, знаменатель", r.findings[0].evidence)
        self.assertNotIn("А-1", r.findings[0].detail)

    def test_weeks_and_clocks_in_other_forms(self):
        for text, weeks in (("ч", range(1, 16, 2)), ("з", range(2, 16, 2)), ("ч/з", range(1, 16)), ("числ.", range(1, 16, 2))):
            self.assertEqual(intake.parse_weeks(text, 15), frozenset(weeks), text)
        self.assertIsNone(intake.parse_weeks("1-16", 15))
        for text in ("8-30 – 9-50", "830-950", "8.30-9.50", "08:30–09:50"):
            self.assertEqual(intake.clocks(text), [510, 590], text)
        self.assertEqual(intake.clocks("1-2"), [])

    def test_groups_through_a_space_and_surname_only(self):
        r = self.check(line(group="А-1 А-2", room="103"), line(group="А-2", subject="Химия", teacher="Эскизов", room="102"),
                       line(pair=2, teacher="Эскизов Д. Е."), line(pair=2, group="Б-1", teacher="Эскизов", room="102"))
        titles = self.titles(r, "high")
        self.assertIn("группа А-2", titles[0])
        self.assertIn("преподаватель Эскизов", titles[1])

    def test_building_heading_belongs_to_rooms_below(self):
        rooms = "Аудитория;Вместимость;Тип;Корпус\nКорпус 1;;;\n101;30 мест;учебная;\nКорпус 2;;;\n201;30;учебная;\n"
        r = self.check(line(), line(pair=2, room="201", time="09:55–11:15"), rooms=rooms)
        self.assertEqual(self.titles(r), ["Образцов А. Б., А-1: соседние занятия в разных корпусах, Пн, 1 пара, 08:30–09:50 → "
                                          "2 пара, 09:55–11:15"])


if __name__ == "__main__":
    unittest.main()
