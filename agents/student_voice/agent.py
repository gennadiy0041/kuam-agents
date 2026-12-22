"""Голос студента: темы из анкет на двух языках, защита ответов и страница «вы сказали — мы сделали»."""

from __future__ import annotations

import datetime as dt
import textwrap
from fractions import Fraction
from pathlib import Path

from kuam_core.contract import (Agent, Bar, Chart, Context, Finding, InputError, InputSpec, Manifest, Metric, Param,
                                Result, Table)
from kuam_core.tables import number, plural, read_table

from . import demo, report, rules, study, survey
from .report import COMMISSION, signed, students
from .rules import decimal

TABLES = (".xlsx", ".csv")
FLOOR = 5                       # меньшую группу не открывают ни параметр, ни таблица норм
MAX_FINDINGS = 15
SEVERITY = {"high": "срочно", "medium": "важно", "low": "можно позже", "info": "к сведению"}
AI_ANSWERS = 200
AI_TASK = ("Ответы студентов пронумерованы. Словарь тем их не распознал. Для каждого ответа, где это возможно, "
           "выпиши из него дословно 1–3 слова, по которым понятна тема, и укажи тему из списка. Если подходящей темы "
           "нет, предложи короткое название новой темы на русском. Бессмысленные ответы пропусти. Темы: ")
AI_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["items"],
    "properties": {"items": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["answer", "words", "theme"],
        "properties": {"answer": {"type": "integer"}, "words": {"type": "string"}, "theme": {"type": "string"}}}}}}


