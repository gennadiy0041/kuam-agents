"""Чтение выгрузок XLSX и CSV. Заголовки ищутся по смыслу: системы вуза называют колонки по-разному."""

from __future__ import annotations

import csv
import datetime as dt
import io
import math
import re
import zipfile
import zlib
from bisect import bisect_right
from collections import Counter
from decimal import ROUND_HALF_UP, Decimal
from itertools import dropwhile, islice
from pathlib import Path

from .contract import Column, InputError
from .privacy import hide

MAX_ROWS = 200_000
MAX_CELL = 1_000_000                 # в выгрузках статей список авторов бывает длиннее обычного предела CSV
MAX_UNPACKED = 300 * 1024 * 1024
LAST_ROW = 1_048_576                 # больше строк в листе Excel не бывает: такой номер пишут только в испорченном файле
MAX_CELLS = 10_000_000               # вместе с пустыми: закрашенные до конца листа строки читаются долго
MAX_COLUMNS = 2_000                  # значение правее — случайная запись в последнем столбце листа
CYRILLIC = "kz1048"                  # cp1251 с казахскими буквами; русский текст в них одинаков
ROW = "_row"      # номер строки в исходном файле: нужен для ссылки на источник


def norm(value) -> str:
    """Приведение заголовков и названий к виду для сравнения."""
    text = str(value if value is not None else "").strip().lower().replace("ё", "е")
    simple = re.sub(r"[\s_./\\№#:;,()\"'«»–—-]+", " ", text).strip()
    return simple or ("№" if "№" in text else "")


def read_table(path: Path, columns: tuple[Column, ...], merged_numbers: bool = False) -> list[dict]:
    """Прочитать таблицу и вернуть строки со стандартными ключами и номером строки в поле _row."""
    raw = _rows(path, merged_numbers, fill_header=True)
    header_index, mapping = _find_header(raw, columns, path)
    header = {key: norm(raw[header_index][1][i]) for key, i in mapping.items()}
    rows = []
    for number, cells in raw[header_index + 1:]:
        item = {key: (cells[i] if i < len(cells) else None) for key, i in mapping.items()}
        filled = {key: text for key, v in item.items() if (text := norm(v))}
        repeated = sum(text == header[key] for key, text in filled.items())
        if repeated == len(filled) or repeated > 1:
            continue                       # пустая строка, второй этаж шапки или шапка, повторённая на новой странице
        item = {k: (v.strip() if isinstance(v, str) else v) for k, v in item.items()}
        for col in columns:
            item.setdefault(col.key, None)
        item[ROW] = number
        rows.append(item)
    if not rows:
        raise InputError(f"В файле «{path.name}» есть заголовки, но нет строк с данными.")
    return rows


def _find_header(raw, columns, path: Path) -> tuple[int, dict[str, int]]:
    best_index, best_map = 0, {}
    for index, (_, cells) in enumerate(raw[:20]):
        names = [norm(c) for c in cells]
        mapping: dict[str, int] = {}
        for col in columns:
            for variant in (norm(v) for v in (col.title, col.key, *col.aliases)):
                hit = next((i for i, n in enumerate(names) if n == variant and i not in mapping.values()), None)
                if hit is not None:
                    mapping[col.key] = hit
                    break
        if len(mapping) > len(best_map):
            best_index, best_map = index, mapping
    missing = [c.title for c in columns if c.required and c.key not in best_map]
    if missing:
        # чужие ячейки не показываем: в файле без шапки первая строка — это уже ФИО и ИИН
        found = ", ".join(c.title for c in columns if c.key in best_map) or "нужных нет"
        raise InputError(f"В файле «{path.name}» не найдены колонки: {', '.join(missing)}. "
                         f"Найденные заголовки: {found}. Переименуйте колонки или возьмите образец из демонстрации.")
    return best_index, best_map


