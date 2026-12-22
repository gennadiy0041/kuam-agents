"""Экспертиза тестовых заданий: ошибки банка до экзамена и вопросы, которые плохо сработали на прошлом."""

from __future__ import annotations

import datetime as dt
from collections import Counter
from pathlib import Path

from kuam_core.contract import (SEVERITIES, Agent, Bar, Chart, Column, Context, Finding, InputError, InputSpec,
                                Manifest, Metric, Param, Result)
from kuam_core.norms import Norms
from kuam_core.tables import ROW, norm, plural, read_rows, read_table

from . import demo, report, rules, stats
from .report import AUTHORS, CENTER, COMMISSION, Picture
from .rules import KINDS, Issue, rows_text

TABLES = (".xlsx", ".csv")


PATTERNS = ("{}", "вариант {}", "ответ {}", "вариант ответа {}", "{} вариант", "{} вариант ответа", "{} ответ", "нұсқа {}",
            "{} нұсқа", "{} нұсқасы", "жауап {}", "{} жауап", "{} жауабы", "жауап нұсқасы {}", "option {}", "answer {}")


def _option(letter: str, twins: str, number: int, required: bool) -> Column:
    """Колонка варианта: «A», «Вариант A», «A нұсқасы», «Ответ 1». Русские буквы перебираем в порядке twins."""
    names = [pattern.format(x) for x in (letter, *twins, str(number)) for pattern in PATTERNS
             if not (x.isdigit() and pattern == "{}")]
    return Column(letter.lower(), f"Вариант {letter}", tuple(names), required)


BANK = (
    Column("number", "Номер вопроса", ("№ вопроса", "номер", "№", "№ п/п", "номер задания", "№ задания", "id", "код вопроса",
                                       "код задания", "сұрақ нөмірі", "нөмірі", "тапсырма нөмірі", "р/с"), required=False),
    Column("question", "Вопрос", ("текст вопроса", "вопросы", "текст", "тестовое задание", "задание", "текст задания", "содержание вопроса", "формулировка",
                                  "сұрақ", "сұрақтар", "сұрақ мәтіні", "тест сұрағы", "тапсырма", "тапсырма мәтіні",
                                  "question")),
    _option("A", "А", 1, True), _option("B", "БВ", 2, True), _option("C", "СВ", 3, False), _option("D", "ГД", 4, False),
    _option("E", "ЕД", 5, False),
    Column("key", "Ключ", ("правильный ответ", "верный ответ", "правильный вариант", "верный вариант", "ответ",
                           "код правильного ответа", "номер правильного ответа", "буква правильного ответа", "ключ ответа",
                           "ключи", "правильные ответы", "верные ответы", "прав ответ", "эталон", "дұрыс жауап", "дұрыс жауабы", "дұрыс нұсқа", "жауап", "жауабы",
                           "дұрыс жауап нұсқасы", "кілт", "кілті", "correct answer")),
    Column("topic", "Тема", ("раздел", "модуль", "тақырып", "тақырыбы", "бөлім", "topic"), required=False),
    Column("outcome", "Результат обучения", ("РО", "результат", "оқу нәтижесі", "оқыту нәтижесі", "ОН"), required=False),
    Column("level", "Уровень", ("сложность", "уровень сложности", "деңгей", "деңгейі", "күрделілігі"), required=False),
)
LONG = (
    Column("attempt", "Попытка", ("номер попытки", "№ попытки", "код попытки", "id попытки", "номер работы", "код работы",
                                  "код студента", "студент", "әрекет", "әрекет нөмірі", "жұмыс нөмірі", "attempt")),
    Column("question", "Вопрос", ("номер вопроса", "№ вопроса", "задание", "номер задания", "сұрақ", "сұрақ нөмірі",
                                  "question")),
    Column("answer", "Ответ", ("выбранный вариант", "выбранный ответ", "ответ студента", "вариант", "жауап", "жауабы",
                               "таңдалған жауап", "answer", "response")),
)
PLAN = (Column("topic", "Тема", ("раздел", "модуль", "тақырып", "тақырыбы", "бөлім")),
        Column("need", "Сколько заданий нужно", ("нужно", "нужно заданий", "количество", "количество заданий",
                                                 "число заданий", "количество вопросов", "заданий", "план", "саны",
                                                 "тапсырма саны", "сұрақ саны", "қажетті саны")))
