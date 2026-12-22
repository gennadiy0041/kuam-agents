"""Чем подтверждена рекомендация и чего не хватает к визиту. Чистые функции: без файлов и сети."""

from __future__ import annotations

import calendar
import datetime as dt
import re
from collections import defaultdict
from dataclasses import dataclass, field

from kuam_core.tables import norm, plural, to_date, to_decimal, to_text

READY, PARTLY, EMPTY = "подтверждено", "подтверждено частично", "нет документа"
STATES = (READY, PARTLY, EMPTY)
DONE, WORK, OPEN, UNCLEAR = "выполнено", "в работе", "не начато", ""
RESULT, PLAN = "результат", "намерение"
NO_TEXT = "Текст рекомендации не указан"

# Что не так с документом. Чем больше вес, тем дальше документ от подтверждения.
IS_PLAN, EARLY, FUTURE, NO_FILE, OLD, NO_DATE, NO_KIND, SHARED = (
    "plan", "early", "future", "no_file", "old", "no_date", "no_kind", "shared")
WEIGHT = {IS_PLAN: 9, EARLY: 8, FUTURE: 6, OLD: 5, NO_FILE: 4, NO_DATE: 3, NO_KIND: 2, SHARED: 1}
MINOR = (NO_FILE, NO_DATE, NO_KIND, SHARED)      # документ годится, уточнить нужно только сведения о нём


@dataclass(eq=False)
class Doc:
    """Строка перечня документов."""
    row: int
    title: str
    kind: str = ""                     # RESULT, PLAN или пусто: вид не распознан
    kind_text: str = ""
    date: dt.date | None = None
    date_text: str = ""
    number: str = ""
    place: str = ""
    file: str = ""                     # имя файла из графы «Где лежит», если с ним что-то не так
    file_issue: str = ""               # что именно: файла нет или он пустой
    named: bool = False                # вид понятен из графы «вид», а не из названия
    lasting: bool = False              # положение, политика: действует до отмены, возраст не важен

    @property
    def kind_name(self) -> str:
        """Как назвать документ о намерении: «заявка», а если вид не вписан — в общем."""
        return self.kind_text.lower() if self.named and len(self.kind_text) <= 40 else "план или приказ"

    @property
    def label(self) -> str:
        """Номер и дату не повторяем, если они уже записаны в названии: «Протокол № 5 от 18.06.2026»."""
        number = f" № {self.number}" if self.number[:1].isdigit() else f" {self.number}" if self.number else ""
        date = f" от {self.date:%d.%m.%Y}" if self.date and self.date not in find_dates(f"{self.title} {number}") else ""
        quoted = self.title.startswith("«") and self.title.endswith("»") and self.title.count("«") == 1
        title = self.title if quoted else f"«{self.title}" + ("" if self.title.endswith("»") else "»")
        return title + number + date                    # две закрывающие кавычки подряд не ставят


@dataclass(eq=False)
class Link:
    """Документ применительно к одной рекомендации."""
    doc: Doc
    issues: dict[str, str]             # что не так → пояснение словами

    @property
    def main(self) -> str:
        return max(self.issues, key=WEIGHT.get, default="")


@dataclass(eq=False)
class Rec:
    row: int
    number: str
    standard: str
    text: str
    owner: str = ""
    issued: dt.date | None = None
    due: dt.date | None = None
    due_text: str = ""
    status: str = UNCLEAR
    status_text: str = ""
    done_text: str = ""
    links: list[Link] = field(default_factory=list)
    more_rows: list[int] = field(default_factory=list)    # остальные строки той же рекомендации
    mark: str = ""                     # чем отличить от другой рекомендации с тем же номером

    @property
    def label(self) -> str:
        return f"Рек. {self.number}{self.mark}" if self.number else f"Рекомендация без номера (строка {self.row})"

    @property
    def due_label(self) -> str:
        """Срок датой, а «сентябрь 2026» — ещё и так, как он написан в перечне."""
        if not self.due:
            return self.due_text
        exact = not self.due_text or self.due in find_dates(self.due_text)
        return f"{self.due:%d.%m.%Y}" if exact else f"{self.due_text} (до {self.due:%d.%m.%Y})"

    @property
    def state(self) -> str:
        if not self.links:
            return EMPTY
        return READY if any(not link.issues for link in self.links) else PARTLY

    @property
    def closest(self) -> Link | None:
        """Документ, которому меньше всего не хватает до подтверждения."""
        return min(self.links, key=lambda link: (WEIGHT.get(link.main, 0), len(link.issues)), default=None)