def read_rows(path: Path, merged_numbers: bool = False) -> list[tuple[int, list]]:
    """Все ячейки файла с номерами строк: для таблиц с произвольными колонками и поиска лишних сведений.

    Текст и дата из ячейки, объединённой по высоте, относятся к каждой её строке: кафедра, срок, ФИО. Число
    по умолчанию не повторяем: «50 студентов» на три строки — это общее количество. Если числа в файле — номера,
    а не количества, агент передаёт merged_numbers=True.
    """
    return _rows(path, merged_numbers, fill_header=False)


def _rows(path: Path, merged_numbers: bool, fill_header: bool) -> list[tuple[int, list]]:
    suffix = path.suffix.lower()
    if suffix == ".xlsx":
        rows = _read_xlsx(path, merged_numbers, fill_header)
    elif suffix == ".csv":
        rows = _read_csv(path)
    else:
        raise InputError(f"Файл «{path.name}»: нужен формат XLSX или CSV. "
                         "Старый XLS откройте в Excel и сохраните как XLSX.")
    if not rows:
        raise InputError(f"Файл «{path.name}» пустой.")
    return rows


def check_zip(path: Path) -> None:
    """XLSX и DOCX — это ZIP: защищаемся от «бомб» и битых файлов до разбора."""
    try:
        with zipfile.ZipFile(path) as z:
            if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED:
                raise InputError(f"Файл «{path.name}» слишком большой после распаковки.")
    except zipfile.BadZipFile as exc:
        raise InputError(f"Файл «{path.name}» повреждён или защищён паролем. "
                         "Откройте его, снимите пароль и сохраните заново.") from exc


def _read_xlsx(path: Path, merged_numbers: bool, fill_header: bool) -> list[tuple[int, list]]:
    book = _open_book(path)
    rows = []
    try:
        sheet, *others = _sheets(book, path)
        sheet.reset_dimensions()                 # размер листа, записанный другой программой, бывает неверным
        seen = [0]
        for number, cells in _walk(sheet, path, seen):
            if cells := _clean(cells):
                if len(cells) > MAX_COLUMNS:
                    raise InputError(f"В файле «{path.name}» в строке {number} есть значение в столбце № {len(cells)}. "
                                     "Похоже, это случайная запись: удалите её и загрузите файл ещё раз.")
                rows.append((number, cells))
                _check_size(rows, path)
        if not rows and (filled := _filled(others, path, seen)):
            places = ", ".join(str(book.worksheets.index(s) + 1) for s in filled)               # название листа бывает ФИО
            raise InputError(f"В файле «{path.name}» первый лист пустой. Данные есть на листах № {places}. "
                             "Перенесите нужную таблицу на первый лист.")
        areas = _merged(path, sheet)
        if sum(min(bottom - top, len(rows)) for _, top, _, bottom in areas) > MAX_CELLS:
            raise InputError(f"В файле «{path.name}» слишком много объединённых ячеек. Скопируйте данные в новую книгу.")
        _fill_merged(rows, areas, merged_numbers, fill_header)
    except InputError:
        raise
    except (SyntaxError, LookupError, ValueError, OSError, EOFError, zipfile.BadZipFile, zlib.error) as exc:
        raise InputError(_BROKEN_BOOK.format(path.name)) from exc                      # лист внутри файла обрезан
    finally:
        book.close()
    return rows


_BROKEN_BOOK = "Файл «{}» не открывается как таблица Excel. Сохраните его в Excel заново как «Книга Excel (*.xlsx)»."


def _open_book(path: Path):
    import openpyxl
    check_zip(path)
    try:
        # из памяти: openpyxl не закрывает файл, который не смог открыть, и отклонённую копию нельзя удалить
        return openpyxl.load_workbook(io.BytesIO(path.read_bytes()), read_only=True, data_only=True)
    except Exception as exc:
        raise InputError(_BROKEN_BOOK.format(path.name)) from exc