CHART = (("good", "good"), ("fair", "good"), ("weak", "warn"), ("easy", "neutral"), ("hard", "warn"), ("reverse", "warn"),
         ("suspect", "bad"))
TONE = {"high": "bad", "medium": "warn", "low": "neutral", "info": "neutral"}
MAX_SINGLE, MAX_SUSPECT, MAX_BARS = 3, 8, 12


class TestBank(Agent):
    manifest = Manifest(
        key="test_bank", order=14, name_ru="Экспертиза тестовых заданий", name_kk="Тест тапсырмаларын сараптау",
        tagline="Находит ошибки в банке заданий до экзамена и вопросы, которые плохо сработали",
        problem="В большом банке заданий трудно вручную заметить повтор, пустой вариант или опечатку в ключе. "
                "Проверка до экзамена и разбор ответов прошлой сессии помогают исправить такие вопросы заранее, "
                "а не во время апелляции.",
        owner="Центр тестирования совместно с кафедрами",
        trigger="Когда кафедра сдала банк и после экзамена, когда есть выгрузка ответов",
        steps=("Читает банк: номер, вопрос, варианты, ключ, тема. Строки, которые не разобрал, показывает отдельно",
               "Проверяет ключи и варианты: пустой ключ, пустой вариант, одинаковые варианты, верный ответ длиннее остальных",
               "Ищет повторы вопросов: точные и почти точные",
               "Проверяет, равномерно ли верные ответы распределены по вариантам",
               "Сравнивает число заданий по темам с планом",
               "По ответам без имён считает долю верных и связь вопроса с результатом по остальному тесту",
               "Находит вопросы, где ключ, вероятно, неверный: сильные работы чаще выбирают другой вариант"),
        outputs=("Лист правок с ключами, XLSX. Скачает только уполномоченный", "Заключение по банку без ключей, DOCX",
                 "Черновики: кафедре, центру тестирования и предметной комиссии"),
        ai_role="Не используется. Все проверки — правила и статистика, поэтому банк с ключами не покидает сервер вуза.",
        human_decision="Верный ответ подтверждает предметная комиссия. Что исправить, убрать или оставить, решает кафедра. "
                       "Нужен ли пересчёт прошлых результатов, решает комиссия.",
        analog="University of Washington: отчёт Item Analysis для экзаменов (система ScorePak)",
        analog_url="https://www.washington.edu/assessment/scanning-scoring/scoring/reports/item-analysis/",
        analog_result="Отчёт показывает трудность вопроса и выбор вариантов. Отрицательная связь с остальным тестом "
                      "может указывать на ошибку в ключе. Эффект в цифрах не указан. "
                      "Инструмент «Проверка тестов» есть и у Костанайского регионального университета.",
        inputs=(
            InputSpec("bank", "Банк заданий", "Один вопрос — одна строка: номер, вопрос, варианты A–E, ключ. "
                      "Желательно тема, результат обучения и уровень", TABLES, columns=BANK),
            InputSpec("answers", "Ответы прошлого экзамена", "Без ФИО. Одна строка на попытку, в заголовках номера вопросов. "
                      "Или три колонки: попытка, вопрос, ответ", TABLES, required=False, columns=LONG),
            InputSpec("plan", "План по темам", "Тема и сколько заданий нужно", TABLES, required=False, columns=PLAN),
        ),
        params=(Param("subject", "Дисциплина", "", "Попадёт в заключение и черновики"),),
        data="internal",
    )

    def demo_inputs(self, folder: Path) -> dict[str, list[Path]]:
        return demo.files(folder)

    def demo_params(self) -> dict[str, str]:
        return {"subject": demo.SUBJECT}

    def demo_date(self) -> dt.date:
        return demo.TODAY

    def run(self, inputs, params, ctx: Context) -> Result:
        notes: list[str] = []
        p = self._study(inputs, params.get("subject", ""), ctx.norms, notes)
        findings = _findings(p, ctx.norms)
        summary = _summary(p)
        files = [report.fix_book(ctx.out_dir / report.FIX_FILE, p), report.note(ctx.out_dir / report.NOTE_FILE, p, summary)]
        tables = [report.fix_table(p, True), report.fix_table(p, False), report.topic_table(p)]
        tables += [report.stat_table(p)] if p.rated else []
        tables += [report.doubt_table(p)] if p.doubts else []
        return Result(summary=summary, metrics=_metrics(p), findings=findings, charts=_charts(p),
                      tables=[t for t in tables if t.rows], drafts=report.drafts(p), files=files, restricted=files[:1],
                      notes=notes + _notes(p))

    @staticmethod
    def _study(inputs, subject: str, norms: Norms, notes: list[str]) -> Picture:
        path = inputs["bank"][0]
        rows = read_table(path, _columns(read_rows(path)))
        if not any(r["number"] is not None for r in rows):
            notes.append("В банке нет номеров вопросов: они пронумерованы по порядку строк.")
        items, bad, sections = rules.parse_bank(rows)
        if sections:
            notes.append("Строки без вариантов и ключа приняты за заголовки разделов: " + "; ".join(
                f"строка {row} — «{title}»" for row, title in sections[:10])
                + (f" и ещё {len(sections) - 10}" if len(sections) > 10 else "") + ".")
        if not items:
            raise InputError(f"В файле «{path.name}» нет ни одного вопроса с вариантами ответа.")
        doubts = [(path.name, *d) for d in bad]
        issues = rules.bank_issues(items, float(norms.number("similarity")) / 100, float(norms.number("long.ratio")),
                                   int(norms.number("long.signs")))
        balance = rules.key_balance(items)
        p = Picture(subject, path.name, items, issues, balance, False, [], False, set(), doubts=doubts)
        p.skewed = bool(balance) and balance.p * 100 < norms.number("key.level") and (
            max(balance.counts) >= float(norms.number("key.excess")) * balance.expected)
        for f in inputs.get("answers") or ():
            _add_answers(p, f, norms)
        plan = None
        for f in inputs.get("plan") or ():
            plan, bad = rules.parse_plan(read_table(f, PLAN))
            p.doubts += [(f.name, *d) for d in bad]
        p.planned = bool(plan) and any(i.topic for i in items)
        if plan and not p.planned:
            notes.append("План по темам не сверён: в банке не указаны темы. Добавьте колонку «Тема».")
            plan = None
        p.blocked = {item.row for i in p.issues if i.rule.blocks for item in i.items}
        p.topics = rules.topic_rows(items, p.blocked, plan)
        order = list(KINDS)
        p.issues.sort(key=lambda i: (order.index(i.kind), i.items[0].row))
        return p