class StudentVoice(Agent):
    manifest = Manifest(
        key="student_voice", order=5, name_ru="Голос студента", name_kk="Студент үні",
        tagline="Собирает темы из анкет на двух языках и показывает, по каким из них ещё нет решения",
        problem="Открытые ответы в опросах студентов обычно читают вручную. Общие темы видны поздно, "
                "а студенты могут не узнать, что изменилось благодаря их ответам.",
        owner="Отдел качества и комиссии факультетов", trigger="После каждого опроса студентов",
        steps=("Находит в анкете оценки, открытые ответы и разрезы. Почта, имена и телефоны в отчёт не попадают",
               "Удаляет имена и контакты из текста. Ответы, где имя могло остаться, не цитирует",
               "Относит ответы к темам по словарю на русском и казахском, показывает долю нераспознанных",
               "Выносит угрозы и жалобы на конкретного человека в отдельный закрытый файл",
               "Скрывает малые группы так, чтобы их нельзя было вычислить вычитанием",
               "Сравнивает с прошлым опросом только одинаковые вопросы",
               "Связывает темы с мерами и собирает проект страницы «Вы сказали — мы сделали»"),
        outputs=("Отчёт по темам с цитатами, DOCX", "Темы, динамика и меры, XLSX",
                 "Проект страницы на русском и казахском, DOCX", "Поручения по темам без решения",
                 "Закрытый список для уполномоченного сотрудника, XLSX"),
        ai_role="Необязательная. Читает обезличенные ответы, которые не распознал словарь, "
                "и предлагает слова для него. Темы и числа в отчёте считают правила.",
        human_decision="Комиссия проверяет темы и цитаты. Руководство решает, что сделать. "
                       "Страницу публикует ответственный сотрудник.",
        analog="Бирмингемский университет (Великобритания): разбор комментариев национального опроса студентов",
        analog_url="https://itinnovation.bham.ac.uk/"
                   "using-ai-to-improve-the-reporting-of-national-student-survey-nss-responses/",
        analog_result="250 комментариев — менее чем за 2 минуты, сводка по всему опросу — менее чем за 2 дня. "
                      "Это оценка самого вуза, 2024 год. Независимый замер не опубликован.",
        inputs=(
            InputSpec("survey", "Анкеты студентов", "Выгрузка Google Forms как есть, вид колонок агент определит сам",
                      TABLES),
            InputSpec("previous", "Прошлый опрос", "Такая же выгрузка за прошлый раз: появится динамика", TABLES,
                      False),
            InputSpec("actions", "Принятые меры", "Что решено по темам, срок, статус и можно ли публиковать", TABLES,
                      False, columns=survey.ACTION_COLUMNS),
            InputSpec("names", "Фамилии для удаления", "Например, список преподавателей: имена находятся точнее",
                      TABLES, False, columns=survey.NAME_COLUMNS),
            InputSpec("questions", "Разметка колонок", "Нужна, только если агент неверно понял вид колонки", TABLES,
                      False, columns=survey.MARK_COLUMNS),
            InputSpec("themes", "Свой словарь тем", "Заменяет встроенный словарь", TABLES, False,
                      columns=survey.THEME_COLUMNS),
            InputSpec("signals", "Свой список признаков", "Заменяет встроенный список для закрытого файла", TABLES,
                      False, columns=survey.SIGNAL_COLUMNS)),
        params=(Param("min_group", "Наименьшая группа, студентов", str(FLOOR),
                      "Ниже 5 нельзя. Если в нормах вуза число больше, действует оно", "number", FLOOR, 100),
                Param("top", "Сколько тем показать", "10", "В файле XLSX остаются все темы", "number", 1, 50)),
        data="personal")

    def demo_inputs(self, folder: Path) -> dict[str, list[Path]]:
        return demo.files(folder)

    def demo_date(self) -> dt.date:
        return demo.TODAY

    def run(self, inputs, params, ctx: Context) -> Result:
        files = {key: paths[0] for key, paths in inputs.items() if paths}
        minimum, top = _minimum(params["min_group"], ctx.norms), int(float(params["top"]))
        themes = survey.read_themes(files.get("themes"))
        guard = survey.read_guard(files.get("signals"), themes, survey.read_names(files.get("names")))
        marks = survey.read_marks(files.get("questions"))
        now = survey.read_survey(files["survey"], marks, themes, guard)
        if len(now.forms) < minimum:
            raise InputError(f"В файле «{now.name}» анкет: {len(now.forms)}. Это меньше наименьшей группы ({minimum}): "
                             "отчёт раскрыл бы ответы отдельных студентов.")
        before = survey.read_survey(files["previous"], marks, themes, guard) if "previous" in files else None
        checked, compared = "actions" in files, before is not None
        rows = read_table(files["actions"], survey.ACTION_COLUMNS) if checked else []
        measures, wrong = study.measures(rows, themes, now.guard, ctx.today)
        problems = [[s.name, *p] for s in (now, before) if s for p in s.problems]
        problems += [[survey.file_label(files["actions"], now.guard), row, "—", what] for row, what in wrong]
        problems += [[survey.file_label(files["questions"], now.guard), "—", rules.clean(header, now.guard).text,
                      "такой колонки в анкете нет"]
                     for header in marks if header not in {q.key.rpartition(" ")[0] for q in now.questions}]

        found, rare = study.lines(now, before, measures, themes, minimum)
        scores, groups = study.scores(now, before, minimum), study.groups(now, found, minimum)
        tables = [report.themes_table(found[:top], rare, minimum, checked, compared),
                  report.scores_table(scores, minimum, compared), report.groups_table(groups, minimum),
                  report.languages_table(now), report.questions_table(now)]
        if suggested := _suggestions(ctx.ai, now, themes, minimum):
            tables.append(suggested)
        findings = [*_urgent(now, ctx.norms), *_themes(now, found, checked, ctx.norms),
                    *_scores(now, scores, ctx.norms), *_quality(now, groups, problems, minimum, ctx.norms)]
        summary = _summary(now, found, checked, minimum)
        full = [report.themes_table(found, rare, minimum, checked, compared), tables[1],
                report.groups_table(groups, minimum, limit=None), *tables[3:],
                Table("Замечания", ["Важность", "Что найдено", "Основание", "Предложение", "Кому"],
                      [[SEVERITY[f.severity], f.title, f.evidence, f.action, f.owner] for f in findings])]
        out = [report.save_report(ctx.out_dir / "Отчёт по темам.docx", summary, now, found[:top], tables[:4]),
               report.save_workbook(ctx.out_dir / "Темы, динамика и меры.xlsx", full, groups, now, problems, minimum)]
        if any(report.on_page(x) for x in found):
            out.append(report.save_page(ctx.out_dir / "Проект страницы для сайта.docx", found, now))
        closed = [report.save_closed(ctx.out_dir / "Закрытый список — только уполномоченному.xlsx", now)
                  ] if any(p.signals for p in now.parts()) else []
        return Result(summary, _metrics(now, found, checked), findings[:MAX_FINDINGS],
                      _charts(found[:top], scores, checked, ctx.norms), tables,
                      drafts=report.drafts(found, now, checked, ctx.norms.text("closed_owner")),
                      files=out + closed, restricted=closed,
                      notes=_notes(now, found, measures, minimum, top, len(findings), checked, compared, ctx.norms))


