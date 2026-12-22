"""Предпроверка образовательных программ: паспорт, учебный план и силлабусы сверяются до подачи в Реестр."""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from kuam_core.contract import (Agent, Bar, Chart, Column, Context, Draft, Finding, InputError, InputSpec, Manifest,
                                Metric, Param, Result, Table)
from kuam_core.docs import Block, read_blocks
from kuam_core.export import save_docx, save_xlsx
from kuam_core.tables import plural, read_table, to_date, to_decimal, to_text

from . import demo, rules
from .documents import (PLAN_COLUMNS, WORD_COLUMNS, Document, Plan, Words, authors, listed_disciplines, outcome_texts,
                        parse, read_plan, split_code, topics)
from .rules import Act, Course, Issue, Line, Match, num

HERE = Path(__file__).parent
ACT_COLUMNS = (Column("number", "Номер"), Column("date", "Дата"), Column("title", "Название"),
               Column("cancelled_by", "Чем отменён"), Column("source", "Источник"))
AREAS = {"план": ("учебный план", "Методист, который ведёт учебный план"),
         "паспорт": ("паспорт программы", "Автор программы"), "силлабус": ("силлабусы", "Авторы силлабусов")}
STRICT, DOUBT = "Расхождение по правилу", "Проверить человеку"
SMART = {"outcome_unclear": "Возможно, результат обучения сформулирован неясно",
         "outcome_not_covered": "Возможно, темы не раскрывают результат обучения",
         "topics_overlap": "Возможно, темы повторяются в другой дисциплине"}
SMART_LIMIT = 5
ON_SCREEN = 6                 # мест в одном замечании на экране; в файлах список полный
SMART_TASK = (
    "Прочитай результаты обучения программы и темы силлабусов. Найди не больше пяти мест, которые стоит проверить "
    "методисту: результат обучения сформулирован неясно; темы силлабуса не раскрывают его результат обучения; "
    "темы двух дисциплин повторяются по смыслу. quote — дословная цитата из одного документа, document — его метка. "
    "comment — одно предложение по-русски, без оценок и новых чисел. Кредиты, часы и разделы не проверяй. "
    "Если замечаний нет, верни пустой список.")
SMART_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["remarks"], "properties": {"remarks": {
        "type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["kind", "document", "quote", "comment"],
            "properties": {"kind": {"type": "string", "enum": list(SMART)}, "document": {"type": "string"},
                           "quote": {"type": "string"}, "comment": {"type": "string"}}}}}}


@dataclass
class Review:
    """Всё, что собрано за один запуск."""
    plan: Plan
    courses: list[Course]
    passport: Document
    outcomes: dict[int, Block]
    threshold: float          # сходство названий и тем, с которого пара показывается человеку
    issues: list[Issue] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)
    unknown: dict[str, list[str]] = field(default_factory=dict)  # поле → силлабусы, где его не с чем сравнить
    matches: list[Match] = field(default_factory=list)
    syllabi: list[tuple[Document, Match]] = field(default_factory=list)
    skipped: list[list[str]] = field(default_factory=list)      # что не проверено, почему, что сделать
    level: str = ""

    def skip(self, what: str, why: str, action: str) -> None:
        self.skipped.append([what, why, action])