def _columns(raw: list[tuple[int, list]]) -> tuple[Column, ...]:
    """Колонки банка. Если варианты обозначены А, Ә, Б, В, Г, буква «Б» — третья, а не вторая."""
    heads = {norm(c) for _, cells in raw[:20] for c in cells}
    if not heads & {pattern.format("ә") for pattern in PATTERNS}:
        return BANK
    twins = {"a": ("A", "А", 1), "b": ("B", "Ә", 2), "c": ("C", "Б", 3), "d": ("D", "В", 4), "e": ("E", "Г", 5)}
    return tuple(_option(*twins[c.key], c.required) if c.key in twins else c for c in BANK)


def _add_answers(p: Picture, path: Path, norms: Norms) -> None:
    letters = rules.alphabet(i.key_text for i in p.items)
    raw = read_rows(path)
    try:
        rows = read_table(path, LONG, merged_numbers=True)       # номер попытки бывает объединён на все её ответы
    except InputError:
        p.answers = stats.read_wide(raw, p.items, letters, path.name)
    else:
        stats.check_private([c for number, cells in raw if number < rows[0][ROW] for c in cells], [])
        p.answers = stats.read_long(rows, p.items, letters)
    value = {key: norms.number(key) for key in ("answers.min", "answers.firm", "answers.others", "group.share",
                                                "link.weak", "link.good", "link.rival", "rival.share", "option.unused", "easy",
                                                "mismatch")}
    p.limits = stats.Limits(int(value["answers.min"]), int(value["answers.firm"]), int(value["answers.others"]),
                            value["group.share"], *(float(v) for v in list(value.values())[4:]))
    p.answers_file = path.name
    p.doubts += [(path.name, *d) for d in p.answers.doubts]
    p.stats = stats.count(p.items, p.answers, p.limits)
    p.foreign = stats.mismatched(p.stats, p.answers, p.limits)
    if not p.foreign:
        p.issues += stats.issues(p.stats, p.limits, path.name)


