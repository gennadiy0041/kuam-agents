"""Вымышленный вуз «Пример»: 80 записей из двух баз. Люди, работы и организации придуманы.

ORCID и DOI взяты из незанятых диапазонов (0000-0000-…, 10.0000), номера OpenAlex состоят из нулей:
ссылки никуда не ведут.
Заложено: 12 повторов, 15 работ с чужой или пустой организацией, 3 однофамильца, 4 написания названия.
"""

from __future__ import annotations

import csv
import datetime as dt
from pathlib import Path

from kuam_core.contract import Table
from kuam_core.export import save_xlsx

TODAY = dt.date(2026, 11, 16)
OURS, CITY = "Example University", "Model City, Kazakhstan"
ORG_NAMES = [["Example University", "английский", "да", "да"], ["Университет «Пример»", "русский", "да", "да"],
             ["«Үлгі» университеті", "казахский", "да", "нет"], ["University of Example", "английский", "да", "нет"],
             ["Primer University", "английский", "да", "нет"], ["Example State University", "английский", "нет", "нет"]]
# ФИО на русском, на казахском, латиницей. ORCID есть у первых двадцати.
AUTHORS = [line.split("|") for line in """
Примеров Илья Олегович|Примеров Илья Олегович|Primerov Ilya; Primerov I.O.
Образцова Анна Игоревна|Образцова Анна Игоревна|Obraztsova Anna
Мысалов Ерлан Улгиулы|Мысалов Ерлан Үлгіұлы|Mysalov Yerlan; Mysalov Erlan
Сынакова Дана Мысалкызы|Сынақова Дана Мысалқызы|Synakova Dana
Шаблонов Пётр Ильич|Шаблонов Пётр Ильич|Shablonov Petr
Кестеев Нурлан Тизимулы|Кестеев Нұрлан Тізімұлы|Kesteyev Nurlan
Черновикова Ольга Петровна|Черновикова Ольга Петровна|Chernovikova Olga
Деректова Айгерим Кестекызы|Деректова Айгерім Кестеқызы|Derektova Aigerim
Страницын Олег Ильич|Страницын Олег Ильич|Stranitsyn Oleg
Жобаев Арман Улгиулы|Жобаев Арман Үлгіұлы|Zhobayev Arman; Jobaev A.
Абзацева Вера Олеговна|Абзацева Вера Олеговна|Abzatseva Vera
Нускаев Данияр Тизимулы|Нұсқаев Данияр Тізімұлы|Nuskayev Daniyar
Сноскин Лев Петрович|Сноскин Лев Петрович|Snoskin Lev
Тизимова Сауле Жобакызы|Тізімова Сәуле Жобақызы|Tizimova Saule
Таблицын Глеб Ильич|Таблицын Глеб Ильич|Tablitsyn Gleb
Каламова Мадина Улгикызы|Қаламова Мадина Үлгіқызы|Kalamova Madina
Формулин Иван Олегович|Формулин Иван Олегович|Formulin Ivan
Кагазов Тимур Кестеулы|Қағазов Тимур Кестеұлы|Kagazov Timur; Qagazov T.
Графикова Нина Львовна|Графикова Нина Львовна|Grafikova Nina
Дептеров Асхат Жобаулы|Дәптеров Асхат Жобаұлы|Depterov Askhat
Цитатов Егор Ильич|Цитатов Егор Ильич|Tsitatov Egor
Белгиева Жанар Улгикызы|Белгіева Жанар Үлгіқызы|Belgiyeva Zhanar
Кавычкин Фёдор Львович|Кавычкин Фёдор Львович|Kavychkin Fedor
Суракова Динара Жобакызы|Сұрақова Динара Жобақызы|Surakova Dinara
Запятова Яна Олеговна|Запятова Яна Олеговна|Zapyatova Yana""".strip().splitlines()]
DEPARTMENTS = ["Агрономия"] * 6 + ["Биология"] * 6 + ["Информатика"] * 6 + ["Педагогика"] * 5 + ["Экономика"] * 2
ASPECTS = ("Field study of", "A simple model of", "Methods for measuring", "Teaching materials on")
SUBJECTS = ("steppe soil moisture", "spring wheat yield", "lake water quality", "school robotics", "rural tourism",
            "winter road safety", "mineral fertilisers", "digital libraries", "dairy farming", "bird migration",
            "language learning", "solar heating", "local budgets", "forest belts", "student reading", "wind erosion",
            "honey plants")
JOURNALS = (("Example Journal of Field Research", "0000-0001"), ("Vestnik Primer", "0000-0002"),
            ("Model Studies in Education", "0000-0003"))
INSTITUTE = "Sample Technical Institute"
# Строка аффилиации из статьи, организация в базе, сколько таких работ. Первые 15 — ошибки привязки.
LINKS = [
    (f"Primer University, {CITY}", "Primer Institute of Technology", 4),
    (f"Department of Biology, University of Example, {CITY}", "Example Medical Center", 3),
    (f"Example State University, {CITY}", "", 3),
    (f"Faculty of Economics, Example State University, {CITY}", "State University of Samples", 2),
    (f"{OURS}, {CITY}", "", 2),
    (f"Primer University, School of Education, {CITY}", "Primer Institute of Technology", 1),
    (f"{OURS}, {CITY}", OURS, 30),
    (f"University of Example, {CITY}", OURS, 5),
    (f"{INSTITUTE}, {CITY}", INSTITUTE, 5),             # вуза нет в самой статье
    (f"{INSTITUTE}, Sample Town", INSTITUTE, 3),        # однофамильцы
    (f"{INSTITUTE}, {CITY}", OURS, 1),                  # база приписала вузу чужую работу
    (f"{INSTITUTE}, Sample Town", INSTITUTE, 1),        # автор уже ответил «не моя»
    (f"{OURS}, {CITY}", None, 8),                       # есть только в Scopus
]
HOMONYMS, STRANGER, REFUSED, ONLY_SCOPUS = range(55, 58), 58, 59, range(60, 68)
NO_DOI = (20, 33)
REPEATS = (0, 5, 9, 14, 20, 24, 28, 33, 37, 41, 46, 51)      # есть и в OpenAlex, и в Scopus
OPENALEX = ("id", "doi", "display_name", "publication_year", "authorships.author.display_name",
            "authorships.author.orcid", "authorships.raw_affiliation_strings", "authorships.institutions.display_name",
            "primary_location.source.display_name", "primary_location.source.issn_l", "type")