class ProgramPrecheck(Agent):
    manifest = Manifest(
        key="program_precheck", order=1, name_ru="Предпроверка образовательных программ",
        name_kk="Білім беру бағдарламаларын алдын ала тексеру",
        tagline="Находит расхождения в программе, учебном плане и силлабусах до подачи в Реестр",
        problem="Стандарты высшего образования меняются, и программы, планы и силлабусы приводят к новой редакции. "
                "Паспорт, план и силлабусы готовят разные люди, и числа в них расходятся. "
                "Удобнее увидеть это заранее и спокойно исправить.",
        owner="Методический отдел и Академический комитет",
        trigger="Перед утверждением программы и перед подачей в Реестр",
        steps=("Находит в паспорте, плане и силлабусах одни и те же дисциплины: по коду, затем по названию",
               "Считает кредиты по программе, циклам и годам, проверяет часы и порядок пререквизитов",
               "Проверяет, что каждый результат обучения связан с дисциплинами",
               "Ищет пустые разделы, ссылки на отменённые документы и повторы тем",
               "Отдельно показывает, что не проверено и почему"),
        outputs=("Замечания с местом в файле и расчётом", "Матрица дисциплин и результатов обучения, XLSX",
                 "Протокол предпроверки, DOCX", "Поручения на исправление"),
        ai_role="Необязательный. Подсказывает, где результат обучения неясен или темы повторяются по смыслу, "
                "и приводит цитату. Кредиты, часы и разделы проверяют обычные правила.",
        human_decision="Методист отмечает каждое замечание: верно, неверно или не относится. "
                       "Документы исправляет автор, программу утверждает Академический комитет.",
        analog="Кассельский университет (Германия): открытый ИИ-помощник для разработки образовательных программ",
        analog_url="https://www.uni-kassel.de/uni/en/aktuelles-aus-der-universitaet/sitemap-detail-news/2026/11/12/"
                   "universitaet-kassel-stellt-erste-open-source-ki-tools-fuer-hochschulverwaltungen-zur-verfuegung-"
                   "exportkontrolle-und-studiengangsentwicklung.html",
        analog_result="По данным вуза, отчёт с предложениями и матрица целей обучения готовы за 90 секунд, "
                      "раньше на документ уходило несколько часов. Независимая оценка эффекта не опубликована.",
        inputs=(
            InputSpec("passport", "Паспорт программы", "Документ Word или PDF с текстом: название, уровень, кредиты, "
                      "результаты обучения РО1, РО2…, перечень дисциплин", (".docx", ".pdf")),
            InputSpec("curriculum", "Рабочий учебный план", "Одна строка — одна дисциплина в одном семестре",
                      (".xlsx", ".csv"), columns=PLAN_COLUMNS),
            InputSpec("syllabi", "Силлабусы", "Один файл — одна дисциплина. Можно загрузить сразу много",
                      (".docx", ".pdf"), required=False, multiple=True),
            InputSpec("compare", "План другой программы",
                      "Для поиска повторов, например между бакалавриатом и магистратурой",
                      (".xlsx", ".csv"), required=False, columns=PLAN_COLUMNS),
            InputSpec("acts", "Перечень отменённых документов", "Заменяет встроенный перечень acts.csv",
                      (".xlsx", ".csv"), required=False, columns=ACT_COLUMNS),
            InputSpec("words", "Словарь названий разделов", "Заменяет встроенный словарь words.csv", (".xlsx", ".csv"),
                      required=False, columns=WORD_COLUMNS)),
        params=(Param("similar", "Сходство названий и тем, %", "80", "Ниже — больше пар на проверку", "number",
                      50, 100),
                Param("top", "Сколько замечаний показать на экране", "15", "Остальные — в протоколе", "number", 1, 15),
                Param("total", "Особый объём программы, кредитов", "",
                      "Обычно пусто. Например, 300 для архитектуры или меньше 240 для сокращённой программы")),
        data="internal")

    def demo_inputs(self, folder: Path) -> dict[str, list[Path]]:
        return demo.build(folder)

    def demo_date(self) -> dt.date:
        return demo.TODAY

    def run(self, inputs, params, ctx: Context) -> Result:
        words = Words(_optional(inputs, "words"))
        acts = read_acts(_optional(inputs, "acts"))
        plan, issues = rules.drop_repeats(read_plan(inputs["curriculum"][0], words))
        passport = read_document(inputs["passport"][0], words)
        threshold = float(params["similar"])
        review = Review(plan, rules.group_courses(plan.rows, threshold), passport, outcome_texts(passport), threshold,
                        issues)
        if not review.outcomes and len(passport.sections) < 2:
            raise InputError(f"Файл «{passport.file}» не похож на паспорт программы: нет ни результатов обучения "
                             "РО1, РО2…, ни знакомых разделов. Проверьте, тот ли файл загружен.")
        check_plan(review, ctx.norms)
        check_credits(review, words, params["total"], ctx.norms)
        check_passport(review, words, acts, ctx)
        check_syllabi(review, inputs.get("syllabi", []), words, acts, ctx.norms)
        if inputs.get("compare"):
            other = read_plan(inputs["compare"][0], words)
            review.issues += rules.shared_with(plan, review.courses, other, threshold, ctx.norms.ref("duplicates"))
        else:
            review.skip("Повторы с другой программой", "второй план не загружен",
                        "Загрузите план, с которым нужно сравнить")
        review.issues = rules.collapse(review.issues)
        ask_ai(review, ctx)
        review.skip("Влияние дисциплин на результаты обучения",
                    f"коэффициент считают в Реестре по оценкам экспертов, нужно не менее "
                    f"{num(ctx.norms.number('expert_influence'))} %",
                    f"Подготовьте обоснование связей: {ctx.norms.ref('expert_influence')}")
        review.issues.sort(key=lambda i: (not i.strict, not i.urgent))
        return build_result(review, int(float(params["top"])), ctx)


