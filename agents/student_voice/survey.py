"""Чтение файлов: анкета с любыми заголовками, словари, фамилии и таблица мер."""

from __future__ import annotations

import datetime as dt
import re
import statistics
import textwrap
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from kuam_core.contract import Column, InputError
from kuam_core.tables import norm, read_rows, read_table, to_date, to_text

from . import rules
from .rules import Clean, Guard, Theme

HERE = Path(__file__).resolve().parent
SCALE, OPEN, CUT, TIME, PERSONAL, SKIP = ("шкала 1–5", "открытый ответ", "разрез", "время", "имя или контакт",
                                          "не используется")
KINDS = {"шкала": SCALE, "шкала 1 5": SCALE, "открытый": OPEN, "открытый ответ": OPEN, "открытый вопрос": OPEN,
         "разрез": CUT, "не использовать": SKIP, "не используется": SKIP}

THEME_COLUMNS = (Column("name", "Тема"), Column("name_kk", "Тема на казахском", ("тақырып",)),
                 Column("ru", "Слова на русском"), Column("kk", "Слова на казахском"),
                 Column("unit", "Подразделение", ("ответственное подразделение",), required=False))
SIGNAL_COLUMNS = (Column("name", "Признак"), Column("ru", "Слова на русском"), Column("kk", "Слова на казахском"))
MARK_COLUMNS = (Column("header", "Заголовок колонки", ("заголовок", "колонка", "вопрос")),
                Column("kind", "Вид", ("тип", "вид вопроса")),
                Column("title", "Короткое название", ("название",), required=False))
NAME_COLUMNS = (Column("name", "Фамилия", ("фио", "имя", "фамилия имя отчество")),
                Column("variants", "Варианты", ("варианты написания",), required=False))
ACTION_COLUMNS = (
    Column("theme", "Тема"), Column("text", "Что решено", ("решение", "мера", "что сделано")),
    Column("text_kk", "Что решено на казахском", ("мера на казахском", "решение на казахском"), required=False),
    Column("unit", "Ответственное подразделение", ("подразделение", "ответственный"), required=False),
    Column("due", "Срок", ("срок исполнения",), required=False), Column("status", "Статус", required=False),
    Column("publish", "Можно публиковать", ("публиковать", "публикация"), required=False))

_TIME = re.compile(r"\b(?:отметка времени|timestamp|уақыт белгісі|время начала|время выполнения|start time|"
                   r"completion time|(?:дата|время) (?:заполнения|прохождения|отправки|ответа))\b"
                   r"|^(?:дата|время|дата и время|күні|уақыты)$")
_NUMBER = re.compile(r"№|n|id|ид|(?:№ )?п п|номер|рет саны")
_PERSONAL = re.compile(r"\b(?:username|фио|фамилия|имя|отчество|e ?mail|почта|почты|пошта|телефон[аы]?|иин|жсн|логин|"
                       r"(?:эл|электрон\w+) адрес|контактн\w+ данн\w+|дата рождения|туған күн\w*|"
                       r"аты жөн\w*|атыңыз|есімі\w*|тегі|тегіңіз|id студента|зачетк\w*)\b")
_STAFF = re.compile(r"(?:\w+ ){0,3}(?:преподавател|куратор|эдвайзер|тьютор|лектор|руководител|оқытушы|мұғалім)\w*")
_CUT = re.compile(r"\b(?:факультет\w*|институт\w*|курс(?:а|е|та|ты|тың|ыңыз)?|язык\w* обучения|форма обучения|"
                  r"год\w* обучения|уровень обра\w+|высшая школа|оқу тілі|оқу нысаны|оқу жылы)\b")
_WHERE = re.compile(r"\b(?:қай|қандай|нешінші|как\w+) (?:факультет|курс|институт|язык)\w*")
_RATING = re.compile(r"\b(?:оцен\w+|насколько|согласн\w+|удовлетвор\w+|доволь\w+|бағала\w+|қанағат\w+|келісесіз\w*)\b")
_FREE = re.compile(r"\b(?:улучш\w+|предлож\w+|пожелан\w+|комментари\w+|напишите|опишите|расскажите|ұсыныс\w*|"
                   r"пікір\w*|тілек\w*|жазыңыз|жақсарт\w*)\b")
