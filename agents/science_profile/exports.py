"""Чтение выгрузок научных баз и таблиц вуза. Разные названия колонок и разделители приводятся к одному виду.

Колонки взяты из настоящих выгрузок: OpenAlex (CSV с сайта), Scopus (CSV), Web of Science (Excel и табличный
текст), Crossref (таблица из ответа API, где авторы записаны списком JSON).
"""

from __future__ import annotations

import ast
import datetime as dt
import html
import json
import re
from dataclasses import dataclass
from pathlib import Path

from kuam_core import tables
from kuam_core.contract import Column, InputError
from kuam_core.tables import norm, read_table, to_date, to_text

from .rules import OPENALEX, OrgName, Person, Record, clean_doi, clean_orcid, plain

TITLES = ("title", "display_name", "article title", "document title", "ti", "наименование", "название статьи",
          "наименование статьи", "название публикации", "наименование публикации", "название работы",
          "наименование работы", "атауы", "мақала атауы", "жарияланым атауы", "еңбек атауы")
YEARS = ("publication_year", "publication year", "year", "py", "issued", "issued.date-parts", "published",
         "published-print", "publication_date", "год издания", "год публикации", "год выпуска", "дата публикации",
         "жылы", "жыл", "жарияланған жылы")
AUTHORS = ("authorships.author.display_name", "author full names", "af", "authors", "author", "au", "автор",
           "ф.и.о. авторов", "фио авторов", "ф.и.о. автора", "авторлар", "авторлары")
JOURNALS = ("primary_location.source.display_name", "source title", "container-title", "so", "publication title",
            "source", "издание", "название журнала", "наименование журнала", "журнал атауы")
# Порядок колонок важен: «Source» у OpenAlex — журнал, а у Scopus — название базы;
# «Affiliations» у Scopus — строка из статьи, а у Web of Science — организация в базе.
PUBLICATIONS = (
    Column("title", "Название", TITLES),
    Column("names", "Авторы", AUTHORS),
    Column("year", "Год", YEARS),
    Column("doi", "DOI", ("ids.doi", "di", "doi link"), required=False),
    Column("raw", "Аффилиация", ("аффилиация как в статье", "authorships.raw_affiliation_strings",
                                 "authorships.raw_affiliation_string", "raw affiliation strings",
                                 "raw affiliation string", "authorships.affiliations", "addresses", "c1",
                                 "affiliations", "affiliation", "authors with affiliations", "аффилиации",
                                 "место работы авторов", "аффилиациясы"), required=False),
    Column("org", "Организация в базе", ("организация", "authorships.institutions.display_name", "institution",
                                         "institutions", "affiliations", "c3", "базадағы ұйым"), required=False),
    Column("journal", "Журнал", JOURNALS, required=False),
    Column("issn", "ISSN", ("primary_location.source.issn_l", "primary_location.source.issn", "sn", "eissn"),
           required=False),
    Column("kind", "Тип", ("type", "document type", "dt", "түрі"), required=False),
    Column("base", "Источник", ("база", "source", "database", "база данных", "дереккөз"), required=False),
    Column("record", "ID", ("work id", "eid", "ut (unique wos id)", "ut", "id"), required=False),
    Column("orcid", "ORCID", ("authorships.author.orcid", "orcids", "oi"), required=False),
    Column("link", "Ссылка", ("link", "url", "primary_location.landing_page_url", "doi link", "сілтеме"),
           required=False),
)
PEOPLE = (
    Column("code", "Код автора", ("код", "коды", "табельный номер", "табельный №", "id")),
    Column("name", "ФИО на русском", ("фио", "ф.и.о.", "фио рус", "автор", "фио автора", "фио преподавателя",
                                      "ф.и.о. преподавателя", "фамилия, имя, отчество", "аты-жөні",
                                      "тегі, аты, әкесінің аты")),
    Column("name_kk", "ФИО на казахском", ("фио каз", "аты-жөні", "тегі, аты, әкесінің аты"), required=False),
    Column("latin", "ФИО латиницей и варианты", ("фио латиницей", "латиница", "варианты"), required=False),
    Column("department", "Кафедра", ("подразделение", "department", "кафедрасы"), required=False),
    Column("orcid", "ORCID", required=False),
    Column("since", "Работает с", ("дата приема",), required=False),
    Column("until", "Работает по", ("дата увольнения",), required=False),
)
ORG_NAMES = (
    Column("text", "Вариант", ("написание", "название", "наименование", "вариант названия", "атауы", "нұсқа")),
    Column("language", "Язык", ("language", "тілі", "тіл"), required=False),
    Column("active", "Действует", ("действующее", "қолданыста"), required=False),
    Column("official", "Официальное", ("утверждено", "ресми"), required=False),
)
REGISTRY = (
    Column("title", "Название", TITLES),
    Column("year", "Год", YEARS, required=False),
    Column("doi", "DOI", required=False),
    Column("record", "ID", ("номер", "№"), required=False),
    Column("names", "Авторы", AUTHORS, required=False),
    Column("journal", "Журнал", JOURNALS, required=False),
)
DECISIONS = (
    Column("work", "ID или DOI", ("id", "doi")),
    Column("code", "Код автора", ("код",)),
    Column("answer", "Решение", ("ответ", "шешім")),
    Column("date", "Дата", ("күні",), required=False),
    Column("name", "Автор", ("фио",), required=False),
    Column("title", "Работа", ("название",), required=False),
)
BASES = (("openalex", OPENALEX), ("2-s2.0-", "Scopus"), ("scopus", "Scopus"), ("wos:", "Web of Science"),
         ("web of science", "Web of Science"), ("webofscience", "Web of Science"), ("crossref", "Crossref"))
