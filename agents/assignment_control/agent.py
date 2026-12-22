"""Контроль поручений: протокол → реестр со сроками, вопросы секретарю, сводка для ректора."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from kuam_core.contract import Agent, Column, Context, Finding, InputError, InputSpec, Manifest, Param, Result
from kuam_core.docs import read_blocks
from kuam_core.tables import ROW, norm, read_table, to_text

from . import demo
from .dates import Deadline, WorkCalendar, find_deadline, read_date
from .protocol import (SURNAME_ONLY, Directory, is_decision, position_only, read_header, read_point, split_points,
                       unspaced)
from .report import Report
from .rules import (BAD_DUE, BAD_STATUS, DONE, NO_OWNER, NO_RESULT, WORK, Record, add_gaps, merge, parse_doubts,
                    read_status, state)

REGISTRY = (
    Column("number", "№", ("номер", "п п", "р с"), required=False),
    Column("protocol", "Протокол", ("протокола", "номер протокола", "номер и дата протокола", "протокола и дата",
                                    "протокола дата", "хаттама", "хаттама нөмірі"), required=False),
    Column("date", "Дата протокола", ("хаттама күні",), required=False),
    Column("point", "Пункт", ("пункта", "пункт протокола", "номер пункта", "тармақ"), required=False),
    Column("task", "Поручение", ("поручения", "текст поручения", "содержание поручения", "содержание", "задача",
                                 "решение", "мероприятие", "тапсырма", "тапсырма мазмұны")),
    Column("owner", "Ответственный", ("ответственные", "ответственный должность", "ответственный исполнитель",
                                      "ответственные исполнители", "ответственное лицо", "исполнитель", "исполнители",
                                      "жауапты", "жауапты орындаушы", "орындаушы")),
    Column("due", "Срок", ("сроки", "срок исполнения", "срок выполнения", "сроки исполнения", "срок до",
                           "первоначальный срок", "мерзімі", "орындау мерзімі", "орындалу мерзімі")),
    Column("status", "Статус", ("состояние", "отметка об исполнении", "отметка о выполнении", "статус исполнения",
                                "мәртебесі", "орындалуы"), required=False),
    Column("done", "Дата исполнения", ("исполнено дата", "фактическая дата", "дата выполнения", "орындалған күні"),
           required=False),
    Column("proof", "Подтверждение", ("подтверждение документ", "подтверждающий документ", "документ",
                                      "растайтын құжат"), required=False),
    Column("new_due", "Новый срок", ("срок перенесён на", "жаңа мерзім"), required=False),
    Column("reason", "Основание переноса", ("основание", "ауыстыру негізі"), required=False),
    Column("doubts", "Что уточнить", required=False),
    Column("how", "Как получен срок", required=False),
)
POSITIONS = (Column("name", "Должность", ("наименование должности", "лауазым")),
             Column("variants", "Варианты написания", ("варианты", "другие названия"), required=False))
TOTAL = (["итого"], ["всего"], ["барлығы"], ["жиыны"])
YES_NO = {"да": True, "иә": True, "нет": False, "жоқ": False}
WORDING = {"type": "object", "additionalProperties": False, "required": ["items"], "properties": {"items": {
    "type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["id", "wording"],
                               "properties": {"id": {"type": "integer"}, "wording": {"type": "string"}}}}}}
WORDING_TASK = (
    "Перед тобой пункты протокола, в которых неясен результат. Для каждого предложи одну формулировку, по которой "
    "видно, какой документ, список или действие подтвердит исполнение. Пиши на языке пункта, до 25 слов. "
    "Не называй ответственных, сроки и числа, которых нет в пункте: их назначает руководитель.")


class AssignmentControl(Agent):
    manifest = Manifest(
        key="assignment_control", order=4, name_ru="Контроль поручений ректората",
        name_kk="Ректорат тапсырмаларын бақылау",
        tagline="Превращает протокол в реестр поручений со сроками и готовит сводку на одну страницу",
        problem="Поручения совещаний записаны в протоколах. Чтобы следить за сроками, их вручную переносят в реестр, "
                "считают даты и собирают сводку. Единый реестр избавляет от повторного ввода.",
        owner="Канцелярия", trigger="Когда подписан протокол и раз в неделю перед совещанием",
        steps=("Находит в протоколе раздел решений и делит его на пункты, русские и казахские",
               "Выделяет поручение, ответственную должность и срок, показывает расчёт срока",
               "Неполные пункты не дополняет сам, а готовит вопрос секретарю",
               "Сверяет пункты с реестром, чтобы не было повторов",
               "Определяет, где срок прошёл, где близко и где нет подтверждения",
               "Готовит напоминания и сводку на одну страницу"),
        outputs=("Обновлённый реестр поручений, XLSX", "Сводка для ректора на одну страницу, DOCX",
                 "Вопросы по неполным пунктам", "Черновики напоминаний и записей в реестр"),
        ai_role="По умолчанию выключен. С разрешения вуза модель на его сервере предлагает более ясную формулировку "
                "пункта без проверяемого результата. Срок и ответственного ИИ не назначает.",
        human_decision="Секретарь подтверждает записи, сам отправляет напоминания и отмечает исполнение. "
                       "Срок переносит руководитель.",
        analog="Калифорнийский университет в Сан-Диего: TritonGPT, помощник Expert Notetaker",
        analog_url="https://tritonai.ucsd.edu/training-resources/tritongpt/assistants.html",
        analog_result="Из расшифровки или заметок встречи помощник составляет перечень решений и таблицу поручений: "
                      "задача, ответственный, срок, статус. Измеренный эффект не опубликован.",
        inputs=(InputSpec("protocol", "Протокол или лист решений",
                          "Номер, дата, раздел «Решили» с пунктами или таблица решений (таблица — только в DOCX). "
                          "Можно несколько файлов",
                          (".docx", ".pdf", ".txt"), required=False, multiple=True),
                InputSpec("registry", "Действующий реестр",
                          "Прошлый файл «Реестр поручений.xlsx». Без него начнётся новый реестр. "
                          "Свои графы, которых нет в образце, не переносятся",
                          (".xlsx", ".csv"), required=False, columns=REGISTRY),
                InputSpec("positions", "Справочник должностей",
                          "Должность и варианты написания. Без файла работает встроенный",
                          (".xlsx", ".csv"), required=False, columns=POSITIONS)),
        params=(Param("soon", "За сколько дней «срок близко»", "3", "Целое число дней", "number", 0, 60),
                Param("workdays", "Считать эти дни рабочими", "нет", "да или нет"),
                Param("days_off", "Дополнительные нерабочие даты", "",
                      "Через запятую, ДД.ММ.ГГГГ: Курбан-айт, переносы выходных"),
                Param("ai", "Разрешить ИИ для обезличенного текста", "нет",
                      "да или нет; только с письменного разрешения вуза")),
        data="internal", schedule_hours=168,
    )

    def demo_inputs(self, folder: Path) -> dict[str, list[Path]]:
        return {"protocol": [demo.protocol(folder)], "registry": [demo.registry(folder)]}

    def demo_date(self) -> dt.date:
        return demo.TODAY

    def run(self, inputs, params, ctx: Context) -> Result:
        if not inputs.get("protocol") and not inputs.get("registry"):
            raise InputError("Загрузите протокол или действующий реестр: нужен хотя бы один файл.")
        soon, by_workdays, use_ai = _whole(params["soon"]), _flag(params, "workdays"), _flag(params, "ai")
        calendar = WorkCalendar(ctx.norms.text("weekend"), ctx.norms.text("holidays"), ctx.norms.text("days_off"),
                                params["days_off"], int(ctx.norms.number("start")), int(ctx.norms.number("week")))
        directory = read_positions((inputs.get("positions") or [Path(__file__).with_name("positions.csv")])[0])
        report = Report(ctx.today, soon, by_workdays, calendar, int(ctx.norms.number("report_days")), ctx.norms)
        old = read_registry(inputs["registry"][0], directory, calendar, report) if inputs.get("registry") else []
        new: list[Record] = []
        for path in inputs.get("protocol") or []:
            new += read_protocol(path, directory, calendar, report)
        report.records, report.known = merge(old, new)
        for rec in report.records:
            add_gaps(rec)
        report.states = {id(r): state(r, ctx.today, soon, calendar, by_workdays) for r in report.records}
        report.unknown = sorted({r.owner for r in new if r.owner and not directory.find(r.owner, anywhere=True)})
        if use_ai:
            suggest_wording([r for r in report.records if NO_RESULT in r.doubts and r.quote], directory, calendar, ctx)
        return report.result(ctx.out_dir)


def _whole(text: str) -> int:
    if not text.isdigit():
        raise InputError(f"«За сколько дней «срок близко»»: нужно целое число, а указано «{text}».")
    return int(text)


def _flag(params: dict[str, str], key: str) -> bool:
    if (answer := YES_NO.get(norm(params[key]))) is None:
        title = next(p.title for p in AssignmentControl.manifest.params if p.key == key)
        raise InputError(f"«{title}»: напишите «да» или «нет», а указано «{params[key]}».")
    return answer


def read_positions(path: Path) -> Directory:
    rows = ((to_text(r["name"]), to_text(r["variants"])) for r in read_table(path, POSITIONS))
    return Directory([(name, variants) for name, variants in rows if name])


def read_protocol(path: Path, directory: Directory, calendar: WorkCalendar, report: Report) -> list[Record]:
    blocks = unspaced(read_blocks(path))
    number, date = read_header(blocks)
    points, lost = split_points(blocks)
    if not points:
        raise InputError(f"В файле «{path.name}» не найдены пункты решения. Нужен заголовок «РЕШИЛИ», «ПОСТАНОВИЛИ» "
                         "или «ШЕШТІ» и пункты под ним либо таблица с графами «Поручение», «Ответственный», «Срок».")
    if path.suffix.lower() == ".pdf" and all(p.counted for p in points):
        raise InputError(f"В файле «{path.name}» пункты решения без номеров или оформлены таблицей. В PDF графы и абзацы "
                         "не различаются: загрузите этот протокол в формате DOCX.")
    if not number:
        raise InputError(f"В файле «{path.name}» не найден номер протокола. Напишите в начале «Протокол № 3 от "
                         "11.01.2027»: по номеру агент отличает новые пункты от уже внесённых.")
    vague, phrases = (_phrases(report.norms.text(key)) for key in ("vague", "decisions"))
    records = []
    for point in points:
        rec = read_point(point, directory, calendar, date, vague)
        rec.protocol, rec.date, rec.fresh, rec.source = number, date, True, f"{path.name}, {point.place}"
        (report.decisions if is_decision(rec, phrases) else records).append(rec)
    report.lost += [(f"{path.name}, {b.place}", directory.hide_names(b.text)[0], "Не относится ни к одному пункту")
                    for b in lost]
    report.protocols.append((path.name, number, date, len(records)))
    return records


def _phrases(text: str) -> list[str]:
    return [p.strip().lower().replace("ё", "е") for p in text.split(",") if p.strip()]


def read_registry(path: Path, directory: Directory, calendar: WorkCalendar, report: Report) -> list[Record]:
    records = []
    for row in read_table(path, REGISTRY, merged_numbers=True):
        source = f"{path.name}, строка {row[ROW]}"
        values = {c.key: directory.hide_names(" ".join(to_text(row[c.key]).split()), field=c.key == "owner")[0]
                  for c in REGISTRY}
        first = next((v for v in values.values() if v), "")
        if norm(first).split()[:1] in TOTAL and not values["owner"] and not values["due"]:
            continue
        if not values["task"]:
            report.lost.append((source, " | ".join(v for v in values.values() if v), "Нет текста поручения"))
            continue
        records.append(_registry_record(row, values, source, calendar, report))
    report.old_name = path.name
    return records


def protocol_number(text: str) -> tuple[str, dt.date | None]:
    """«Протокол № 3 от 11 января 2027 года» → «3» и дата."""
    text = re.sub(r"протокол\w*|хаттама\w*", " ", text.rpartition("№")[2], flags=re.I).strip()
    number, *rest = re.split(r"\s+от\s+|[\s(,]+(?=\d{1,2}[.\s]\S+[.\s]\d{4})", text, maxsplit=1)
    return number.strip(" .,"), read_date(rest[0]) if rest else None


def _registry_record(row: dict, values: dict[str, str], source: str, calendar: WorkCalendar, report: Report) -> Record:
    def date(key: str) -> dt.date | None:
        day = read_date(row[key])
        if values[key] and not day:
            title = next(c.title for c in REGISTRY if c.key == key)
            report.findings.append(Finding("low", f"Дата не читается: графа «{title}»", f"Поручение: {values['task']}",
                                           f"«{values[key]}»", source, "Записать дату в виде ДД.ММ.ГГГГ"))
        return day

    owner, doubts = position_only(values["owner"]), parse_doubts(values["doubts"])
    if values["owner"] and not owner:
        doubts[NO_OWNER] = SURNAME_ONLY
    number, protocol_date = protocol_number(values["protocol"])
    status = read_status(values["status"])
    rec = Record(
        task=values["task"], owner=owner, protocol=number, date=date("date") or protocol_date,
        point=values["point"].rstrip("."), status=status or WORK, mark=values["status"],
        done=date("done") or (read_date(values["status"]) if status == DONE else None), proof=values["proof"],
        new_due=date("new_due"), reason=values["reason"], number=values["number"], doubts=doubts, source=source,
        quote=values["task"])
    excel = read_date(values["due"]) if values["due"].isdigit() else None       # дата, сохранённая числом
    due = Deadline(excel) if excel else find_deadline(values["due"], rec.date, calendar, field=True)
    rec.due = due.date
    if due.problem:
        rec.doubts[BAD_DUE] = due.problem
    if due.date and f"{due.date:%d.%m.%Y}" in values["how"]:      # срок не правили вручную: прежний расчёт ещё верен
        rec.how = values["how"]
    elif not read_date(values["due"]):                            # «5 рабочих дней», «20.01»: дату посчитал агент
        rec.how = due.how
    doubts.pop(BAD_STATUS, None)
    if not status:
        doubts[BAD_STATUS] = f"«{rec.mark}»"
    return rec


def suggest_wording(records: list[Record], directory: Directory, calendar: WorkCalendar, ctx: Context) -> None:
    """ИИ предлагает формулировку. Предложение с новым сроком, числом или должностью отбрасывается."""
    if not records:
        return
    data = "\n".join(f"{i}. {r.quote}" for i, r in enumerate(records, start=1))
    text, names = directory.hide_names(data)
    answer = ctx.ai.ask_json("Формулировка неясного пункта", WORDING_TASK, text, WORDING, names=names)
    for item in (answer or {}).get("items", []):
        rec = dict(enumerate(records, start=1)).get(item["id"])
        if rec and wording_is_safe(rec, item["wording"], directory, calendar):
            rec.hint = item["wording"].strip()


def wording_is_safe(rec: Record, wording: str, directory: Directory, calendar: WorkCalendar) -> bool:
    due = find_deadline(wording, None, calendar)
    known = {h.name for h in directory.find(rec.quote, anywhere=True)}
    numbers = set(re.findall(r"\d+", wording)) <= set(re.findall(r"\d+", rec.quote))
    return (0 < len(wording.strip()) <= 300 and numbers and not due.date and not due.problem
            and {h.name for h in directory.find(wording, anywhere=True)} <= known)


AGENT = AssignmentControl()
