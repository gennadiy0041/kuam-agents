"""Сверка показателей: одни и те же цифры в отчёте, анкете и на сайте против утверждённого паспорта."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import replace
from itertools import groupby
from pathlib import Path

from kuam_core.contract import Agent, Column, Context, InputError, InputSpec, Manifest, Result
from kuam_core.docs import Block, read_blocks
from kuam_core.tables import norm, other_sheets, plural, read_rows, read_table, to_text

from . import demo, report
from .grid import Grid, Row
from .passport import add_months, parse
from .report import OWNER, Doc, Picture
from .rules import DISTANT, FAR_NUMBERS, Rules, read_text

TABLES = (".xlsx", ".csv")
PASSPORT = (
    Column("name", "Показатель", ("наименование показателя", "название показателя", "наименование", "индикатор",
                                  "көрсеткіш", "көрсеткіштің атауы", "көрсеткіш атауы")),
    Column("aliases", "Как ещё называют", ("другие названия", "синонимы", "варианты названия", "басқа атаулары"), required=False),
    Column("value", "Значение", ("утвержденное значение", "значение показателя", "величина", "факт", "мәні", "мән")),
    Column("unit", "Единица", ("единица измерения", "ед изм", "ед", "өлшем бірлігі"), required=False),
    Column("day", "На дату", ("дата", "дата значения", "дата среза", "по состоянию на", "күні"), required=False),
    Column("tolerance", "Допуск", ("допустимое отклонение", "погрешность", "рұқсат етілген ауытқу"), required=False),
    Column("source", "Источник", ("источник данных", "основание", "дереккөз", "дереккөзі"), required=False),
    Column("owner", "Ответственный", ("ответственное подразделение", "ответственные", "жауапты", "жауапты бөлімше"),
           required=False),
    Column("formula", "Формула", ("расчет", "формула расчета", "есептеу формуласы"), required=False),
)


class FiguresCheck(Agent):
    manifest = Manifest(
        key="figures_check", order=16, name_ru="Сверка показателей", name_kk="Көрсеткіштерді салыстырып тексеру",
        tagline="Сверяет числа в отчёте, анкете и на сайте с утверждённым паспортом показателей",
        problem="Одни и те же показатели вуза готовят для министерства, аккредитации, рейтинга и сайта в разных "
                "подразделениях и в разное время. Сверка с одним утверждённым паспортом до подписи помогает отправить всем "
                "получателям одинаковые числа.",
        owner=OWNER, trigger="Перед подписанием отчёта, отправкой анкеты и обновлением страницы сайта",
        steps=("Читает паспорт: значения, даты, допуски, другие названия показателей и формулы долей",
               "Находит в тексте и таблицах каждого документа название показателя и число рядом с ним",
               "Отделяет чужие числа: годы, номера пунктов, планы, приросты, данные факультета или другого вуза",
               "Сравнивает число с паспортом на ту же дату, с учётом допуска, единицы и округления",
               "Проверяет итоги таблиц, доли «N из M» и даты самого паспорта",
               "Готовит замены с цитатами. Если не уверен, о каком показателе речь, пишет «Проверить человеку»"),
        outputs=("Таблица «показатель × документ», XLSX", "Лист исправлений с цитатой и готовой заменой, DOCX",
                 "Черновики поручений исполнителям документов", "Запрос на обновление устаревших показателей"),
        ai_role="Не используется. Числа ищут и сравнивают обычные правила, поэтому каждый вывод можно проверить по цитате.",
        human_decision="Паспорт утверждает университет. Верно ли число и что исправлять, решает исполнитель документа вместе с "
                       "отделом стратегии.",
        analog="Loyola University Chicago: Office of Institutional Research and Analysis, правило проверки данных до отправки",
        analog_url="https://www.luc.edu/oira/institutionaldata/oirareportingpolicy/",
        analog_result="Служба данных, за немногими исключениями, проверяет общевузовские сведения до отправки. Это "
                      "правило, а не программа. Эффект не опубликован.",
        inputs=(
            InputSpec("passport", "Паспорт показателей", "Одна строка — одно значение на дату. Нужны показатель и значение, "
                      "желательно другие названия, единица, дата, допуск, источник, ответственный, формула", TABLES,
                      columns=PASSPORT),
            InputSpec("documents", "Документы для сверки", "Отчёт, самооценка, анкета рейтинга, текст страницы сайта. Можно "
                      "несколько файлов", (".docx", ".pdf", ".txt", *TABLES), multiple=True),
        ),
        data="internal",
    )

    def demo_inputs(self, folder: Path) -> dict[str, list[Path]]:
        return demo.files(folder)

    def demo_date(self) -> dt.date:
        return demo.TODAY

    def run(self, inputs, params, ctx: Context) -> Result:
        path, norms = inputs["passport"][0], ctx.norms
        items, doubts = parse(read_table(path, PASSPORT), norms.number("tolerance"))
        if not items:
            raise InputError(f"В файле «{path.name}» нет ни одного показателя с числом. {doubts[0].name}: {doubts[0].what}.")
        rules = Rules(items, ctx.today, norms.number("approx.percent"), norm(norms.text("rounding")) == "да")
        docs, failed, unread = [], [], {path.name: other_sheets(path)}
        for name, file in _names(inputs["documents"]):
            try:
                docs.append(_check(name, file, rules))
                unread[file.name] = other_sheets(file)
            except InputError as exc:                       # один испорченный файл не должен закрывать остальные
                failed.append(str(exc))
        if not docs:
            raise InputError(" ".join(failed))
        months = int(norms.number("passport.months"))
        stale = [i for i in items if i.now.day and add_months(i.now.day, months) < ctx.today]
        p = Picture(ctx.today, path.name, items, doubts, stale, months, docs, failed, {f: s for f, s in unread.items() if s})
        files = [report.book(ctx.out_dir / "Сверка показателей.xlsx", p), report.sheet(ctx.out_dir / "Лист исправлений.docx", p)]
        tables = [report.matrix(p), report.fix_table(p), report.doubt_table(p), report.passport_table(p)]
        return Result(summary=report.summary(p), metrics=report.metrics(p), findings=report.findings(p),
                      charts=[report.chart(p)], tables=[t for t in tables if t], drafts=report.drafts(p), files=files,
                      notes=_notes(p, norms.ref("law.reliable")))


def _names(paths: list[Path]) -> list[tuple[str, Path]]:
    """Короткие имена документов. У двух файлов с одним именем оставляем расширение, а потом и номер."""
    stems, result = [p.stem for p in paths], []
    for path in paths:
        name = path.stem if stems.count(path.stem) == 1 else path.name
        same = sum(n == name or n.startswith(f"{name} (") for n, _ in result)
        result.append((f"{name} ({same + 1})" if same else name, path))
    return result


def _check(name: str, path: Path, rules: Rules) -> Doc:
    doc = Doc(name, path.name)
    if path.suffix.lower() in TABLES:
        parts = [[Row(f"строка {n}", [to_text(c) for c in cells]) for n, cells in read_rows(path)]]
    else:
        blocks = read_blocks(path)
        blocks = _paragraphs(blocks) if path.suffix.lower() == ".pdf" else blocks
        parts = []
        for table, group in groupby(blocks, key=lambda b: b.place.partition(",")[0] if b.cells else ""):
            parts.append([Row(b.place, list(b.cells)) for b in group] if table else list(group))
    for part in parts:
        if isinstance(part[0], Row):
            results = [Grid(part, rules).result()]
        else:
            results = [tuple([replace(x, place=b.place) for x in xs] for xs in read_text(b.text, rules)) for b in part]
        for found, skipped, sums in results:
            doc.found += found
            doc.skipped += skipped
            doc.sums += sums
    return doc


def _paragraphs(lines: list[Block]) -> list[Block]:
    """PDF отдаёт строки, а число часто переносится на следующую. Номер страницы и новый пункт не приклеиваем."""
    result: list[Block] = []
    for line in lines:
        if re.fullmatch(r"[-–—\s]*\d{1,3}[-–—\s]*", line.text):
            continue
        last = result[-1] if result else None
        goes_on = last and last.text[-1] not in ".;:!?" and re.match(r"[a-zа-яёәіңғүұқөһ—–(]|\d+(?![.)\d]*[.)]\s)", line.text)
        if goes_on and last.place == line.place:
            glue = "" if last.text.endswith("-") else " "
            result[-1] = Block(last.text.removesuffix("-") + glue + line.text, last.place)
        else:
            result.append(line)
    return result


def _notes(p: Picture, law: str) -> list[str]:
    skipped = sum(len(d.skipped) for d in p.docs)
    missing = [f"{d.name} — {len(p.items) - len({x.item.name for x in d.found})}" for d in p.docs]
    notes = [
        "Агент сравнивает документы с паспортом. Ошибку в самом паспорте он заметит, только если не сходится формула или "
        "устарела дата.",
        f"Не найдены показатели паспорта (из {len(p.items)}): {'; '.join(missing)}. Это сведение, а не ошибка: "
        "показатель может быть не нужен в документе или назван словами, которых нет в паспорте.",
        "Не читаются числа на картинках, диаграммах и сканах. Число без названия показателя рядом не проверяется.",
        f"Данные для статистических форм закон требует представлять достоверными: {law}. На анкеты рейтингов и сайт эта "
        "норма не распространяется.",
    ]
    if skipped:
        notes.insert(1, f"Рядом с названиями показателей не взято {plural(skipped, 'число', 'числа', 'чисел')}: приросты, планы, "
                        "данные за другие годы и другие показатели. Все они с причиной — на листе «Не взято в сверку».")
    if distant := sum(x.reason == DISTANT for d in p.docs for x in d.skipped):
        notes.insert(1, f"Есть строка, где подряд идёт больше {FAR_NUMBERS} чисел. Без сверки осталось {plural(distant, 'число', 'числа', 'чисел')} "
                        "далеко от названия показателя: проверьте эту строку вручную.")
    if p.count(report.DOUBT) > report.MAX_DOUBTS:
        notes.insert(0, f"На экране {report.MAX_DOUBTS} спорных мест из {p.count(report.DOUBT)}, все — в файле сверки.")
    return notes


AGENT = FiguresCheck()