# ---------- чтение значений ----------
def number_key(value) -> str:
    """«Рек. № 2,3.» → «2.3»."""
    return re.sub(r"\s+", "", number_text(value).lower()).replace(",", ".").strip(".;")


def number_text(value) -> str:
    """Номер так, как его написали: «1.2», «A-3». Дата в ячейке номера — это «1.2», которое Excel принял за 1 февраля."""
    if isinstance(value, dt.date):
        return f"{value.day}.{value.month}"
    return re.sub(r"^\s*(?:рекомендаци\w*|рек\b|пункт\w*|п(?=[.\s])|ұсыны\w*)?[\s.№]*", "", to_text(value),
                  flags=re.I).strip(" .;:()\u00a0")


_WITH_TEXT = re.compile(r"(\S*\d)[.):]*\s+(?:[-–—]\s*)?(?!и\s|және\s)[«\"(]?[^\W\d_]", re.I)     # «1.1 Обновить фонд»


def split_numbers(value, known) -> list[str]:
    """Номера из ячейки. «1,3» — это одна рекомендация 1.3, если такая есть, иначе первая и третья."""
    whole = number_key(value)
    apart = [number_key(part) for part in re.split(r",\s+", to_text(value))]
    if whole and len(apart) > 1 and all(key in known for key in apart):       # «1, 2» с пробелом — две рекомендации
        return list(dict.fromkeys(apart))
    if not whole or whole in known:
        return [whole] if whole else []
    found: list[str] = []
    for line in to_text(value).split("\n"):
        found += _line_numbers(line, known)
    return list(dict.fromkeys(k for k in found if k))


def _line_numbers(line: str, known) -> list[str]:
    if (lead := _lead(line)) and lead in known:       # дальше идёт текст рекомендации: берём из него только явные номера
        parts = (_lead(part) or number_key(part) for part in line.split(";")[1:])
        return [lead, *(key for key in parts if "." in key and key in known)]
    if not re.search(r"\d", line) and norm(line):
        return [number_text(line)]
    found = []
    for part in re.split(r";|,\s+|\s+(?:и|және)\s+", line):
        key = number_key(part)
        pieces = [number_key(x) for x in re.split(r"[,\s/]+", part.strip()) if number_key(x)]
        if key in known:
            found.append(key)
        elif pieces and all(p in known for p in pieces):
            found += pieces
        elif _lead(part) in known:
            found.append(_lead(part))
        elif re.search(r"\d", key):
            found += _range(key, known) or [number_text(part)]
    return found


def _lead(text: str) -> str:
    """Номер, за которым в той же ячейке идёт текст рекомендации."""
    hit = _WITH_TEXT.match(number_text(text))
    return number_key(hit[1]) if hit else ""


def _range(key: str, known) -> list[str]:
    """«1.1–1.4» → 1.1, 1.2, 1.3, 1.4. Обе границы должны быть в перечне."""
    hit = re.fullmatch(r"(.*?)(\d{1,3})[-–—](.*?)(\d{1,3})", key)
    if not hit or hit[3] not in ("", hit[1]) or not int(hit[2]) < int(hit[4]):
        return []
    keys = [f"{hit[1]}{n}" for n in range(int(hit[2]), int(hit[4]) + 1)]
    return [k for k in keys if k in known] if keys[0] in known and keys[-1] in known else []


_WORK = ("частич", "не полн", "не в полн", "не все", "в работе", "выполняется", "исполняется", "реализуется",
         "в процессе", "в стадии", "на стадии", "будет", "ведется", "продолжа", "на исполнении", "ішінара", "жартылай",
         "толық емес", "орындалуда", "үстінде", "барысында", "жүргізілуде")
_OPEN = re.compile(r"\bне ?(?:был[аои]? )?(?:выполн|исполн|реализ|начат|начин|приступ|заверш|закрыт|сделан|наступил)"
                   r"|планируется|запланирован|подлежит|\bк (?:выполн|исполн)ению|орындалма|орындалған жоқ|басталма")