# ---------- чтение ----------
def _optional(inputs: dict, key: str) -> Path:
    return inputs[key][0] if inputs.get(key) else HERE / f"{key}.csv"


def read_document(path: Path, words: Words) -> Document:
    try:
        return parse(path.name, read_blocks(path), words)
    except InputError as exc:
        raise InputError(f"{exc} Откройте исходный документ в Word, сохраните его как DOCX "
                         "и загрузите ещё раз.") from exc


def read_acts(path: Path) -> list[Act]:
    acts = []
    for row in read_table(path, ACT_COLUMNS):
        date, act_number = to_date(row["date"]), to_text(row["number"])
        if date is None or not act_number:
            raise InputError(f"Перечень «{path.name}», строка {row['_row']}: нужны номер и дата вида 31.10.2018.")
        acts.append(Act(act_number, date, to_text(row["title"]), to_text(row["cancelled_by"]), to_text(row["source"])))
    return acts


# ---------- проверки по порядку ----------
def check_plan(review: Review, norms) -> None:
    plan, courses, threshold = review.plan, review.courses, review.threshold
    review.issues += rules.check_rows(plan, courses, norms.number("hours_per_credit"), norms.ref("hours_per_credit"))
    review.issues += rules.prerequisite_issues(plan, courses, threshold, norms.ref("prerequisite"))
    review.issues += rules.similar_names(plan, courses, threshold, norms.ref("duplicates"))
    if without := [r for r in plan.rows if r.hours is None]:
        review.skip("Часы дисциплин",
                    f"не указаны или не распознаны в {plural(len(without), 'строке', 'строках', 'строках')} плана",
                    "Заполните колонку «Часы всего»")
    if not any(r.prerequisites for r in plan.rows):
        review.skip("Порядок пререквизитов", "в плане нет колонки «Пререквизиты» или она пустая", "Добавьте колонку")
    elif blind := [r for r in plan.rows if not r.semesters]:
        review.skip("Порядок пререквизитов", f"не указан или не распознан семестр: {rules.places(blind)}",
                    "Укажите номера семестров: 1, 2, 3…")
    if garbled := [r for r in plan.rows if r.garbled]:
        review.skip("Коды РО в плане",
                    f"не распознаны, или Excel превратил номера в дату либо дробь: {rules.places(garbled)}",
                    "Запишите коды с буквами: РО1, РО3")
    if plan.shared:
        review.skip("Объединённые ячейки с кредитами",
                    f"посчитаны один раз на все свои строки, как дисциплины на выбор: {rules.places(plan.shared)}",
                    "Если это разные дисциплины, снимите объединение и укажите кредиты каждой")
    if plan.subtotals:
        review.skip("Строки разделов с кредитами",
                    f"посчитаны суммой по разделу и в расчёт не вошли: {rules.places(plan.subtotals)}",
                    "Если это дисциплина, укажите её код и семестр")
    if plan.headings:
        review.skip("Строки плана без кредитов", f"посчитаны заголовками и подписями: {rules.places(plan.headings)}",
                    "Если это дисциплина, укажите кредиты")