def _minimum(param: str, norms) -> int:
    norm = norms.number("min_group")
    if norm < FLOOR or norm != int(norm):
        raise InputError(f"Норма «Наименьшая группа» — {norm}. Нужно целое число не меньше {FLOOR}.")
    return max(int(norm), int(float(param)))


# ---------- экран ----------
def _summary(now, found, checked: bool, minimum: int) -> str:
    if not now.parts():
        return f"Анкет: {len(now.forms)}. Открытых ответов нет, посчитаны только оценки."
    named = [x for x in found if x.theme.needs_action and x.now]
    if not named:
        return f"Анкет: {len(now.forms)}. Ни одну тему в открытых ответах не назвали {minimum} или больше студентов."
    text = f"Анкет: {len(now.forms)}. Найдено тем: {len(named)}, чаще всего пишут о теме " \
           f"«{named[0].theme.name}» ({students(named[0].now)})."
    if not checked:
        return f"{text} Таблица мер не приложена, поэтому темы без решения не определены."
    waiting = [f"«{x.theme.name}»" for x in named if x.open]
    if not waiting:
        return f"{text} По каждой теме есть решение."
    more = f" и ещё {len(waiting) - 3}" if len(waiting) > 3 else ""
    return f"{text} Решения пока нет по темам: {', '.join(waiting[:3])}{more}."


def _metrics(now, found, checked: bool) -> list[Metric]:
    closed = sum(bool(p.signals) for p in now.parts())
    named = [x for x in found if x.theme.needs_action and x.now]
    waiting = sum(x.open for x in named)
    languages = report.languages_table(now).rows
    return [Metric("Анкет", number(len(now.forms)), f"с открытым ответом: {sum(bool(f.parts) for f in now.forms)}"),
            Metric("Тем без решения", str(waiting) if checked else "—",
                   f"из {len(named)}" if checked else "таблица мер не приложена",
                   "warn" if waiting and checked else "neutral"),
            Metric("Ответов не распознано", f"{number(languages[-1][-1])} %" if languages else "—",
                   ", ".join(f"{r[0]}: {number(r[-1])} %" for r in languages[:-1])),
            Metric("В закрытом списке", str(closed), "прочитать в первую очередь" if closed else "признаков не найдено",
                   "bad" if closed else "good")]


def _charts(found, scores, checked: bool, norms) -> list[Chart]:
    limit, charts = Fraction(norms.number("scale_change")), []
    if named := [x for x in found if x.now and x.theme.needs_action]:
        charts.append(Chart("О чём пишут студенты", [
            Bar(x.theme.name, x.now, f"{x.now} · {number(decimal(x.share))} %",
                "warn" if x.open and checked else "neutral") for x in named], named[0].now,
            "Число студентов и доля от тех, кто написал ответ." + (" Выделены темы без решения." if checked else "")))
    bars = []
    for s in (s for s in scores if s.mean):
        was = "" if s.mean_before is None else f" (было {number(decimal(s.mean_before), 2)})"
        tone = "neutral" if s.change is None or abs(s.change) < limit else "good" if s.change > 0 else "warn"
        bars.append(Bar(textwrap.shorten(s.question.title, 45, placeholder="…"), float(decimal(s.mean)),
                        number(decimal(s.mean), 2) + was, tone))
    if bars:
        charts.append(Chart("Средние оценки", bars, 5, "Шкала от 1 до 5"))
    return charts


