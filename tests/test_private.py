"""Чего не должен увидеть сотрудник без права на закрытые файлы. Имена вымышлены."""

import io
import json
import tempfile
import time
import unittest
from pathlib import Path

import docx
import openpyxl

from agents.rules_answers.clauses import split
from agents.rules_answers.rules import values
from agents.rules_answers.words import stem
from kuam_core.contract import InputError
from kuam_core.docs import Block, read_blocks
from kuam_core.privacy import hide
from kuam_core.runner import _unique, temp_runner
from kuam_core.tables import read_rows


def book(*sheets) -> bytes:
    result = openpyxl.Workbook()
    result.remove(result.active)
    for title, rows in sheets:
        sheet = result.create_sheet(title)
        for row in rows:
            sheet.append(row)
    data = io.BytesIO()
    result.save(data)
    return data.getvalue()


def order(*lines: str) -> bytes:
    result, data = docx.Document(), io.BytesIO()
    for line in lines:
        result.add_paragraph(line)
    result.save(data)
    return data.getvalue()


class OpenPlacesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runner = temp_runner()

    @classmethod
    def tearDownClass(cls):
        cls.runner.close()

    def seen(self, agent: str, key: str, name: str, data: bytes, beside: bool = False) -> tuple[str, str]:
        """Запустить показ агента с одним подменённым (beside — добавленным) файлом. Вернуть состояние и всё, что видно без особых прав."""
        run_id, folder = self.runner.prepare()
        files = self.runner.agents[agent].demo_inputs(folder / "in")
        path = _unique(folder / "in", self.runner.agents[agent], key, name)
        path.write_bytes(data)
        files[key] = [*(files[key][:1] if beside else ()), path]
        self.runner.start(run_id, agent, files, self.runner.agents[agent].demo_params(), "тест", wait=True)
        run, result = self.runner.store.run(run_id), self.runner.result(run_id) or {}
        texts = [run["error"] or "", json.dumps([run["inputs"], result], ensure_ascii=False)]
        closed = json.dumps(result.get("restricted", []), ensure_ascii=False)
        for file in (folder / "out").glob("*.docx"):
            if file.name not in closed:
                texts += [b.text for b in read_blocks(file)]
        return run["status"], "\n".join(texts).lower()

    def assertHidden(self, text: str, *secrets: str):
        for secret in secrets:
            self.assertNotIn(secret.lower(), text)

    def test_order_about_person_without_patronymic(self):
        for name in ("Төлеген Арман", "Үлгібай Дана", "Синица Ольга", "Sinitsa Olga"):
            for heading in (f"Об отчислении {name}", f"ОБ ОТЧИСЛЕНИИ {name.upper()}"):
                with self.subTest(heading):
                    status, text = self.seen("order_extracts", "orders", f"Отчисление {name}.docx", order(
                        "ПРИКАЗ", "№ 12-с от 11.01.2027", heading, "ПРИКАЗЫВАЮ:",
                        f"1. Отчислить {name}, студента 2 курса группы ПО-24-1, с 11.01.2027.",
                        f"Основание: заявление {name} от 10.01.2027", "Ректор О. О. Образцов"), beside=True)
                    self.assertEqual(status, "done")
                    self.assertHidden(text, *name.split())

    def test_names_of_sheets_and_file_are_not_shown(self):
        demo = self.runner.agents["credit_transfer"].demo_inputs(Path(tempfile.mkdtemp()))["transcript"][0]
        source = openpyxl.load_workbook(demo)
        for title in ("Синица Ольга", "Образцов Нурлан", "Үлгібай Дана 050312500123"):
            source.create_sheet(title).append(["x"])
        data = io.BytesIO()
        source.save(data)
        status, text = self.seen("credit_transfer", "transcript", "транскрипт Ольга Синица.xlsx", data.getvalue())
        self.assertEqual(status, "done")
        self.assertIn("прочитан только первый лист", text)
        self.assertHidden(text, "Ольга", "Образцов", "Үлгібай", "050312500123")

    def test_first_row_of_table_without_header_is_not_quoted(self):
        rows = [["Образцов Нурлан", "050312500123", 87000000000, "Как взять академический отпуск?"], ["Синица Ольга", "", "", "Как?"]]
        status, text = self.seen("rules_answers", "questions", "вопросы.xlsx", book(("Лист", rows)))
        self.assertEqual(status, "failed")
        self.assertIn("не найдены колонки", text)
        self.assertHidden(text, "Образцов", "050312500123", "87000000000")

    def test_signature_and_unusual_numbers_in_question(self):
        rows = [["Вопрос"], ["Как взять академический отпуск? С уважением, Төлеген Арман"], ["Это Синица Ольга, как пересдать экзамен?"],
                ["Когда пересдача у Нурлан Ермек?"], ["Как получить справку? 7000000000 или +7.700.000.00.01"],
                ["Как получить дубликат? 050312–500123 или 312500123"]]
        status, text = self.seen("rules_answers", "questions", "вопросы.xlsx", book(("Лист", rows)))
        self.assertEqual(status, "done")
        self.assertHidden(text, "Төлеген", "Арман", "Ольга", "Ермек", "7000000000", "00.01", "500123")

    def test_file_of_documents_keeps_its_name(self):
        folder = Path(tempfile.mkdtemp())
        for name in ("Служебная Записка.docx", "Состав Комиссии.docx"):
            self.assertEqual(_unique(folder, self.runner.agents["accreditation_file"], "files", name).name, name)

    def test_ordinary_words_are_not_people(self):
        for text in ("О ПРЕДОСТАВЛЕНИИ АКАДЕМИЧЕСКОГО ОТПУСКА", "Факультет Цифровых Технологий", "Чем отличается СРО от СРОП?",
                     "О переводе в Евразийский Национальный Университет", "с 01.02.2027–01.03.2027", "Как зайти в Google Classroom?",
                     "Кокшетауский университет имени Абая Мырзахметова", "Когда Рождественские каникулы?", "инвентарный 123456789"):
            self.assertEqual(hide(text, lone=True, pairs=True), text)


class LimitsTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "a.xlsx"

    def test_stray_value_in_last_column_is_named(self):
        sheet = openpyxl.Workbook()
        sheet.active.append(["Название"])
        sheet.active["XFD2"] = 1
        sheet.save(self.path)
        with self.assertRaisesRegex(InputError, "в строке 2 есть значение в столбце № 16384"):
            read_rows(self.path)

    def test_text_in_one_endless_line_is_refused(self):
        path = self.path.with_suffix(".txt")
        path.write_text("слово " * 20_000, encoding="utf-8")
        with self.assertRaisesRegex(InputError, "одним абзацем"):
            read_blocks(path)

    def test_long_line_of_regulation_is_fast(self):
        started = time.monotonic()
        for text in ("." * 90_000, "1 " * 45_000, "1.1." * 22_000):
            split("Правила.txt", [Block(text, "строка 1")])
            values(text)
        stem("а" * 90_000, False)
        self.assertLess(time.monotonic() - started, 20)


if __name__ == "__main__":
    unittest.main()
