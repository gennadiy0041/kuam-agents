"""Карта книгообеспеченности: литература силлабусов против фонда и ЭБС, лист закупки."""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from pathlib import Path

from kuam_core.contract import (Agent, Bar, Chart, Context, InputError, InputSpec, Manifest, Metric, Param,
                                Result)
from kuam_core.tables import plural

from . import demo, report
from .intake import DECISIONS, EBS, FUND, REFERENCES, STUDENTS, WORDS, Intake, by_record
from .parse import EXTRA, MAIN, fold
from .rules import (COVERED, FULL, LACK, NO_YEAR, NOT_BOOK, UNCOUNTED, UNSURE, Shelf, cards, match, nearest, needs,
                    percent, plain, renewal, status)

FOLDER = Path(__file__).parent
TABLES, DOCS = (".xlsx", ".csv"), (".docx", ".pdf", ".txt")
AI_RECORDS, BAR_LABEL = 40, 45
AI_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["pairs"], "properties": {"pairs": {
    "type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["record", "id", "quote"],
                               "properties": {"record": {"type": "integer"}, "id": {"type": "string"},
                                              "quote": {"type": "string"}}}}}}
AI_TASK = ("Сопоставь записи о литературе с карточками библиотеки. Для каждой записи даны номер, текст и карточки "
           "с ID. Если карточка описывает ту же книгу, верни номер записи (record), ID карточки (id) и слова "
           "названия из текста записи без изменений (quote). Перевод на другой язык и другая часть — разные книги. "
           "Если подходящей карточки нет, запись пропусти. ID бери только из переданных карточек этой записи.")