# ---------- замечания ----------
def _urgent(now, norms) -> list[Finding]:
    closed = [p.signals for p in now.parts() if p.signals]
    if not closed:
        return []
    kinds = "; ".join(f"{k}: {n}" for k in (rules.THREAT, rules.COMPLAINT) if (n := sum(k in s for s in closed)))
    return [Finding("high", f"Передать уполномоченному сотруднику: {plural(len(closed), 'ответ', 'ответа', 'ответов')}",
                    "Текст и номера строк есть только в закрытом файле. В отчёте эти ответы не цитируются.",
                    f"Сработали признаки. {kinds.capitalize()}", f"{now.name}; строки указаны в закрытом файле",
                    "Прочитать полный текст и решить, нужна ли помощь или проверка", norms.text("closed_owner"))]


def _themes(now, found, checked: bool, norms) -> list[Finding]:
    result, rise = [], Fraction(norms.number("change_points"))
    for x in (x for x in found if x.now and x.theme.needs_action):
        waiting, grew = checked and x.open, x.change is not None and x.change >= rise
        if not (waiting or grew):
            continue
        evidence = f"{students(x.now)}, {number(decimal(x.share), 1)} % написавших"
        if x.change is not None:
            evidence += f"; в прошлый раз {number(decimal(x.before), 1)} %, изменение {signed(x.change)} п. п."
        source = f"{now.name}, открытые ответы"
        if x.quotes:
            evidence += f"; пример: «{x.quotes[0].clean.text}»"
            source += f", пример — строка {x.quotes[0].row}"
        result.append(Finding(
            "medium", f"«{x.theme.name}»: " + " и ".join(
                t for t, yes in (("решения нет", waiting), ("пишут чаще, чем раньше", grew)) if yes),
            "В таблице мер нет решения по этой теме." if waiting else f"Меры: {report.measure_state(x, checked)}.",
            evidence, source,
            "Принять решение или объяснить студентам, почему изменить нельзя" if waiting else
            "Проверить, помогают ли принятые меры" if x.measures else "Указать решение в таблице мер", x.theme.unit))
    return result


def _scores(now, scores, norms) -> list[Finding]:
    limit = Fraction(norms.number("scale_change"))
    return [Finding("medium", f"Средняя оценка снизилась: «{s.question.title}»", "Вопрос в обеих анкетах одинаковый.",
                    f"Было {number(decimal(s.mean_before), 2)} (ответов: {s.count_before}), "
                    f"стало {number(decimal(s.mean), 2)} (ответов: {s.count})",
                    f"{now.name}, колонка {s.question.index + 1}",
                    "Сопоставить с открытыми ответами по этой теме", COMMISSION)
            for s in scores if s.change is not None and -s.change >= limit]


def _quality(now, groups, problems, minimum: int, norms) -> list[Finding]:
    """Что агент не распознал, скрыл или не смог прочитать."""
    result = [Finding("low", f"Много нераспознанных ответов, язык: {name}", "Словарь тем не знает части слов.",
                      f"{missed} из {n} ответов, {number(share, 1)} %", f"{now.name}, открытые ответы",
                      "Прочитать эти ответы и дополнить словарь тем", COMMISSION)
              for name, n, _, missed, share in report.languages_table(now).rows[:-1]
              if share >= norms.number("unrecognized_share")]
    if unsafe := sum(bool(p.clean.reasons) and not p.signals for p in now.parts()):
        result.append(Finding(
            "low", f"Прочитать до цитирования: {plural(unsafe, 'ответ', 'ответа', 'ответов')}",
            "Возможно, в них назван человек. Ответы посчитаны, но их текста нет ни в отчёте, ни в запросе к ИИ.",
            f"Имена, контакты, упоминания сотрудника или слова, похожие на имя: {unsafe}",
            f"{now.name}; строки — в файле XLSX, лист «Прочитать до цитирования»",
            "Прочитать эти строки. Жалобу на человека передать уполномоченному сотруднику", COMMISSION))
    if hidden := [g for g in groups if g.hidden]:
        result.append(Finding(
            "info", "Малые группы скрыты", report.hidden_note(minimum),
            "; ".join(f"{g.title}: скрыто {g.hidden} из {len(g.sizes)}" for g in hidden), now.name,
            "Не запрашивать эти числа отдельно: по ним можно узнать студента", COMMISSION))
    if unknown := [q for q in now.questions if "не распознан" in q.why]:
        result.append(Finding(
            "low", f"Не использованы колонки: {len(unknown)}",
            "Непонятно, что в них: оценка, открытый ответ или разрез. В подсчёт они не вошли.",
            "; ".join(f"«{q.title}»" for q in unknown), f"{now.name}, строка заголовков",
            "Указать вид этих колонок в файле разметки", COMMISSION))
    if problems:
        result.append(Finding(
            "low", f"Проверить строки: {len(problems)}", "Полный список — в файле XLSX, лист «Не разобрано».",
            "; ".join(f"{f'«{column}»' if row == '—' else f'строка {row}'}: {what}"
                      for _, row, column, what in problems[:3]),
            ", ".join(dict.fromkeys(p[0] for p in problems)),
            "Исправить в исходном файле и запустить агента ещё раз", COMMISSION))
    return result


