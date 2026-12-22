"""Ответы по правилам вуза: вопрос студента → пункт положения, дословная цитата и черновик ответа."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from kuam_core.contract import (SEVERITIES, Agent, Bar, Chart, Column, Context, Finding, InputError, InputSpec, Manifest,
                                Metric, Param, Result)
from kuam_core.docs import read_blocks
from kuam_core.privacy import hide
from kuam_core.runner import upload_name
from kuam_core.tables import ROW, plural, read_table, to_date, to_text

from . import demo, report
from .clauses import approved, split
from .report import LABEL, Document, Picture, percent, short
from .rules import CHECK, CONFLICT, FOUND, NONE, OUTCOMES, Group, Index, Limits, answer, group, spread
from .words import Dictionary, is_kazakh

QUESTIONS = (
    Column("question", "Вопрос", ("вопрос студента", "вопросы", "текст вопроса", "содержание вопроса", "обращение",
                                  "текст обращения", "содержание", "сообщение", "сұрақ", "сұрақтар", "сұрақ мәтіні",
                                  "сауал", "өтініш мәтіні")),
    Column("language", "Язык", ("язык вопроса", "тіл", "тілі", "сұрақ тілі"), required=False),
    Column("date", "Дата", ("дата вопроса", "дата обращения", "получен", "күні", "сұрақ күні", "түскен күні"),
           required=False),
)
WORDS = (Column("concept", "Понятие", ("термин", "как в документах", "ұғым", "термин құжатта")),
         Column("variants", "Варианты", ("варианты написания", "синонимы", "как пишут студенты", "нұсқалары",
                                         "синонимдер")))
MAX_FINDINGS, MAX_GROUPS, MAX_MISSING, MAX_CONFLICTS = 16, 6, 6, 6
_GREETING = re.compile(r"^(?:(?:здравствуйте|добр\w+ (?:день|утро|вечер)|привет|сәлеметсіз(?: бе)?|сәлем|қайырлы күн)\W+"
                       r"|(?:подскажите|скажите|уточните)(?:,? пожалуйста)?\W+"
                       r"|(?:меня зовут|менің атым)(?:[ -]\[ФИО\]){1,3}\W+|(?:\d{1,3}[.)]|[-–—•*])\s+)+", re.I)
_TOTAL = re.compile(r"(?:итого|всего|барлығы|жиыны)(?:\s+\w+){0,2}\W*\d*\W*", re.I)          # итоговая строка внизу таблицы
_CAPITAL = re.compile(r"\b[А-ЯЁӘҒҚҢӨҰҮҺІ]\w{3,}")
_KEPT = "\u02bc"                                                # знак перед словом из словаря: закрывать его не нужно
NO_QUESTIONS = "В файле «{}» нет ни одного вопроса. Запишите их в колонку «Вопрос»."
TONES = {FOUND: "good", CONFLICT: "warn", CHECK: "neutral", NONE: "warn"}


class RulesAnswers(Agent):
    manifest = Manifest(
        key="rules_answers", order=10, name_ru="Ответы по правилам вуза", name_kk="ЖОО қағидалары бойынша жауаптар",
        tagline="Находит ответ в положениях вуза, показывает цитату и готовит черновик",
        problem="Ответ на вопрос студента часто уже есть в положении, но его нужно найти среди нескольких документов. "
                "Когда рядом с ответом стоит точная цитата, сотрудники отвечают одинаково, а список вопросов без "
                "ответа показывает, что стоит дописать в правилах.",
        owner="Офис регистратора и центр обслуживания студентов",
        trigger="По новым вопросам, а также после изменения правил",
        steps=("Делит положения на пункты и запоминает документ, номер и место каждого",
               "Приводит слова вопроса и документа к одному виду: «академка», «академ отпуск» и «академиялық демалыс» — "
               "одно и то же",
               "Ищет пункт, в котором есть все важные слова вопроса, и показывает его дословно",
               "Если хотя бы одного важного слова в пункте нет, не отвечает, а показывает до двух вариантов для выбора",
               "Сравнивает документы: разные сроки или суммы по одному вопросу показывает рядом",
               "Собирает похожие вопросы и отдельно те, на которые ответ в документах не нашёлся"),
        outputs=("Журнал ответов с цитатами, XLSX", "Черновики ответов на русском и казахском, DOCX",
                 "Вопросы к правилам: на что ответ не нашёлся и где документы расходятся, DOCX"),
        ai_role="Не используется. Агент ищет по словам и по словарю замен, ничего не сочиняет и не пересказывает: "
                "в ответе только цитата из документа.",
        human_decision="Сотрудник читает цитату, правит и отправляет ответ. Какой из двух документов верный и что "
                       "дописать в правилах, решает подразделение, которое ведёт документ.",
        analog="Университет Короля Хуана Карлоса (Испания): черновики ответов на письма по документам вуза",
        analog_url="https://www.mdpi.com/2078-2489/17/6/587",
        analog_result="Из 32 ответов на настоящие письма верными признаны 29, частично верными 3. Писем за "
                      "сентябрь–декабрь стало на 21,4 % меньше, но автор пишет о связи, а не о причине. Там работает "
                      "языковая модель, у нас поиск по словам.",
        inputs=(
            InputSpec("documents", "Положения и правила", "Действующие документы вуза, можно сразу несколько. PDF — "
                      "с текстом, не скан", (".docx", ".pdf", ".txt"), multiple=True),
            InputSpec("questions", "Вопросы студентов", "Таблица с колонкой «Вопрос», по желанию «Язык» и «Дата». "
                      "Или TXT, один вопрос на строку", (".xlsx", ".csv", ".txt"), columns=QUESTIONS),
            InputSpec("synonyms", "Свои слова для словаря", "«Понятие» — как в документах, «Варианты» — как пишут "
                      "студенты, через знак |. Дополняет встроенный словарь", (".xlsx", ".csv"), required=False,
                      columns=WORDS),
        ),
        params=(Param("sign", "Подпись в ответе", "Офис регистратора"),
                Param("sign_kk", "Подпись в ответе на казахском", "Регистратор офисі")),
        data="internal",
    )

    def demo_inputs(self, folder: Path) -> dict[str, list[Path]]:
        return demo.files(folder)

    def demo_date(self) -> dt.date:
        return demo.TODAY

    def run(self, inputs, params, ctx: Context) -> Result:
        picture = _picture(inputs, params, ctx)
        files = [report.journal(ctx.out_dir / "Журнал ответов.xlsx", picture),
                 report.letters(ctx.out_dir / "Черновики ответов.docx", picture),
                 report.gaps(ctx.out_dir / "Вопросы к правилам.docx", picture)]
        tables = (report.answer_table(picture), report.gap_table(picture), report.conflict_table(picture),
                  report.document_table(picture))
        return Result(summary=_summary(picture), metrics=_metrics(picture), findings=_findings(picture)[:MAX_FINDINGS],
                      charts=_charts(picture), tables=[t for t in tables if t.rows], dialogs=report.dialogs(picture),
                      drafts=report.drafts(picture), files=files, notes=_notes(picture))


def _picture(inputs, params, ctx: Context) -> Picture:
    documents, clauses, broken = [], [], []
    for path in inputs["documents"]:
        try:
            blocks = read_blocks(path)
        except InputError as exc:                         # один скан не должен закрывать остальные документы
            broken.append((path.name, str(exc)))
            continue
        found = split(path.name, blocks)
        documents.append(Document(path.name, approved(blocks), len(found)))
        clauses += found
    if not clauses:
        raise InputError(" ".join(text for _, text in broken) or "В документах нет пунктов с текстом.")
    index = Index(clauses, _dictionary(inputs.get("synonyms") or ()))
    limits = Limits(*(float(ctx.norms.number(f"share.{key}")) / 100 for key in ("found", "check", "gap")))
    path = inputs["questions"][0]
    source = upload_name(path.name)                          # «Вопросы Образцовой.xlsx»: имя файла видно во всех отчётах
    questions, empty, undated = _questions(path, source, index.book)
    answers = []
    for text, row, day, kazakh in questions:
        item = answer(LABEL.sub(" ", text), row, index, limits)
        if not item.terms:                               # «Спасибо!», «Сколько дней?»: о чём вопрос, не сказано
            empty.append(row)
            continue
        item.question, item.day, item.kazakh = text, day, kazakh
        answers.append(item)
    if not answers:
        raise InputError(NO_QUESTIONS.format(source))
    spread(answers)
    return Picture(source, documents, answers, group(answers), index, limits, int(ctx.norms.number("repeat.min")),
                   ctx.today, params["sign"], params["sign_kk"], broken, sorted(empty), undated)


def _dictionary(own: list[Path]) -> Dictionary:
    rows = [r for path in (Path(__file__).with_name("words.csv"), *own) for r in read_table(path, WORDS)]
    pairs = [(to_text(r["concept"]), to_text(r["variants"])) for r in rows]
    return Dictionary.build([(concept, variants or concept) for concept, variants in pairs if concept])


def _clean(text: str, book: Dictionary) -> str:
    """Вопрос без приветствия, а вместо ФИО, ИИН и телефонов метки: журнал увидят несколько сотрудников.

    Слова из словаря не закрываем: «АКАДЕМИЧЕСКИЙ ОТПУСК» похож на фамилию с именем, но без него ответ будет о другом.
    """
    text = _GREETING.sub("", " ".join(text.split()))            # «Здравствуйте! Kim Olga, …»: имя ищем в начале строки
    text = _CAPITAL.sub(lambda m: _KEPT + m[0] if book.knows(m[0]) else m[0], text)
    text = _GREETING.sub("", hide(text, lone=True, pairs=not text.isupper()).replace(_KEPT, ""))                        # «Меня зовут [ФИО]. …»
    return text[:1].upper() + text[1:]


def _questions(path: Path, source: str, book: Dictionary) -> tuple[list[tuple], list[int], list[int]]:
    """Вопросы с номером строки, датой и языком; строки без вопроса; строки с непонятной датой."""
    if path.suffix.lower() == ".txt":
        rows = [{"question": b.text, "language": None, "date": None, ROW: int(b.place.split()[-1])}
                for b in read_blocks(path)]
    else:
        rows = read_table(path, QUESTIONS)
    result, empty, undated = [], [], []
    for r in rows:
        text = _clean(to_text(r["question"]), book)
        if _TOTAL.fullmatch(text) and "?" not in text:
            continue
        if not any(c.isalpha() for c in text):
            empty.append(r[ROW])
            continue
        day = to_date(r["date"])
        if r["date"] not in (None, "") and day is None:
            undated.append(r[ROW])
        named = to_text(r["language"]).lower()[:3]
        result.append((text, r[ROW], day, named in ("каз", "қаз", "kk", "kaz", "kz") or (not named and is_kazakh(text))))
    if not result:
        raise InputError(NO_QUESTIONS.format(source))
    return result, empty, undated


# ---------- экран ----------
def _summary(p: Picture) -> str:
    n = p.count
    total = len(p.answers)
    done = "Разобран" if total % 10 == 1 and total % 100 != 11 else "Разобрано"
    text = (f"{done} {plural(total, 'вопрос', 'вопроса', 'вопросов')}: "
            + (f"на {n[FOUND]} найден ответ с цитатой" if n[FOUND] else "готовых ответов нет")
            + (f", {n[CHECK]} нужно проверить" if n[CHECK] else "")
            + (f", на {n[NONE]} ответ в документах не нашёлся" if n[NONE] else "") + ".")
    if pairs := len(p.conflicts):
        text += (f" Ещё по {plural(n[CONFLICT], 'вопросу', 'вопросам', 'вопросам')} документы расходятся: сверить нужно "
                 f"{plural(pairs, 'пару', 'пары', 'пар')} пунктов.")
    if p.broken:
        text += f" Не прочитано документов: {len(p.broken)}, поэтому ответов может быть больше."
    return text


def _metrics(p: Picture) -> list[Metric]:
    n = p.count
    return [Metric("Ответ найден", str(n[FOUND]), f"из {plural(len(p.answers), 'вопроса', 'вопросов', 'вопросов')}, "
                   "черновики готовы", "good" if n[FOUND] else "neutral"),
            Metric("Похоже, проверьте", str(n[CHECK]), "в журнале до двух вариантов"),
            Metric("Документы расходятся", str(n[CONFLICT]), f"вопросов; пар пунктов — {len(p.conflicts)}",
                   "warn" if n[CONFLICT] else "good"),
            Metric("Ответ не найден", str(n[NONE]), f"вопросов; разных тем — {len(p.missing)}",
                   "warn" if n[NONE] else "good")]


def _charts(p: Picture) -> list[Chart]:
    total = len(p.answers)
    result = [Chart("Чем закончился поиск", [Bar(o.capitalize(), p.count[o], f"{p.count[o]} из {total}", TONES[o])
                                             for o in OUTCOMES], total)]
    if often := [g for g in p.groups if g.size > 1][:MAX_GROUPS]:
        bars = [Bar(short(g.first.question, 60), g.size, f"{g.size}, {g.first.outcome}", TONES[g.first.outcome])
                for g in often]
        result.append(Chart("О чём спрашивают чаще", bars, often[0].size,
                            "Похожие вопросы собраны вместе, в том числе на разных языках"))
    return result


def _findings(p: Picture) -> list[Finding]:
    result = [Finding("high", f"Документ «{name}» не прочитан", "Ответов из него нет, поэтому итог «ответ не найден» "
                      "может оказаться неверным.", text, f"«{name}»", "Загрузить этот документ заново.", report.OWNER)
              for name, text in p.broken]
    result += [_conflict(p, pair, items) for pair, items in p.conflicts[:MAX_CONFLICTS]]
    result += [_missing(p, g) for g in p.missing[:MAX_MISSING]]
    if doubts := [a for a in p.answers if a.outcome == CHECK]:
        listed = "; ".join(f"строка {a.row} — {a.reason}" for a in doubts[:6])
        result.append(Finding("low", f"Проверить человеку: {plural(len(doubts), 'вопрос', 'вопроса', 'вопросов')}",
                              "Пункт похож, но для готового ответа чего-то не хватает. В журнале стоят варианты с цитатами.",
                              listed + ("; остальные в журнале" if doubts[6:] else ""), p.rows(doubts),
                              "Выбрать верный пункт или ответить самостоятельно.", report.OWNER))
    if p.empty:
        result.append(Finding("low", f"Строки без вопроса: {len(p.empty)}", "Текста нет или непонятно, о чём спрашивают. Эти "
                              "строки агент не разбирал.", f"{'строка' if len(p.empty) == 1 else 'строки'} {', '.join(map(str, p.empty[:20]))}"
                              + (" и другие" if p.empty[20:] else ""), f"«{p.source}»",
                              "Дописать вопрос или удалить строку.", report.OWNER))
    result += [Finding("info", f"Часто спрашивают: «{short(g.first.question, 80)}»", "Ответ в документе есть, но студенты "
                       "спрашивают о нём снова.",
                       f"{plural(g.size, 'похожий вопрос', 'похожих вопроса', 'похожих вопросов')}, "
                       f"ответ — {g.first.best.clause.ref}", p.rows(g.answers),
                       "Вынести этот ответ на сайт, в чат-бот или в памятку.", report.OWNER)
               for g in p.groups if g.first.outcome == FOUND and g.size >= p.repeat]
    return sorted(result, key=lambda f: SEVERITIES.index(f.severity))


def _conflict(p: Picture, pair, items) -> Finding:
    a, b, left, right = pair
    newer = p.newer(a.clause.document, b.clause.document)
    one, two = (h.clause.place if a.clause.place != b.clause.place else h.clause.ref for h in (a, b))
    return Finding("high", f"{report.theme(a, items[0])}: в двух документах сказано разное",
                   f"Об этом спросили {plural(len(items), 'раз', 'раза', 'раз')}. Пока не решено, какой пункт верный, "
                   f"черновик ответа агент не готовит. {newer}".strip(),
                   f"{one}: {left}; {two}: {right}",
                   f"{a.clause.ref}; {b.clause.ref}; вопросы: {p.rows(items)}",
                   "Решить, какой пункт действует, и поправить второй документ.", report.RULES_OWNER)


def _missing(p: Picture, g: Group) -> Finding:
    first = g.first
    near = (f"ближайший пункт — {first.best.clause.ref}, совпадение {percent(first.best.share)} при пороге "
            f"{percent(p.limits.check)}" if first.best else "похожих пунктов нет")
    words = p.unknown(first)
    return Finding("medium" if g.size > 1 else "low", f"Ответ не найден: «{short(first.question, 80)}»",
                   f"Спросили {plural(g.size, 'раз', 'раза', 'раз')}.",
                   near + (f"; в документах не встречается: {', '.join(words)}" if words else ""), p.rows(g.answers),
                   "Ответить самостоятельно. Если такого правила действительно нет, решить, нужно ли его дописать.", report.RULES_OWNER)


def _notes(p: Picture) -> list[str]:
    notes = ["Агент ищет только в загруженных документах. Действует ли документ, проверяет сотрудник.",
             "На личные вопросы («какой у меня долг») ответа в правилах нет: их смотрят в системе вуза."]
    if (rest := len(p.conflicts) - MAX_CONFLICTS) > 0:
        notes.append(f"Среди замечаний показаны {MAX_CONFLICTS} расхождений, о которых спрашивают чаще. Ещё {rest} — в таблице "
                     "«Где документы расходятся».")
    if (rest := len(p.missing) - MAX_MISSING) > 0:
        notes.append(f"Среди замечаний показаны {MAX_MISSING} самых частых тем без ответа. Ещё {rest} — в журнале и в файле "
                     "«Вопросы к правилам».")
    if p.undated:
        notes.append(f"Дата не распознана, на ответ это не влияет: "
                     f"{'строка' if len(p.undated) == 1 else 'строки'} {', '.join(map(str, p.undated[:20]))}"
                     + (" и другие." if p.undated[20:] else "."))
    if silent := [d.name for d in p.documents if not d.day]:
        notes.append(f"Не найдена дата утверждения: {', '.join(silent)}.")
    return notes


AGENT = RulesAnswers()