class BookCoverage(Agent):
    manifest = Manifest(
        key="book_coverage", order=3, name_ru="Карта книгообеспеченности", name_kk="Кітаппен қамтамасыз ету картасы",
        tagline="Сверяет литературу силлабусов с фондом и готовит лист закупки",
        problem="Карту обеспеченности дисциплин литературой составляют вручную: сотни записей из силлабусов ищут "
                "в каталоге по одной. Агент готовит черновик карты и лист закупки по языкам обучения.",
        owner="Библиотека и методический отдел",
        trigger="В начале и в конце учебного года, при обновлении силлабусов",
        steps=("Находит в силлабусе раздел литературы и разбивает его на записи",
               "Ищет каждую книгу в фонде и ЭБС: по ISBN, затем по названию, авторам, году, части и языку",
               "Делит результат на «точно», «проверить» и «не найдено»; прошлые решения библиотекаря применяет сразу",
               "Считает обеспеченность дисциплин на языке обучения и обновление фонда по образовательным программам",
               "Считает, сколько экземпляров купить, и показывает замену в ЭБС"),
        outputs=("Карта книгообеспеченности, XLSX", "Лист закупки с расчётом, XLSX",
                 "Пары на подтверждение библиотекарю, XLSX", "Сводка по образовательным программам, DOCX",
                 "Черновик заявки на закупку"),
        ai_role="Необязателен. Для записей, которые не нашлись правилами, предлагает пару из строк фонда. Модели "
                "уходят только эти записи и карточки книг, а не весь силлабус. Предложение всегда попадает "
                "в «проверить».",
        human_decision="Библиотекарь подтверждает сомнительные пары, методический отдел утверждает карту. "
                       "О закупке и бюджете решает вуз.",
        analog="Карагандинский индустриальный университет: библиотечный ИИ-помощник",
        analog_url="https://tttu.edu.kz/page/ii-agenty?lang=en",
        analog_result="Помощник считает обеспеченность литературой, отмечает нехватку и готовит заявку на закупку. "
                      "Измеренный эффект не опубликован.",
        inputs=(
            InputSpec("syllabi", "Силлабусы", "Нужны силлабусы или готовый список литературы ниже", DOCS, False, True),
            InputSpec("references", "Готовый список литературы", "Вместо силлабусов или вместе с ними", TABLES, False,
                      columns=REFERENCES),
            InputSpec("fund", "Выгрузка фонда", "Из библиотечной системы", TABLES, columns=FUND),
            InputSpec("ebs", "Электронные ресурсы", "Без файла доступ через ЭБС не учитывается", TABLES, False,
                      columns=EBS),
            InputSpec("students", "Контингент", "Без файла число книг к закупке не считается", TABLES, False,
                      columns=STUDENTS),
            InputSpec("confirmed", "Решения по парам", "Файл «Пары на подтверждение» с ответами «да» и «нет»", TABLES,
                      False, columns=DECISIONS),
            InputSpec("words", "Словарь заголовков силлабуса", "Нужен, если разделы у вас называются иначе. "
                      "Образец — words.csv в папке агента, ваш файл заменит его целиком", TABLES, False, columns=WORDS),
        ),
        params=(Param("exact", "Названия совпали точно, %", "100", "Ниже 100 возможны ложные совпадения", "number",
                      95, 100),
                Param("similar", "Названия похожи, на проверку, %", "80", "Ниже — считается другой книгой", "number",
                      60, 100),
                Param("since", "Обновление фонда считать с даты", "", "Пусто — за последние 12 месяцев", "date")),
        data="internal",
    )

    def demo_inputs(self, folder: Path) -> dict[str, list[Path]]:
        return demo.build(folder)

    def demo_date(self) -> dt.date:
        return demo.DATE

    def run(self, inputs, params, ctx: Context) -> Result:
        given = {spec.key: inputs.get(spec.key) or [] for spec in self.manifest.inputs}
        if not given["syllabi"] and not given["references"]:
            raise InputError("Нужны силлабусы или готовый список литературы: добавьте один из этих файлов.")
        intake = Intake((given["words"] or [FOLDER / "words.csv"])[0], ctx.today)
        units, entries = intake.literature(given["syllabi"], given["references"])
        if not entries:
            raise InputError("В файлах не найдено ни одной записи о литературе. Проверьте, что раздел назван "
                             "«Основная литература» или «Негізгі әдебиет», либо добавьте словарь заголовков.")
        editions, fund_rows = intake.fund(given["fund"][0])
        shelves = [Shelf(editions), Shelf([e for path in given["ebs"] for e in intake.ebs(path)])]
        groups = [g for path in given["students"] for g in intake.students(path)]
        decisions, notes = _decisions(given["confirmed"], intake, ctx.state_dir / "pairs.json")
        said = by_record(decisions)
        for entry in entries:
            entry.said = said.get(fold(entry.text), {})
            for shelf in shelves:
                match(entry, shelf, Decimal(params["exact"]), Decimal(params["similar"]))
        _ask_ai(ctx, entries, shelves[0])
        for entry in entries:
            book = entry.book
            if not (entry.found or entry.doubts or entry.trouble or book.year or book.isbns):
                entry.trouble = NO_YEAR                  # без года и ISBN неясно, что именно покупать
            entry.status = status(entry, ctx.today)
        since = dt.date.fromisoformat(params["since"]) if params["since"] else _year_ago(ctx.today)
        if since > ctx.today:
            raise InputError("«Обновление фонда считать с даты»: дата ещё не наступила.")
        per_student = {MAIN: ctx.norms.number("copies_main"), EXTRA: ctx.norms.number("copies_extra")}
        facts = report.Facts(
            cards=cards(units, entries, ctx.norms.number("min_titles")), entries=entries,
            needs=needs(entries, groups, per_student, ctx.today), renewal=renewal(fund_rows, since, ctx.today),
            problems=intake.problems, since=since, today=ctx.today, min_titles=ctx.norms.number("min_titles"),
            courses_norm=ctx.norms.number("courses_share"),
            renewal_norm=ctx.norms.number("renewal_share"), max_age=int(ctx.norms.number("max_age")),
            has_students=bool(groups), has_ebs=bool(given["ebs"]), has_dates=any(r["received"] for r in fund_rows),
            fund_file=given["fund"][0].name)
        notes += intake.notes + _notes(facts, groups)
        if not intake.has_copies:
            notes.insert(0, "В выгрузке фонда не найдена колонка «Экземпляров»: каждая строка посчитана "
                            "как один экземпляр.")
        if ctx.demo:
            notes.append(demo.report(entries))
        return _result(facts, ctx, notes)