_OPEN = re.compile(_FREE.pattern + r"|\b(?:что|чего|не|нені|қандай)\b")
_SCORE = re.compile(r"([1-5])(?:[.,]0)?(?:\s*балл\w*|\s*\(.*\)|\s*[-–—.)]\s*[^\s\d].*)?")
_SLASHES = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})\b")
_NO_NAME = re.compile(r"(?:аноним|студент|секрет)\w*|нет|жок")
_TOTAL = re.compile(r"(?:итого\w*|всего|средн(?:ее|яя|ий балл)|барлығы|жиыны|орташа)(?: (?:по|ответ|анкет).*)?\W*")
_SERVICE = re.compile(r"(?:итого|всего|средн|барлығы|жиыны|орташа|проверил|составил|исполнитель|ответственный|"
                      r"примечание)")
UNKNOWN = "вид не распознан, укажите его в файле разметки"
ABOUT_PERSON = "вопрос о конкретном сотруднике: оценок по людям агент не считает"
MAX_GROUPS = 50


@dataclass(frozen=True)
class Question:
    index: int
    key: str                    # по нему вопрос ищется в прошлой анкете
    title: str                  # короткое название для отчёта, уже без имён
    kind: str
    why: str


@dataclass(frozen=True)
class Part:
    """Один открытый ответ без имён и контактов."""
    row: int
    question: str
    clean: Clean
    themes: frozenset[str]
    language: str
    signals: tuple[str, ...]

    @property
    def quotable(self) -> bool:
        """Можно показать в отчёте и передать ИИ."""
        return not (self.clean.reasons or self.clean.unsure or self.signals)


@dataclass
class Form:
    row: int
    month: str
    groups: dict[str, str] = field(default_factory=dict)
    scores: dict[str, int] = field(default_factory=dict)
    parts: list[Part] = field(default_factory=list)


@dataclass
class Survey:
    name: str
    questions: list[Question]
    forms: list[Form]
    problems: list[list]        # [строка, колонка, что не так]: ничего не пропускаем молча
    guard: Guard

    def of(self, kind: str) -> list[Question]:
        return [q for q in self.questions if q.kind == kind]

    def parts(self) -> list[Part]:
        return [p for f in self.forms for p in f.parts]

    def title(self, key: str) -> str:
        return next(q.title for q in self.questions if q.key == key)

    def period(self, names: tuple[str, ...]) -> str:
        """«октябрь 2026 – ноябрь 2026»: names — названия месяцев на нужном языке."""
        months = sorted({f.month for f in self.forms if f.month}, key=lambda m: (m[3:], m[:2]))
        return " – ".join(dict.fromkeys(f"{names[int(m[:2]) - 1]} {m[3:]}" for m in (months[:1] + months[-1:])))


def read_themes(path: Path | None) -> list[Theme]:
    rows = read_table(path or HERE / "themes.csv", THEME_COLUMNS)
    themes = [Theme(to_text(r["name"]), to_text(r["name_kk"]) or to_text(r["name"]),
                    rules.compile_words(f"{to_text(r['ru'])}, {to_text(r['kk'])}"), to_text(r["unit"])) for r in rows]
    names = [norm(t.name) for t in themes]
    if "" in names or len(set(names)) < len(names):
        raise InputError(f"Словарь тем «{path.name if path else 'themes.csv'}»: у каждой темы должно быть "
                         "своё название без повторов.")
    return themes


def read_guard(path: Path | None, themes: list[Theme], names: list[str]) -> Guard:
    source = path or HERE / "signals.csv"
    rows = {norm(r["name"]): (to_text(r["ru"]), to_text(r["kk"])) for r in read_table(source, SIGNAL_COLUMNS)}
    needed = ("угроза безопасности", "не угроза", "жалоба", "сотрудник", "имя", "не имя")
    if missing := [n for n in needed if not any(rows.get(n, ()))]:
        raise InputError(f"Файл «{source.name}»: нет слов для признака «{missing[0]}». Верните строку из образца.")
    threat, harmless, complaint, staff, given, ordinary = (rules.compile_words(", ".join(rows[n])) for n in needed)
    address = rules.compile_words(rows["сотрудник"][1])
    return Guard(threat, harmless, complaint, staff, address, given,
                 (ordinary, staff, *(t.words for t in themes))).with_names(names)