# ---------- экран ----------
def _questions(n: int) -> str:
    return plural(n, "вопрос", "вопроса", "вопросов")


def _summary(p: Picture) -> str:
    text = (f"Из {plural(len(p.items), 'вопроса', 'вопросов', 'вопросов')} до экзамена нужно исправить {len(p.blocked)}."
            if p.blocked else f"Проверено вопросов: {len(p.items)}. Ошибок, которые мешают экзамену, не найдено.")
    parts = []
    if p.foreign:
        parts.append("ответы прошлого экзамена, похоже, не подходят к этому банку, их нужно проверить")
    elif suspects := len(p.of("suspect")):
        parts.append(f"по {plural(len(p.answers.works), 'работе', 'работам', 'работам')} прошлого экзамена неверный ключ "
                     f"вероятен в {plural(suspects, 'вопросе', 'вопросах', 'вопросах')}")
    if p.lacking:
        lack = sum(t.lack for t in p.lacking)
        parts.append(f"до плана по темам не хватает {plural(lack, 'задания', 'заданий', 'заданий')}")
    line = "; ".join(parts)
    return text + (f" {line[0].upper()}{line[1:]}." if line else "")


def _metrics(p: Picture) -> list[Metric]:
    suspects, lack = len(p.of("suspect")), sum(t.lack for t in p.lacking)
    works = plural(len(p.answers.works), "работе", "работам", "работам") if p.answers else ""
    return [
        Metric("Вопросов в банке", str(len(p.items)), f"готовы к экзамену: {len(p.items) - len(p.blocked)}"),
        Metric("Исправить до экзамена", str(len(p.blocked)), "ключи, варианты и повторы",
               "bad" if p.blocked else "good"),
        Metric("Вероятно, неверный ключ", str(suspects) if p.rated else "—",
               f"по {works} прошлого экзамена" if p.rated else "ответы не подходят к банку" if p.foreign
               else "ответов мало" if p.answers else "нет ответов прошлого экзамена",
               "neutral" if not p.rated else "bad" if suspects else "good"),
        Metric("Не хватает заданий", str(lack) if p.planned else "—",
               f"тем ниже плана: {len(p.lacking)} из {sum(t.need is not None for t in p.topics)}" if p.planned
               else "нет плана по темам", "neutral" if not p.planned else "warn" if lack else "good")]