def check_credits(review: Review, words: Words, special: str, norms) -> None:
    plan, passport = review.plan, review.passport
    names = ("уровень", "присуждаемая степень", "уровень квалификации", "образовательная программа")
    level = next(filter(None, (words.find("уровень", passport.whole(n)) for n in names)), "")
    review.level = level
    limits = rules.LIMITS.get(level, ())
    total = to_decimal(special)
    if special and (total is None or total <= 0):
        raise InputError(f"«Особый объём программы»: нужно число кредитов, а указано «{special}».")
    if total is not None:
        whole = rules.Limit("", "Вся программа")
        review.lines.append(Line(whole.title, rules.cycle_sum(plan.rows, whole), total, "объём указан при запуске"))
        if not limits or total < norms.number(limits[0].norm):
            limits = ()
            review.skip("Кредиты по циклам", "указан особый объём программы", "Сверьте циклы вручную")
        limits = limits[1:]
    elif not limits:
        review.skip("Объём программы по стандарту", "в паспорте не найден уровень",
                    f"Впишите в поле «Уровень образования» одно из значений: {', '.join(rules.LIMITS)}")
    blind = [r for r in plan.rows if not r.cycle or (r.cycle == "ООД" and not r.component)]
    if blind and any(limit.cycles for limit in limits):
        limits = tuple(limit for limit in limits if not limit.cycles)
        review.skip("Кредиты по циклам", f"цикл или компонент не распознан: {rules.listing([rules.places(blind)])}",
                    "Укажите цикл ООД, БД, ПД или ИА, а для ООД ещё и компонент")
    review.lines += [Line(x.title, rules.cycle_sum(plan.rows, x), norms.number(x.norm), norms.ref(x.norm), x.exact)
                     for x in limits]
    years = []
    if mixed := [r for r in plan.rows if len(rules.years_of(r)) != 1]:
        review.skip("Кредиты по годам обучения",
                    f"семестр не указан или строка охватывает несколько лет: {rules.places(mixed)}",
                    "Дайте каждому семестру свою строку с номером: 1, 2, 3…")
    else:
        years = rules.year_lines(plan.rows, norms.number("year_credits"), norms.ref("year_credits"))
    if not review.lines:
        fact = rules.cycle_sum(plan.rows, rules.Limit("", ""))
        review.lines.append(Line("Вся программа", fact, fact, "только сумма плана: уровень не найден"))
    review.lines += years
    review.issues += rules.credit_issues(review.lines, plan, rules.program_credits(passport), passport)


