"""Проверка расписания: накладки, места, тип аудитории, окна и переходы — до публикации и со свободными вариантами."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from kuam_core.contract import SEVERITIES, Agent, Context, Finding, InputError, InputSpec, Manifest, Metric, Result
from kuam_core.tables import other_sheets, plural

from . import demo, report
from .intake import GROUPS, PLAN, ROOMS, SCHEDULE, Book, Reader
from .report import OWNER, SOLVED
from .rules import CLASH, GAP, MOVE, SEATS, TYPE, Checker, Issue, rows_text
from .rules import PLAN as BY_PLAN

TABLES = (".xlsx", ".csv")
MAX_FINDINGS = 20


class ScheduleCheck(Agent):
    manifest = Manifest(
        key="schedule_check", order=13, name_ru="Проверка расписания", name_kk="Сабақ кестесін тексеру",
        tagline="Находит накладки в расписании до публикации и предлагает свободный вариант",
        problem="Расписание складывается из сотен строк, и одна поздняя правка может поставить два занятия в одну "
                "аудиторию или одного преподавателя в две. Удобнее увидеть такие места до публикации и сразу "
                "с готовой заменой.",
        owner=OWNER, trigger="Перед публикацией расписания и после каждой крупной правки",
        steps=("Читает расписание, список аудиторий, численность групп и, если есть, учебный план",
               "Собирает потоки: одна дисциплина, преподаватель, аудитория и время — это одно занятие",
               "Ищет накладки аудиторий, преподавателей и групп. Числитель и знаменатель не пересекаются",
               "Сверяет места со студентами всего потока и тип аудитории с видом занятия",
               "Находит длинные окна, короткие переходы между корпусами и расхождения с планом",
               "Подбирает до трёх свободных вариантов и проверяет, что новой накладки не появится"),
        outputs=("Лист правок с вариантами, XLSX", "Расписание каждой группы с отметками, XLSX",
                 "Загрузка аудиторий по дням и парам", "Черновики: правки диспетчеру, согласование с кафедрами"),
        ai_role="Не используется: накладки и свободные места находит точный расчёт",
        human_decision="Какой вариант принять, решает офис регистратора, перенос времени согласует кафедра. "
                       "Агент не меняет расписание и ничего не рассылает.",
        analog="Имперский колледж Лондона, медицинский факультет: Timetabling Compliance Checker",
        analog_url="https://medlearn.imperial.ac.uk/innovation/?p=209",
        analog_result="Опытная версия: проверяет выгрузку расписания более чем по 12 правилам. По словам "
                      "разработчиков, верно находит накладки аудиторий. Эффект в цифрах не опубликован.",
        inputs=(
            InputSpec("schedule", "Расписание", "Одна строка — одно занятие: день, пара или время, неделя, группа, "
                      "дисциплина, вид, преподаватель, аудитория", TABLES, columns=SCHEDULE),
            InputSpec("rooms", "Аудитории", "Номер, число мест, тип, корпус", TABLES, columns=ROOMS),
            InputSpec("groups", "Группы", "Группа и число студентов", TABLES, columns=GROUPS),
            InputSpec("plan", "Учебный план на семестр", "Группа, дисциплина, занятий в неделю", TABLES,
                      required=False, columns=PLAN)),
        data="internal",
    )

    def demo_inputs(self, folder: Path) -> dict[str, list[Path]]:
        return demo.files(folder)

    def demo_date(self) -> dt.date:
        return demo.TODAY

    def run(self, inputs, params, ctx: Context) -> Result:
        files = {key: paths[0] for key, paths in inputs.items() if paths}
        book = Reader(files["schedule"], files["rooms"], files["groups"], files.get("plan"), ctx.norms).book
        if not book.lessons:
            reasons = "; ".join(f"{rows_text(d.rows)} — {d.what}" for d in book.doubts if not d.counted)
            raise InputError(f"В файле «{book.file}» нет ни одной строки, которую можно проверить: {reasons[:600]}.")
        checker = Checker(book, ctx.norms)
        load = checker.occupancy()
        issues = checker.issues()
        busy = {row for i in issues for row in i.rows}
        clean = sum(not busy & set(s.rows) for s in checker.sessions)
        groups = report.group_tables(issues, checker)             # расписание как в файле, до переносов
        left = checker.solve(issues)
        doubts = [table] if (table := report.doubt_table(book)).rows else []
        loads = report.load_table(checker, load)
        fixes = report.fix_table(issues, checker)
        return Result(
            summary=_summary(book, checker, issues, left), metrics=_metrics(checker, issues, clean),
            findings=_findings(book, checker, issues), charts=report.load_charts(checker, load),
            tables=[*([report.screen_table(issues, checker)] if issues else []), loads, groups[0], *doubts],
            files=[report.save_book(ctx.out_dir / "Лист правок.xlsx", [fixes, *doubts, loads],
                                    {fixes.title: [5, 18, 30, 34, 13, 13, 34, 34, 34, 18]}),
                   report.save_book(ctx.out_dir / "Расписание групп с отметками.xlsx", groups,
                                    {t.title: [15] + [27] * (len(t.columns) - 1) for t in groups[1:]})],
            drafts=report.drafts(issues, left, checker), notes=_notes(book, issues, files))


def _summary(book: Book, c: Checker, issues: list[Issue], left: int) -> str:
    groups = len({x.group for x in book.lessons})
    clashes = sum(i.kind == CLASH and i.sure for i in issues)
    text = f"Проверено {plural(len(c.sessions), 'занятие', 'занятия', 'занятий')} " \
           f"у {plural(groups, 'группы', 'групп', 'групп')}. " \
           + (f"Накладок: {clashes}, других замечаний: {len(issues) - clashes}." if issues else "Накладок и замечаний нет.")
    if clashes and not left:
        text += " Если принять первые варианты из листа правок, накладок не останется."
    elif left and not any(i.options for i in issues if i.kind == CLASH):
        text += " Свободного варианта для накладок на парах этого расписания нет."
    elif left:
        text += f" После первых вариантов из листа правок останется {plural(left, 'накладка', 'накладки', 'накладок')}."
    if doubtful := sum(i.kind == CLASH and not i.sure for i in issues):
        text += (f" Ещё {plural(doubtful, 'случай', 'случая', 'случаев')} нужно посмотреть: это одно общее занятие "
                 "или два разных.")
    if skipped := sum(len(d.rows) for d in book.doubts if not d.counted and d.file == book.file):
        text += f" Не проверено: {plural(skipped, 'строка', 'строки', 'строк')}. Исправьте в файле и запустите ещё раз."
    return text


def _metrics(c: Checker, issues: list[Issue], clean: int) -> list[Metric]:
    clashes = sum(i.kind == CLASH and i.sure for i in issues)
    need = [i for i in issues if i.kind in SOLVED and i.sure]
    done = sum(bool(i.options or i.closed_by) for i in need)
    total = len(c.sessions)
    return [Metric("Накладки", str(clashes), "два занятия на одно время", "bad" if clashes else "good"),
            Metric("Другие замечания", str(len(issues) - clashes), "места, тип аудитории, план, окна, переходы",
                   "warn" if len(issues) > clashes else "good"),
            Metric("Есть свободный вариант", f"{done} из {len(need)}" if need else "—", "накладки, места, лабораторные",
                   "good" if done == len(need) else "warn"),
            Metric("Занятия без замечаний", f"{clean} из {total}", "поток считается одним занятием",
                   "good" if clean == total else "neutral")]


def _findings(book: Book, c: Checker, issues: list[Issue]) -> list[Finding]:
    result = []
    for n, i in enumerate(issues, start=1):
        severity = {CLASH: "high", SEATS: "medium", TYPE: "medium", BY_PLAN: "medium", GAP: "low", MOVE: "low"}[i.kind]
        severity = severity if i.sure else {"high": "medium"}.get(severity, "low")
        source = f"«{book.file}», {rows_text(i.rows)}" if i.rows else f"«{book.plan_file}»"
        result.append(Finding(severity, i.title, f"{i.detail.rstrip('.')}. № {n} в листе правок.",
                              i.evidence, source, report.advice(i, c), "Кафедра" if i.kind == BY_PLAN else OWNER))
    for counted, severity, title, text in (
            (False, "medium", "Не проверены", "Накладка в этих строках осталась бы незамеченной."),
            (True, "low", "Записаны неполно", "Строки участвуют в проверке, но не во всех её частях.")):
        if some := [d for d in book.doubts if d.counted == counted]:
            count = sum(len(d.rows) for d in some)
            result.append(Finding(
                severity, f"{title}: {plural(count, 'строка', 'строки', 'строк')}", text,
                "; ".join(f"{rows_text(d.rows)} — {d.what}" for d in some[:5])
                + ("; остальные в таблице" if len(some) > 5 else ""),
                ", ".join(f"«{name}»" for name in dict.fromkeys(d.file for d in some)),
                "Исправить строки и запустить проверку ещё раз.", "Составитель расписания"))
    if book.repeats:
        count = plural(len(book.repeats), "строка повторяется", "строки повторяются", "строк повторяются")
        result.append(Finding("info", f"Повторы: {count}", "Каждое занятие посчитано один раз.",
                              "; ".join(f"строка {a} повторяет строку {b}" for a, b in book.repeats[:8]),
                              f"«{book.file}»", "Удалить лишние строки.", "Составитель расписания"))
    result.sort(key=lambda f: SEVERITIES.index(f.severity))
    return result[:MAX_FINDINGS]


def _notes(book: Book, issues: list[Issue], files: dict[str, Path]) -> list[str]:
    result = ["Пожелания преподавателей, оснащение лабораторий и занятость вне этого файла агенту неизвестны: "
              "вариант подтверждает кафедра."]
    if len(issues) + bool(book.doubts) + bool(book.repeats) > MAX_FINDINGS:
        result.append(f"На экране первые {MAX_FINDINGS} замечаний, все {len(issues)} — в листе правок.")
    if not book.timed:
        result.append("В расписании нет времени, только номера пар: переход между корпусами проверен по соседним парам.")
    if book.short_end:
        result.append(f"Не указано окончание занятия ({rows_text(book.short_end)}): взят один академический час.")
    if book.days_filled:
        result.append(f"День недели взят из строки выше: {plural(book.days_filled, 'строка', 'строки', 'строк')}.")
    if not any(x.kind for x in book.lessons):
        result.append("Вид занятия не указан: лабораторные не проверены.")
    if "plan" not in files:
        result.append("Учебный план не загружен: число занятий в неделю не проверено.")
    if book.service:
        names = dict.fromkeys(name for name, _ in book.service)
        result.append("Пропущены итоги, подписи, заголовки и пустые пары: " + "; ".join(
            f"«{name}», {rows_text([row for file, row in book.service if file == name])}" for name in names) + ".")
    for path in files.values():
        if sheets := other_sheets(path):
            result.append(f"В файле «{path.name}» прочитан только первый лист. Не прочитаны: {', '.join(sheets)}.")
    return result


AGENT = ScheduleCheck()