def _charts(p: Picture) -> list[Chart]:
    charts = []
    counts = Counter(i.kind for i in p.issues)
    if counts:
        bars = [Bar(f"{KINDS[k].title[0].upper()}{KINDS[k].title[1:]}", counts[k], str(counts[k]), TONE[KINDS[k].severity])
                for k in KINDS if counts[k]]
        charts.append(Chart("Что нашлось в банке", bars[:MAX_BARS], max(counts.values()),
                            "Число вопросов. У одного вопроса может быть несколько замечаний"))
    if p.rated:
        verdicts = Counter(s.verdict for s in p.stats)
        rated = sum(verdicts[v] for v, _ in CHART)
        charts.append(Chart("Как вопросы сработали на прошлом экзамене",
                            [Bar(f"{report.VERDICTS[v][0].upper()}{report.VERDICTS[v][1:]}", verdicts[v],
                                 f"{verdicts[v]} из {rated}", tone) for v, tone in CHART if verdicts[v]], max(rated, 1),
                            f"Работ: {len(p.answers.works)}. Различает — значит, по вопросу видно, кто подготовлен лучше"))
    if p.planned:
        rows = [t for t in p.topics if t.need]
        charts.append(Chart("Готовые задания и план по темам",
                            [Bar(t.name, min(100 * t.ready / t.need, 100), f"{t.ready} из {t.need}",
                                 "bad" if t.lack else "warn" if t.lack_ready else "good") for t in rows[:MAX_BARS]], 100,
                            "Вопросы, которые нужно исправить, готовыми не считаются"
                            + (f". Показаны {MAX_BARS} тем из {len(rows)}" if len(rows) > MAX_BARS else "")))
    return charts


def _findings(p: Picture, norms: Norms) -> list[Finding]:
    result = []
    for kind, rule in KINDS.items():
        group = p.of(kind)
        if not group:
            continue
        if rule.hidden:
            result.append(_hidden(p, rule, len(group)))
        elif len(group) <= (MAX_SUSPECT if kind == "suspect" else MAX_SINGLE):
            result += [_single(p, i, norms) for i in group]
        else:
            result.append(_grouped(p, group))
    result += _file_findings(p, norms) + _topic_findings(p)
    return sorted(result, key=lambda f: SEVERITIES.index(f.severity))


def _source(p: Picture, issues: list[Issue]) -> str:
    text = f"«{p.file}», {rows_text(item.row for i in issues for item in i.items)}"
    return text + (f"; «{issues[0].file}»" if issues[0].file else "")


def _single(p: Picture, issue: Issue, norms: Norms) -> Finding:
    names, detail, source = [i.label for i in issue.items], issue.rule.why, _source(p, [issue])
    if issue.kind == "suspect":
        source += f"; порог: {norms.ref('link.rival')}; для сравнения: {norms.ref('appeal')}"
        detail += " На ЕНТ ошибка в ключе — основание для апелляции, на внутренних экзаменах порядок задаёт вуз."
    title = f"{'Вопросы' if len(names) > 1 else 'Вопрос'} {' и '.join(names)}: {issue.rule.title}"
    return Finding(issue.rule.severity, title, detail, issue.public, source, issue.rule.action,
                   COMMISSION if issue.kind == "suspect" else AUTHORS)


def _grouped(p: Picture, group: list[Issue]) -> Finding:
    rule = group[0].rule
    shown = "; ".join(f"{i.items[0].label} — {i.public}" for i in group[:5])
    return Finding(rule.severity, f"{rule.title[0].upper()}{rule.title[1:]}: {_questions(len(group))}", rule.why,
                   shown + (f"; ещё {len(group) - 5} — в таблице" if len(group) > 5 else ""), _source(p, group), rule.action,
                   AUTHORS)


def _hidden(p: Picture, rule: rules.Kind, n: int) -> Finding:
    return Finding(rule.severity, f"{rule.title[0].upper()}{rule.title[1:]}: {_questions(n)}", rule.why,
                   f"таких вопросов: {n} из {len(p.items)}. Номера не показаны: они подсказывают верный ответ",
                   f"«{p.file}», строки указаны в закрытом листе правок", rule.action, AUTHORS)