def check_passport(review: Review, words: Words, acts: list[Act], ctx: Context) -> None:
    plan, courses, passport, norms = review.plan, review.courses, review.passport, ctx.norms
    # Перечень из PDF не прочитать, об этом сказано ниже отдельной строкой.
    names = [n for n in _names(norms.text("passport_fields")) if not (passport.pdf and n == "перечень дисциплин")]
    issues = rules.missing_fields(passport, names, "паспорт", norms.ref("passport_fields"), "паспорте")
    issues += rules.approval_issue(passport, ctx.today)
    if not review.outcomes:
        review.skip("Связь дисциплин с результатами обучения", "в паспорте не прочитаны РО1, РО2…",
                    "Загрузите паспорт в DOCX" if passport.pdf else "Пронумеруйте результаты обучения: «РО1. …»")
    elif any(c.outcomes for c in courses):
        issues += rules.outcome_issues(plan, courses, review.outcomes, passport, norms.ref("outcome_link"))
    else:
        review.skip("Связь дисциплин с результатами обучения",
                    "коды РО в плане не распознаны" if any(r.garbled for r in plan.rows)
                    else "в плане нет колонки «РО» или она пустая", "Заполните колонку «РО»: РО1, РО3")
    # Пункт об ИИ есть только в стандарте высшего образования, в стандарте магистратуры его нет.
    if review.level in ("", "бакалавриат") and norms.text("ai_outcome").lower() == "да":
        issues += rules.ai_issue(review.outcomes, courses, passport.file, words, norms.ref("ai_outcome"))
    rows = listed_disciplines(passport, words)
    listed = [match_course(passport, r.place, r.code, r.name, review) for r in rows]
    review.matches += listed
    if any(m.course for m in listed):
        issues += rules.compare_lists(listed, rows, plan, courses)
    elif rows:
        review.skip("Перечень дисциплин в паспорте", "ни одна дисциплина не совпала с планом",
                    "Проверьте, что паспорт и план относятся к одной программе и составлены на одном языке")
    else:
        review.skip("Перечень дисциплин в паспорте", "в PDF таблицы теряют границы" if passport.pdf
                    else "таблица с колонкой «Дисциплина» не найдена",
                    "Загрузите паспорт в DOCX с таблицей: код, дисциплина, кредиты")
    if passport.unread:
        review.skip("Строки перечня в паспорте",
                    f"нет названия дисциплины: {rules.listing(b.place for b in passport.unread)}",
                    "Сверьте эти строки вручную")
    review.issues += rules.from_document(passport, issues) + rules.act_issues(passport, "паспорт", acts)


def check_syllabi(review: Review, paths: list[Path], words: Words, acts: list[Act], norms) -> None:
    plan, courses = review.plan, review.courses
    if not paths:
        review.skip("Силлабусы", "файлы не загружены", "Загрузите силлабусы, чтобы сверить их с планом")
        return
    for path in paths:
        try:
            doc = read_document(path, words)
        except InputError as exc:                         # один плохой файл не отменяет проверку остальных
            review.skip(f"Силлабус «{path.name}»", str(exc), "Загрузите исправленный файл")
            continue
        stated = doc.text("дисциплина")                   # названия в тексте нет — попробуем имя файла
        code, name = split_code(stated or re.sub(r"[\s_]*силлабус[\s_]*", " ", path.stem, flags=re.I).strip())
        code = doc.text("код") or code
        match = match_course(doc, doc.place("дисциплина"), code, name, review)
        review.syllabi.append((doc, match))
        review.matches.append(match)
        issues = rules.missing_fields(doc, _names(norms.text("syllabus_sections")), "силлабус",
                                      norms.ref("syllabus_sections"), f"силлабусе: «{name}»")
        if match.course and not match.doubt:
            different, unknown = rules.compare_syllabus(doc, match.course, plan, words)
            issues += different
            for what in unknown:
                review.unknown.setdefault(what, []).append(f"«{name}»")
        elif not match.doubt and not stated and not code:
            review.skip(f"Силлабус «{doc.file}» и план", "название и код дисциплины не прочитаны",
                        "Загрузите силлабус в DOCX" if doc.pdf else "Впишите строку «Дисциплина: …»")
        elif not match.doubt:
            issues.append(Issue("силлабус", False, f"Дисциплины силлабуса нет в плане: «{name}»",
                                f"код «{code or 'не указан'}», название «{name}»: совпадений в плане нет",
                                f"{doc.file}, {doc.place('дисциплина')}; {plan.file}, все строки",
                                "Проверьте код и название или уберите лишний файл."))
        review.issues += rules.from_document(doc, issues) + rules.act_issues(doc, "силлабус", acts)
    for what, names in review.unknown.items():
        review.skip(f"Силлабусы и план: {what}", f"не найдено значение для сравнения: {rules.listing(names)}",
                    "Впишите значение в силлабус и план или сверьте вручную")
    if len(review.syllabi) > 1:
        review.issues += rules.similar_topics(review.syllabi, review.threshold, norms.number("topic_overlap"),
                                              norms.ref("topic_overlap"))
    if no_topics := [m.name for d, m in review.syllabi if not topics(d)]:
        review.skip("Повторы тем", f"не найдены темы: {rules.listing(no_topics)}",
                    "Проверьте раздел «Темы» в этих силлабусах")
    covered = {id(m.course) for _, m in review.syllabi if m.course}
    if rest := [c for c in courses if id(c) not in covered]:
        review.skip("Дисциплины без силлабуса", f"загружены не все: нет {len(rest)} из {len(courses)}",
                    "Список — в файле XLSX, лист «Сопоставление»")