def read_names(path: Path | None) -> list[str]:
    if not path:
        return []
    return [n for r in read_table(path, NAME_COLUMNS)
            for n in (to_text(r["name"]), *to_text(r["variants"]).split(",")) if n.strip()]


def read_marks(path: Path | None) -> dict[str, tuple[str, str]]:
    marks = {}
    for r in read_table(path, MARK_COLUMNS) if path else []:
        kind = KINDS.get(norm(r["kind"]))
        if kind is None:
            raise InputError(f"Файл «{path.name}», строка {r['_row']}: вид «{to_text(r['kind'])}» — нужно "
                             "«шкала», «открытый», «разрез» или «не использовать».")
        marks[norm(r["header"])] = (kind, to_text(r["title"]))
    return marks


def file_label(path: Path, guard: Guard) -> str:
    """Имя файла для отчёта: «Анкета Выдумкина.csv» тоже называет человека."""
    return rules.clean(path.stem, guard, title=True).text + path.suffix


def read_survey(path: Path, marks: dict, themes: list[Theme], guard: Guard) -> Survey:
    raw = read_rows(path)
    header, start = _header(raw)
    titles, width = [[norm(c) for c in cells] for _, cells in raw[:start]], len(header)
    body, problems = [], []
    for number, cells in raw[start:]:
        if [norm(c) for c in cells] in titles:
            problems.append([number, "—", "повтор строки заголовков, в подсчёт не вошёл"])
            continue
        if any(to_text(c) for c in cells[width:]):
            problems.append([number, "—", "значений больше, чем заголовков: ответ мог разбиться на части, "
                                          "лишнее не прочитано"])
        cells = [c if isinstance(c, dt.date) else to_text(c) for c in [*cells, *[None] * width][:width]]
        if any(c != "" for c in cells):
            body.append((number, cells))
    clock = next((i for i, name in enumerate(header) if _TIME.search(norm(name)) and any(c[i] != "" for _, c in body)),
                 None)
    months = dict(zip((n for n, _ in body), _months([c[clock] for _, c in body]))) if clock is not None else {}
    body = _forms_only(body, months, problems)
    columns = [[c[i] for _, c in body if c[i] != ""] for i in range(width)]
    found = [_classify(name, values, guard) for name, values in zip(header, columns)]
    guard = guard.with_names(_own_names([c for c, (kind, _) in zip(columns, found) if kind == PERSONAL]))
    questions = _questions(header, found, marks, guard)
    if not any(q.kind in (SCALE, OPEN) for q in questions):
        raise InputError(f"В файле «{path.name}» не найдены ни оценки от 1 до 5, ни открытые ответы. Проверьте, что "
                         "это выгрузка анкеты с заголовками, или укажите вид колонок в файле разметки.")
    if wide := [q.title for q in questions if q.kind == CUT and len(set(columns[q.index])) > MAX_GROUPS]:
        raise InputError(f"В файле «{path.name}» в колонке «{wide[0]}» больше {MAX_GROUPS} разных значений. "
                         "Это не разрез: исправьте вид колонки в файле разметки.")
    guard = guard.with_texts([to_text(v) for q in questions if q.kind == OPEN for v in columns[q.index]])
    survey = Survey(file_label(path, guard), questions, [], problems, guard)
    if undated := [n for n, _ in body if clock is not None and not months[n]]:
        problems.append([undated[0], header[clock], f"время не распознано, таких строк: {len(undated)}. "
                                                    "Период в отчёте неполный или не указан"])
    for q in survey.of(CUT):
        if (empty := len(body) - len(columns[q.index])) * 4 >= len(body):
            problems.append(["—", q.title, f"пусто в {empty} строках из {len(body)}. Если ячейки объединены, "
                                           "разъедините их и заполните каждую строку"])
    seen: dict[tuple, int] = {}
    for number, cells in body:
        same = seen.setdefault(tuple(cells), number)
        if same != number and clock is not None and _to_minute(cells[clock]):
            problems.append([number, "—", f"полный повтор строки {same}, посчитана один раз"])
        else:
            survey.forms.append(_form(number, months.get(number, ""), cells, survey, themes))
    _same_spelling(survey)
    return survey