_DONE = re.compile(r"(?:выполнен|исполнен|реализован|завершен|закрыт|сделан)(?!и)"           # «выполнение» — ещё не итог
                   r"|снят[ао]? с контроля|орындалды|орындалған|аяқталды")


def read_status(value) -> str:
    """Статус словами. То, что нельзя понять однозначно, остаётся неясным: его решает человек."""
    text = norm(value)
    if percents := [int(p) for p in re.findall(r"(\d{1,3})(?:[.,]\d+)?\s*%", to_text(value))]:
        return DONE if min(percents) >= 100 else WORK if max(percents) else OPEN
    if any(word in text for word in _WORK) or any(int(a) < int(b) for a, b in re.findall(r"(\d+) из (\d+)", text)):
        return WORK
    if _OPEN.search(text) or text in ("нет", "жоқ"):
        return OPEN
    if _DONE.search(text) or text in ("да", "иә", "готово", "дайын"):
        return DONE
    return WORK if "просроч" in text else UNCLEAR


def read_kind(texts: list[str], plans: list[str], results: list[str]) -> str:
    """Вид документа по первому знакомому слову: сначала смотрим графу «вид», потом название.

    «Отчёт о выполнении плана» — отчёт, «План-отчёт» — план. Если через точку с запятой перечислены несколько
    документов, хватает одного результата.
    """
    for text in texts:
        words = [w for part in text.split(";") if (w := first_word(part, [*plans, *results]))]
        if words:
            return PLAN if all(w in plans for w in words) else RESULT
    return ""


def first_word(text: str, stems: list[str]) -> str:
    """Первое знакомое слово или сочетание: «акт», но не «активность»; «учебный план» раньше, чем «план»."""
    tokens = norm(text).split()
    for i in range(len(tokens)):
        hits = [stem for stem in stems if (words := stem.split()) and len(words) <= len(tokens) - i and all(
            token.startswith(w) and len(token) - len(w) <= 2 for token, w in zip(tokens[i:], words))]
        if hits:
            return max(hits, key=lambda stem: len(stem.split()))
    return ""


def one_kind(text: str, stems: list[str]) -> bool:
    """В названии назван один документ. В «Отчёте об исполнении приказа от 01.02.2024» дата относится к приказу."""
    return sum(bool(first_word(token, stems)) for token in norm(text).split()) <= 1


def is_lasting(texts: list[str], stems: list[str], lasting: list[str]) -> bool:
    """Положение или политика действуют, пока их не отменят. «Отчёт о реализации политики» — обычный отчёт."""
    word = next((w for text in texts if (w := first_word(text, [*lasting, *stems]))), "")
    return word in lasting


_DATE_IN = re.compile(r"(?<![\d.])(?:\d{4}-\d{2}-\d{2}|\d{1,2}([./-])\d{1,2}\1\d{4}|\d{2}\.\d{2}\.\d{2}"
                      r"|\d{1,2}\s+[^\W\d_]{3,}\s+\d{4})(?!\d)")                       # «п. 1.2.10» — не дата
_DATE_KK = re.compile(r"(?<!\d)(\d{4})\s*(?:жыл\w*|ж\.?)\s*(\d{1,2})\s+([^\W\d_]{3,})")              # 2026 жылғы 15 желтоқсан
_MONTH = re.compile(r"(?<!\bдо )(?<!\bк )\b([^\W\d_]{3,})\s+(\d{4})(?!\d)"                # «до сентября» — это август
                    r"|(?<!\d)(\d{4})\s*(?:жыл\w*|ж\.?)\s*([^\W\d_]{3,})")
_QUARTER = re.compile(r"(?<!\w)(IV|I{1,3}|[1-4])(?:-?\w{1,2})?\s*(?:кв\b\.?|квартал\w*|тоқсан)\s*(\d{4})", re.I)

_QUARTERS = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "1": 1, "2": 2, "3": 3, "4": 4}