def match_course(doc: Document, place: str, code: str, name: str, review: Review) -> Match:
    course, doubt = rules.find_course(code, name, review.courses, review.threshold)
    if doubt == rules.OTHER_NAME and rules.is_kazakh(" ".join(b.text for b in doc.blocks)) != rules.is_kazakh(
            " ".join(c.name for c in review.courses)):
        doubt = ""                                        # казахский силлабус и русский план: сверяем по коду
    if course is None:
        without_credits = rules.group_courses(review.plan.unread, review.threshold)
        if rules.find_course(code, name, without_credits, review.threshold)[0]:
            doubt = "в плане у дисциплины не указаны кредиты"
    return Match(doc.file, place, name, course, doubt)


def ask_ai(review: Review, ctx: Context) -> None:
    """Смысловые подсказки. Модель видит только результаты обучения, темы и названия дисциплин из плана.

    Файлы заменены метками: в имени файла бывает фамилия преподавателя.
    """
    sent = {"паспорт": [Block(f"РО{n}. {b.text}", b.place) for n, b in review.outcomes.items()]}
    files, titles = {"паспорт": review.passport.file}, {"паспорт": "результаты обучения программы"}
    for n, (doc, match) in enumerate(review.syllabi, start=1):
        label = f"силлабус {n}"
        sent[label], files[label] = topics(doc), doc.file
        titles[label] = f"«{match.course.name}», {rules.outcomes_text(match.course.outcomes)}" if match.course \
            else "дисциплина не найдена в плане"
    data = json.dumps([{"document": label, "about": titles[label], "text": [b.text for b in blocks]}
                       for label, blocks in sent.items()], ensure_ascii=False, indent=1)
    names = [n for doc in (review.passport, *(d for d, _ in review.syllabi)) for n in authors(doc)]
    answer = ctx.ai.ask_json("смысловая проверка программы", SMART_TASK, data, SMART_SCHEMA, names=names)
    if answer is None:
        review.skip("Смысл формулировок и тем", "ИИ не использован", "Прочитайте результаты обучения и темы сами")
        return
    for item, block in rules.verified_remarks(answer, sent)[:SMART_LIMIT]:
        area = "паспорт" if item["document"] == "паспорт" else "силлабус"
        review.issues.append(Issue(area, False, SMART[item["kind"]], f"«{item['quote']}»",
                                   f"{files[item['document']]}, {block.place}", "Прочитайте и решите, нужна ли правка.",
                                   f"Подсказка ИИ: {item['comment']}"))


def _names(text: str) -> list[str]:
    return [name.strip() for name in text.split(",") if name.strip()]