def _file_findings(p: Picture, norms: Norms) -> list[Finding]:
    """Замечания не к отдельным вопросам, а к файлу целиком."""
    result = []
    if p.skewed:
        top = max(p.balance.counts)
        result.append(Finding(
            "medium", "Верные ответы распределены по вариантам неравномерно",
            f"Один вариант верный в {top} из {p.balance.total} вопросов, при равномерном распределении было бы около "
            f"{round(p.balance.expected)}. Кто отмечает его наугад, получит лишние баллы. "
            f"{report.chance_text(p.balance)}.",
            f"самый частый вариант — {top}, самый редкий — {min(p.balance.counts)}; какая это буква, указано в листе правок",
            f"«{p.file}», колонка с ключами; порог {norms.text('key.level')} %: {norms.ref('key.level')}",
            "Поменять порядок вариантов в части вопросов. Если система перемешивает варианты, менять ничего не нужно.",
            CENTER))
    if p.foreign:
        rated = [s for s in p.stats if s.link is not None]
        lost = sum(p.answers.unknown.values())
        detail, evidence = (
            "У многих вопросов сразу связь с остальным тестом обратная или слабая. Обычно причина в файле: другой вариант банка, "
            "другая нумерация или перемешанные варианты.",
            f"обратная связь у {sum(s.link < 0 for s in rated)} из {len(rated)} вопросов, слабая или обратная — у "
            f"{sum(s.link < p.limits.weak for s in rated)}") if p.foreign == "links" else (
            "Много ответов не совпадает ни с буквами, ни с текстом вариантов банка.",
            f"не распознано ответов: {lost} из {lost + sum(map(len, p.answers.works))}. Например: {p.answers.doubts[0][1]}")
        result.append(Finding(
            "high", ("Похоже, ответы" if p.foreign == "links" else "Ответы") + " прошлого экзамена не подходят к банку", f"{detail} Выводы по отдельным вопросам не показаны.",
            evidence, f"«{p.answers_file}» и «{p.file}»"
            + (f"; порог: {norms.ref('mismatch')}" if p.foreign == "links" else ""),
            "Выгрузить ответы в исходном порядке вариантов и проверить, что номера вопросов совпадают с банком.", CENTER))
    elif p.answers and not p.rated:
        most = max((s.n for s in p.stats), default=0)
        result.append(Finding(
            "info", "Ответов мало: статистика не посчитана", "На малом числе работ доля верных и связь с тестом случайны.",
            f"больше всего ответов на один вопрос — {most}, нужно {p.limits.works}, и в каждой работе ещё "
            f"не меньше {p.limits.others} других вопросов",
            f"«{p.answers_file}»; порог: {norms.ref('answers.min')}",
            "Объединить ответы нескольких потоков, если они сдавали один и тот же банк.", CENTER))
    if p.rated and (idle := [s for s in p.stats if s.unused]):
        result.append(Finding(
            "info", f"Есть варианты, которые почти никто не выбирает: {_questions(len(idle))}",
            "Такой вариант не помогает отличить знание от догадки, а время на чтение занимает.",
            f"вариантов, которые выбрали меньше {p.limits.unused:g} % работ: {sum(len(s.unused) for s in idle)}",
            f"«{p.answers_file}»; буквы — в листе правок; порог: {norms.ref('option.unused')}",
            "При обновлении банка заменить на правдоподобные или убрать.", AUTHORS))
    if p.doubts:
        result.append(Finding(
            "medium", f"Не разобрано: {plural(len(p.doubts), 'запись', 'записи', 'записей')}",
            "Эти записи не вошли в проверку. Полный список — в таблице «Не разобрано».",
            "; ".join(f"строка {row} — {text}" for _, row, text in p.doubts[:3]),
            "; ".join(f"«{name}», {rows_text(list(dict.fromkeys(r for f, r, _ in p.doubts if f == name))[:10])}"
                      for name in dict.fromkeys(d[0] for d in p.doubts)), "Исправить записи и повторить проверку.", CENTER))
    empty = {title: sum(not getattr(i, key) for i in p.items)
             for key, title in (("topic", "тема"), ("outcome", "результат обучения"), ("level", "уровень"))}
    if some := {title: n for title, n in empty.items() if 0 < n < len(p.items)}:
        result.append(Finding("low", "Сведения о вопросах заполнены не везде",
                              "Без темы и результата обучения вопрос не попадёт в проверку по плану.",
                              "не заполнено: " + "; ".join(f"{title} — {n}" for title, n in some.items()),
                              f"«{p.file}», " + rows_text(i.row for i in p.items if any(
                                  not getattr(i, k) for k, t in (("topic", "тема"), ("outcome", "результат обучения"),
                                                                 ("level", "уровень")) if t in some)),
                              "Дописать сведения.", AUTHORS))
    return result


