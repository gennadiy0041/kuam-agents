"""Перезачёт кредитов: транскрипт против учебного плана и проект решения комиссии."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from kuam_core.contract import (SEVERITIES, Agent, Bar, Chart, Column, Context, Finding, InputError, InputSpec,
                                Manifest, Metric, Param, Result)
from kuam_core.tables import ROW, norm, other_sheets, plural, read_rows, read_table, to_text

from . import demo, personal, report, rules
from .report import OWNER, Picture, cr, disciplines, listed, num, pair, rows_text

TABLES = (".xlsx", ".csv")
CODE = Column("code", "Код", ("код дисциплины", "шифр", "код предмета", "пән коды", "пәннің коды", "коды"),
              required=False)
NAME = Column("name", "Дисциплина", (
    "наименование дисциплины", "название дисциплины", "наименование дисциплин", "дисциплины", "предмет", "наименование",
    "название", "наименование предмета", "название предмета", "наименование учебной дисциплины",
    "наименование учебных дисциплин", "учебная дисциплина", "пән", "пәннің атауы", "пән атауы", "пәндер"))
CREDITS = Column("credits", "Кредиты", (
    "кредит", "кредитов", "количество кредитов", "кол во кредитов", "академические кредиты", "академических кредитов",
    "кол во академических кредитов", "количество академических кредитов", "всего кредитов", "объем кредитов",
    "кредиты рк", "количество кредитов рк", "ects", "кредиты ects", "количество кредитов ects", "объем в кредитах",
    "кредиттер", "кредит саны", "кредиттер саны", "академиялық кредит", "академиялық кредиттер"))
ECTS = Column("ects", "ECTS", ("кредиты ects", "количество кредитов ects", "кол во кредитов ects", "ects кредиты"),
              required=False)
SEMESTER = ("семестр изучения", "семестр обучения", "номер семестра", "№ семестра", "академический период", "период",
            "сем", "семестрі", "семестры")
YEARS = (Column("study_year", "Курс", ("год обучения", "курс обучения", "оқу курсы", "курсы"), required=False),
         Column("school_year", "Учебный год", ("академический год", "уч год", "оқу жылы"), required=False))
PLACE = Column("place", "Откуда", ("организация", "вуз", "университет", "овпо", "учебное заведение", "оқу орны",
                                   "откуда переводится", "колледж"), required=False)
CASE = Column("case", "Номер заявления", ("заявление", "заявления", "номер дела", "дело", "код студента", "id студента",
                                         "id", "өтініш нөмірі", "өтініш", "студент коды"), required=False)
TRANSCRIPT = (
    CASE, Column("base", "Основание", ("вид заявления", "тип заявления", "негізі", "өтініш түрі"), required=False),
    PLACE, Column("target", "Зачислить на семестр", ("на семестр", "семестр зачисления", "қабылдау семестрі"),
                  required=False),
    Column("semester", "Семестр", SEMESTER, required=False), *YEARS, CODE, NAME, CREDITS, ECTS,
    Column("grade", "Оценка", ("буквенная оценка", "оценка буквой", "оценка буквенная", "итоговая оценка", "баға",
                               "оценка по буквенной системе", "әріптік баға", "бағасы", "балл", "баллы",
                               "итоговый балл")),
    Column("points", "Балл", ("баллы", "итоговый балл", "оценка в баллах", "оценка баллы", "проценты", "процент",
                              "балы", "традиционная оценка"), required=False))
PLAN = (CODE, NAME, Column("name_kk", "Название на казахском", ("дисциплина на казахском", "қазақша атауы",
                                                               "пәннің атауы", "пән атауы"), required=False),
        CREDITS, ECTS, YEARS[0], Column("cycle", "Цикл", ("цикл дисциплины", "циклі"), required=False),
        Column("component", "Компонент", ("компонент цикла", "компоненті", "вид компонента"), required=False),
        Column("semester", "Семестр", SEMESTER))
MEMORY = (Column("name", "Дисциплина в транскрипте", ("дисциплина из транскрипта", "изученная дисциплина")),
          Column("target", "Дисциплина плана", ("дисциплина учебного плана", "засчитана как")),
          Column("code", "Код плана", ("код дисциплины плана",), required=False),
          Column("decision", "Решение", ("решение комиссии", "шешім")),
          Column("protocol", "Протокол", ("протокол комиссии", "основание", "хаттама"), required=False), PLACE)
PRIVATE = re.compile(r"\b(?:иин|жсн|iin|фио|ф и о|т а ә|фамилия|отчество|аты жөні|тегі|дата рождения|туған күні|"
                     r"телефон\w*|адрес|удостоверени\w*)\b")
PERSONAL = {"ФИО": "запись похожа на ФИО", "ИИН": "число похоже на ИИН"}
MAX_FINDINGS = 30


class CreditTransfer(Agent):
    manifest = Manifest(
        key="credit_transfer", order=9, name_ru="Перезачёт кредитов", name_kk="Кредиттерді қайта есептеу",
        tagline="Сверяет транскрипт с учебным планом и готовит проект решения комиссии",
        problem="При переводе, восстановлении и поступлении после колледжа каждую изученную дисциплину сравнивают "
                "с учебным планом новой программы. Если таблица соответствий и расчёт разницы готовы заранее, комиссия "
                "тратит время только на спорные пары, а студент раньше узнаёт, что ему досдать.",
        owner=OWNER, trigger="По новому заявлению о переводе, восстановлении или поступлении после колледжа",
        steps=("Не принимает файл, если видит в нём ФИО, ИИН, телефон или графу с датой рождения. Имя в необычной записи "
               "может пропустить, поэтому имена лучше убрать заранее",
               "Читает оценки буквой, баллом или словом и отделяет те, что ниже проходной",
               "Засчитывает совпадения по названию и пары, которые комиссия уже утвердила",
               "Похожие названия показывает комиссии, сам их не засчитывает",
               "Следит, чтобы один кредит не был засчитан дважды, и показывает, где кредитов меньше, чем в плане",
               "Считает академическую разницу: незакрытые дисциплины прошлых семестров",
               "Готовит проект протокола, карту соответствий и ответы заявителям"),
        outputs=("Проект протокола комиссии, DOCX", "Карта соответствий по каждому заявлению, XLSX",
                 "Вопросы комиссии, XLSX: после решения файл становится памятью агента",
                 "Черновики ответов заявителям"),
        ai_role="Не используется. Названия сравниваются по общим словам, итог считают правила.",
        human_decision="Что засчитать и что досдать, решает комиссия вуза. Агент готовит ей проект.",
        analog="CourseWise: разработка Калифорнийского университета в Беркли, партнёр пилота — ассоциация "
               "университетских систем NASH, США",
        analog_url="https://www.govtech.com/education/higher-ed/"
                   "university-developed-ai-tool-helps-simplify-transfer-process",
        analog_result="Предлагает соответствия дисциплин по прежним решениям вуза, сотрудник принимает или отклоняет. "
                      "Пилот примерно в 120 кампусах. Сколько времени это экономит, не опубликовано",
        inputs=(
            InputSpec("transcript", "Транскрипты", "Одна строка — одна дисциплина. Вместо ФИО — номер заявления, "
                      "в файле может быть несколько заявлений", TABLES, multiple=True, columns=TRANSCRIPT),
            InputSpec("curriculum", "Учебный план принимающей программы", "Списком: код, дисциплина, кредиты, цикл, "
                      "компонент, семестр", TABLES, columns=PLAN),
            InputSpec("equivalents", "Утверждённые соответствия", "Прежние решения комиссии: какую дисциплину чем "
                      "засчитывали и где отказали", TABLES, required=False, columns=MEMORY)),
        params=(Param("semester", "На какой семестр зачисляют", "3",
                      "Графа «Зачислить на семестр» в файле важнее этого значения", "number", 1, 12),),
        data="personal")

    def demo_inputs(self, folder: Path) -> dict[str, list[Path]]:
        return demo.files(folder)

    def demo_date(self) -> dt.date:
        return demo.TODAY

    def run(self, inputs, params, ctx: Context) -> Result:
        p = _count(inputs, int(float(params["semester"])), ctx)
        findings = sorted(_findings(p), key=lambda f: SEVERITIES.index(f.severity))
        files = [report.protocol(ctx.out_dir / "Проект протокола комиссии.docx", p),
                 report.card(ctx.out_dir / "Карта соответствий.xlsx", p)]
        if p.questions():
            files.append(report.questions(ctx.out_dir / "Вопросы комиссии.xlsx", p))
        tables = [report.totals_table(p), report.owed_table(p)]
        tables += [report.question_table(p)] if p.questions() else []
        return Result(summary=_summary(p), metrics=_metrics(p), findings=findings[:MAX_FINDINGS], charts=_charts(p),
                      tables=tables, files=files, drafts=report.drafts(p),
                      notes=_file_notes(p, inputs) + _notes(p, len(findings)))


# ---------- чтение ----------
def _count(inputs, target: int, ctx: Context) -> Picture:
    names, path = _names(inputs), inputs["curriculum"][0]
    source = _read(path, names[path], PLAN, ("semester", "study_year"))
    rows, doubts, skipped, split = rules.parse_plan(source, names[path])
    if not rows:
        raise InputError(f"В учебном плане «{names[path]}» нет ни одной дисциплины с кредитами.")
    plan, memory = rules.Plan(rows), []
    p = Picture(ctx.today, ctx.norms, names[path], plan, plan_doubts=doubts, split=split)
    p.note_skipped(names[path], skipped)
    p.note_ects(names[path], source)
    for f in inputs.get("equivalents") or ():
        found, bad = rules.parse_memory(_read(f, names[f], MEMORY), names[f], plan)
        memory += found
        p.memory_doubts += bad
    p.memory = len(memory)
    low, letters = ctx.norms.number("pass_score"), rules.letters_of(ctx.norms.text("pass_letters"))
    apps: dict[str, rules.Application] = {}
    for f in inputs["transcript"]:
        name = names[f]
        source = _read(f, name, TRANSCRIPT, ("case", "target", "semester", "study_year"))
        p.cases_filled += rules.fill_cases(source)
        _check_cases(source, name)
        bad, skipped = rules.parse_transcript(source, name, target, low, letters, apps)
        p.unread += bad
        p.note_skipped(name, skipped)
        p.note_ects(name, source)
    if not apps:
        reasons = "; ".join(f"строка {d.row}: {d.what}" for d in p.unread[:3]) or "есть только итоги"
        raise InputError(f"В транскриптах нет ни одной дисциплины, которую можно сравнить с планом: {reasons}.")
    level = float(ctx.norms.number("similar"))
    college = norm(ctx.norms.text("college")).startswith("засчит")
    p.cases = [rules.assess(app, plan, memory, level, college) for app in apps.values()]
    return p


def _names(inputs) -> dict[Path, str]:
    """Как назвать файлы в документах и на странице: в имени файла о студенте часто стоит его фамилия."""
    names = {f: personal.shown(f, f"Транскрипт {i}") for i, f in enumerate(inputs["transcript"], start=1)}
    names |= {f: personal.shown(f, "Учебный план", strict=False) for f in inputs["curriculum"]}
    return names | {f: personal.shown(f, "Соответствия", strict=False) for f in inputs.get("equivalents") or ()}


def _check_cases(rows: list[dict], name: str) -> None:
    """«ID» в выгрузке бывает порядковым номером строки. Тогда каждая дисциплина стала бы отдельным заявлением."""
    numbers = [norm(r["case"]) for r in rows if norm(r["case"])]
    if len(numbers) > 3 and len(numbers) * 10 >= len(rows) * 9 and len(set(numbers)) == len(numbers):
        raise InputError(f"Файл «{name}»: в графе с номером заявления у каждой строки свой номер. Похоже, это "
                         "порядковый номер строки. Укажите один номер для всех дисциплин студента или удалите графу, "
                         "если в файле один транскрипт.")


def _read(path: Path, name: str, columns: tuple[Column, ...], spread: tuple[str, ...] = ()) -> list[dict]:
    """Прочитать таблицу. spread — графы с номерами: номер, объединённый на несколько строк, относится ко всем.

    Кредиты так повторять нельзя: «5» на две строки — это пять кредитов на обе, а не по пять на каждую.
    """
    try:
        rows = read_table(path, columns)
    except InputError as exc:
        raise InputError(personal.veil(str(exc).replace(path.name, name))) from None
    # в учебном плане стоят подписи должностных лиц, данных студентов там нет
    if columns is not PLAN and (place := _private(read_rows(path), rows)):
        raise InputError(f"Файл «{name}» не принят: в нём есть лишние персональные данные ({place}). Удалите ФИО, "
                         "ИИН, дату рождения и контакты, оставьте номер заявления.")
    whole = {r[ROW]: r for r in read_table(path, columns, merged_numbers=True)} if spread else {}
    for r in rows:
        r.update({key: whole[r[ROW]][key] for key in spread})
    return rows


def _private(cells: list[tuple[int, list]], rows: list[dict]) -> str | None:
    """Что лишнее в файле. Само значение в сообщение не попадает. rows — строки под шапкой."""
    # дисциплина и вуз нужны агенту и пишутся по-разному, поэтому в строках с оценкой к ним проверка мягче
    graded = [r for r in rows if to_text(r["name"]) and (rules.credits_of({"credits": None, **r}) is not None or any(
        to_text(r.get(key)) for key in ("grade", "points", "target")))]
    titles = {r[ROW]: {to_text(r.get(key)) for key in ("name", "target", "place")} for r in graded}
    seen: set[tuple[str, bool]] = set()
    for number, row in cells:
        texts = [text for value in row if (text := to_text(value))]
        for case in ((t, t in titles.get(number, ())) for t in texts):
            if case not in seen and (kind := personal.kind(*case)):
                return f"строка {number}: {PERSONAL.get(kind, 'запись похожа на телефон, почту или другой контакт')}"
            seen.add(case)
        if number < rows[0][ROW] and len(texts) > 2:
            if hit := next((m for t in texts if (m := PRIVATE.search(norm(t)))), None):
                return f"графа со словом «{hit.group().upper()}»"
    return None


# ---------- экран ----------
def _summary(p: Picture) -> str:
    n = len(p.cases)
    text = f"По {n} {'заявлению' if n % 10 == 1 and n % 100 != 11 else 'заявлениям'} можно засчитать " \
           f"{cr(p.sum('credited'))}"
    pending, owed = p.sum("pending"), p.owed()
    text += f", ещё {num(pending)} решает комиссия. " if pending else ". "
    text += (f"Досдать нужно {cr(owed)} из прошлых семестров плана" if owed else "Академической разницы нет")
    return text + (", если комиссия согласится со всеми спорными парами." if p.sum("pending", True) else ".")


def _metrics(p: Picture) -> list[Metric]:
    ahead, owed, pending = p.sum("credited", False), p.owed(), p.sum("pending")
    worst = owed + p.sum("pending", True)
    return [Metric("Заявлений", str(len(p.cases)), f"дисциплин в транскриптах: {sum(len(c.marks) for c in p.cases)}"),
            Metric("Можно засчитать", num(p.sum("credited")), "кредитов" + (
                f", из них {num(ahead)} за будущие семестры" if ahead else ""), "good"),
            Metric("Решает комиссия", num(pending), "кредитов, пары показаны рядом", "warn" if pending else "good"),
            Metric("Академическая разница", num(owed), "кредитов досдать" + (
                f"; если комиссия откажет по всем парам — {num(worst)}" if worst > owed else ""),
                   "warn" if owed else "good")]


def _charts(p: Picture) -> list[Chart]:
    bars = []
    for c in p.cases[:12]:
        done, pending, owed = c.total("credited", True), c.total("pending", True), c.total("owed", True)
        if c.plan_past:
            text = f"{num(done)} из {num(c.plan_past)}" + (f", комиссия {num(pending)}" if pending else "")
            bars.append(Bar(report.label(c), float(done / c.plan_past * 100),
                            text + (f", досдать {num(owed)}" if owed else ""), "warn" if owed or pending else "good"))
    reasons = [("Засчитать", p.sum("credited"), "good"), ("Решает комиссия", p.sum("pending"), "warn"),
               ("Оценка ниже проходной", p.lost(rules.LOW), "bad"),
               ("Нет в плане", p.lost(rules.OUT, rules.REFUSED), "neutral"),
               ("Повтор или сверх плана", p.lost(rules.REPEAT, rules.DONE) + p.surplus(), "neutral")]
    total = sum(n for _, n, _ in reasons)
    note = "Показаны первые 12 заявлений" if len(p.cases) > 12 else "Доля кредитов плана до семестра зачисления"
    charts = [Chart("Сколько кредитов прошлых семестров уже закрыто", bars, 100, note)] if bars else []
    return charts + [Chart("Что стало с кредитами из транскриптов", [
        Bar(label, float(n), f"{num(n)} из {num(total)}", tone) for label, n, tone in reasons], float(max(total, 1)),
        "Каждый кредит учтён в одной строке")]


def _findings(p: Picture) -> list[Finding]:
    result = []
    for c in p.cases:
        who, plan = f"Заявление {c.app.title}", f"план «{p.plan_file}»"
        if weak := rules.shaky_start(c):
            result.append(Finding(
                "high", f"{who}: проверить, завершён ли первый академический период",
                "При восстановлении или переводе после отчисления первый период должен быть завершён полностью. "
                "В транскрипте за первый семестр есть непройденная дисциплина.",
                "; ".join(f"«{x.name}», семестр {x.semester}, оценка {x.grade}" for x in weak),
                f"{report.where(weak)}; {p.norms.ref('first_period')}",
                "Сверить с индивидуальным учебным планом и приказом об отчислении до заседания.", OWNER))
        if c.owed:
            result.append(Finding(
                "medium", f"{who}: академическая разница — {cr(c.total('owed', True))}",
                "Не закрыто: " + listed([report.lack(s) for s in c.owed], 8) + ".",
                f"план до {c.app.target}-го семестра {num(c.plan_past)} = засчитать {num(c.total('credited', True))} + "
                f"комиссия {num(c.total('pending', True))} + досдать {num(c.total('owed', True))}",
                f"{plan}, {rows_text(s.row.row for s in c.owed)}",
                "Включить дисциплины в индивидуальный учебный план и согласовать срок.", OWNER))
        result += _questions(c, who, plan)
        for s in c.slots:
            if s.got and s.owed > 0:
                names = "; ".join(f"«{x.name}», {cr(x.credits)}" for x, _ in s.got)
                result.append(Finding(
                    "medium", f"{who}: «{s.row.name}» — кредитов меньше, чем в плане, на {num(s.owed)}",
                    f"Засчитать {num(s.credited)} из {num(s.row.credits)}. " + (
                        "Остаток вошёл в академическую разницу." if s.past else "Остаток изучается по плану."),
                    f"транскрипт: {names}; план: {cr(s.row.credits)}",
                    f"{report.where([x for x, _ in s.got])}; {plan}, строка {s.row.row}",
                    "Комиссии решить, как добрать остаток: дополнительной работой или частью дисциплины.", OWNER))
        result += _left_out(c, who, p)
    return result + _file_findings(p)


def _questions(c: rules.Case, who: str, plan: str) -> list[Finding]:
    """Спорные пары по одной. Совпадения названий из колледжа собраны вместе: вопрос у них общий."""
    result, marks = [], c.of(rules.BOARD)
    college = [m for m in marks if m.kind == "exact"]
    if college:
        result.append(Finding(
            "medium", f"{who}: колледж, названия совпали — {disciplines(len(college))}, решает комиссия",
            "Названия совпали, но уровень образования другой. Прежних решений комиссии по ним в таблице нет.",
            listed([f"«{m.course.name}», {cr(m.course.credits)}, оценка {m.course.grade}" for m in college], 8),
            f"{report.where([m.course for m in college])}; {plan}, {rows_text(m.slots[0].row.row for m in college)}",
            "Сравнить программы дисциплин и внести решения в файл «Вопросы комиссии.xlsx».", OWNER))
    for m in (m for m in marks if m.kind != "exact"):
        s = m.slots[0].row
        result.append(Finding(
            "medium", f"{who}: {pair(m, ' и ')} — решает комиссия", m.why[:1].upper() + m.why[1:] + ".",
            f"транскрипт: {cr(m.course.credits)}, оценка {m.course.grade}; план: {cr(s.credits)}, "
            f"семестр {s.semester or 'не указан'}", f"{report.where([m.course])}; {plan}, строка {s.row}",
            "Уточнить оценку или кредиты по документу." if m.kind == "other" else
            "Сравнить программы двух дисциплин и записать решение.", OWNER))
    return result


def _left_out(c: rules.Case, who: str, p: Picture) -> list[Finding]:
    def item(m: rules.Mark) -> str:
        return f"«{m.course.name}», {cr(m.course.credits)}, оценка {m.course.grade}"
    texts = [
        ("medium", rules.LOW, "оценка ниже проходной", f"Кредиты дают только за положительную оценку: "
         f"от D, {p.norms.text('pass_score')} баллов.", p.norms.ref("pass_score"), "Зачёт возможен после положительной "
         "оценки. Незакрытые дисциплины прошлых семестров уже вошли в разницу."),
        ("low", rules.REPEAT, "повтор в одном семестре", "Засчитана один раз.", "",
         "Если это две части одной дисциплины, указать их семестры."),
        ("low", rules.DONE, "дисциплина плана уже закрыта", "Второй раз те же кредиты плана не засчитываются.", "",
         "Проверить, что это повторная сдача, и решить, какую из двух оценок перенести."),
        ("low", rules.REFUSED, "комиссия раньше отказала в зачёте", "Пара есть в таблице соответствий с отказом.", "",
         "Оставить без изменений или вынести на комиссию заново."),
        ("low", rules.OUT, "нет в учебном плане", "Похожей дисциплины в плане не нашлось.", "",
         "Предложить комиссии, если дисциплина подходит в компонент по выбору."),
    ]
    result = []
    for severity, state, title, detail, basis, action in texts:
        marks = [m for m in c.of(state) if not (state == rules.LOW and m.why.startswith("есть положительная"))]
        if marks:
            result.append(Finding(
                severity, f"{who}: {title} — {disciplines(len(marks))}", detail, listed(map(item, marks), 8),
                report.where([m.course for m in marks]) + (f"; {basis}" if basis else ""), action, OWNER))
    return result


def _file_findings(p: Picture) -> list[Finding]:
    groups = [("medium", "Строки транскрипта не разобраны", "В расчёт они не вошли.", p.unread,
               "Исправить строки и запустить расчёт ещё раз."),
              ("medium", "Строки учебного плана нужно проверить", "От них зависит академическая разница.", p.plan_doubts,
               "Исправить план и запустить расчёт ещё раз."),
              ("low", "Строки таблицы соответствий не применены", "Остальные решения комиссии учтены.", p.memory_doubts,
               "Внести решение «засчитывать» или «не засчитывать» либо проверить название дисциплины плана.")]
    return [Finding(severity, f"{title}: {len(items)}", detail,
                    listed([f"строка {d.row} — {d.what}" for d in items], 8),
                    "; ".join(f"«{f}», {rows_text(d.row for d in items if d.file == f)}"
                              for f in dict.fromkeys(d.file for d in items)), action, OWNER)
            for severity, title, detail, items, action in groups if items]


def _file_notes(p: Picture, inputs) -> list[str]:
    """Что в файлах прочитано не так, как мог ожидать сотрудник."""
    notes, names = [], _names(inputs)
    if spare := [name for f, name in names.items() if name != f.name]:
        notes.append(f"Имена файлов скрыты, в них могли быть ФИО: {listed(spare, 10)}. Номер — порядок загрузки.")
    for path, name in names.items():
        if sheets := other_sheets(path):
            known = [s for s in sheets if personal.is_plain(s)]
            known += [f"листов без показа названия — {len(sheets) - len(known)}"] * (len(known) < len(sheets))
            notes.append(f"В файле «{name}» прочитан только первый лист. Не прочитаны: {listed(known, 10)}.")
    if p.ects:
        notes.append(f"Есть графы «Кредиты» и «ECTS» с разными числами, взяты ECTS: {listed(p.ects, 5)}.")
    if p.cases_filled:
        notes.append("Номер заявления взят из строки выше: "
                     f"{plural(p.cases_filled, 'строка', 'строки', 'строк')}.")
    if rows := p.plan.single_electives(max(c.app.target for c in p.cases)):
        notes.append(f"В плане несколько дисциплин по выбору в одном семестре: {rows_text(rows)}. Каждая посчитана "
                     "обязательной. Если студент выбирает одну из них, запишите варианты в одной строке через «/».")
    return notes


def _notes(p: Picture, found: int) -> list[str]:
    n = p.norms
    notes = [
        f"Это проект. Решение о перезачёте принимает {n.text('board')}: {n.ref('board')}.",
        "Агент сравнивает названия, кредиты и оценки. Содержание дисциплин он не видит: программы сравнивает комиссия.",
        f"Перевод и восстановление проходят {n.text('period')}. Дату заявления агент не проверяет.",
        "Не проверяются: сертификат ЕНТ или КТ и специальный экзамен для программ образования и здравоохранения, "
        "условия гранта, лицензия и аккредитация. Эти требования тоже есть в п. 31 Типовых правил.",
        f"Кредиты в обоих файлах считаются одинаковыми: 1 кредит = {n.text('credit_hours')} академических часов. "
        "Старые транскрипты в других кредитах пересчитайте заранее."]
    if any(c.app.base == rules.COLLEGE for c in p.cases) and norm(n.text("college")).startswith("решает"):
        notes.append("После колледжа агент засчитывает только пары из таблицы соответствий. Совпадение названия — "
                     "вопрос комиссии.")
    if assumed := [c.app.title for c in p.cases if c.app.assumed]:
        notes.insert(1, f"Семестр зачисления в файле не указан, взят из параметров запуска: "
                        f"{listed(assumed, 10)}.")
    if silent := [c.app.title for c in p.cases if not c.app.base]:
        notes.insert(1, f"Основание не указано, заявление посчитано как перевод: {listed(silent, 10)}. Для колледжа "
                        "правило строже: заполните графу «Основание».")
    if found > MAX_FINDINGS:
        notes.insert(0, f"На экране {MAX_FINDINGS} замечаний из {found}. Все строки — в файле «Карта соответствий.xlsx».")
    if p.split:
        notes.append(f"Дисциплины плана на несколько семестров разделены поровну: {rows_text(p.split)}.")
    if p.skipped:
        notes.append(f"Пропущены строки с итогами, заголовками и подписями: {'; '.join(p.skipped)}.")
    if not p.memory:
        notes.append("Утверждённых соответствий нет, поэтому все пары с разными названиями решает комиссия.")
    return notes


AGENT = CreditTransfer()
