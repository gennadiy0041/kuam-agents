"""Запас по лицензионным требованиям: хватает ли штатных преподавателей со степенью по каждому направлению."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from kuam_core.contract import (SEVERITIES, Agent, Bar, Chart, Column, Context, Finding, InputError, InputSpec,
                                Manifest, Metric, Param, Result)
from kuam_core.tables import ROW, plural, read_rows, read_table

from . import demo, report, rules
from .report import HR, OWNER, Picture, limit, pct
from .rules import Check, Unit, rows_text

TABLES = (".xlsx", ".csv")
DIRECTION = Column("direction", "Направление подготовки", (
    "направление", "код и направление", "код направления", "направление подготовки кадров", "даярлау бағыты", "бағыт",
    "образовательная программа", "оп", "білім беру бағдарламасы"))          # код программы содержит код направления
LEVEL = Column("level", "Уровень", ("уровень образования", "уровень подготовки", "деңгей", "деңгейі"), required=False)
CODE = Column("code", "Код преподавателя", ("код", "id", "id преподавателя", "табельный номер", "табельный №", "таб №",
                                            "код сотрудника", "оқытушы коды", "оқытушының коды"))
STAFF = (
    CODE, DIRECTION, LEVEL,
    Column("employment", "Форма занятости", ("занятость", "вид занятости", "тип занятости", "штатный или совместитель",
                                             "штатный совместитель", "жұмыспен қамту түрі", "жұмыспен қамту нысаны")),
    Column("degree", "Степень или звание", ("ученая степень", "степень", "ученая степень или звание",
                                            "ученая степень звание", "ученая степень ученое звание",
                                            "ғылыми дәрежесі", "ғылыми дәреже", "ғылыми дәрежесі атағы")),
    Column("title", "Ученое звание", ("звание", "ғылыми атағы", "ғылыми атақ"), required=False),
    Column("contract", "Договор до", ("дата окончания договора", "окончание договора", "срок договора",
                                      "срок действия договора", "договор действует до", "шарттың аяқталу күні",
                                      "шарт мерзімі"), required=False),
)
COURSES = (CODE, Column("kind", "Вид курса", ("тип курса", "курс", "направление курса", "курс түрі")),
           Column("hours", "Часы", ("количество часов", "объем часов", "объем", "сағат")),
           Column("end", "Дата окончания", ("окончен", "дата окончания курса", "дата сертификата", "аяқталған күні")))
SCENARIO = (DIRECTION, LEVEL, Column("action", "Действие", ("шаг", "әрекет")),
            Column("count", "Сколько человек", ("число человек", "количество", "человек", "саны")),
            Column("employment", "Форма занятости", ("занятость",), required=False),
            Column("degree", "Степень или звание", ("степень", "ученая степень"), required=False),
            Column("date", "Дата", ("дата шага", "күні"), required=False))
OWN = (DIRECTION, LEVEL, Column("kind", "Показатель", ("доля",)), Column("percent", "Порог, %", ("порог", "минимум")),
       Column("since", "Действует с", ("с",), required=False), Column("until", "Действует по", ("по",), required=False),
       Column("basis", "Документ и пункт", ("документ", "основание")),
       Column("checked_on", "Дата проверки", ("проверено",), required=False),
       Column("checked_by", "Кто проверил", ("проверил",), required=False))
BOOK = (Column("code", "Код"), Column("name", "Направление"),
        Column("name_kk", "Название на казахском", required=False), Column("area", "Область", required=False),
        Column("other", "Другие названия", required=False))
MAX_FINDINGS, MAX_BARS = 15, 12
STAFF_FILE = "Только для кадров — коды и сроки.xlsx"
TONE = {"short_now": "warn", "short_new": "warn", "edge": "warn", "unset": "neutral", "ok": "good"}


class LicenseMargin(Agent):
    manifest = Manifest(
        key="license_margin", order=2, name_ru="Запас по лицензионным требованиям",
        name_kk="Лицензиялық талаптар бойынша қор",
        tagline="Показывает по каждому направлению, сколько специалистов нужно и к какой дате",
        problem="Доля штатных преподавателей со степенью — лицензионное требование для каждого направления. "
                "С 16 февраля 2027 года порог для педагогических направлений бакалавриата растёт с 50 до 60 %, вузам "
                "с действующей лицензией даётся 12 месяцев. Посчитанный заранее запас помогает спокойно спланировать "
                "приём, обучение и докторантуру.",
        owner=OWNER, trigger="По новому списку от отдела кадров и перед решением о приёме или уходе",
        steps=("Проверяет список: повторы, пустые степени, незнакомые направления. Спорные строки показывает отдельно",
               "Не принимает файл с ИИН, ФИО, датой рождения или возрастом",
               "Считает по каждому направлению и уровню, какую долю всех преподавателей составляют штатные "
               "и штатные со степенью",
               "Сравнивает с порогом на дату расчёта и с порогом, который начнёт действовать",
               "Считает, сколько людей добавить или сколько может уйти без потери порога",
               "Применяет сценарий «что если» и показывает, как было и как станет",
               "Считает курсы, срок которых подходит: на экране только количество, коды — в файле для кадров"),
        outputs=("Справка для ректора на одну страницу, DOCX", "Таблица долей, порогов и запаса, XLSX",
                 "Калькулятор «что если» с формулами, XLSX", "План мер по направлениям, черновик",
                 "Сроки курсов: сводка для руководства и список для кадров"),
        ai_role="Для расчёта не нужен. Если включён, пишет пояснение на казахском и русском по итогам направлений, "
                "без данных о людях. Числа в тексте сверяет программа: при расхождении остаётся текст, собранный "
                "правилами.",
        human_decision="Пороги и порядок подсчёта подтверждает юрист. О приёме, обучении и других кадровых шагах "
                       "решает руководство.",
        analog="Костанайский региональный университет им. Ахмет Байтұрсынұлы: Academic Workload AI",
        analog_url="https://ksu.edu.kz/ru/ai-sana/",
        analog_result="Используется: готовит документы по нагрузке кафедр, отчёты по программам и остепенённости. "
                      "Эффект в цифрах не опубликован",
        inputs=(
            InputSpec("staff", "Преподаватели по направлениям", "Одна строка — один преподаватель в одном направлении. "
                      "Вместо ФИО — код", TABLES, columns=STAFF),
            InputSpec("courses", "Повышение квалификации", "Курсы по профилю, по искусственному интеллекту "
                      "и по инклюзивному образованию", TABLES, required=False, columns=COURSES),
            InputSpec("scenario", "Сценарий «что если»", "Приём, уход или защита: направление и число человек", TABLES,
                      required=False, columns=SCENARIO),
            InputSpec("thresholds", "Свои пороги по направлениям", "Нужен, если порог вуза отличается от приказа",
                      TABLES, required=False, columns=OWN),
            InputSpec("directions", "Справочник направлений", "Заменяет встроенный список из классификатора", TABLES,
                      required=False, columns=BOOK),
        ),
        params=(Param("date", "Дата расчёта", "", "Пусто — сегодня", "date"),
                Param("warn", "За сколько месяцев предупреждать о сроках", "6", "Для курсов и договоров", "number",
                      1, 36)),
        data="personal",
    )

    def demo_inputs(self, folder: Path) -> dict[str, list[Path]]:
        return demo.files(folder)

    def demo_date(self) -> dt.date:
        return demo.TODAY

    def run(self, inputs, params, ctx: Context) -> Result:
        day = dt.date.fromisoformat(params["date"]) if params["date"] else ctx.today
        picture = self._count(inputs, day, rules.add_months(day, int(float(params["warn"]))), ctx)
        findings = sorted(_findings(picture), key=lambda f: SEVERITIES.index(f.severity))
        summary = _summary(picture)
        files = [report.rector_note(ctx.out_dir / "Справка для ректора.docx", picture, summary),
                 report.summary_book(ctx.out_dir / "Запас по направлениям.xlsx", picture, findings),
                 report.calculator(ctx.out_dir / "Калькулятор что если.xlsx", picture)]
        restricted = []
        if picture.doubts or picture.repeats or picture.trainings:
            restricted = [report.staff_book(ctx.out_dir / STAFF_FILE, picture)]
        tables = [report.share_table(picture, "degree"), report.share_table(picture, "staff")]
        tables += [report.scenario_table(picture)] if picture.steps else []
        tables += [report.course_table(picture)] if picture.trainings else []
        tables += [report.doubt_table(picture)] if picture.doubts else []
        return Result(summary=summary, metrics=_metrics(picture), findings=findings[:MAX_FINDINGS],
                      charts=[_chart(picture)], tables=tables, files=files + restricted, restricted=restricted,
                      drafts=report.drafts(picture, report.explanations(picture, ctx.ai)),
                      notes=_notes(picture, len(findings)))

    @staticmethod
    def _count(inputs, day: dt.date, warn_until: dt.date, ctx: Context) -> Picture:
        own_book = inputs.get("directions")
        path = own_book[0] if own_book else Path(__file__).with_name("directions.csv")
        book = rules.parse_directions(read_table(path, BOOK), path.name)
        staff = inputs["staff"][0]
        skipped: list[str] = []
        teachers, doubts = rules.parse_staff(_rows(staff, STAFF, skipped), book, day, staff.name)
        if not teachers:
            reasons = "; ".join(f"строка {d.row}: {d.what}" for d in doubts[:3]) or "Есть только итоги"
            raise InputError(f"В файле «{staff.name}» нет ни одной строки, которую можно посчитать. {reasons}.")
        teachers, repeats = rules.drop_repeats(teachers)
        own = [t for f in inputs.get("thresholds") or ()
               for t in rules.parse_thresholds(read_table(f, OWN), book, f.name)]
        thresholds = rules.Thresholds(ctx.norms, own)
        units = rules.build_units(teachers, day, warn_until)
        degree, shares = ([thresholds.check(u, kind, day) for u in units] for kind in ("degree", "staff"))
        picture = Picture(day, warn_until, staff.name, thresholds, degree, shares, doubts=doubts, repeats=repeats,
                          skipped=skipped, outside=[d for d in doubts if not d.counted])
        for f in inputs.get("scenario") or ():
            steps, bad = rules.parse_steps(_rows(f, SCENARIO, skipped), book, day, f.name)
            picture.doubts += bad + _play(picture, steps, units, f.name)
        for f in inputs.get("courses") or ():
            people = {}
            for t in teachers:
                people.setdefault(t.code.casefold(), t)
            hours = {kind: ctx.norms.number(f"course.{kind}.hours") for kind in rules.COURSES}
            best, bad = rules.parse_courses(_rows(f, COURSES, skipped), people, hours, day, f.name)
            years = int(ctx.norms.number("course.years"))
            picture.trainings = rules.training_states(people, best, years, day, warn_until)
            picture.doubts += bad
            picture.course_file = f.name
        return picture


def _rows(path: Path, columns: tuple[Column, ...], skipped: list[str]) -> list[dict]:
    """Прочитать таблицу. Лишние персональные данные ищем во всех колонках, а read_table отдаёт только известные."""
    rows = read_table(path, columns)
    if place := rules.private_field(read_rows(path), rows[0][ROW]):
        raise InputError(f"Файл «{path.name}» не принят: в нём есть лишние персональные данные ({place}). Удалите ИИН, "
                         "ФИО, дату рождения, возраст, телефон, оклад и оценки. Оставьте код: ключ к нему хранит "
                         "отдел кадров.")
    people, service = rules.split_service(rows)
    if service:
        skipped.append(f"«{path.name}», {rows_text(service)}")
    return people


def _play(p: Picture, steps: list[rules.Step], units: list[Unit], file: str) -> list[rules.Doubt]:
    """Пройти шаги по датам. Шаг, для которого не хватает людей, не применяется и показывается отдельно."""
    state, bad = {(u.direction, u.level): u for u in units}, []
    for step in steps:
        key = (step.direction, step.level)
        before = state.get(key) or Unit(*key, 0, 0, 0)
        after = rules.move(before, step)
        if after is None:
            bad.append(rules.Doubt(file, step.row, before.label,
                                   f"шаг сценария не применён: «{step.text}» больше, чем есть людей"))
            continue
        state[key] = after
        limits = p.thresholds.at("degree", step.direction, step.level, step.day)
        p.steps.append((step, Check(before, "degree", limits, None), Check(after, "degree", limits, None)))
    return bad


# ---------- экран ----------
def _summary(p: Picture) -> str:
    """Итог в несколько фраз. О строках, которые не вошли в расчёт, говорим здесь же: от них вывод может измениться."""
    short = sorted(p.short(), key=lambda c: report.ORDER[c.state])
    rated, total = sum(c.goal is not None for c in p.degree), len(p.degree)
    if not rated:
        text = "Порог не задан ни для одного направления, поэтому запас не посчитан."
    elif not short:
        text = ("Штатных преподавателей со степенью хватает везде, где задан порог. Направлений с порогом: "
                f"{rated} из {total}.")
    else:
        text = _shortage(p, short, total)
    if few := [c.unit.label for c in p.staff if c.state.startswith("short")]:
        text += f" Доля всех штатных ниже порога: {'; '.join(few[:2])}"
        text += f" и ещё {len(few) - 2}." if len(few) > 2 else "."
    if p.outside:
        text += f" Не учтено: {plural(len(p.outside), 'спорная строка', 'спорные строки', 'спорных строк')}"
        text += ", вывод предварительный." if rated and not short else "."
    return text


def _shortage(p: Picture, short: list[Check], total: int) -> str:
    need = sum(c.need or 0 for c in short)
    people = plural(need, "штатного преподавателя", "штатных преподавателей", "штатных преподавателей")
    where = f"{len(short)} из {plural(total, 'направления', 'направлений', 'направлений')}"
    already = all(c.now and c.now.percent == c.goal.percent for c in short)
    limits = "действующим порогам" if already else f"порогам, действующим с {p.new_from},"
    text = f"К {limits} не хватает {people} со степенью в {where}: " if need else f"Ниже порога {where}: "
    text += "; ".join(f"{c.unit.label} — {pct(c.share)} при пороге {limit(c.goal)}" for c in short[:2])
    text += f" и ещё {len(short) - 2}." if len(short) > 2 else "."
    late = sum(c.overdue for c in short)
    if late and not already:
        text += f" Действующий порог не выполнен уже сейчас: {late} из {total}."
    if delayed := sum(c.goal.transition for c in short):
        text += (f" Срок для вуза с действующей лицензией — до {p.deadline}." if delayed == len(short) else
                 f" Отсрочка до {p.deadline} есть только там, где порог вырос: {delayed} из {len(short)}.")
    return text


def _metrics(p: Picture) -> list[Metric]:
    states = [c.state for c in p.degree]
    now, short, edge = states.count("short_now"), p.short(), states.count("edge")
    need = sum(c.need or 0 for c in short)
    late = any(c.overdue for c in p.degree)
    note = f"из {plural(len(states), 'направления', 'направлений', 'направлений')}"
    note += f", срок до {p.deadline}" if now and not late else ""
    return [Metric("Ниже порога сейчас", str(now), note, "bad" if late else "warn" if now else "good"),
            Metric(f"Ниже порога с {p.new_from}", str(len(short)), "если ничего не менять",
                   "warn" if short else "good"),
            Metric("Не хватает специалистов", str(need) if need or not short else "—",
                   "штатных со степенью" if need or not short else "приёмом порог не достичь",
                   "warn" if short else "good"),
            Metric("Без запаса", str(edge), "уход одного опустит долю ниже порога", "warn" if edge else "good")]


def _chart(p: Picture) -> Chart:
    checks = sorted(p.degree, key=lambda c: report.ORDER[c.state])
    bars = [Bar(report.short_label(c.unit), float(c.share * 100), f"{pct(c.share)}, {_limits(c)}",
                "bad" if c.overdue else TONE[c.state]) for c in checks[:MAX_BARS]]
    rest = f". Показаны {MAX_BARS} из {len(checks)}, остальные в таблице" if len(checks) > MAX_BARS else ""
    return Chart("Доля штатных со степенью и порог", bars, 100, f"Стрелка: порог сейчас → порог с {p.new_from}{rest}")


def _limits(c: Check) -> str:
    if not (c.now and c.new):
        return "порог не задан" if c.goal is None else f"порог {limit(c.goal)}"
    return f"порог {limit(c.now)}" + (f" → {limit(c.new)}" if c.new.percent != c.now.percent else "")


def _findings(p: Picture) -> list[Finding]:
    result = [_lack(c, p) for c in p.degree + p.staff if c.state.startswith("short")]
    for c in p.degree:
        if c.state in ("ok", "edge") and c.unit.ending > c.spare:
            result.append(_risk(c, p, c.unit.ending, "medium", f"{c.unit.label}: договоры заканчиваются до "
                                f"{p.warn_until:%d.%m.%Y}, без продления доля станет ниже порога",
                                "Решить вопрос о продлении договоров или найти замену до окончания срока."))
        elif c.state == "edge":
            result.append(_risk(c, p, 1, "low", f"{c.unit.label}: порог выполнен, запаса нет",
                                "Учесть при кадровых решениях и заранее подготовить резерв."))
        elif c.state == "unset":
            result.append(Finding(
                "medium", f"{c.unit.label}: порог не задан", "Направление не найдено в справочнике или для него нет "
                "нормы, поэтому запас не посчитан.", f"доля {_share(c)}", _source(c, p, False),
                "Указать код из классификатора, например 6B011, или добавить порог.", HR))
    return result + _data_findings(p) + _course_findings(p)


def _share(c: Check) -> str:
    return f"{c.part} / {c.unit.total} = {pct(c.share)}"


def _source(c: Check, p: Picture, basis: bool = True) -> str:
    return f"«{p.source}», {rows_text(c.unit.rows)}" + (f"; порог: {c.goal.source}" if basis else "")


def _lack(c: Check, p: Picture) -> Finding:
    text, proof = [], [f"доля {_share(c)}", f"порог {limit(c.goal)}"]
    grows = not c.now or c.goal.percent > c.now.percent
    if c.now:
        text.append(f"Порог {limit(c.now)} действует сейчас и {'не ' if c.state == 'short_now' else ''}выполнен.")
    if grows:
        text.append(f"С {p.new_from} порог — {limit(c.goal)}.")
    if c.goal.transition:
        text.append(f"Вузу, который получил лицензию до {p.new_from}, приказ даёт срок до {p.deadline}.")
    if c.need:
        proof.append(f"если добавить {c.need}: {report.after_hiring(c, c.need)}")
    if c.need and c.need > 1:
        proof.append(f"если {c.need - 1}: {report.after_hiring(c, c.need - 1)}, мало")
    if c.overdue and grows:
        proof.append(f"до порога {limit(c.now)} не хватает "
                     f"{rules.hires_needed(c.part, c.unit.total, c.now.share)}")
    return Finding("high" if c.overdue else "medium",
                   f"{c.unit.label}: не хватает {report.WHO[c.kind]}"
                   + (f" — {c.need}" if c.need else ", приёмом не достичь"), " ".join(text), "; ".join(proof),
                   _source(c, p), "Выбрать: " + "; или ".join(report.options(c)) + ".", OWNER)


def _risk(c: Check, p: Picture, count: int, severity: str, title: str, action: str) -> Finding:
    part, whole = c.unit.degree - count, c.unit.total - count
    return Finding(severity, title, f"Штатных со степенью: {c.unit.degree} из {c.unit.total} преподавателей. "
                   f"Порог {limit(c.goal)}.", f"сейчас {_share(c)}; после ухода {count}: "
                   f"{part} / {whole} = {pct(rules.share(part, whole))}", _source(c, p), action, OWNER)


def _data_findings(p: Picture) -> list[Finding]:
    result = []
    if p.outside:
        result.append(Finding(
            "medium", f"Не вошли в расчёт: {plural(len(p.outside), 'строка', 'строки', 'строк')}",
            " ".join(["Доля может измениться, когда кадры уточнят сведения.", *_outside_effect(p)]),
            "; ".join(f"строка {d.row} — {d.what}" for d in p.outside[:5])
            + ("; остальные в таблице" if len(p.outside) > 5 else ""),
            f"«{p.source}», {rows_text(d.row for d in p.outside)}",
            "Исправить строки и запустить расчёт ещё раз.", HR))
    if p.repeats:
        groups = ["строки " + " и ".join(str(t.row) for t in g) + f" ({g[0].direction.name})" for g in p.repeats]
        who = plural(len(groups), "преподаватель указан", "преподавателя указаны", "преподавателей указаны")
        result.append(Finding(
            "low", f"Повторы: {who} в одном направлении несколько раз", "В расчёте каждый учтён один раз.",
            "один и тот же код: " + "; ".join(groups[:5]) + ("; остальные в файле" if len(groups) > 5 else ""),
            f"«{p.source}», {rows_text(t.row for g in p.repeats for t in g)}",
            "Проверить, что это один человек с несколькими программами.", HR))
    return result


def _outside_effect(p: Picture) -> list[str]:
    """Чем грозят неучтённые строки: худший случай по долям и направления, которые не посчитаны совсем."""
    groups: dict[tuple, set] = {}
    for d in p.outside:
        if d.unit:
            groups.setdefault(d.unit, set()).add(d.code.casefold() or d.row)
    known = {(c.unit.direction, c.unit.level): c for c in p.degree}
    worst, missing = [], []
    for unit, people in groups.items():
        if c := known.get(unit):
            total = c.unit.total + len(people)
            worst.append(f"{c.unit.label} — {c.part} / {total} = {pct(rules.share(c.part, total))}, {_limits(c)}")
        else:
            missing.append(Unit(*unit, 0, 0, 0).label)
    texts = ["Если это люди без степени или не из штата: " + "; ".join(worst[:5]) + "."] if worst else []
    return texts + (["Не посчитаны совсем: " + "; ".join(missing[:5]) + "."] if missing else [])


def _course_findings(p: Picture) -> list[Finding]:
    if p.trainings is None:
        return []
    result = []
    source = f"«{p.course_file}» и «{p.source}»; правило: "
    for kind in ("profile", "ai"):
        group = [t for t in p.trainings if t.kind == kind]
        late = sum(t.state != rules.ACTIVE for t in group)
        if late:
            who = plural(late, "преподавателя", "преподавателей", "преподавателей")
            whom = ("Приказ требует такой курс от тех, для кого вуз — основное место работы." if kind == "profile" else
                    "Приказ не выделяет совместителей, поэтому учтены и они.")
            result.append(Finding("low", f"Курсы {rules.COURSES[kind]}: запланировать для {who} из {len(group)}",
                                  f"Срок курса прошёл, скоро закончится или сведений о курсе нет. {whom}",
                                  report.course_line(p, kind),
                                  source + p.thresholds.norms.ref(f"course.{kind}.hours"),
                                  "Включить в план повышения квалификации. Коды — в файле для кадров.", HR))
    if not any(t.kind == "inclusion" for t in p.trainings):
        result.append(Finding("medium", "Нет сведений о курсах по инклюзивному образованию",
                              "В вузе должны быть преподаватели, которые прошли такой курс.",
                              "подходящих курсов в файле: 0",
                              source + p.thresholds.norms.ref("course.inclusion.hours"),
                              "Добавить сведения о курсах или запланировать обучение.", HR))
    return result


def _notes(p: Picture, found: int) -> list[str]:
    norms = p.thresholds.norms
    before, after = (norms.text(f"research.bachelor.01{suffix}") for suffix in ("", ".new"))
    notes = [
        "Доля со степенью считается от всех преподавателей направления, включая совместителей: так сказано в приказе. "
        "Степень совместителя в долю не входит.",
        "Считаются люди, а не ставки. Порядок подсчёта подтверждает юрист.",
        "Преподаватель, который работает в двух направлениях, учтён в каждом. Поэтому один новый специалист может "
        "закрыть нехватку сразу в двух.",
        "Агент не проверяет пп. 15.4: какая доля преподавателей профильных дисциплин педагогических направлений ведёт "
        f"исследования на базе школ и детских садов. С {p.new_from} порог — {after} % вместо {before} %, срок для вуза "
        f"с действующей лицензией — до {p.deadline}. Эту долю нужно посчитать отдельно.",
        "Другие требования тоже не проверяются: практики по совместительству, публикации, образование по профилю "
        "дисциплин.",
    ]
    if found > MAX_FINDINGS:
        notes.insert(0, f"На экране {MAX_FINDINGS} замечаний из {found}, все — в файле «Запас по направлениям.xlsx».")
    if p.skipped:
        notes.append(f"Пропущены строки с итогами и номерами колонок: {'; '.join(p.skipped)}.")
    if unused := p.thresholds.unused(p.day):
        notes.append(f"Не повлияли на расчёт свои пороги: {'; '.join(unused)}.")
    if p.trainings is None:
        notes.append("Файл о курсах не загружен: сроки повышения квалификации не проверены.")
    if not p.steps:
        notes.append("Нет шагов сценария. Посчитать «что если» можно в файле «Калькулятор что если.xlsx».")
    if p.doubts or p.repeats or p.trainings:
        notes.append(f"Коды преподавателей есть только в файле «{STAFF_FILE}». Не пересылайте его вместе со справкой.")
    return notes


AGENT = LicenseMargin()