def _topic_findings(p: Picture) -> list[Finding]:
    if not p.planned:
        return []
    source, result = f"«{p.file}», колонка с темами, и план по темам", []
    bare = sum(not i.topic for i in p.items)
    unknown = f"; ещё у {plural(bare, 'вопроса', 'вопросов', 'вопросов')} тема не указана" if bare else ""
    for t in p.lacking:
        result.append(Finding("medium", f"Тема «{t.name}»: не хватает {plural(t.lack, 'задания', 'заданий', 'заданий')}",
                              "Чем меньше заданий в теме, тем чаще они повторяются в билетах.",
                              f"нужно {t.need}, есть {t.total}, готовы к экзамену {t.ready}{unknown}", source,
                              "Написать новые задания.", AUTHORS))
    alien = [t for t in p.topics if t.need is None and t.name != rules.NO_TOPIC]
    listed = "; ".join(f"«{t.name}» — {_questions(t.total)}" for t in alien[:5])
    if unseen := [t for t in p.topics if t.unseen]:
        result.append(Finding("medium", f"Темы плана не найдены в банке: {len(unseen)}",
                              "Возможно, в банке они названы иначе. Поэтому недостающие задания по ним не посчитаны.",
                              "в плане: " + "; ".join(f"«{t.name}» — нужно {t.need}" for t in unseen[:5])
                              + f". В банке есть темы вне плана: {listed}", source,
                              "Назвать темы одинаково и повторить проверку. Если заданий по теме нет, написать их.", AUTHORS))
    elif alien:
        result.append(Finding("low", f"Тем нет в плане: {len(alien)}", "Возможно, тема названа в банке иначе, чем в плане.",
                              listed, source, "Сверить названия тем.", AUTHORS))
    if fixable := [t for t in p.topics if t.lack_ready and not t.lack]:
        result.append(Finding("low", f"План по темам будет выполнен после исправлений: {len(fixable)}",
                              "Заданий достаточно, но часть нужно исправить до экзамена.",
                              "; ".join(f"«{t.name}»: нужно {t.need}, есть {t.total}, готовы {t.ready}" for t in fixable),
                              source, "Исправить вопросы из листа правок.", AUTHORS))
    return result


def _notes(p: Picture) -> list[str]:
    notes = ["Агент проверяет форму вопроса и ответы на него. Верен ли сам факт в вопросе, решает специалист.",
             f"Буквы ключей есть только в файле «{report.FIX_FILE}». На экране, в заключении и черновиках их нет."]
    if p.balance is None:
        notes.append("Распределение ключей не проверено: для этого нужно не меньше пяти вопросов на каждый вариант.")
    if p.answers is None:
        notes.append("Ответы прошлого экзамена не загружены: как вопросы сработали, не проверено.")
    else:
        if p.rated:
            notes.append(f"Сильные и слабые работы — примерно по {p.limits.group} % лучших и худших по остальным вопросам. "
                         "При равном результате в группу входят все такие работы. Оцениваются вопросы, а не студенты.")
        notes.append("Доля верных считается от тех, кто ответил. Пустая ячейка — это «не ответил» или «вопрос не выпал»: "
                     "по файлу их не различить.")
        notes.append("Буквы в ответах должны соответствовать порядку вариантов в банке. Если система их перемешивает, нужна "
                     "выгрузка в исходном порядке.")
        absent = [i.label for i in p.items if not any(s.item is i for s in p.stats)]
        if absent:
            notes.append(f"Нет ответов по вопросам: {', '.join(absent[:15])}" + (
                f" и ещё {len(absent) - 15}" if len(absent) > 15 else "") + ". Они проверены только по тексту.")
        notes += [f"В файле «{p.answers_file}» пропущено: {'; '.join(p.answers.skipped[:10])}."] if p.answers.skipped else []
    if not p.planned:
        notes.append("План по темам не загружен: хватает ли заданий, не проверено.")
    return notes


AGENT = TestBank()