SCOPUS = ("Authors", "Author full names", "Title", "Year", "Source title", "DOI", "Link", "Affiliations", "ISSN",
          "Document Type", "Source", "EID")


def works() -> list[dict]:
    affiliations = [(text, org) for text, org, count in LINKS for _ in range(count)]
    works = []
    for i, (text, org) in enumerate(affiliations):
        author = i % 20 if i not in ONLY_SCOPUS else i - 43
        surname, name = AUTHORS[author][2].split(";")[0].split()
        full = i not in (*HOMONYMS, STRANGER, REFUSED)
        works.append({
            "title": f"{ASPECTS[i % 4]} {SUBJECTS[i // 4]}", "year": 2021 + i % 6, "author": author, "text": text,
            "org": org, "doi": "" if i in NO_DOI else f"10.0000/example.{2021 + i % 6}.{i:03}",
            "journal": JOURNALS[i % 3],
            "surname": "Placeholder" if i == STRANGER else surname, "name": name if full else name[0] + ".",
            "orcid": _orcid(author) if full and org is not None else ""})
    return works


def _orcid(author: int) -> str:
    return f"0000-0000-0000-{author + 1:04}" if author < 20 else ""


def _openalex(i: int, w: dict) -> list:
    """У каждой третьей работы есть соавтор из другого института: значения авторов разделены чертой."""
    cells = [f"{w['name']} {w['surname']}", w["orcid"] and f"https://orcid.org/{w['orcid']}", w["text"], w["org"]]
    if i % 3 == 0:
        cells = [f"{a}|{b}" for a, b in zip(cells, ("Alex Dummy", "", f"{INSTITUTE}, Sample Town", INSTITUTE))]
    doi = w["doi"] and f"https://doi.org/{w['doi']}"
    return [f"https://openalex.org/W{i:010}", doi, w["title"], w["year"],
            *cells, *w["journal"], "article"]


def _scopus(i: int, w: dict) -> list:
    """Тот же DOI записан иначе: заглавными буквами или с приставкой doi."""
    doi = w["doi"] and (w["doi"], w["doi"].upper(), f"doi:{w['doi']}")[i % 3]
    title = w["title"].replace(" of ", " of: ").capitalize() if not doi else w["title"]
    return [f"{w['surname']} {w['name'][0]}.", f"{w['surname']}, {w['name']} ({i:011})", title, w["year"],
            w["journal"][0], doi, f"https://scopus.example/record/{i}", w["text"], w["journal"][1], "Article", "Scopus",
            f"2-s2.0-{i:011}"]


def _csv(path: Path, header: tuple, rows: list[list]) -> Path:
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def files(folder: Path) -> dict[str, list[Path]]:
    items = works()
    people = [[f"A{i + 1:02}", *names, DEPARTMENTS[i], _orcid(i), "01.09.2015"] for i, names in enumerate(AUTHORS)]
    known = [w for i, w in enumerate(items) if i not in (*HOMONYMS, STRANGER, REFUSED)]
    rows = [w for i, w in enumerate(known) if i % 8 != 7]                # каждую восьмую работу в реестр не внесли
    registry = [[n, AUTHORS[w["author"]][0], w["title"], w["year"], w["doi"], w["journal"][0]]
                for n, w in enumerate(rows, 1)]
    registry += [[len(rows) + n, AUTHORS[n][0], f"Работа {n} из сборника конференции", 2022, "", "Сборник «Пример»"]
                 for n in (1, 2, 3)]
    answers = [[items[i]["doi"], f"A{items[i]['author'] + 1:02}", AUTHORS[items[i]["author"]][0], items[i]["title"],
                "не моя" if i == REFUSED else "моя", dt.date(2026, 8, 17)] for i in (REFUSED, *ONLY_SCOPUS)]
    return {
        "publications": [
            _csv(folder / "OpenAlex works.csv", OPENALEX,
                 [_openalex(i, w) for i, w in enumerate(items) if i not in ONLY_SCOPUS]),
            _csv(folder / "Scopus export.csv", SCOPUS, [_scopus(i, items[i]) for i in (*REPEATS, *ONLY_SCOPUS)])],
        "org_names": [save_xlsx(folder / "Названия вуза.xlsx", [Table(
            "Названия", ["Вариант", "Язык", "Действует", "Официальное"], ORG_NAMES)])],
        "authors": [save_xlsx(folder / "Авторы вуза.xlsx", [Table("Авторы", [
            "Код автора", "ФИО на русском", "ФИО на казахском", "ФИО латиницей и варианты", "Кафедра", "ORCID",
            "Работает с"], people)])],
        "registry": [save_xlsx(folder / "Реестр публикаций вуза.xlsx", [Table("Реестр", [
            "ID", "Авторы", "Название", "Год", "DOI", "Журнал"], registry)])],
        "decisions": [save_xlsx(folder / "Ответы авторов, август.xlsx", [Table("Ответы", [
            "ID или DOI", "Код автора", "Автор", "Работа", "Решение", "Дата"], answers)])],
    }
