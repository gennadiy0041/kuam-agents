"""Досье аккредитации: чем подтверждена каждая рекомендация экспертов и чего не хватает к визиту."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import replace
from pathlib import Path

from kuam_core.contract import Agent, Column, Context, InputError, InputSpec, Manifest, Param, Result
from kuam_core.tables import ROW, norm, read_rows, read_table, to_text

from . import demo, rules
from .report import Report
from .rules import Doc, Rec

TABLES = (".xlsx", ".csv")
FILES = (".pdf", ".docx", ".doc", ".pptx", ".jpg", ".jpeg", ".png")
NO_STANDARD = "Стандарт не указан"
STANDARD = Column("standard", "Стандарт", ("стандарт аккредитации", "наименование стандарта", "критерий", "раздел",
                                           "номер стандарта", "№ стандарта", "стандарт атауы"), required=False)
RECOMMENDATIONS = (
    Column("number", "Номер рекомендации", ("номер", "код рекомендации", "ұсыныс нөмірі", "ұсыным нөмірі",
                                            "ұсыныстың нөмірі", "№", "№ п/п", "р/с", "рет №")),
    STANDARD,
    Column("text", "Рекомендация", ("рекомендация экспертов", "текст рекомендации", "содержание рекомендации",
                                    "рекомендации", "рекомендации экспертов", "рекомендации вэк", "рекомендация вэк",
                                    "рекомендации внешней экспертной комиссии", "рекомендации экспертной комиссии",
                                    "рекомендации экспертной группы", "рекомендации внешних экспертов",
                                    "замечания и рекомендации", "формулировка", "ұсыныс", "ұсыным", "ұсыныстар",
                                    "ұсыныс мәтіні", "ұсыныс мазмұны", "сарапшылардың ұсыныстары")),
    Column("owner", "Ответственное подразделение", (
        "подразделение", "ответственный", "ответственные", "ответственные подразделения", "ответственные исполнители",
        "ответственный исполнитель", "ответственное лицо", "ответственные лица", "исполнитель", "исполнители",
        "жауапты бөлімше", "жауапты", "жауаптылар", "жауапты орындаушы", "жауапты орындаушылар")),
    Column("due", "Срок", ("срок исполнения", "срок выполнения", "сроки", "сроки исполнения", "сроки выполнения",
                           "срок реализации", "сроки реализации", "срок устранения", "сроки устранения", "мерзімі",
                           "мерзім", "орындау мерзімі", "орындалу мерзімі")),
    Column("status", "Статус", ("состояние", "статус выполнения", "статус исполнения", "статус рекомендации",
                                "отметка о выполнении", "отметка об исполнении", "отметка о реализации", "ход исполнения",
                                "ход выполнения", "выполнение", "исполнение", "мәртебесі", "күйі", "орындалуы",
                                "орындалу мәртебесі", "орындалу күйі", "орындалу барысы")),
    Column("issued", "Дата рекомендации", ("дата отчета экспертов", "дата заключения", "дата отчета вэк", "дата визита",
                                           "ұсыныс күні"), required=False),
    # «Мероприятия» сюда не относятся: обычно это план, а не то, что уже сделано
    Column("done", "Что сделано", ("принятые меры", "проведенная работа", "проделанная работа", "результат",
                                   "не істелді", "атқарылған жұмыс"), required=False),
)
EVIDENCE = (
    Column("rec", "Номер рекомендации", ("№ рекомендации", "рекомендация", "рекомендация №", "рекомендации",
                                         "номера рекомендаций", "код рекомендации", "к рекомендации",
                                         "ұсыныс нөмірі", "ұсыным нөмірі", "ұсыныстың нөмірі", "ұсыныс")),
    Column("title", "Документ", ("название документа", "наименование документа", "подтверждающий документ",
                                 "подтверждающие документы", "подтверждение", "документы", "наименование", "название",
                                 "құжат", "құжат атауы", "құжаттың атауы", "растайтын құжат")),
    Column("kind", "Вид документа", ("вид", "тип документа", "тип", "құжат түрі", "құжаттың түрі", "түрі"),
           required=False),
    Column("date", "Дата документа", ("дата", "дата и номер", "номер и дата", "дата утверждения", "дата принятия",
                                      "реквизиты", "реквизиты документа", "құжат күні", "құжаттың күні", "күні")),
    Column("number", "Номер документа", ("рег номер", "регистрационный номер", "номер", "№ документа", "құжат нөмірі",
                                         "құжаттың нөмірі"), required=False),
    Column("place", "Где лежит", ("место хранения", "где хранится", "ссылка", "файл", "имя файла", "путь", "папка",
                                  "расположение", "сақталған жері", "қайда сақталған", "сақтау орны"), required=False),
    STANDARD,
)


class AccreditationFile(Agent):
    manifest = Manifest(
        key="accreditation_file", order=11, name_ru="Досье аккредитации", name_kk="Аккредиттеу досьесі",
        tagline="Показывает, чем подтверждена каждая рекомендация экспертов и чего не хватает",
        problem="Выполнение рекомендаций внешних экспертов подтверждают документами, а хранятся они в разных "
                "подразделениях. К следующему визиту удобно видеть в одном перечне, что уже подтверждено "
                "и что осталось собрать.",
        owner="Отдел качества", trigger="Раз в месяц и перед каждым визитом экспертов",
        steps=("Читает перечень рекомендаций и перечень документов, находит нужные колонки по смыслу",
               "Раскладывает документы по рекомендациям, в том числе когда один документ указан сразу к нескольким",
               "Отличает результат (отчёт, протокол, акт) от намерения (план, приказ)",
               "Проверяет дату: документ не раньше рекомендации и не старше срока, принятого в вузе. У положений "
               "и политик возраст не важен",
               "Ставит готовность: подтверждено, подтверждено частично или нет документа",
               "Показывает сроки, которые прошли или наступают перед самым визитом",
               "Собирает досье по стандартам, список «что собрать» и черновики поручений"),
        outputs=("Досье по стандартам, DOCX", "Список «Что собрать к визиту», XLSX",
                 "Поручения подразделениям, черновики и DOCX"),
        ai_role="Не используется. Готовность определяют правила, которые можно проверить по таблице норм.",
        human_decision="Отдел качества читает документы по существу, правит досье и сам рассылает поручения. "
                       "Статус рекомендации меняет ответственное подразделение.",
        analog="Куинс-колледж, Городской университет Нью-Йорка (CUNY): перечень доказательств к аккредитации MSCHE",
        analog_url="https://www.qc.cuny.edu/accreditation/middle-states/",
        analog_result="По странице колледжа, рабочие группы по семи стандартам собирали перечень доказательств и "
                      "восполняли пробелы. Отдельная программа не описана, эффект в цифрах не опубликован.",
        inputs=(
            InputSpec("recommendations", "Перечень рекомендаций",
                      "Номер, стандарт, рекомендация, подразделение, срок, статус. По желанию — дата рекомендации "
                      "и что сделано", TABLES, columns=RECOMMENDATIONS),
            InputSpec("evidence", "Перечень документов",
                      "Номер рекомендации, документ, вид (план, приказ, отчёт, протокол, скриншот), дата, номер, "
                      "где лежит", TABLES, columns=EVIDENCE),
            InputSpec("files", "Сами документы",
                      "Если загрузить, агент проверит, что каждый файл из графы «Где лежит» на месте. Содержание "
                      "не читает, файлы Excel не сверяет", FILES, required=False, multiple=True),
        ),
        params=(Param("visit", "Дата визита экспертов", "", "Нужна всегда: от неё считаются сроки и свежесть", "date"),
                Param("issued", "Дата отчёта экспертов", "", "Если в перечне нет графы «Дата рекомендации»", "date")),
        data="internal",
    )

    def demo_inputs(self, folder: Path) -> dict[str, list[Path]]:
        return demo.files(folder)

    def demo_params(self) -> dict[str, str]:
        return {"visit": demo.VISIT.isoformat()}

    def demo_date(self) -> dt.date:
        return demo.TODAY

    def run(self, inputs, params, ctx: Context) -> Result:
        frame = rules.Rules(ctx.today, _visit(params["visit"], ctx.today), _whole(ctx.norms, "evidence_months"),
                            _whole(ctx.norms, "prepare_days"))
        report = Report(frame, ctx.norms, _whole(ctx.norms, "max_recs"))
        issued = dt.date.fromisoformat(params["issued"]) if params["issued"] else None
        if issued and issued > ctx.today:
            raise InputError(f"Дата отчёта экспертов {issued:%d.%m.%Y} ещё не наступила. Укажите дату прошлого отчёта.")
        report.recs = read_recommendations(inputs["recommendations"][0], issued, report)
        entries = read_evidence(inputs["evidence"][0], ctx.norms, report)
        if files := inputs.get("files"):
            check_files(files, [doc for doc, *_ in entries], report)
        report.orphans, report.repeats = rules.attach(report.recs, entries, frame)
        report.docs = [doc for doc, *_ in entries]
        check_match(report, entries)
        return report.result(ctx.out_dir)


def _visit(text: str, today: dt.date) -> dt.date:
    if not text:
        raise InputError("Укажите дату визита экспертов: от неё считаются сроки и свежесть документов.")
    visit = dt.date.fromisoformat(text)
    if visit < today:
        raise InputError(f"Дата визита {visit:%d.%m.%Y} уже прошла. Укажите дату следующего визита.")
    return visit


def _whole(norms, key: str) -> int:
    value = norms.number(key)
    if value != int(value) or value < 1:
        raise InputError(f"Норма «{norms.get(key).title}» — {value}. Нужно целое число от 1.")
    return int(value)


def _columns(path: Path, columns: tuple[Column, ...]) -> tuple[Column, ...]:
    """Ядро не различает «№ рекомендации» и «Рекомендации»: знак номера отбрасывается. Смотрим заголовки сами."""
    top = [[str(cell or "") for cell in cells] for _, cells in read_rows(path)[:20]]
    named = tuple(norm(h) for heads in top for h in heads if re.match(r"\s*рекомендации\s", h, re.I) and len(h) < 60)
    columns = tuple(replace(c, aliases=(*c.aliases, *named)) if c.key == "text" else c      # «Рекомендации ВЭК НААР»
                    for c in columns)
    for heads in top:
        marked = next((i for i, h in enumerate(heads) if "№" in h and len(h) < 40
                       and re.search("рекомендаци|ұсыны", h, re.I)), None)
        if marked is None:
            continue
        name, number = norm(heads[marked]), columns[0]
        numbered = replace(number, aliases=(name, *number.aliases))
        if name not in map(norm, heads[:marked]):
            return numbered, *columns[1:]
        # Текст стоит левее номера, а ядро берёт первую подходящую колонку: сначала отдаём ему текст
        text = next((c for c in columns if c.key == "text"), Column("text", "Текст рекомендации", (name,), required=False))
        return replace(text, aliases=(name, *text.aliases)), numbered, *(c for c in columns[1:] if c.key != "text")
    return columns


def _values(row: dict, columns: tuple[Column, ...]) -> dict[str, str]:
    """Значения одной строкой. Прочерк — это пустая ячейка."""
    values = {c.key: " ".join(to_text(row[c.key]).split()) for c in columns}
    return {key: value if norm(value) else "" for key, value in values.items()}


NOTHING = ("нет", "нет документа", "отсутствует", "не указан", "не указано", "нет данных", "н д", "жоқ")


def _is_total(values: dict[str, str]) -> bool:
    first = next((v for v in values.values() if v), "")
    return norm(first).split()[:1] in (["итого"], ["всего"], ["барлығы"], ["жиыны"])


def read_recommendations(path: Path, issued: dt.date | None, report: Report) -> list[Rec]:
    """Строки-заголовки «Стандарт 2. Программы» относятся ко всем строкам под ними."""
    recs, section, above, today = [], "", "", report.rules.today
    columns = _columns(path, RECOMMENDATIONS)
    for row in read_table(path, columns, merged_numbers=True):       # числа здесь — номера, а не количества
        values, place = _values(row, RECOMMENDATIONS), f"{path.name}, строка {row[ROW]}"
        filled = [key for key, value in values.items() if value]
        if not filled or _is_total(values):
            continue
        if len(filled) == 1 and _is_section(filled[0], values[filled[0]]):
            section, above = values[filled[0]], ""
            continue
        number = rules.number_text(row["number"]) if values["number"] else ""
        if not values["text"] and not re.search(r"\d", number):        # строка с подписью или строка без рекомендации
            report.unread.append((place, " | ".join(values[k] for k in filled), "Нет ни номера, ни текста рекомендации"))
            continue
        if isinstance(row["number"], dt.date):
            report.dated.append(f"{place}: {number}")
        above = values["standard"] or above
        standard = values["standard"] or section
        if not standard and above and _continues(number, above):
            standard = above
            report.carried.append(row[ROW])
        due, due_text = rules.read_due(row["due"])
        own, own_text = rules.read_date(row["issued"])
        if own_text and (not own or own > today):
            why = "ещё не наступила" if own else "не читается"
            report.unread.append((place, own_text, f"Дата рекомендации {why}: проверка «документ раньше "
                                                   "рекомендации» для неё не сделана"))
            own = None
        recs.append(Rec(row[ROW], number, standard or NO_STANDARD, values["text"] or rules.NO_TEXT, values["owner"],
                        own or (None if own_text else issued), due, due_text if values["due"] else "",
                        rules.read_status(row["status"]), values["status"], values["done"]))
    if not recs:
        raise InputError(f"В файле «{path.name}» нет ни одной рекомендации с номером или текстом.")
    rules.unite_standards(recs)
    recs = rules.unite_rows(recs, today)
    rules.mark_repeats(recs)
    report.rec_file = path.name
    return recs


def _continues(number: str, standard: str) -> bool:
    """Стандарт вписан только в первую строку группы. «2.3» под «Стандартом 1» к нему не относится."""
    head, dot, _ = rules.number_key(number).partition(".")
    named = rules.standard_number(standard)
    return not (dot and named) or head == named


def _is_section(key: str, value: str) -> bool:
    named = re.match(r"(?:стандарт|критерий|раздел)\b|\d+\s*-?\s*стандарт\b", value, re.I)
    return bool(named) or (key in ("number", "standard") and not rules.looks_numeric(value))


def _words(norms, key: str) -> list[str]:
    return [stem for word in norms.text(key).split(",") if (stem := norm(word))]


def read_evidence(path: Path, norms, report: Report) -> list[tuple[Doc, object, str]]:
    plans, results, lasting = (_words(norms, key) for key in ("plan_words", "result_words", "lasting_words"))
    entries, section = [], ""
    for row in read_table(path, _columns(path, EVIDENCE), merged_numbers=True):
        values = {k: "" if k != "rec" and norm(v) in NOTHING else v for k, v in _values(row, EVIDENCE).items()}
        filled = [key for key, value in values.items() if value]
        if not filled or _is_total(values):
            continue
        if filled in (["rec"], ["standard"]) and _is_heading(values[filled[0]]):
            section = values[filled[0]]
            continue
        title, kind = values["title"], values["kind"]
        if not title and not kind and not values["place"]:
            report.blank.append(row[ROW])                     # номер есть, документа ещё нет: обычная заготовка
            continue
        date, date_text = rules.read_date(row["date"]) if values["date"] else (None, "")
        number = re.sub(r"^\s*№\s*", "", values["number"])
        if not date_text and rules.one_kind(title, [*plans, *results]):       # «Протокол № 5 от 18.06.2026»
            date = rules.read_date(title)[0] or rules.read_date(number)[0]
        texts = [re.sub(r"[,/]|\s+(?:и|және)\s+", ";", kind), title]             # в графе «вид» бывает «приказ, протокол»
        if isinstance(row["rec"], dt.date):
            report.dated.append(f"{path.name}, строка {row[ROW]}: {rules.number_text(row['rec'])}")
        doc = Doc(row[ROW], title or kind or "Без названия", rules.read_kind(texts, plans, results), kind, date,
                  date_text, number, values["place"],
                  named=bool(rules.read_kind(texts[:1], plans, results)),
                  lasting=rules.is_lasting(texts, [*plans, *results], lasting))
        entries.append((doc, row["rec"] if values["rec"] else "", values["standard"] or section))
    if not entries:
        raise InputError(f"В файле «{path.name}» не вписан ни один документ. Заполните графу «Документ».")
    report.doc_file = path.name
    return entries


def _is_heading(value: str) -> bool:
    """Строка «Стандарт 2. Программы» или подпись под таблицей, а не номер рекомендации без документа."""
    return _is_section("", value) or (len(value.split()) > 1 and not re.search(r"\d", value))


def check_match(report: Report, entries: list) -> None:
    """Когда не подошёл ни один документ, дело в записи номеров. Отчёт «документов нет» был бы неверным."""
    if len(entries) < 3 or any(rec.links for rec in report.recs):
        return
    theirs = list(dict.fromkeys(key for _, key in report.orphans if key))[:3]
    ours = [rec.number for rec in report.recs if rec.number][:3]
    dates = any(re.fullmatch(r"\d\d\.\d\d\.\d{4}", key) for key in theirs)
    hint = " Excel мог превратить номера в даты: задайте графе с номером формат «Текстовый»." if dates else ""
    raise InputError(
        f"Ни один документ не удалось отнести к рекомендации. Номера в «{report.rec_file}»: {', '.join(ours) or 'не указаны'}. "
        f"Номера в «{report.doc_file}»: {', '.join(theirs) or 'не указаны'}. Запишите их одинаково и запустите ещё раз.{hint}")


_FILE = re.compile(r"[^\\/\n;,|]+?\.(?:" + "|".join(f.lstrip(".") for f in FILES) + r")(?!\w)", re.I)
_LINK = re.compile(r"(?:https?://|www\.)\S+", re.I)


def check_files(paths: list[Path], docs: list[Doc], report: Report) -> None:
    """Сверить имена файлов из графы «Где лежит» с загруженными. Папку или номер дела проверить нельзя."""
    names = {p: f" {norm(p.stem if len(p.stem) >= 100 else p.name)} " for p in paths}       # длинное имя ядро обрезает
    for doc in docs:
        wanted = [name.strip() for name in _FILE.findall(_LINK.sub(" ", doc.place))]      # страницу сайта не загружают
        found = [p for p, name in names.items() if name in f" {norm(doc.place)} "]
        whole = [names[p] for p in found if p.stat().st_size]
        if len(whole) < len(wanted):
            doc.file = next((w for w in wanted if not any(name in f" {norm(w)} " for name in whole)), wanted[0])
            empty = any(names[p] in f" {norm(doc.file)} " for p in found)
            doc.file_issue = f"файл «{doc.file}» пустой" if empty else f"файла «{doc.file}» нет среди загруженных"
    listed = [f" {norm(f'{doc.place} {doc.title}')} " for doc in docs]
    report.extra = [p.name for p in paths if not any(f" {norm(p.stem)} " in text for text in listed)]
    report.files = len(paths)


AGENT = AccreditationFile()