def find_dates(text: str) -> list[dt.date]:
    """Все полные даты в тексте: «№ 5 от «18» июня 2026 г.»."""
    text = re.sub(r"[«»\"]", "", text)
    found = [to_date(hit[0]) for hit in _DATE_IN.finditer(text)]
    found += [to_date(f"{hit[2]} {hit[3]} {hit[1]}") for hit in _DATE_KK.finditer(text)]
    return sorted({d for d in found if d})


def read_date(value) -> tuple[dt.date | None, str]:
    """Дата документа. Если в ячейке две разные даты, выбирать не берёмся."""
    text = " ".join(to_text(value).split())
    dates = find_dates(text)
    return to_date(value) or (dates[0] if len(dates) == 1 else None), text


def read_due(value) -> tuple[dt.date | None, str]:
    """Срок. «До 30.06.2026» и «01.09–30.12.2026» — последняя дата, «сентябрь 2026» и «IV квартал 2026» — конец периода."""
    text = " ".join(to_text(value).split())
    if day := to_date(value) or max(find_dates(text), default=None):
        return day, text
    starts = [to_date(f"1 {hit[1] or hit[4]} {hit[2] or hit[3]}") for hit in _MONTH.finditer(text)]
    starts += [dt.date(int(hit[2]), 3 * _QUARTERS[hit[1].lower()], 1) for hit in _QUARTER.finditer(text)]
    last = max((d for d in starts if d), default=None)
    return last and add_months(last, 1) - dt.timedelta(1), text


def add_months(day: dt.date, months: int) -> dt.date:
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return dt.date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


# ---------- проверки ----------
@dataclass(frozen=True)
class Rules:
    today: dt.date
    visit: dt.date
    months: int                        # сколько месяцев подтверждение считается свежим
    prepare_days: int                  # за сколько дней до визита документы должны быть собраны

    @property
    def fresh_from(self) -> dt.date:
        return add_months(self.visit, -self.months)

    @property
    def collect_by(self) -> dt.date:
        return self.visit - dt.timedelta(self.prepare_days)


def check_doc(doc: Doc, rec: Rec, rules: Rules, shared: str = "") -> Link:
    issues = {}
    if doc.kind == PLAN:
        issues[IS_PLAN] = f"это {doc.kind_name}, а не документ о результате"
    elif not doc.kind:
        issues[NO_KIND] = f"вид документа не распознан: «{doc.kind_text}»" if doc.kind_text else "вид документа не указан"
    if not doc.date:
        if doc.kind != PLAN:
            issues[NO_DATE] = f"дата не читается: «{doc.date_text}»" if doc.date_text else "дата не указана"
    elif rec.issued and doc.date < rec.issued:
        issues[EARLY] = f"датирован раньше рекомендации от {rec.issued:%d.%m.%Y}"
    elif doc.date > rules.today:
        issues[FUTURE] = "дата документа ещё не наступила"
    elif doc.date < rules.fresh_from and doc.kind != PLAN and not doc.lasting:
        issues[OLD] = f"ко дню визита ему больше {plural(rules.months, 'месяца', 'месяцев', 'месяцев')}"
    if doc.file_issue:
        issues[NO_FILE] = doc.file_issue
    if shared:
        issues[SHARED] = shared
    return Link(doc, issues)


def needed(rec: Rec, rules: Rules) -> str:
    """Что собрать по рекомендации, одной фразой."""
    if rec.state == READY:
        return ""
    if not rec.links:
        return "документ о результате (отчёт, протокол, акт, справка или снимок страницы сайта)"
    doc, main = rec.closest.doc, rec.closest.main
    wanted = {
        IS_PLAN: "документ о результате, сейчас есть только " + " и ".join(dict.fromkeys(
            link.doc.kind_name for link in rec.links if link.doc.kind == PLAN)),
        EARLY: f"документ о том, что сделано после {rec.issued:%d.%m.%Y}" if rec.issued else "",
        FUTURE: f"верная дата документа {doc.label}",
        OLD: f"свежий документ о результате, не раньше {rules.fresh_from:%d.%m.%Y}",
        NO_FILE: f"файл «{doc.file}» или верное место, где он лежит",
        NO_DATE: f"дата документа {doc.label}",
        NO_KIND: f"вид документа {doc.label}: результат это или план",
        SHARED: f"уточнить, к какой рекомендации относится документ {doc.label}",
    }
    return "; ".join(wanted[x] for x in MINOR if x in rec.closest.issues) if main in MINOR else wanted[main]