LANGUAGES = {"ру": "ru", "ru": "ru", "ор": "ru", "ка": "kk", "қа": "kk", "kk": "kk", "kz": "kk", "ka": "kk",
             "ан": "en", "en": "en", "ағ": "en"}
YES, NO = {"да", "yes", "иә", "1", "+"}, {"нет", "no", "жоқ", "0", "-"}
MINE = {"моя", "мое", "да", "менікі", "иә"}
NOT_MINE = {"не моя", "не мое", "нет", "менікі емес", "жоқ"}
EMPTY = {"", "нет", "жоқ", "н д", "б н", "n a"}                  # так отмечают, что номера DOI нет
TOTALS = {"итого", "всего", "барлығы", "жиыны", "total"}
AND_OTHERS = re.compile(r"[\s,;]*(\bи др|\bet al|\band others|\bжәне т\.?\s?б|\bжәне басқалар)\.?\s*$", re.I)


@dataclass
class Problem:
    """Строка, которую нельзя прочитать целиком: показывается сотруднику, а не теряется."""
    place: str
    value: str
    what: str


def read_rows(path: Path, columns: tuple[Column, ...], problems: list[Problem]) -> list[dict]:
    """Строки таблицы с готовой ссылкой на место. Пустые в главной колонке и итоговые уходят в список вопросов."""
    good, cells = [], dict(tables.read_rows(path))              # слово «Итого» часто стоит в колонке с номером строки
    for row in read_table(path, columns):
        row["place"] = f"{path.name}, строка {row['_row']}"
        filled = [text for cell in cells[row["_row"]] if (text := to_text(cell))]
        if _is_total([norm(text) for text in filled if not text[0].isdigit()]):
            what = "строка-итог, пропущена"
        elif len(filled) > 2 and all(re.fullmatch(r"\d{1,2}", text) for text in filled):
            what = "строка с номерами колонок, пропущена"
        elif not (to_text(row[columns[0].key]) or clean_doi(to_text(row.get("doi")))):
            what = f"нет значения «{columns[0].title}», строка пропущена"
        else:
            good.append(row)
            continue
        problems.append(Problem(row["place"], "; ".join(filled)[:120], what))
    return good


def _is_total(labels: list[str]) -> bool:
    """«Итого», «Итого: 45», «Всего работ» без других подписей. «Total synthesis of …» — название статьи."""
    return any(re.sub(r"[\d ]+$", "", text) in TOTALS for text in labels) \
        or len(labels) == 1 and labels[0].split(" ")[0] in TOTALS - {"total"}


def read_publications(paths: list[Path], problems: list[Problem]) -> list[Record]:
    records = []
    for path in paths:
        rows = read_rows(path, PUBLICATIONS, problems)
        has_org = any(row["org"] is not None for row in rows) or _has_org_column(path)
        records += [_record(row, path.stem, has_org, problems) for row in rows]
    return records


def _has_org_column(path: Path) -> bool:
    """Пустая колонка XLSX читается так же, как отсутствующая, а смысл разный: база не привязала ни одной работы."""
    column = next(c for c in PUBLICATIONS if c.key == "org")
    names = {norm(v) for v in (column.title, *column.aliases)} - {"affiliations"}
    return any(norm(cell) in names for _, cells in tables.read_rows(path)[:20] for cell in cells)