# ---------- результат ----------
def build_result(review: Review, top: int, ctx: Context) -> Result:
    strict = [i for i in review.issues if i.strict]
    doubtful = [i for i in review.issues if not i.strict]
    pairs = [m for m in review.matches if m.doubt]
    whole = review.lines[0]
    read = f"паспорт, план и {plural(len(review.syllabi), 'силлабус', 'силлабуса', 'силлабусов')}" if review.syllabi \
        else "паспорт и план"
    found = f"Расхождений по правилу — {len(strict)}, проверить человеку — {len(doubtful)}." if review.issues \
        else "Расхождений не найдено."
    amount = f"{num(whole.fact)} из {num(whole.need)}" if whole.gap else num(whole.fact)
    summary = f"Проверены {read}. {found} Кредитов в плане: {amount}."
    tables = [Table("Кредиты по плану и правилам", ["Показатель", "В плане", "По правилу", "Итог", "Основание"],
                    [[x.title, x.fact, ("" if x.exact else "не менее ") + num(x.need), x.verdict, x.basis]
                     for x in review.lines]),
              Table("Результаты обучения", ["РО", "Формулировка", "Дисциплин", "Дисциплины"],
                    [[f"РО{n}", b.text, len(c), rules.listing((x.name for x in c), 4) or "нет"]
                     for n, b in review.outcomes.items() for c in [_forming(review, n)]])]
    if pairs:
        tables.append(Table("Неуверенные пары", ["Документ", "Название в документе", "В плане", "Почему"],
                            [[f"{m.file}, {m.place}", m.name, m.course.name if m.course else "—", m.doubt]
                             for m in pairs],
                            "Эти пары не сверялись: сначала подтвердите, что это одна дисциплина"))
    skipped = Table("Не проверено", ["Что", "Почему", "Что сделать"], review.skipped)
    notes = ["Это подсказка методисту, а не юридическое заключение. Документы агент не меняет."]
    if len(review.issues) > top:
        notes.insert(0, f"На экране {top} из {len(review.issues)} замечаний, остальные — в протоколе и таблице.")
    if pairs:
        notes.append(f"Неуверенных пар: {len(pairs)}. Они в отдельной таблице и в расчёт замечаний не вошли.")
    return Result(
        summary=summary,
        metrics=[Metric("Кредиты в плане", num(whole.fact), f"нужно {num(whole.need)}" if whole.gap else "",
                        "warn" if whole.gap else "good"),
                 Metric("Расхождения по правилу", str(len(strict)), tone="warn" if strict else "good"),
                 Metric("Проверить человеку", str(len(doubtful)), tone="neutral"),
                 Metric("Силлабусы", str(len(review.syllabi)),
                        f"дисциплин в плане: {len(review.courses)}")],
        findings=[_finding(i) for i in review.issues[:top]], charts=_charts(review), tables=[*tables, skipped],
        drafts=_drafts(review, ctx.today), notes=notes,
        files=[_protocol(ctx, review, summary, [tables[0], *tables[2:], skipped]),
               _workbook(ctx, review, [*tables, skipped])])


def _forming(review: Review, outcome: int) -> list[Course]:
    return [c for c in review.courses if outcome in c.outcomes]


def _explain(issue: Issue) -> str:
    own = issue.basis.startswith("Правило вуза")
    basis = f"{'' if own else 'Основание: '}{issue.basis}." if issue.basis else ""
    return " ".join(filter(None, (issue.detail, basis)))


def _finding(issue: Issue) -> Finding:
    severity = "low" if not issue.strict else "high" if issue.urgent else "medium"
    kind = STRICT if issue.strict else DOUBT
    return Finding(severity, issue.title, f"{kind}. {_explain(issue)}".strip(), issue.proof(ON_SCREEN), issue.source,
                   issue.action, AREAS[issue.area][1])


def _charts(review: Review) -> list[Chart]:
    charts = []
    counts = {n: len(_forming(review, n)) for n in review.outcomes}
    if any(counts.values()):
        charts.append(Chart("Сколько дисциплин формируют каждый результат обучения",
                            [Bar(f"РО{n}", c, str(c), "neutral" if c else "bad") for n, c in counts.items()],
                            float(max(counts.values()))))
    years = [x for x in review.lines if "год обучения" in x.title]
    if years:
        charts.append(Chart("Кредиты по годам обучения",
                            [Bar(x.title, float(x.fact), num(x.fact), "warn" if x.gap else "neutral") for x in years],
                            float(max(x.fact for x in years)),
                            f"Типичная нагрузка года — {num(years[0].need)} кредитов"))
    return charts