def _sheets(book, path: Path) -> list:
    """Листы с ячейками. Первым идёт тот, который человек видит первым: скрытый справочник не считается."""
    if not book.worksheets:                      # только диаграммы или «строгий» формат Open XML
        raise InputError(_BROKEN_BOOK.format(path.name))
    return sorted(book.worksheets, key=lambda sheet: sheet.sheet_state != "visible")


def _walk(sheet, path: Path, seen: list[int]):
    """Строки листа с номерами. Маленький испорченный файл может заявить миллиарды пустых ячеек: такой не читаем.

    seen — сколько ячеек уже прочитано во всей книге: предел общий, а не для каждого листа.
    """
    for number, cells in enumerate(sheet.iter_rows(values_only=True), start=1):
        seen[0] += len(cells) + 1
        if number > LAST_ROW or seen[0] > MAX_CELLS:
            raise InputError(f"В файле «{path.name}» слишком большой лист, почти весь пустой. "
                             "Скопируйте строки с данными в новую книгу и загрузите её.")
        yield number, cells


def _filled(sheets: list, path: Path, seen: list[int]) -> list:
    return [s for s in sheets if any(cell is not None for _, row in _walk(s, path, seen) for cell in row)]


def _clean(cells) -> list:
    """Ячейки строки без пустого хвоста: закрашенные колонки тянутся до конца листа."""
    cells = [c.replace("_x000D_", "").replace("\r", "") if isinstance(c, str) and ("_x000D_" in c or "\r" in c) else c
             for c in cells]                     # так Excel хранит возврат каретки внутри ячейки
    while cells and cells[-1] in (None, ""):
        cells.pop()
    return cells


def _check_size(rows: list, path: Path) -> None:
    if len(rows) > MAX_ROWS:
        raise InputError(f"В файле «{path.name}» больше {MAX_ROWS} строк. Разделите выгрузку на части.")


def _merged(path: Path, sheet) -> list[tuple[int, int, int, int]]:
    """Объединённые ячейки. При построчном чтении openpyxl их не отдаёт, поэтому берём из самого листа."""
    from openpyxl.utils.cell import range_boundaries
    with zipfile.ZipFile(path) as z:
        xml = z.read(sheet._worksheet_path.lstrip("/"))
    tail = xml[max(xml.rfind(b"</sheetData>"), 0):]
    return [range_boundaries(ref.decode())
            for ref in re.findall(rb"""mergeCell\s[^>]*?ref=["']([A-Z]+\d+:[A-Z]+\d+)""", tail)]


def _fill_merged(rows: list[tuple[int, list]], areas: list[tuple[int, int, int, int]], numbers: bool,
                 fill_header: bool) -> None:
    by_number, order = dict(rows), [number for number, _ in rows]
    header = None if fill_header else _two_storey_header(rows, areas)
    for left, top, _, bottom in areas:
        first = by_number.get(top, [])
        value = first[left - 1] if left <= len(first) else None
        if left > MAX_COLUMNS or bottom == top or top == header or value is None or (not numbers and to_decimal(value) is not None):
            continue
        for number in order[bisect_right(order, top):bisect_right(order, bottom)]:
            cells = by_number[number]
            cells += [None] * (left - len(cells))
            if cells[left - 1] is None:
                cells[left - 1] = value


def _two_storey_header(rows: list[tuple[int, list]], areas: list[tuple[int, int, int, int]]) -> int | None:
    """Номер строки, где «Язык» стоит над «Рус» и «Каз». Все строки выше неё короче: это название отчёта."""
    wide = {top for left, top, right, bottom in areas if right > left and top == bottom}
    longest = 0
    for number, cells in rows[:20]:
        filled = sum(c is not None for c in cells)
        if number in wide and filled > max(longest, 1):
            return number
        longest = max(longest, filled)
    return None