def _record(row: dict, file_name: str, has_org: bool, problems: list[Problem]) -> Record:
    base, listed = _base(row, file_name), _literal(to_text(row["names"]))
    doi, year = clean_doi(to_text(row["doi"])), year_of(row["year"])
    # Номеру записи верим только у известных баз: в своей таблице это часто порядковый номер строки.
    key = to_text(row["record"]).rstrip("/").rsplit("/", 1)[-1] if base in {name for _, name in BASES} else ""
    record = Record(base, _title(row["title"]) or f"Без названия, DOI {doi}", year, row["place"], key, doi,
                    journal=_title(row["journal"]), issn=_title(row["issn"]), kind=to_text(row["kind"]))
    if not to_text(row["title"]):
        problems.append(Problem(row["place"], doi, "нет названия, работа оставлена по DOI"))
    if not doi and norm(row["doi"]) not in EMPTY:
        problems.append(Problem(row["place"], to_text(row["doi"]), "DOI не распознан, работа сравнивалась по названию"))
    if year is None:
        problems.append(Problem(row["place"], to_text(row["year"]) or "пусто", "год не распознан, работа оставлена"))
    if isinstance(listed, list):                                # Crossref: авторы со своими аффилиациями
        people = [a for a in listed if isinstance(a, dict)]
        record.names = [(" ".join(str(a[k]) for k in ("family", "given", "name") if a.get(k)),
                         clean_orcid(str(a.get("ORCID") or ""))) for a in people]
        record.raw = [s for a in people for s in _strings(a.get("affiliation"))]
    else:
        names = split_names(to_text(row["names"]), base)
        orcids = [clean_orcid(p) for p in _parts(to_text(row["orcid"]), base)]
        record.orcids = set(filter(None, orcids))
        record.names = list(zip(names, orcids if len(orcids) == len(names) else [""] * len(names)))
    _check_letters("; ".join(name for name, _ in record.names), row["place"], problems)
    record.orcids |= {orcid for _, orcid in record.names if orcid}
    record.raw = record.raw or _texts(to_text(row["raw"]), base)
    record.orgs = _texts(to_text(row["org"]), base) if has_org else None
    link = to_text(row["link"])
    if base == OPENALEX and key:                                # форма OpenAlex просит адрес работы в самой базе
        link = f"https://openalex.org/{key}"
    record.link = link if link.startswith(("http://", "https://")) else f"https://doi.org/{doi}" if doi else ""
    return record


def _check_letters(text: str, place: str, problems: list[Problem]) -> None:
    if re.search(r"\w\?|\?\w", text):
        problems.append(Problem(place, text[:120], "вместо буквы стоит «?», поиск по имени не сработает. "
                                                   "Если пропали все казахские буквы, сохраните файл как XLSX"))


def _base(row: dict, file_name: str) -> str:
    """Какая это база: по колонке «Источник», номеру записи или ссылке, иначе по имени файла."""
    given = to_text(row["base"])
    for text in (given, to_text(row["record"]), to_text(row["link"])):
        for mark, name in BASES:
            if mark in text.casefold():
                return name
    if re.fullmatch(r"[Ww]\d{5,}", to_text(row["record"])):
        return OPENALEX
    return given or file_name


def _literal(text: str):
    """Список или словарь, записанный в ячейку как JSON или как в Python. None — обычный текст."""
    if text[:1] in ("[", "{"):
        for load in (json.loads, ast.literal_eval):
            try:
                return load(text)
            except (ValueError, SyntaxError, TypeError, RecursionError, MemoryError):
                continue
    return None


def _strings(data) -> list[str]:
    """Тексты аффилиаций из строки, словаря или списка: у OpenAlex и Crossref ключи разные."""
    if isinstance(data, list):
        return [s for item in data for s in _strings(item)]
    if isinstance(data, dict):
        return _strings(data.get("raw_affiliation_string") or data.get("name") or "")
    return [str(data)] if data else []


def _texts(text: str, base: str) -> list[str]:
    """Аффилиации или организации дословно: OpenAlex принимает исправление только для точной строки."""
    if (listed := _literal(text)) is not None:
        return _strings(listed)
    found = []
    for part in _parts(text, base):
        listed = _literal(part)
        found += [re.sub(r"^\[[^\]]*\]\s*", "", part)] if listed is None else _strings(listed)
    return found


def _parts(text: str, base: str) -> list[str]:
    """Значения из одной ячейки. Пустые места внутри «A||C» сохраняются: по ним сопоставляются авторы."""
    if not text:
        return []
    if "|" in text or base == OPENALEX:
        return [p.strip() for p in text.split("|")]
    return [p.strip() for p in re.split(r"[;\n](?![^\[\]]*\])", text) if p.strip()]


def split_names(text: str, base: str) -> list[str]:
    """Авторы из ячейки. Запятая делит авторов только в «Иванов И., Петров П.», но не в «Ivanov, Ivan»."""
    if "|" not in text and base != OPENALEX:
        text = re.sub(r"\s+(?:и|and|және|&)\s+", "\n", AND_OTHERS.sub("", text))
    names = []
    for part in _parts(text, base):
        by_comma = [p.strip() for p in part.split(",") if p.strip()] if ";" not in text and base != OPENALEX else []
        several = len(by_comma) > 1 and all(len(p.split()) > 1 for p in by_comma)
        names += by_comma if several else [re.sub(r"\s*\(\d+\)$", "", part)]
    return names


