"""Чтение документов DOCX, PDF и TXT с сохранением места в тексте."""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path

from .contract import InputError
from .tables import check_zip, decode


@dataclass(frozen=True)
class Block:
    text: str
    place: str            # «абзац 12», «таблица 2, строка 3», «с. 4»
    cells: tuple[str, ...] = ()   # строка таблицы Word: каждая графа на своём месте, абзацы внутри неё сохранены


def read_blocks(path: Path) -> list[Block]:
    suffix = path.suffix.lower()
    if suffix == ".docx":
        blocks = _docx(path)
    elif suffix == ".pdf":
        blocks = _pdf(path)
    elif suffix in (".txt", ".md"):
        blocks = _txt(path)
    else:
        raise InputError(f"Файл «{path.name}»: нужен формат DOCX, PDF или TXT. Старый DOC сохраните в Word как DOCX.")
    if not blocks:
        raise InputError(f"В файле «{path.name}» нет текста.")
    if len(blocks) > MAX_BLOCKS:
        raise InputError(f"В файле «{path.name}» больше {MAX_BLOCKS} абзацев. Разделите документ на части.")
    if long := next((b for b in blocks if len(b.text) > MAX_LINE), None):
        raise InputError(f"В файле «{path.name}» весь текст записан одним абзацем ({long.place}). Разбейте его на абзацы.")
    return blocks


def read_text(path: Path) -> str:
    return "\n".join(b.text for b in read_blocks(path))


def _docx(path: Path) -> list[Block]:
    import docx
    check_zip(path)
    try:
        document = docx.Document(io.BytesIO(path.read_bytes()))          # из памяти: отклонённый файл не остаётся занятым
    except Exception as exc:
        raise InputError(f"Файл «{path.name}» не открывается как документ Word. "
                         "Сохраните его в Word заново в формате DOCX.") from exc
    blocks, p, t = [], 0, 0
    for element in _inside(document.element.body, "p", "tbl"):
        if element.tag.endswith("}p"):
            p += 1
            if text := _text(element).strip():
                blocks.append(Block(text, f"абзац {p}"))
        else:
            t += 1
            for r, (cells, short) in enumerate(_table(element), start=1):
                text = " | ".join(short)
                if text.strip(" |"):
                    blocks.append(Block(text, f"таблица {t}, строка {r}", tuple(cells)))
    return blocks


# Обёртки, внутри которых лежит обычный текст: поля для заполнения, вставки с исправлениями, ссылки.
MAX_BLOCKS, MAX_LINE = 50_000, 100_000      # в приказе или положении на 500 страниц абзацев в несколько раз меньше
MAX_SPAN = 63      # столько столбцов бывает в таблице Word: в испорченном файле записаны миллионы
_WRAPPERS = {"sdt", "sdtContent", "customXml", "smartTag", "ins", "moveTo", "hyperlink", "fldSimple", "dir", "bdo"}


def _inside(parent, *names: str):
    """Вложенные элементы по порядку, в том числе внутри обёрток. Удалённое с исправлениями не читаем."""
    for child in parent.iterchildren("{*}*"):
        name = child.tag.rpartition("}")[2]
        if name in names:
            yield child
        elif name in _WRAPPERS:
            yield from _inside(child, *names)


def _text(paragraph) -> str:
    return "".join(run.text for run in _inside(paragraph, "r"))


def _table(table):
    """По строкам: графы на своих местах и видимые ячейки. Объединённая по высоте ячейка есть в каждой своей строке."""
    above: dict[int, str] = {}
    for row in _inside(table, "tr"):
        cells, short, started = [""] * min(row.grid_before, MAX_SPAN), [], {}
        for cell in _inside(row, "tc"):
            text = above.get(len(cells)) if cell.vMerge == "continue" else None
            text = _cell(cell) if text is None else text
            started[len(cells)] = text
            short.append(text.replace("\n", " "))
            cells += [text] + [""] * (min(cell.grid_span, MAX_SPAN) - 1)
        above = started
        yield cells + [""] * min(row.grid_after, MAX_SPAN), short


def _cell(cell) -> str:
    """Непустые абзацы ячейки. Строка вложенной таблицы — один абзац."""
    lines = []
    for element in _inside(cell, "p", "tbl"):
        if element.tag.endswith("}p"):
            lines += _text(element).splitlines()
        else:
            lines += [" ".join(short) for _, short in _table(element)]
    return "\n".join(x for x in (" ".join(line.split()) for line in lines) if x)


def _pdf(path: Path) -> list[Block]:
    from pypdf import PdfReader
    from pypdf.errors import DependencyError
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted and not reader.decrypt(""):
            raise InputError(f"Файл «{path.name}» защищён паролем. Снимите пароль и загрузите ещё раз.")
        pages = [(i, page.extract_text() or "") for i, page in enumerate(reader.pages, start=1)]
    except InputError:
        raise
    except DependencyError as exc:
        raise InputError(f"Файл «{path.name}» защищён от изменений, прочитать его нельзя. "
                         "Снимите защиту или загрузите документ Word.") from exc
    except Exception as exc:                       # испорченный PDF ломает разбор в самых разных местах
        raise InputError(f"Файл «{path.name}» не открывается как PDF. Сохраните его заново.") from exc
    pages = [(i, text.encode("utf-8", "ignore").decode("utf-8")) for i, text in pages]        # половинки символов
    blocks = [Block(line.strip(), f"с. {i}") for i, text in pages for line in text.splitlines() if line.strip()]
    if not blocks:
        raise InputError(f"Файл «{path.name}» — скан без текста. "
                         "Нужен PDF, сохранённый из Word, или сам документ Word.")
    return blocks


def _txt(path: Path) -> list[Block]:
    text = decode(path.read_bytes())
    if text is None:
        raise InputError(f"Файл «{path.name}»: не удалось определить кодировку. Сохраните как DOCX.")
    return [Block(line.strip(), f"строка {i}") for i, line in enumerate(text.splitlines(), start=1) if line.strip()]