def _result(f: report.Facts, ctx: Context, notes: list[str]) -> Result:
    findings = report.findings(f, ctx.norms)
    if len(findings) > report.MAX_FINDINGS:
        notes.append(f"На экране {report.MAX_FINDINGS} замечаний из {len(findings)}, полный перечень — в карте.")
    return Result(summary=_summary(f), metrics=_metrics(f), findings=findings[:report.MAX_FINDINGS],
                  charts=[_chart(f)], tables=report.screen_tables(f), drafts=report.drafts(f, ctx.norms),
                  files=report.files(f, ctx.out_dir, findings), notes=notes)


def _summary(f: report.Facts) -> str:
    ready, pairs = sum(c.verdict in report.READY for c in f.cards), len(report.pairs(f))
    text = (f"Литературой на языке обучения обеспечено {ready} из "
            f"{plural(len(f.cards), 'дисциплины', 'дисциплин', 'дисциплин')} ({percent(ready, len(f.cards))} %), "
            f"по приказу нужно {plain(f.courses_norm)} %.")
    if f.has_students:
        text += f" К закупке: {plural(f.to_buy, 'экземпляр', 'экземпляра', 'экземпляров')}"
        text += f", из них {f.analogs} — аналоги на языке обучения." if f.analogs else "."
    if pairs:
        text += f" На проверке у библиотекаря: {plural(pairs, 'пара', 'пары', 'пар')} книг."
    return text


def _metrics(f: report.Facts) -> list[Metric]:
    ready, pairs = sum(c.verdict in report.READY for c in f.cards), len(report.pairs(f))
    books = [e for e in f.entries if e.status != NOT_BOOK]
    covered = sum(e.status in COVERED for e in books)
    purchase = "нет данных о контингенте"
    if f.has_students:
        analogs, in_ebs = sum(n.analog for n in f.needs), sum(n.ebs_until is not None for n in f.needs)
        purchase = plural(len(f.needs), "издание", "издания", "изданий")
        purchase += f", из них подобрать аналог: {analogs}" if analogs else ""
        purchase += f", есть в ЭБС: {in_ebs}" if f.has_ebs else ", ЭБС не проверена"
    return [Metric("Дисциплин обеспечено", f"{ready} из {len(f.cards)}",
                   f"основных книг на языке обучения не меньше {plain(f.min_titles)}",
                   "good" if percent(ready, len(f.cards)) >= f.courses_norm else "bad"),
            Metric("Записей с доступной книгой", f"{covered} из {len(books)}", f"{percent(covered, len(books))} %"
                   + ("; сайты, статьи и законы не в счёт" if len(books) < len(f.entries) else "")),
            Metric("Пар на проверку", str(pairs), "решает библиотекарь", "warn" if pairs else "good"),
            Metric("Купить экземпляров", str(f.to_buy) if f.has_students else "—", purchase)]


def _year_ago(today: dt.date) -> dt.date:
    try:
        return today.replace(year=today.year - 1) + dt.timedelta(days=1)
    except ValueError:                                   # 29 февраля
        return today.replace(year=today.year - 1, month=3, day=1)


def _decisions(paths: list[Path], intake: Intake, memory: Path) -> tuple[list[dict], list[str]]:
    """Решения из файла важнее запомненных. Вместе они сохраняются для следующего запуска."""
    notes, saved = [], []
    if memory.exists():
        try:
            saved = json.loads(memory.read_text(encoding="utf-8"))
        except ValueError:
            notes.append("Память о прошлых решениях повреждена. Загрузите последний файл решений ещё раз.")
    fresh = [d for path in paths for d in intake.decisions(path)]
    merged = list({(d["record"], d["id"]): d for d in saved + fresh}.values())
    if fresh:
        draft = memory.with_suffix(".new")
        draft.write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding="utf-8")
        draft.replace(memory)
    return merged, notes