def _title(value) -> str:
    text = to_text(value)
    listed = _literal(text)
    if isinstance(listed, list) and listed:                     # Crossref: ['Название']
        text = str(listed[0])
    return " ".join(html.unescape(re.sub(r"</?[a-zA-Z][^<>]*>", "", text)).split())


def year_of(value) -> int | None:
    date = to_date(value)
    found = re.search(r"(?<!\d)(?:19|20)\d{2}(?!\d)", to_text(value))
    return date.year if date else int(found.group(0)) if found else None


def read_people(path: Path, problems: list[Problem]) -> list[Person]:
    people: dict[str, Person] = {}
    owners: dict[str, Person] = {}
    rows = read_rows(path, PEOPLE, problems)
    has_departments = any(to_text(row["department"]) for row in rows)
    for row in rows:
        code, name, given = to_text(row["code"]), to_text(row["name"]), to_text(row["orcid"])
        if not name or code in people:
            what = "нет ФИО" if not name else f"код «{code}» уже есть выше"
            problems.append(Problem(row["place"], name or code, f"{what}, строка пропущена"))
            continue
        latin = tuple(v.strip() for v in to_text(row["latin"]).split(";") if v.strip())
        person = Person(code, name, to_text(row["name_kk"]), latin, to_text(row["department"]), clean_orcid(given),
                        year_of(row["since"]), year_of(row["until"]))
        twin = owners.get(person.orcid)
        if twin and plain(twin.name) == plain(name):
            problems.append(Problem(row["place"], name, f"тот же автор, что с кодом «{twin.code}»: учтён один раз, "
                                                        f"кафедра — «{twin.department or 'не указана'}»"))
            continue
        people[code] = person
        _check_letters(f"{name} {person.name_kk}", row["place"], problems)
        if has_departments and not person.department:
            problems.append(Problem(row["place"], name, "кафедра пуста. Если ячейки объединены, разъедините их "
                                                        "и заполните в каждой строке"))
        for key in ("since", "until"):
            if re.search(r"\d", to_text(row[key])) and not year_of(row[key]):
                problems.append(Problem(row["place"], to_text(row[key]), "дата работы в вузе не распознана, не учтена"))
        if given and not person.orcid:
            problems.append(Problem(row["place"], given, "ORCID записан неверно, автор ищется только по имени"))
        elif twin:
            twin.orcid = person.orcid = ""
            problems.append(Problem(row["place"], given, "один ORCID у двух авторов, оба ищутся только по имени"))
        elif person.orcid:
            owners[person.orcid] = person
    return list(people.values())


def read_org_names(path: Path, problems: list[Problem]) -> list[OrgName]:
    names: dict[str, OrgName] = {}
    official: set[str] = set()
    for row in read_rows(path, ORG_NAMES, problems):
        text, language = to_text(row["text"]), LANGUAGES.get(norm(row["language"])[:2], "")
        active, main = norm(row["active"]), norm(row["official"])
        if text in names:
            continue
        if not plain(text):
            problems.append(Problem(row["place"], text, "в написании нет ни букв, ни цифр, строка пропущена"))
            continue
        if main in YES and language in official:
            problems.append(Problem(row["place"], text, "второе официальное написание на том же языке, взято первое"))
            main = ""
        if not language:
            problems.append(Problem(row["place"], text, "язык не распознан: написание ищется, но в памятку не попадёт"))
        _check_letters(text, row["place"], problems)
        if main in YES and language:
            official.add(language)
        names[text] = OrgName(text, language, active not in NO, main in YES)
    if not names:
        raise InputError(f"В файле «{path.name}» нет ни одного написания вуза. Заполните колонку «Вариант».")
    return list(names.values())


def read_registry(path: Path, problems: list[Problem]) -> list[Record]:
    return [Record("реестр вуза", _title(row["title"]) or f"Без названия, DOI {to_text(row['doi'])}",
                   year_of(row["year"]), row["place"], to_text(row["record"]), clean_doi(to_text(row["doi"])))
            for row in read_rows(path, REGISTRY, problems)]


def read_decisions(paths: list[Path], problems: list[Problem]) -> list[dict]:
    """Ответы авторов по порядку дат: поздний ответ заменяет ранний. Пустой ответ — вопрос ещё открыт."""
    rows = []
    for path in paths:
        for row in read_rows(path, DECISIONS, problems):
            answer = norm(row["answer"])
            if answer in MINE | NOT_MINE:
                rows.append({**row, "mine": answer in MINE, "when": to_date(row["date"])})
            elif answer:
                problems.append(Problem(row["place"], to_text(row["answer"]),
                                        "решение не распознано: нужно «моя» или «не моя»"))
    return sorted(rows, key=lambda r: r["when"] or dt.date.min)