def crowded(recs: list[Rec], limit: int) -> list[tuple[Doc, list[Rec]]]:
    """Документы, которые закрывают больше рекомендаций, чем принято. Один документ бывает записан в нескольких строках."""
    groups: dict[tuple, dict[int, Rec]] = defaultdict(dict)
    first: dict[tuple, Doc] = {}
    for rec in recs:
        for link in rec.links:
            doc = link.doc
            if doc.kind == PLAN or not (doc.number or doc.date):     # общий план мероприятий — обычное дело
                continue
            key = (norm(doc.title), norm(doc.number) or norm(doc.place), doc.date)
            first.setdefault(key, doc)
            groups[key][id(rec)] = rec
    return [(first[key], list(group.values())) for key, group in groups.items() if len(group) > limit]


def attach(recs: list[Rec], entries: list[tuple[Doc, object, str]], rules: Rules) -> tuple[list[tuple[Doc, str]], int]:
    """Разложить документы по рекомендациям. Возвращает строки, которым рекомендация не нашлась, и число повторов.

    entries: документ, ячейка с номерами рекомендаций и, если есть, стандарт. Стандарт нужен, когда рекомендации
    в каждом стандарте нумеруют заново: «2.1» тогда означает стандарт 2, рекомендация 1.
    """
    index = _index(recs)
    by_text = _unique((norm(rec.text), rec) for rec in recs if rec.text != NO_TEXT)
    cells = [(doc, cell, standard, split_numbers(cell, index)) for doc, cell, standard in entries]
    written = {key for _, cell, _, keys in cells if isinstance(cell, str) for key in keys}
    lost, repeats, seen = [], 0, set()
    for doc, cell, standard, keys in cells:
        if not any(key in index for key in keys) and (same_text := by_text.get(norm(to_text(cell)))):
            pairs = [("", [same_text])]                            # вместо номера вписан сам текст рекомендации
        else:
            pairs = [(key, index.get(key, [])) for key in keys] or [("", [])]
        for key, found in pairs:
            why = SAME_NUMBER
            if len(found) > 1 and standard:
                same = [r for r in found if norm(r.standard) == norm(standard)
                        or standard_number(r.standard) == standard_number(standard) != ""]
                found = same or found
            if isinstance(cell, float) and "." in key and f"{key}0" in index and f"{key}0" not in written:
                found, why = [*found, *index[f"{key}0"]], (f"номер {key} записан числом, а Excel так же показывает и "
                                                           f"{key}0: неясно, к какой рекомендации относится документ")
            if not found:
                lost.append((doc, key))
            for rec in found:
                mark = (id(rec), norm(doc.title), norm(doc.number), doc.date, doc.kind_text, norm(doc.place))
                if mark in seen:
                    repeats += 1
                    continue
                seen.add(mark)
                rec.links.append(check_doc(doc, rec, rules, why if len(found) > 1 else ""))
    return lost, repeats


SAME_NUMBER = "номер рекомендации повторяется, неясно, к какой относится документ"


def _index(recs: list[Rec]) -> dict[str, list[Rec]]:
    """По каким номерам можно найти рекомендацию."""
    index: dict[str, list[Rec]] = {}
    for rec in recs:
        if rec.number:
            index.setdefault(number_key(rec.number), []).append(rec)
    if any(len(group) > 1 for group in index.values()):            # «2.1» — стандарт 2, рекомендация 1
        for key, rec in _unique((f"{standard_number(r.standard)}.{number_key(r.number)}", r) for r in recs
                                if r.number and standard_number(r.standard)).items():
            index.setdefault(key, [rec])
    for key, rec in _unique((hit[1], r) for r in recs if (hit := re.match(r"\s*(\d+(?:\.\d+)+)[.)]*\s", r.text))).items():
        index.setdefault(key, [rec])                               # «№ п/п» 7, а в тексте «2.3. Обновить фонд»
    return index


def _unique(pairs) -> dict[str, Rec]:
    groups: dict[str, list[Rec]] = defaultdict(list)
    for key, rec in pairs:
        groups[key].append(rec)
    return {key: group[0] for key, group in groups.items() if len(group) == 1}