def _ask_ai(ctx: Context, entries, fund: Shelf) -> None:
    """ИИ только предлагает пару: ID и цитату сверяет код, решает библиотекарь."""
    if not ctx.ai.enabled:
        return
    lost = [(e, nearest(e.text, fund)) for e in entries if not e.found and not e.doubts]
    lost = [(e, options) for e, options in lost if options][:AI_RECORDS]
    if not lost:
        return
    data = "\n\n".join(f"Запись {n}: {e.text}\n" + "\n".join(f"  ID {x.ids[0]}: {x.label}" for x in options)
                       for n, (e, options) in enumerate(lost, start=1))
    names = {a.written for e, options in lost for a in (*e.book.authors, *(a for x in options for a in x.book.authors))}
    answer = ctx.ai.ask_json("подбор книги", AI_TASK, data, AI_SCHEMA, names=sorted(names)) or {}
    for pair in answer.get("pairs", []):
        number, quote = pair.get("record"), str(pair.get("quote", ""))
        if number not in range(1, len(lost) + 1):
            continue
        entry, options = lost[number - 1]
        edition = next((x for x in options if x.ids[0] == pair.get("id")), None)
        quoted = len(fold(quote)) > 3 and fold(quote) in fold(entry.text)
        if edition and quoted and not entry.doubts and entry.verdict(edition) is not False:
            entry.doubts, entry.trouble = [(edition, f"предложил ИИ по словам «{quote}»")], ""


def _chart(f: report.Facts) -> Chart:
    tone = {FULL: "good", LACK: "bad", UNSURE: "warn"}
    worst = sorted(f.cards, key=lambda c: percent(c.count(*COVERED), c.books))[:12]
    bars = [Bar(_bar_label(c.unit.name, c.unit.language or "язык не указан"), percent(c.count(*COVERED), c.books),
                f"{c.count(*COVERED)} из {c.books}", tone.get(c.verdict, "neutral")) for c in worst]
    return Chart("Сколько книг из силлабуса доступно на языке обучения", bars, 100,
                 "Показаны 12 дисциплин с наименьшей долей" if len(f.cards) > 12 else "")


def _bar_label(name: str, language: str) -> str:
    """Подпись идёт на слайд, места на 45 знаков. Сокращается название: без языка обучения строки не различить."""
    room = BAR_LABEL - len(language) - 2
    return f"{name if len(name) <= room else name[:room - 1].rstrip(' ,.') + '…'}, {language}"


def _notes(f: report.Facts, groups) -> list[str]:
    notes = [report.how_counted(f) + " Сколько изданий нужно, приказ не называет, это решает вуз."]
    if not f.has_ebs:
        notes.append("Файла ЭБС нет: электронный доступ не проверен.")
    if not f.has_students:
        notes.append("Данных о контингенте нет: число экземпляров к закупке не рассчитано.")
    elif unknown := [c.unit for c in f.cards if not any(g.studies(c.unit) for g in groups)]:
        notes.append("Не найдено число студентов, закупка не рассчитана: "
                     + ", ".join(f"{u.name} ({u.language})" for u in unknown) + ".")
    if codes := sorted({u for u in {c.unit.language for c in f.cards} | {g.language for g in groups}
                        if u and not u.endswith("кий")}):
        notes.append(f"Непонятный язык обучения: «{'», «'.join(codes)}». Напишите «казахский», «русский» или "
                     "«английский», иначе книги для этих дисциплин не найдутся.")
    if uncounted := {x.label for e in f.with_status(UNCOUNTED) for x in e.fits(False)}:
        notes.append(f"В фонде не указано число экземпляров, изданий: {len(uncounted)}. Закупка по ним не рассчитана.")
    if any(n.students for n in f.needs):
        notes.append("Если книга нужна в двух дисциплинах, студенты складываются, даже когда это одни и те же люди.")
    if any(e.doubts for e in f.entries):
        notes.append("Книги, которые ждут проверки, в закупку не входят. Внесите решения и запустите агента ещё раз.")
    if stale := sum(not e.confirmed and any(d.approved for d in e.said.values()) for e in f.entries):
        notes.append(f"Прошлых решений не применено: {stale}. Номера больше нет в фонде или под ним другая книга.")
    return notes


AGENT = BookCoverage()