def _drafts(review: Review, today: dt.date) -> list[Draft]:
    drafts = []
    for area, (title, owner) in AREAS.items():
        group = [i for i in review.issues if i.area == area]
        if group:
            body = "\n\n".join(
                f"{n}. {i.title}\nЧто найдено: {i.proof(ON_SCREEN)}\nГде: {i.source}\nЧто сделать: {i.action}"
                for n, i in enumerate(group[:10], start=1))
            tail = f"\n\nЕщё {len(group) - 10} — в протоколе предпроверки." if len(group) > 10 else ""
            drafts.append(Draft("task", f"Проверить и исправить до подачи: {title}", body + tail, owner,
                                f"Предпроверка {today:%d.%m.%Y}, замечаний: {len(group)}"))
    return drafts


def _protocol(ctx: Context, review: Review, summary: str, extra: list[Table]) -> Path:
    def block(strict: bool) -> list:
        rows = [[n, i.title, f"{i.proof()}. {_explain(i)}".strip(), i.source, i.action, ""]
                for n, i in enumerate((x for x in review.issues if x.strict is strict), start=1)]
        columns = ["№", "Замечание", "Что найдено и почему", "Где", "Что сделать", "Решение"]
        return [Table("", columns, rows)] if rows else ["Замечаний нет."]

    program = review.passport.text("образовательная программа") or "название в паспорте не найдено"
    files = ", ".join([review.passport.file, review.plan.file, *(d.file for d, _ in review.syllabi)])
    return save_docx(ctx.out_dir / "Протокол предпроверки.docx", "Протокол предпроверки образовательной программы", [
        ("", [f"Программа: {program}", f"Дата: {ctx.today:%d.%m.%Y}", f"Файлы: {files}", summary]),
        (STRICT, block(True)), (DOUBT, block(False)),
        *((t.title, [t.note, t] if t.note else [t]) for t in extra),
        ("Решение", ["В колонке «Решение» отметьте: верно, неверно или не относится.",
                     "Методист: ____________________    Дата: ____________",
                     "Академический комитет: ____________________    Дата: ____________"]),
    ], "Подготовлено агентом «Предпроверка образовательных программ». "
       "Это рабочий документ, а не юридическое заключение.")


def _workbook(ctx: Context, review: Review, tables: list[Table]) -> Path:
    matched = {id(m.course): m.file for _, m in review.syllabi if m.course and not m.doubt}
    matrix = Table("Матрица", ["Код", "Дисциплина", *(f"РО{n}" for n in review.outcomes)],
                   [[c.code, c.name, *("+" if n in c.outcomes else "" for n in review.outcomes)]
                    for c in review.courses],
                   "«+» — дисциплина формирует результат обучения")
    issues = Table("Замечания", ["Вид", "Замечание", "Что найдено", "Правило, пояснение", "Где", "Что сделать", "Кому"],
                   [[STRICT if i.strict else DOUBT, i.title, i.proof(), _explain(i), i.source, i.action,
                     AREAS[i.area][1]] for i in review.issues])
    matching = Table("Сопоставление", ["Код", "Дисциплина", "Семестр", "Кредиты", "Строки плана", "Силлабус"],
                     [[c.code, c.name, ", ".join(map(str, c.semesters)), c.credits, c.place, matched.get(id(c), "нет")]
                      for c in review.courses])
    return save_xlsx(ctx.out_dir / "Матрица дисциплин и результатов обучения.xlsx", [matrix, issues, matching, *tables],
                     review.passport.text("образовательная программа") or "Предпроверка программы")


AGENT = ProgramPrecheck()