def other_sheets(path: Path) -> list[str]:
    """Непустые листы, кроме прочитанного: агенты читают только первый, об остальных нужно сказать.

    В книге «лист на студента» название листа — это ФИО, поэтому похожее на имя закрыто.
    """
    if path.suffix.lower() != ".xlsx":
        return []
    book = _open_book(path)
    try:
        return [hide(s.title, lone=True, pairs=True) for s in _filled(_sheets(book, path)[1:], path, [0])]
    finally:
        book.close()


def decode(data: bytes) -> str | None:
    """Текст файла в UTF-8, UTF-16 или старой кодировке Windows. None — кодировка другая."""
    encodings = ["utf-16"] if data.startswith((b"\xff\xfe", b"\xfe\xff")) else ["utf-8-sig", CYRILLIC]
    for encoding in encodings:
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        return None if "\0" in text else text.replace("\r\n", "\n")
    return None


def _read_csv(path: Path) -> list[tuple[int, list]]:
    text = decode(path.read_bytes())
    if text is None:
        raise InputError(f"Файл «{path.name}»: не удалось определить кодировку. Сохраните как CSV UTF-8.")
    csv.field_size_limit(MAX_CELL)
    rows = []
    try:
        for number, row in enumerate(csv.reader(io.StringIO(text), delimiter=_delimiter(text)), start=1):
            if any(c.strip() for c in row):
                rows.append((number, row))
                _check_size(rows, path)
    except csv.Error as exc:
        raise InputError(f"Файл «{path.name}» не читается как CSV. Откройте его в Excel и сохраните как XLSX.") from exc
    if _open_quote(text, rows):
        raise InputError(f"Файл «{path.name}», строка {rows[-1][0]}: кавычка открыта и не закрыта, поэтому строки ниже "
                         "слились в одну. Исправьте кавычку или сохраните таблицу как XLSX.")
    return rows


def _open_quote(text: str, rows: list[tuple[int, list]]) -> bool:
    """Кавычка открыта и не закрыта до конца файла: в последнее значение попали все строки ниже неё."""
    last = rows[-1][1][-1] if rows else ""
    return "\n" in last and text.endswith(last[-50:])


def _delimiter(text: str) -> str:
    """Разделитель, при котором больше всего строк имеют одинаковое число колонок: над шапкой бывает заголовок отчёта.

    «Столы, стулья» и «Столы; стулья» — это текст одной колонки. Знак с пробелом считаем разделителем, только если
    другого нет и все строки делятся им одинаково.
    """
    def score(mark: str, spaced: bool) -> tuple[float, int]:
        rows = (row for row in csv.reader(io.StringIO(text), delimiter=mark) if any(c.strip() for c in row))
        widths = [1 + sum(spaced or mark in "\t|" or not c.startswith(" ") for c in row[1:]) for row in islice(rows, 50)]
        table = list(dropwhile(lambda w: w == 1, widths))
        if not table or table.count(1) * 2 > len(table) or (spaced and len(set(widths)) > 1):
            return 0, 1
        width, times = max(((w, n) for w, n in Counter(table).items() if w > 1), key=lambda x: (x[1], x[0]))
        return times / len(widths), width
    for spaced in (False, True):
        best = max(";,\t|", key=lambda mark: score(mark, spaced))
        if score(best, spaced)[1] > 1:
            return best
    return "\x1f"                                 # в файле одна колонка


_NUMBER = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:E[+-]\d+)?", re.I)      # «12E3» — это код группы, а не 12 000
_GROUPS = re.compile(r"[+-]?\d{1,3}(?:(?:,\d{3}){2,}|(?:\.\d{3}){2,})")   # «1,234,567»


