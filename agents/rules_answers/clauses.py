"""Документ → пункты: текст дословно, номер, глава и место в файле."""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from dataclasses import dataclass

from kuam_core.docs import Block
from kuam_core.tables import to_date

LONG = 900                                      # перечень длиннее этого делим на подпункты: цитата должна быть короткой
_NUMBER = re.compile(r"(?:п\.\s*)?(\d{1,3}(?:\.\d{1,3}){0,3})(?:[.)](?=\s|\D)|(?=\s+[А-ЯЁӘҒҚҢӨҰҮҺІA-Z«]))\s*(?=\D)")
_SUB = re.compile(r"(?:(\d{1,2}|[а-яa-z])\)|[-–—•*·])\s*")
_CHAPTER = re.compile(r"(?:глава|раздел|параграф|часть|бөлім|тарау)\s+[\dIVX]+|\d+\s*-?\s*(?:тарау|бөлім|параграф)\b",
                      re.I)
_FOOTNOTE = re.compile(r"(?:сноска|ескерту|примечание ипс)\s*\.", re.I)
_CONTENTS = re.compile(r"(?:\.{3}|…|\t)\s{0,20}\d{1,3}$")          # строка оглавления: «Глава 2 ........ 7»
_APPROVED = re.compile(r"утвержд|бекіт|редакц|протокол|приказ|бұйры|хаттама", re.I)
_DATE = re.compile(r"\d{1,2}[./]\d{1,2}[./]\d{4}|\d{1,2}\s+[а-яё]+\s+\d{4}|\d{4}\s*(?:жылғы|ж\.)\s*\d{1,2}\s+[а-яәіңғүұқөһ]+", re.I)


@dataclass(frozen=True)
class Clause:
    document: str
    place: str                                  # «п. 2.2», «строка 8», «таблица 1, строка 4»
    text: str
    section: str = ""

    @property
    def ref(self) -> str:
        return f"«{self.document}», {self.place}"


def split(document: str, blocks: list[Block]) -> list[Clause]:
    """Нарезать документ. Абзацы без номера относятся к пункту выше, без нумерации каждый абзац — отдельный пункт."""
    lines = [b for b in _without_running_titles(blocks) if not _FOOTNOTE.match(b.text) and not _CONTENTS.search(b.text)]
    clauses: list[Clause] = []
    section, current, header = "", None, ()                 # current: [место, строки, пронумерован ли]
    pdf = document.lower().endswith(".pdf")

    def close() -> None:
        nonlocal current
        if current:
            clauses.extend(_pieces(document, current[0], current[1], section))
        current = None

    for i, block in enumerate(lines):
        text, following = block.text, lines[i + 1].text if i + 1 < len(lines) else ""
        if block.cells:
            close()
            if block.place.endswith("строка 1"):
                header = block.cells
                continue
            clauses.append(Clause(document, block.place, _row(header, block.cells), section))
            continue
        number = _NUMBER.match(text)
        if _is_heading(text, number, following, bool(current and current[2] and not pdf)) or (
                number and i + 1 < len(lines) and lines[i + 1].cells and len(text) <= 110 and text[-1] not in ".;:,!?"):
            close()
            section = text
        elif number and not _SUB.match(text):
            close()
            current = [f"п. {number[1]}", [text], True]
        elif current and (current[2] or _continues(current[1][-1], text)):
            if pdf and not _SUB.match(text):                # в PDF перенос строки — не новый абзац
                current[1][-1] += " " + text
            else:
                current[1].append(text)
        else:
            close()
            current = [block.place, [text], False]
    close()
    first = next((i for i, c in enumerate(clauses) if c.place.startswith("п. ")), 0)
    return [c for i, c in enumerate(clauses) if i >= first and not (i < 3 and len(c.text) < 120 and _date_in(c.text)
                                                                    and not c.place.startswith("п. "))]


def _is_heading(text: str, number, following: str, inside: bool) -> bool:
    if _CHAPTER.match(text) and len(text) < 200:
        return True
    if len(text) > 110 or text[-1] in ".;:,!?" or _SUB.match(text) or not following:
        return False
    if number and "." not in number[1] and text.isupper():  # «3. СРОКИ ОБСЛУЖИВАНИЯ»
        return True
    if number:                                              # «3. Перевод», дальше «3.1. …»
        nested = _NUMBER.match(following)
        return "." not in number[1] and bool(nested and nested[1].startswith(number[1] + "."))
    if text.isupper():
        return True
    return not inside and len(text.split()) <= 6 and following[:1].isupper() and not _date_in(text) \
        and not re.search(r"\d", text) and len(following) > len(text)


def _continues(previous: str, text: str) -> bool:
    return previous[-1] not in ".!?" or bool(_SUB.match(text)) or text[:1].islower()


def _pieces(document: str, place: str, lines: list[str], section: str) -> list[Clause]:
    """Короткий пункт оставить целиком, длинный перечень — по подпунктам, чтобы цитата была по делу."""
    starts = [i for i, line in enumerate(lines) if i and (hit := _SUB.match(line)) and hit[1]]
    if sum(map(len, lines)) <= LONG or len(starts) < 2:
        return [Clause(document, place, "\n".join(lines), section)]
    lead = lines[:starts[0]]
    result = [Clause(document, place, "\n".join(lead), section)]
    for start, end in zip(starts, [*starts[1:], len(lines)]):
        result.append(Clause(document, f"{place}, пп. {_SUB.match(lines[start])[1]}", "\n".join(lines[start:end]), section))
    return result


def _row(header: tuple[str, ...], cells: tuple[str, ...]) -> str:
    pairs = [(h.strip(), c.strip()) for h, c in zip(header, cells) if c.strip()]
    return "; ".join(f"{h}: {c}" if h else c for h, c in pairs)


def _without_running_titles(blocks: list[Block]) -> list[Block]:
    """Колонтитулы и номера страниц в PDF: одна и та же строка почти на каждой странице."""
    pages = {b.place for b in blocks if b.place.startswith("с. ")}
    if not pages:
        return blocks
    shape = lambda text: re.sub(r"\d+", "#", text)
    seen = Counter(s for page in pages for s in {shape(b.text) for b in blocks if b.place == page})
    often = {s for s, n in seen.items() if (len(pages) > 2 and n * 2 > len(pages)) or re.fullmatch(r"\W*#\W*", s)}
    return [b for b in blocks if shape(b.text) not in often]


def _date_in(text: str) -> dt.date | None:
    text = re.sub(r"[«\"“”„]\s*(\d{1,2})\s*[»\"“”]", r"\1", text)          # «05» сентября 2025 г.
    for hit in _DATE.findall(text):
        hit = re.sub(r"(\d{4})\s*(?:жылғы|ж\.)\s*(\d{1,2})\s+(\S+)", r"\2 \3 \1", hit)
        if day := to_date(hit):
            return day
    return None


def approved(blocks: list[Block]) -> dt.date | None:
    """Дата утверждения в начале документа: по ней видно, какая из двух бумаг новее."""
    head = blocks[:12]
    named = [day for b in head if _APPROVED.search(b.text) and (day := _date_in(b.text))]
    return next(iter(named), None) or next((day for b in head[:4] if len(b.text) < 80 and (day := _date_in(b.text))), None)