def _header(raw: list) -> tuple[list[str], int]:
    """Заголовки и место первой строки данных. Шапка бывает не первой и бывает в две строки."""
    filled = [sum(c not in (None, "") for c in cells) for _, cells in raw[:20]]
    start = next(i for i, n in enumerate(filled) if n * 5 >= max(filled) * 3)
    for top in (start - 1, start):
        if 0 <= top < len(raw) - 1 and (names := _two_rows(raw[top][1], raw[top + 1][1])):
            return names, top + 2
    return [to_text(c) for c in raw[start][1]], start + 1


def _two_rows(upper: list, lower: list) -> list[str] | None:
    """«Оцените» в объединённой ячейке, под ней темы: получается «Оцените [Питание]», как в Google Forms."""
    width = max(len(upper), len(lower))
    upper, lower = ([to_text(c) for c in [*row, *[None] * width][:width]] for row in (upper, lower))
    names, group = [], ""
    for i, (above, below) in enumerate(zip(upper, lower)):
        group = above or group
        merged = not above or (i + 1 < width and not upper[i + 1])
        if below and (not merged or not group or not re.search(r"[^\W\d_]", below)):
            return None                         # это строка данных, а не вторая строка шапки
        names.append(f"{group} [{below}]" if below else above)
    pairs = list(zip(upper, lower))
    return names if any(a and not b for a, b in pairs) and any(b and not a for a, b in pairs) else None


def _forms_only(body: list, months: dict[int, str], problems: list) -> list:
    """Убрать итоги, подписи и другие почти пустые строки, которые не похожи на анкету. Каждая попадёт в отчёт."""
    typical, forms = statistics.median([sum(c != "" for c in cells) for _, cells in body] or [0]), []
    for number, cells in body:
        values = [to_text(c).lower() for c in cells if c != ""]
        sparse = len(values) * 2 <= typical
        if _TOTAL.fullmatch(values[0]) or (sparse and _SERVICE.match(values[0])):
            problems.append([number, "—", "строка с итогом или подписью, в подсчёт не вошла"])
        elif sparse and months and not months[number]:
            problems.append([number, "—", "почти пустая строка без отметки времени, в подсчёт не вошла"])
        else:
            forms.append((number, cells))
    return forms