def standard_number(text: str) -> str:
    """«Стандарт 3. Обучение» → «3»."""
    found = re.match(r"\s*(?:стандарт|критерий|раздел)?\s*№?\s*(\d+)(?![\d.]*\d)", text, re.I)
    return found[1] if found else ""


def unite_standards(recs: list[Rec]) -> None:
    """«1», «Стандарт 1» и «Стандарт 1. Политика» — один стандарт, если полное название с этим номером одно."""
    full = defaultdict(set)
    for rec in recs:
        if (number := standard_number(rec.standard)) and not _bare(rec.standard):
            full[number].add(rec.standard)
    for rec in recs:
        names = full.get(standard_number(rec.standard), ())
        if _bare(rec.standard) and len(names) == 1:
            rec.standard = next(iter(names))


def _bare(text: str) -> bool:
    return bool(re.fullmatch(r"(?:(?:стандарт|критерий|раздел) ?)?\d+", norm(text)))


def by_standard(recs: list[Rec]) -> dict[str, list[Rec]]:
    """Рекомендации по стандартам в порядке файла."""
    groups: dict[str, list[Rec]] = {}
    names: dict[str, str] = {}
    for rec in recs:
        groups.setdefault(names.setdefault(norm(rec.standard), rec.standard), []).append(rec)
    return groups


def repeated_numbers(recs: list[Rec]) -> dict[str, list[Rec]]:
    groups: dict[str, list[Rec]] = defaultdict(list)
    for rec in recs:
        if rec.number:
            groups[number_key(rec.number)].append(rec)
    return {key: group for key, group in groups.items() if len(group) > 1}


def unite_rows(recs: list[Rec], today: dt.date) -> list[Rec]:
    """Одна рекомендация часто занимает несколько строк: по строке на мероприятие и исполнителя. Считаем её один раз."""
    first: dict[tuple, list[Rec]] = {}
    groups: list[list[Rec]] = []
    for rec in recs:
        key = (number_key(rec.number), norm(rec.standard))
        group = first.get((*key, norm(rec.text))) if rec.number else None
        if rec.number and rec.text == NO_TEXT and groups and (number_key(groups[-1][0].number),
                                                             norm(groups[-1][0].standard)) == key:
            group = groups[-1]                                      # объединён только номер, текст стоит в первой строке
        if group is None:
            groups.append(group := [])
            first[(*key, norm(rec.text))] = group
        group.append(rec)
    return [_united(group, today) for group in groups]


def _united(group: list[Rec], today: dt.date) -> Rec:
    rec = group[0]
    if len(group) == 1:
        return rec
    statuses = {r.status for r in group if r.status_text} or {UNCLEAR}
    pending = [r for r in group if r.status != DONE] or group
    dues = [r for r in pending if r.due]
    late = [r for r in dues if r.due < today and r.status != DONE]
    chosen = min(late, key=lambda r: r.due) if late else max(dues, key=lambda r: r.due) if dues else pending[0]
    rec.due, rec.due_text = chosen.due, chosen.due_text
    rec.owner, rec.status_text, rec.done_text = (
        _joined(getattr(r, name) for r in group) for name in ("owner", "status_text", "done_text"))
    rec.status = statuses.pop() if len(statuses) == 1 else WORK if statuses & {DONE, WORK} else UNCLEAR
    rec.issued = next((r.issued for r in group if r.issued), None)
    rec.more_rows = [r.row for r in group[1:]]
    return rec


def _joined(texts) -> str:
    found: dict[str, str] = {}
    for text in texts:
        if text:
            found.setdefault(norm(text), text)
    return "; ".join(found.values())


def mark_repeats(recs: list[Rec]) -> None:
    """Две рекомендации с номером 1 в тексте замечаний нужно различать."""
    for group in repeated_numbers(recs).values():
        apart = len({norm(r.standard) for r in group}) == len(group) and all(standard_number(r.standard) for r in group)
        for rec in group:
            rec.mark = f" (стандарт {standard_number(rec.standard)})" if apart else f" (строка {rec.row})"


def looks_numeric(text: str) -> bool:
    return to_decimal(text) is not None or bool(re.fullmatch(r"[\d.\-/ ]+", text))
