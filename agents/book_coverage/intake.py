"""Чтение входных файлов. Строка, которую нельзя разобрать, попадает в список problems, а не теряется."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import replace
from pathlib import Path
from typing import NamedTuple

from kuam_core.contract import Column, InputError
from kuam_core.docs import read_blocks
from kuam_core.tables import ROW, norm, read_rows, read_table, to_date, to_decimal, to_text

from .parse import (EXTRA, FIELDS, MAIN, SECTIONS, Book, assemble, catalogue_book, code_key, fold, named,
                    parse_record, program_key, read_syllabus, strip_number)
from .rules import Decision, Edition, Entry, Group, Unit, languages

FUND = (
    Column("id", "Инвентарный номер", ("ID", "ID записи", "ID фонда", "инв. номер", "инв. №", "инвентарный №",
                                       "номер записи", "түгендеу нөмірі", "инвентарлық нөмірі")),
    Column("author", "Автор", ("авторы", "автор(ы)", "авторлар", "авторлары")),
    Column("title", "Название", ("заглавие", "наименование", "название книги", "название издания",
                                 "наименование книги", "атауы", "кітап атауы", "кітаптың атауы")),
    Column("year", "Год издания", ("год", "год изд.", "жылы", "шыққан жылы", "басылған жылы")),
    Column("language", "Язык", ("язык издания", "язык изд.", "язык текста", "тілі", "басылым тілі")),
    Column("copies", "Экземпляров", (
        "количество экземпляров", "кол-во экземпляров", "число экземпляров", "экземпляры", "количество экз",
        "кол-во экз", "кол. экз.", "экз", "количество", "кол-во", "дана саны", "данасы", "саны"), False),
    Column("isbn", "ISBN", required=False),
    Column("received", "Дата поступления", ("поступление", "дата приобретения", "түскен күні", "келіп түскен күні"),
           False),
    Column("program", "ОП", ("образовательная программа", "код ОП", "БББ", "білім беру бағдарламасы"), False),
)
EBS = (
    Column("author", "Автор", ("авторы", "автор(ы)", "авторлар", "авторлары")),
    Column("title", "Название", ("заглавие", "наименование", "название издания", "атауы", "кітап атауы")),
    Column("year", "Год издания", ("год", "год изд.", "жылы", "шыққан жылы")),
    Column("language", "Язык", ("язык издания", "тілі")),
    Column("until", "Доступ до", ("срок доступа", "доступ", "действует до", "срок действия")),
    Column("link", "Ссылка", ("адрес", "url"), False),
    Column("isbn", "ISBN", required=False),
)
STUDENTS = (
    Column("code", "Код дисциплины", ("код", "шифр", "пән коды"), False),
    Column("name", "Дисциплина", ("наименование дисциплины", "название дисциплины", "пән", "пән атауы"), False),
    Column("program", "ОП", ("образовательная программа", "код ОП", "БББ", "білім беру бағдарламасы"), False),
    Column("language", "Язык обучения", ("язык", "отделение", "оқыту тілі", "тілі")),
    Column("students", "Студентов", ("количество студентов", "кол-во студентов", "число студентов", "контингент",
                                      "количество обучающихся", "численность", "студенттер саны",
                                      "білім алушылар саны")),
)
REFERENCES = (
    Column("name", "Дисциплина", ("наименование дисциплины", "название дисциплины", "пән", "пән атауы")),
    Column("language", "Язык обучения", ("язык", "отделение", "оқыту тілі", "тілі")),
    Column("record", "Библиографическая запись", ("запись", "литература", "источник", "библиографическое описание",
                                                  "әдебиет")),
    Column("code", "Код дисциплины", ("код", "шифр", "пән коды"), False),
    Column("program", "ОП", ("образовательная программа", "код ОП", "БББ", "білім беру бағдарламасы"), False),
    Column("kind", "Вид", ("вид литературы", "тип литературы", "түрі", "әдебиет түрі"), False),
)
DECISIONS = (
    Column("record", "Запись из силлабуса", ("запись",)),
    Column("id", "ID фонда", ("ID",)),
    Column("decision", "Решение"),
    Column("edition", "Издание в фонде", required=False),
    Column("date", "Дата", required=False),
)
WORDS = (Column("kind", "Значение"), Column("phrase", "Фраза"))

_TOTAL = re.compile(r"(?:итого|всего|барлыгы|жиыны|total)\b")
_FOREVER = re.compile(r"бессрочн|постоянн|мерзимсиз|открытый доступ")
_LOST_LETTERS = re.compile(r"\w\?\w|(?<!\w)\?\w\w")
NO_LANGUAGE = "не указан язык обучения"


class Problem(NamedTuple):
    place: str
    text: str
    reason: str


class Intake:
    """Один проход чтения: словарь заголовков, дата запуска и общий список проблем."""

    def __init__(self, words_path: Path, today: dt.date):
        self.today, self.has_copies = today, True
        self.problems: list[Problem] = []
        self.notes: list[str] = []
        self.units: dict[tuple, Unit] = {}
        self.words: dict[str, str] = {}
        for row in read_table(words_path, WORDS):
            kind = fold(row["kind"])
            if kind not in (*FIELDS, *SECTIONS, "город"):
                raise InputError(f"«{words_path.name}», строка {row[ROW]}: неизвестное значение «{row['kind']}».")
            self.words[fold(row["phrase"])] = kind

    def problem(self, place: str, text: str, reason: str) -> None:
        self.problems.append(Problem(place, text[:300], reason))

    def rows(self, path: Path, columns, merged: tuple[str, ...] = (), needed: str = "") -> list[dict]:
        """Строки таблицы текстом. Строка-итог и полный повтор в расчёт не идут, но остаются на виду.

        merged — колонки, которые в объединённых ячейках Excel заполнены только в первой строке дисциплины;
        needed — колонка, без которой значение сверху не берётся.
        """
        table, whole = read_table(path, columns), _whole_rows(path)
        seen, result, repeats, damaged, inherited = {}, [], 0, 0, 0
        for row in table:
            cells = {c.key: to_text(row[c.key]) for c in columns}
            filled = [c for c in cells.values() if c]
            place, text = f"{path.name}, строка {row[ROW]}", " | ".join(filled)
            if _is_total(filled):
                self.problem(place, text, "похоже на строку-итог, в расчёт не взята")
                continue
            if len(filled) > 2 and all(_count(c) is not None for c in filled):
                self.problem(place, text, "одни числа: номера колонок или итог, в расчёт не взята")
                continue
            if merged and result and cells[needed] and not (cells["name"] or cells["code"]):
                cells |= {key: cells[key] or result[-1][key] for key in merged}
                inherited += 1
            same = (*cells.values(), *whole[row[ROW]])
            if same in seen:
                repeats += 1
                self.problem(place, text, f"полностью повторяет строку {seen[same]}, учтена один раз")
                continue
            seen[same] = row[ROW]
            if any(_LOST_LETTERS.search(c) for c in filled if "://" not in c):
                damaged += 1
                self.problem(place, text, "вместо букв стоят знаки «?», книга может не найтись")
            result.append({**cells, "place": place, "text": text, "row": row[ROW]})
        if inherited:
            self.notes.append(f"«{path.name}»: строк с пустой дисциплиной {inherited}, она взята из строки выше, "
                              "как в объединённых ячейках.")
        if repeats:
            self.notes.append(f"«{path.name}»: одинаковых строк {repeats}, каждая учтена один раз. Если это разные "
                              "экземпляры или группы студентов, добавьте колонку, по которой их видно.")
        if damaged:
            self.notes.append(f"«{path.name}»: строк, где вместо букв стоят знаки «?»: {damaged}. Такие книги агент "
                              "мог не найти и зря предложить к закупке. Выгрузите файл заново как XLSX или CSV UTF-8.")
        return result

    # ---------- литература ----------
    def literature(self, syllabi: list[Path], lists: list[Path]) -> tuple[dict[tuple, Unit], list[Entry]]:
        raw = [item for path in syllabi for item in self._syllabus(path)]
        raw += [item for path in lists for item in self._references(path)]
        entries, seen = [], {}
        for unit, kind, text, place in raw:
            text = strip_number(text)
            key = (unit.key, fold(text))
            if key in seen:
                self.problem(place, text, f"запись уже есть в этой дисциплине ({seen[key]}), учтена один раз")
                continue
            seen[key] = place
            book, trouble = parse_record(text, self.today.year + 1, self.words)
            entries.append(Entry(unit, kind, text, place, book, trouble if unit.language else NO_LANGUAGE))
        return self.units, entries

    def _by_language(self, code: str, name: str, program: str, language: str) -> list[Unit]:
        """Дисциплина на каждом языке обучения. Она остаётся в карте и тогда, когда литературы у неё нет."""
        units = [Unit(code, name, program, one) for one in sorted(languages(language)) or [""]]
        return [self.units.setdefault(unit.key, unit) for unit in units]

    def _syllabus(self, path: Path) -> list[tuple]:
        about, items, skipped = read_syllabus(read_blocks(path), self.words)
        person = named(path.stem.replace("_", " "))      # ФИО из имени файла не должно попасть в карту и черновики
        name = about.get("дисциплина") or ("без названия" if person else path.stem)
        file = f"силлабус «{name}»" if person else path.name
        if not items:
            self.problem(file, name, "не найден раздел литературы: проверьте заголовок «Основная литература»")
        for why in dict.fromkeys(why for _, why in skipped):
            places = [place for place, reason in skipped if reason == why]
            self.problem(f"{file}, {places[0]}", f"строк: {len(places)}, текст не показан", why)
        units = self._by_language(about.get("код", ""), name, about.get("программа", ""), about.get("язык", ""))
        return [(unit, kind, text, f"{file}, {place}") for unit in units for kind, text, place in items]

    def _references(self, path: Path) -> list[tuple]:
        raw, unknown_kind = [], 0
        for row in self.rows(path, REFERENCES, ("name", "code", "program", "language", "kind"), "record"):
            if not (row["name"] or row["code"]):
                self.problem(row["place"], row["text"], "нет дисциплины")
                continue
            units = self._by_language(row["code"], row["name"] or row["code"], row["program"], row["language"])
            if not row["record"]:
                self.problem(row["place"], row["text"], "нет библиографической записи")
                continue
            kind = EXTRA if fold(row["kind"]).startswith(("доп", "косымша")) else MAIN
            unknown_kind += kind == MAIN and not fold(row["kind"]).startswith(("осн", "обяз", "негизги", "миндетти"))
            lines = [(kind, line, f"строка {row['row']}", True) for line in row["record"].split("\n") if line.strip()]
            raw += [(unit, kind, text, f"{path.name}, {place}") for unit in units for _, text, place in assemble(lines)]
        if unknown_kind:
            self.notes.append(f"«{path.name}»: вид литературы не указан, строк {unknown_kind}. Они посчитаны как "
                              "основная литература, для неё норма экземпляров выше.")
        return raw

    # ---------- фонд и ЭБС ----------
    def fund(self, path: Path) -> tuple[list[Edition], list[dict]]:
        rows, editions, owners = self.rows(path, FUND), {}, {}
        self.has_copies = any(r["copies"] for r in rows)    # без этой колонки каждая строка — один экземпляр
        for r in rows:
            r["copies"], r["received"] = _count(r["copies"]) if self.has_copies else 1, to_date(r["received"])
            if not r["title"]:
                self.problem(r["place"], r["text"], "нет названия книги, строка не учтена")
                r["copies"] = 0
                continue
            uncounted = r["copies"] is None
            if uncounted:
                self.problem(r["place"], r["text"], "число экземпляров не указано или не разобрано")
                r["copies"] = 0
            book = catalogue_book(r["author"], r["title"], r["year"], r["isbn"], self.words)
            langs, number = languages(r["language"]), r["id"] or f"строка {r['row']}"
            key = (book.title, book.volume, book.kind, book.year, book.authors, langs)
            edition = editions.setdefault(key, Edition(book, _label(r, book), langs, [], r["place"]))
            edition.book = replace(edition.book, isbns=edition.book.isbns | book.isbns)
            edition.copies += r["copies"]
            edition.uncounted |= uncounted
            if number not in edition.ids:
                edition.ids.append(number)
            if owners.setdefault(number, key) != key:
                self.problem(r["place"], r["text"], f"номер {number} уже стоит у другой книги")
        return list(editions.values()), rows

    def ebs(self, path: Path) -> list[Edition]:
        result = []
        for r in self.rows(path, EBS):
            if not r["title"]:
                self.problem(r["place"], r["text"], "нет названия издания, строка не учтена")
                continue
            until = dt.date.max if _FOREVER.search(fold(r["until"])) else to_date(r["until"])
            if until is None:
                self.problem(r["place"], r["text"], "не разобран срок доступа, доступ не засчитан")
            book = catalogue_book(r["author"], r["title"], r["year"], r["isbn"], self.words)
            label = _label(r, book)
            result.append(Edition(book, label, languages(r["language"]), [r["link"] or f"ЭБС: {label}"],
                                  r["place"], electronic=True, until=until))
        return result

    # ---------- контингент и решения ----------
    def students(self, path: Path) -> list[Group]:
        result = []
        for r in self.rows(path, STUDENTS, ("code", "name", "program"), "language"):
            count, langs = _count(r["students"]), languages(r["language"])
            if count is None or len(langs) != 1 or not (r["code"] or r["name"]):
                self.problem(r["place"], r["text"], "нужны дисциплина, один язык обучения и целое число студентов")
                continue
            result.append(Group(r["row"], code_key(r["code"]), fold(r["name"]), program_key(r["program"]), *langs,
                                count))
        return result

    def decisions(self, path: Path) -> list[dict]:
        """Решения библиотекаря. Пустое решение означает, что пару ещё не смотрели."""
        result = []
        for r in self.rows(path, DECISIONS):
            answer = fold(r["decision"])
            if answer in ("да", "нет"):
                result.append({"record": fold(strip_number(r["record"])), "id": r["id"], "edition": fold(r["edition"]),
                               "approved": answer == "да", "date": r["date"] or f"{self.today:%d.%m.%Y}"})
            elif answer:
                self.problem(r["place"], r["text"], "в колонке «Решение» нужно «да» или «нет»")
        return result


def by_record(decisions: list[dict]) -> dict[str, dict[str, Decision]]:
    result: dict[str, dict[str, Decision]] = {}
    for d in decisions:
        result.setdefault(d["record"], {})[d["id"]] = Decision(d["approved"], d["edition"])
    return result


def _whole_rows(path: Path) -> dict[int, tuple]:
    """Строки целиком, без номера по порядку. Зал или группа могут стоять в колонке, которую агент не читает."""
    raw, counters = read_rows(path), set()
    for _, cells in raw[:20]:
        counters |= {i for i, c in enumerate(cells) if norm(c) in ("№", "п п", "р с")}
    return {number: tuple(to_text(c) for i, c in enumerate(cells) if i not in counters) for number, cells in raw}


def _is_total(filled: list[str]) -> bool:
    """«Итого | 60» — итог, а дисциплина «Total Quality Management» — нет: рядом с ней нет числа."""
    return len(filled) <= 3 and any(_TOTAL.match(fold(c)) for c in filled) \
        and (len(filled) == 1 or any(_count(c) is not None for c in filled))


def _count(text: str) -> int | None:
    value = to_decimal(re.sub(r"\s*(?:экз|чел|шт|дана)[\w.]*$", "", text))
    return int(value) if value is not None and value >= 0 and value == int(value) else None


def _label(row: dict, book: Book) -> str:
    author = row["author"].rstrip(". ")
    langs = ", ".join(sorted(languages(row["language"]))) or "язык не указан"
    return f"{author + '. ' if author else ''}{row['title'].rstrip('. ')}. {book.year or 'без года'}, {langs}"