def _classify(header: str, values: list, guard: Guard) -> tuple[str, str]:
    """Вид колонки по заголовку и содержимому. Имена и контакты проверяются первыми."""
    name, texts = norm(header), [to_text(v) for v in values]
    if _TIME.search(name):
        return TIME, "по заголовку"
    if _NUMBER.fullmatch(name):
        return SKIP, "номер строки"
    rating = bool(_RATING.search(name))         # «Оцените…» и «Что…» — вопрос, а не данные студента
    asked = rating or (_OPEN.search(name) and not _WHERE.search(name))
    scored = sum(bool(_SCORE.fullmatch(t)) for t in texts) * 10 >= max(len(texts), 1) * 8
    if (_PERSONAL.search(name) and not (rating and scored)) or (_STAFF.fullmatch(name) and not asked and not scored):
        return PERSONAL, "по заголовку"
    if not texts:
        return SKIP, "колонка пустая"
    different = set(texts)
    if not scored and sum(rules.clean(t, guard, title=True).named for t in different) * 2 > len(different):
        return PERSONAL, "по содержимому"
    length = sum(map(len, texts)) / len(texts)
    if _CUT.search(name) and not asked and len(different) <= min(MAX_GROUPS, max(5, len(texts) // 3)) and length <= 60:
        return CUT, "по заголовку"
    if scored:
        return SCALE, "значения от 1 до 5"
    if not _FREE.search(name) and len(different) <= 10 and len(texts) >= (2 * len(different) if rating else 40):
        return SKIP, f"готовые варианты ответа, {UNKNOWN}"
    if re.search(r"[^\W\d_]", "".join(texts)) and (_OPEN.search(name) or (length >= 20
                                                                       and len(different) * 2 > len(texts))):
        return OPEN, "свободный текст"
    return SKIP, UNKNOWN


def _questions(header: list[str], found: list, marks: dict, guard: Guard) -> list[Question]:
    questions, seen = [], Counter()
    for i, (name, (kind, why)) in enumerate(zip(header, found)):
        if not name and why == "колонка пустая":
            continue
        safe, title = rules.clean(name, guard, title=True), ""
        if norm(name) in marks and kind != PERSONAL:
            (kind, title), why = marks[norm(name)], "по файлу разметки"
        if kind != PERSONAL and (safe.named or kind == SCALE and guard.staff.search(rules.fold(name))):
            kind, why = PERSONAL, ABOUT_PERSON
        seen[norm(name)] += 1
        grid = re.search(r"\[([^\]]+)\]\s*$", name) if safe.text == name else None    # «Оцените [Расписание]»
        title = rules.clean(title, guard, title=True).text or (grid.group(1) if grid else safe.text)
        title = title.replace(f"[{rules.HIDDEN}]", rules.HIDDEN)
        title = textwrap.shorten(title, 70, placeholder="…")
        if any(q.title == title for q in questions):
            title = f"{title} ({i + 1})"
        questions.append(Question(i, f"{norm(name)} {seen[norm(name)]}", title or f"Колонка {i + 1}", kind, why))
    return questions


def _own_names(columns: list[list]) -> list[str]:
    """Имена из самой анкеты: студенты упоминают и друг друга. «Аноним» или «студент» — не имя."""
    values = {to_text(v) for column in columns for v in column}
    return [v for v in values if "@" not in v and not _NO_NAME.fullmatch(rules.fold(v))
            and all(w[0].isupper() for w in rules.WORD.findall(v))]


def _form(number: int, month: str, cells: list, survey: Survey, themes: list[Theme]) -> Form:
    form = Form(number, month)
    for q in survey.questions:
        text = to_text(cells[q.index])
        if q.kind == CUT:
            form.groups[q.title] = rules.clean(text, survey.guard, title=True).text or "не указано"
        elif q.kind == SCALE and text:
            if score := _SCORE.fullmatch(text):
                form.scores[q.key] = int(score.group(1))
            else:
                survey.problems.append([number, q.title, "вместо оценки от 1 до 5 другое значение, не посчитано"])
        elif q.kind == OPEN and re.search(r"\w", text):
            cleaned = rules.clean(text, survey.guard)
            form.parts.append(Part(number, q.key, cleaned, rules.find_themes(text, themes), rules.language(text),
                                   rules.signals(text, cleaned.reasons, survey.guard)))
    return form


def _to_minute(value) -> bool:
    """Есть ли в отметке часы. Без них одинаковые анкеты могли заполнить разные студенты."""
    if isinstance(value, dt.datetime):
        return value.time() != dt.time()
    return bool(re.search(r"\d:\d|^\d{5}[.,]\d", to_text(value)))


def _months(values: list) -> list[str]:
    """Месяц каждой отметки. «10/25/2026» и «25/10/2026» различаем по всей колонке, спорное не угадываем."""
    slashes = [_SLASHES.match(to_text(v)) for v in values]
    first, second = (max((int(m[i]) for m in slashes if m), default=0) for i in (1, 2))
    month = 1 if second > 12 >= first else 2 if first > 12 >= second else 0
    result = []
    for value, slash in zip(values, slashes):
        day = None if slash else to_date(value)
        result.append(f"{int(slash[month]):02d}.{slash[3]}" if slash and month else f"{day:%m.%Y}" if day else "")
    return result


def _same_spelling(survey: Survey) -> None:
    """«Факультет  экономики» и «факультет экономики» — одна группа."""
    for q in survey.of(CUT):
        first: dict[str, str] = {}
        for form in survey.forms:
            form.groups[q.title] = first.setdefault(norm(form.groups[q.title]), form.groups[q.title])