def _notes(now, found, measures, minimum: int, top: int, findings: int, checked: bool, compared: bool,
           norms) -> list[str]:
    notes = [f"Обезличивание: {norms.text('anonymize')}. Основание: {norms.ref('anonymize')}.",
             "Имена агент ищет по спискам, по самой анкете и по форме слова. Имя с маленькой буквы, которого нет "
             "в списках, он может пропустить. Поэтому цитаты читает человек."]
    if skipped := sum(q.why == survey.ABOUT_PERSON for q in now.questions):
        notes.append(f"Пропущено вопросов о конкретных сотрудниках: {skipped}. Оценок по людям агент не считает.")
    if not compared:
        notes.append("Прошлый опрос не приложен: динамика не посчитана.")
    elif found and all(x.before is None for x in found):
        notes.append("Темы с прошлым опросом не сравнивались: открытые вопросы разные или ответов слишком мало.")
    if not checked:
        notes.append("Таблица мер не приложена: проект страницы для сайта не собран.")
    if lost := sum(m.publish and not any(m.theme == x.theme.name and x.now for x in found) for m in measures):
        notes.append(f"Мер, которые не попали на страницу: {lost}. Их темы назвали меньше {minimum} студентов "
                     "или не назвал никто.")
    if checked and (waiting := sum(x.open and bool(x.now) for x in found)) > report.MAX_TASKS:
        notes.append(f"Поручения готовы по {report.MAX_TASKS} самым частым темам. Всего тем без решения: {waiting}.")
    if len(found) > top:
        notes.append(f"Не показано тем: {len(found) - top}. Все темы — в файле XLSX.")
    if findings > MAX_FINDINGS:
        notes.append(f"На экране {MAX_FINDINGS} замечаний из {findings}, остальные — в файле XLSX, лист «Замечания».")
    if any(p.signals for p in now.parts()):
        notes.append("Закрытый список передайте лично уполномоченному сотруднику и не прикладывайте к отчёту.")
    return notes


# ---------- ИИ ----------
def _suggestions(ai, now, themes, minimum: int) -> Table | None:
    """ИИ предлагает слова для словаря. Подсчёт тем от его ответа не зависит."""
    texts = [p.clean.text for p in now.parts() if not p.themes and p.quotable][:AI_ANSWERS]
    if not texts:
        return None
    answer = ai.ask_json("слова для словаря тем", AI_TASK + ", ".join(t.name for t in themes if t.needs_action),
                         "\n".join(f"{n}. {t}" for n, t in enumerate(texts, start=1)), AI_SCHEMA,
                         names=list(now.guard.names))
    rows = [[words, theme, n if n >= minimum else f"меньше {minimum}"]
            for words, theme, n in rules.checked_suggestions(answer, texts, themes, now.guard)]
    if not rows:
        return None
    return Table("ИИ предлагает дополнить словарь", ["Слова из ответов", "Тема", "Ответов с этими словами"], rows,
                 "В подсчёт не вошли. Добавьте подходящие слова в словарь тем и запустите агента ещё раз.")


AGENT = StudentVoice()