def to_decimal(value) -> Decimal | None:
    """«1 234,50 ₸» → 1234.50. None, если это не число."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, Decimal)):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(_plain(value)) if math.isfinite(value) else None
    text = re.sub(r"[\s\u00a0\u202f']|тенге|тг\.?|₸|kzt|%", "", str(value), flags=re.I).replace("−", "-")
    if _GROUPS.fullmatch(text):
        text = re.sub("[,.]", "", text)
    elif "," in text and "." in text:
        decimal_is_dot = text.rfind(".") > text.rfind(",")
        text = text.replace(",", "") if decimal_is_dot else text.replace(".", "").replace(",", ".")
    else:
        text = text.replace(",", ".")
    return Decimal(text) if _NUMBER.fullmatch(text) else None


def _plain(value: float) -> str:
    """15 значащих цифр, как показывает Excel: формула «=0,1*3» хранит в файле 0.30000000000000004."""
    return f"{value:.15g}"


_TIME = r"(?:[ T,]+\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?: ?[AP]M)?(?: ?(?:Z|(?:GMT|UTC)?[+-]\d[\d:]*))?)?"
_YEAR = r"(?:\s*(?:г|года|ж|жыл|жылы|жылғы)\.?)?"
_DATES = (re.compile(r"(?P<d>\d{1,2})(?P<s>[./-])(?P<m>\d{1,2})(?P=s)(?P<y>\d{4})" + _YEAR + _TIME),
          re.compile(r"(?P<y>\d{4})(?P<s>[/-])(?P<m>\d{1,2})(?P=s)(?P<d>\d{1,2})" + _TIME),
          re.compile(r"(?P<d>\d{1,2})\.(?P<m>\d{1,2})\.(?P<y>\d{2})" + _YEAR),
          re.compile(r"(?P<d>\d{1,2})\s+(?P<word>[^\W\d_]+)\s+(?P<y>\d{4})" + _YEAR))
_MONTHS = (("янв", "қаң"), ("фев", "ақп"), ("мар", "нау"), ("апр", "сәу"), ("мая", "май", "мам"), ("июн", "мау"),
           ("июл", "шіл"), ("авг", "там"), ("сен", "қыр"), ("окт", "қаз"), ("ноя", "қар"), ("дек", "жел"))
_EXCEL_DAYS = range(36526, 73051)                 # дни с 30.12.1899: с 2000 по 2099 год


def to_date(value) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    text = str(value or "").strip()
    if re.fullmatch(r"\d{5}(?:[.,]\d+)?", text):          # в Excel у ячейки снят формат даты: 46398 → 11.01.2027
        days = int(text[:5])
        return dt.date(1899, 12, 30) + dt.timedelta(days) if days in _EXCEL_DAYS else None
    for pattern in _DATES:
        if hit := pattern.fullmatch(text):
            found = hit.groupdict()
            year = int(found["y"]) + (2000 if len(found["y"]) == 2 else 0)
            word = (found.get("word") or "").lower()
            month = found.get("m") or next((i for i, m in enumerate(_MONTHS, start=1) if word.startswith(m)), 0)
            try:
                return dt.date(year, int(month), int(found["d"]))
            except ValueError:
                return None
    return None


def to_text(value) -> str:
    """Значение ячейки как текст: 2024.0 → «2024», дата → «05.11.2026»."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, float):
        return _plain(value)
    if isinstance(value, (dt.datetime, dt.date)):
        return value.strftime("%d.%m.%Y")
    return str(value).strip()


def number(value, digits: int = 0) -> str:
    """1234567.5 → «1 234 568» с неразрывными пробелами, дробная часть через запятую."""
    quantum = Decimal(1).scaleb(-digits)
    text = f"{Decimal(str(value)).quantize(quantum, rounding=ROUND_HALF_UP) + 0:,}"         # + 0 убирает «-0»
    return text.replace(",", "\u00a0").replace(".", ",")


def money(value) -> str:
    return f"{number(value)}\u00a0₸"


def plural(n: int, one: str, few: str, many: str) -> str:
    """5 → «5 договоров»."""
    tens, units = abs(n) % 100, abs(n) % 10
    if 11 <= tens <= 14 or units == 0 or units >= 5:
        word = many
    else:
        word = one if units == 1 else few
    return f"{n}\u00a0{word}"
