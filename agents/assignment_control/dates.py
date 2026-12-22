"""Сроки в русском и казахском тексте: найти, посчитать и показать расчёт.

Неясный срок не угадывается: вместо даты возвращается причина, по которой её нельзя взять.
"""

from __future__ import annotations

import calendar as months
import datetime as dt
import re
from dataclasses import dataclass, replace

from kuam_core.contract import InputError
from kuam_core.tables import plural, to_date, to_text

WEEK = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
WEEK_FULL = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
FLAT = str.maketrans("ёЁ\u00a0\u202f", "еЕ  ")        # длина строки не меняется: места совпадают с исходным текстом

MONTHS = ("январ|қаңтар", "феврал|ақпан", "март|наурыз", "апрел|сәуір", "ма(?=[йяею]\\b)|мамыр", "июн|маусым",
          "июл|шілде", "август|тамыз", "сентябр|қыркүй", "октябр|қазан", "ноябр|қараша", "декабр|желтоқсан")
MONTH = (rf"(?P<mon>(?:{'|'.join(MONTHS)})(?:[аяеьйую]|ом|ем|ек|егі?|ы|і|сы|сі)?"
         r"(?:на|не|нан|нен|ға|ге|қа|ке|да|де|та|те|дан|ден|тан|тен|ның|нің|дың|дің|тың|тің)?)\b")
NUMBERS = {"одного": 1, "одной": 1, "одно": 1, "двух": 2, "трех": 3, "четырех": 4, "пяти": 5, "шести": 6, "семи": 7,
           "восьми": 8, "девяти": 9, "десяти": 10, "четырнадцати": 14, "пятнадцати": 15, "двадцати": 20, "тридцати": 30,
           "бір": 1, "екі": 2, "үш": 3, "төрт": 4, "бес": 5, "алты": 6, "жеті": 7, "сегіз": 8, "тоғыз": 9,
           "он бес": 15, "он": 10, "жиырма": 20, "отыз": 30}
NUMBER = rf"(?P<n>\d{{1,3}}|{'|'.join(sorted(NUMBERS, key=len, reverse=True))})"
YEAR_RU = r"\s*(?:г(?:ода|од)?\b\.?|ж(?:ыл(?:ы|ға|ғы)?)?\b\.?)"

DATES = tuple(re.compile(p, re.I) for p in (
    r"(?<!\d)(?P<y>\d{4})-(?P<m>\d{2})-(?P<d>\d{2})(?!\d)",
    rf"(?<![\d.])(?P<d>\d{{1,2}})\s?[./]\s?(?P<m>\d{{1,2}})\s?[./]\s?(?P<y>\d{{4}}|\d{{2}})(?!\d)(?:{YEAR_RU})?",
    r"(?<!\d)(?P<y>\d{4})\s*(?:жылғы|жылдың|жыл|ж\.?)\s*"
    rf"[«\"]?(?P<d>\d{{1,2}})[»\"]?(?:\s*-?\s*(?:ші|шы))?\s*{MONTH}",
    rf"(?<![\d.])[«\"]?(?P<d>\d{{1,2}})[»\"]?(?:\s?-?(?:го|ого|е|ші|шы))?\s+{MONTH}"
    rf"(?:,?\s+(?P<y>\d{{4}})(?!\d)(?:{YEAR_RU})?|\s+(?:[тс]\.\s?г\.|(?:текущего|сего)\s+года))?",
))
SHORT = re.compile(r"(?<![\d.])(?P<d>\d{2})\.(?P<m>\d{2})(?!\.?\d)(?!\s*(?:%|балл|тыс|млн|₸|тенге|кредит|час))")
BEFORE = re.compile(r"(?P<cut>(?:\b(?:в\s+)?срок\w*(?:\s+(?:исполн|выполн|сдач)\w+)?[\s:–—-]*)?"
                    r"\b(?:до|ко?|по|не\s+поз(?:днее|же))"
                    r"|\b(?:срок\w*(?:\s+(?:исполн|выполн|сдач)\w+)?|мерзімі?))"
                    r"[\s:–—-]*(?:\d{1,2}[:.]\d{2}\s*(?:час\w*|ч\b\.?)?\s*)?$|[–—(]\s*$", re.I)
AFTER = re.compile(r"[\s,.]*(?:дейін|кешіктірмей|қарай|включительно)\b", re.I)
RANGE = re.compile(r"\d\s*[-–—]\s*$")
NOT_DUE_BEFORE = re.compile(r"\b(?:от|со?|за|на|после)\s*$", re.I)
NOT_DUE_AFTER = re.compile(r"\s*(?:№|жағдай|бастап)", re.I)

RELATIVE = tuple(re.compile(p, re.I) for p in (
    r"\b(?:в\s+течени[еи]|через|не\s+позднее(?:\s+чем\s+через)?|в\s+срок\s+(?:до|не\s+более))\s+"
    rf"(?:{NUMBER}(?:-?(?:х|ти|и))?\s*(?:\([^)]*\)\s*)?)?"
    r"(?P<kind>рабоч\w+|календарн\w+|банковск\w+)?\s*(?P<unit>дн(?:ей|я)|день|недел[ьюия]|месяц(?:а|ев)?|полугод(?:а|ия))\b",
    rf"\bв\s+(?:{NUMBER}(?:\s*-?\s*(?:х|ти))?\s*-?\s*)?(?P<kind>)(?P<unit>дневн|недельн|месячн)\w*\s+срок\b",
    rf"(?<!\w)(?:{NUMBER}\s*(?:\([^)]*\)\s*)?)?(?P<kind>жұмыс|күнтізбелік)?\s*"
    r"(?P<unit>күн|апта|ай)(?:і|дік|лық)?\s+(?:ішінде|мерзімде|мерзім\s+ішінде)\b",
))
COUNTED_FROM = re.compile(r"\s*(?:со\s+дня|с\s+даты|с\s+момента|после|до)\s+(?P<what>[^,.;]+)", re.I)
COUNTED_FROM_KK = re.compile(r"(?P<what>[^,.;]*)\b(?:күннен|күнінен|сәттен)\s+бастап\s*$", re.I)
OWN_START = re.compile(r"(?:протокол|заседани|совещани|хаттама|отырыс|кеңес)\w*|^\s*подписания\s*$", re.I)

PERIOD_END = tuple(re.compile(p, re.I) for p in (
    rf"(?:\bв\s+срок\s+)?\b(?:до|ко?)\s+конц[ауе]\s+(?:текущего\s+)?(?:{MONTH}(?:\s+(?P<y>\d{{4}})(?:{YEAR_RU})?)?"
    rf"|(?P<y2>\d{{4}})\s*года?|(?P<unit>месяца|квартала|года))",
    rf"(?:(?P<y>\d{{4}})\s*(?:жылғы|жылдың|ж\.?)\s*)?(?:{MONTH}(?:\s+айының)?|(?P<unit>ай|тоқсан|жыл)(?:дың|ның)?)"
    r"\s+(?:соңына|аяғына)\s+дейін\b",
))
BROKEN = tuple(re.compile(p, re.I) for p in (
    r"(?<!\S)[«\"(]?(?=\S*[\d_])[\w?]{1,3}[.,/][\w?]{1,3}[.,/][\w?]{2,5}",
    rf"(?<!\S)(?:[\w?]?\d[\w?]*|_+|\?+|[«\"]\s*_*\s*[»\"])\s*{MONTH}",
))
CONSTANT = re.compile(r"\b(?:постоянно(?!\s+действ)|на\s+постоянной\s+основе|систематически"
                      r"|еже(?:дневно|недельно|месячно|квартально|семестрово|годно)"
                      r"|кажд\w+\s+(?:день|недел\w+|месяц\w*|квартал\w*|семестр\w*|год\w*"
                      r"|понедельник|вторник|сред\w|четверг|пятниц\w)"
                      r"|раза?\s+в\s+(?:день|неделю|месяц|квартал|полугодие|семестр|год)"
                      r"|в\s+течение\s+(?:всего\s+|текущего\s+|учебного\s+)*(?:года|семестра)|тұрақты(?:\s+түрде)?"
                      r"|(?:күн|апта|ай|тоқсан|семестр|жыл)\s+сайын|(?:жыл|семестр)\s+бойы)\b", re.I)
NO_DATE = re.compile(r"\b(?:срочно|немедленно|незамедлительно|безотлагательно|оперативно|своевременно"
                     r"|в\s+кратчайш\w+\s+срок\w*|в\s+ближайшее\s+время|по\s+мере\s+(?:необходимости|поступления)"
                     r"|(?:до\s+(?:конца|окончания|завершения)|(?:до|к)\s+начал[ау])"
                     r"\s+(?:(?:[\w-]+\s+){0,3}?(?:недели|семестра|сессии|каникул|года)|\w+(?:\s+\w+)?)"
                     r"|в\s+течени[еи]\s+(?:\w+ого\s+)?\w+|(?:до|к)\s+\d{1,2}(?:-?(?:го|му))?\s+числ[ау]"
                     r"|(?:до|к|на)\s+следующ\w+\s+\w+|[1-4IV]+\s+квартал\w*|жедел|дереу|тез\s+арада|қысқа\s+мерзімде"
                     r"|уақтылы|(?:оқу\s+)?\w+\s+(?:соңына|аяғына|басына)\s+дейін)(?!\w)", re.I)
MONTH_ONLY = re.compile(rf"(?:\bв\s+|^\s*){MONTH}(?:\s+\d{{4}}(?:{YEAR_RU})?)?", re.I)


@dataclass(frozen=True)
class Deadline:
    date: dt.date | None = None
    how: str = ""                                   # как получена дата
    problem: str = ""                               # почему дату нельзя взять; пусто и нет даты — срок не указан
    spans: tuple[tuple[int, int], ...] = ()         # место срока в тексте


class WorkCalendar:
    """Рабочие и нерабочие дни. Праздник в выходной переносит отдых на следующий рабочий день."""

    def __init__(self, weekend: str, holidays: str, days_off: str, extra: str = "", start: int = 1, week: int = 7):
        names = _split(weekend)
        if not names or any(n.lower() not in WEEK for n in names) or len(set(names)) == 7:
            raise InputError(f"Выходные дни недели «{weekend}»: напишите сокращения через запятую, например «сб, вс».")
        self.weekend = {WEEK.index(n.lower()) for n in names}
        self.holidays, self.days_off = _day_months(holidays), _day_months(days_off)
        self.extra = {_full_date(text) for text in _split(extra)}
        self.start, self.week = start, week

    def is_off(self, day: dt.date) -> bool:
        return day.weekday() in self.weekend or day in self.extra or day in self._year(day.year)

    def _year(self, year: int) -> set[dt.date]:
        holidays = sorted(dt.date(year, m, d) for d, m in self.holidays)
        off = set(holidays)
        for day in holidays:
            if day.weekday() in self.weekend:
                while day in off or day.weekday() in self.weekend:
                    day += dt.timedelta(1)
                off.add(day)
        return off | {dt.date(year, m, d) for d, m in self.days_off}

    def add(self, base: dt.date, n: int, unit: str) -> dt.date:
        """unit: work — рабочие дни, day — календарные, week — недели, month — месяцы."""
        day = base + dt.timedelta(self.start - 1)
        if unit == "month":
            year, month = divmod(day.year * 12 + day.month - 1 + n, 12)
            return dt.date(year, month + 1, min(day.day, months.monthrange(year, month + 1)[1]))
        if unit != "work":
            return day + dt.timedelta(n * (self.week if unit == "week" else 1))
        while n:
            day += dt.timedelta(1)
            n -= not self.is_off(day)
        return day

    def left(self, today: dt.date, due: dt.date, by_workdays: bool) -> int:
        """Сколько дней осталось, не считая сегодняшнего."""
        days = (due - today).days
        return sum(not self.is_off(today + dt.timedelta(i)) for i in range(1, days + 1)) if by_workdays else days

    def remark(self, day: dt.date) -> str:
        if not self.is_off(day):
            return ""
        return f"; {WEEK_FULL[day.weekday()]}, нерабочий день, следующий рабочий — {self.add(day, 1, 'work'):%d.%m.%Y}"


def _split(text: str) -> list[str]:
    return [part for part in re.split(r"[\s,;]+", text) if part]


def _day_months(text: str) -> list[tuple[int, int]]:
    result = []
    for part in _split(text):
        try:
            day = dt.datetime.strptime(f"{part}.2027", "%d.%m.%Y")
        except ValueError as exc:
            raise InputError(f"Нерабочий день «{part}»: нужен вид ДД.ММ, например 16.12.") from exc
        result.append((day.day, day.month))
    return result


def _full_date(text: str) -> dt.date:
    try:
        return dt.datetime.strptime(text, "%d.%m.%Y").date()
    except ValueError as exc:
        raise InputError(f"Дополнительная нерабочая дата «{text}»: нужен вид ДД.ММ.ГГГГ, например 16.05.2027.") from exc


def read_date(value) -> dt.date | None:
    """Дата из ячейки или шапки: «11.01.2027 г.», «11 января 2027 года». Число 46398 — так дату хранит Excel."""
    if day := to_date(value):
        return day
    text = to_text(value).translate(FLAT)
    if re.fullmatch(r"[3-6]\d{4}(?:\.\d+)?", text):
        return dt.date(1899, 12, 30) + dt.timedelta(int(text[:5]))
    found = sorted((m.start(), day) for pattern in DATES for m in pattern.finditer(text)
                   if (day := _date(m, None, ()).date))
    return found[0][1] if found else None


def find_deadline(text: str, base: dt.date | None, calendar: WorkCalendar, field: bool = False) -> Deadline:
    """Срок в тексте пункта. base — дата протокола; field — текст взят из графы «Срок»."""
    flat = text.translate(FLAT)
    strong, weak, rest = _dates(flat, base, field)
    relative = _relative(flat, base, calendar)
    if field and not strong and not relative:        # в графе «Срок» пишут коротко: «5 рабочих дней», «5 жұмыс күні»
        relative = _relative(f"в течение {flat}", base, calendar) or _relative(f"{flat} ішінде", base, calendar)
    found = strong + relative + _period_ends(flat, base)
    good = {f.date: f for f in found if f.date}
    if len(good) > 1:
        return Deadline(problem="в пункте несколько дат: " + ", ".join(f"{d:%d.%m.%Y}" for d in sorted(good)))
    if not good:
        return next((f for f in found if f.problem), None) or _unclear(rest, weak, field)
    day, best = next(iter(good.items()))
    if base and day < base:
        return Deadline(problem=f"срок {day:%d.%m.%Y} раньше даты протокола {base:%d.%m.%Y}")
    if base and day.year > base.year + 5:
        return Deadline(problem=f"год в дате {day:%d.%m.%Y} похож на опечатку")
    return replace(best, how=best.how + calendar.remark(day), spans=tuple(s for f in found if f.date for s in f.spans))


def _dates(flat: str, base, field: bool) -> tuple[list[Deadline], list[str], str]:
    """Сроки, даты без слов «до» и «срок», остаток текста без дат."""
    strong, weak, taken = [], [], []
    for pattern in (*DATES, SHORT):
        for m in pattern.finditer(flat):
            if any(m.start() < b and a < m.end() for a, b in taken):
                continue
            before, after = BEFORE.search(flat[:m.start()]), AFTER.match(flat[m.end():])
            ranged = not field and RANGE.search(flat[:m.start()])             # «на праздники 21–23 марта» — не срок
            at_end = not flat[m.end():].strip(" .;,)»\"")
            if pattern is SHORT and not (before or after or field):
                continue
            taken.append(m.span())
            if NOT_DUE_BEFORE.search(flat[:m.start()]) or NOT_DUE_AFTER.match(flat[m.end():]):
                continue
            if ranged or not (before or after or at_end or field):
                weak.append(m.group().strip())
                continue
            words = before.group("cut") if before else ""
            start = before.start() if words else m.start()
            span = (start, m.end() + (after.end() if after else 0))
            strong.append(_date(m, base, () if words == "по" else (span,)))     # «с 15 по 20 января» остаётся в тексте
    rest = "".join(" " if any(a <= i < b for a, b in taken) else c for i, c in enumerate(flat))
    return strong, weak, rest


def _date(m: re.Match, base, spans: tuple[tuple[int, int], ...]) -> Deadline:
    parts, words = m.groupdict(), m.group().strip()
    month = _month(parts["mon"]) if parts.get("mon") else int(parts["m"])
    year, how = parts.get("y"), "дата указана в тексте"
    if not year and not base:
        return Deadline(problem=f"в сроке «{words}» нет года, а дата протокола неизвестна")
    try:
        day = dt.date(int(year) + (2000 if len(year) == 2 else 0) if year else base.year, month, int(parts["d"]))
        if not year:
            day = day if day >= base else day.replace(year=base.year + 1)
            how = f"год не указан, взята ближайшая дата после {base:%d.%m.%Y}: {day:%d.%m.%Y}"
    except ValueError:
        return Deadline(problem=f"даты «{words}» нет в календаре")
    return Deadline(day, how, spans=spans)


def _month(word: str) -> int:
    return next(i for i, stem in enumerate(MONTHS, start=1) if re.match(rf"(?:{stem})", word, re.I))


def _relative(flat: str, base, calendar: WorkCalendar) -> list[Deadline]:
    result = []
    for pattern in RELATIVE:
        for m in pattern.finditer(flat):
            words, end = " ".join(m.group().split()), m.end()
            origin = COUNTED_FROM.match(flat[end:]) or COUNTED_FROM_KK.search(flat[:m.start()])
            own = OWN_START.search(origin["what"]) if origin else None
            if origin and not own:
                result.append(Deadline(problem=f"срок «{words}» считается не от даты протокола: "
                                               f"«{' '.join(origin.group().split())}»"))
            elif not base:
                result.append(Deadline(problem=f"срок «{words}» не посчитать: дата протокола неизвестна"))
            else:
                end += origin.start("what") + own.end() if own and origin.re is COUNTED_FROM else 0
                result.append(_counted(m, base, calendar, (m.start(), end)))
    return result


def _counted(m: re.Match, base: dt.date, calendar: WorkCalendar, span: tuple[int, int]) -> Deadline:
    number, unit, kind = (m["n"] or "1").lower(), m["unit"].lower(), (m["kind"] or "").lower()
    n = int(number) if number.isdigit() else NUMBERS[" ".join(number.split())]
    if unit.startswith(("недел", "апта")):
        code, words = "week", ("неделя", "недели", "недель")
    elif unit.startswith("полугод"):
        code, n, words = "month", 6, ("месяц", "месяца", "месяцев")
    elif unit.startswith(("меся", "ай")):
        code, words = "month", ("месяц", "месяца", "месяцев")
    elif kind.startswith(("рабоч", "банковск", "жұмыс")):
        code, words = "work", ("рабочий день", "рабочих дня", "рабочих дней")
    else:
        code, words = "day", ("календарный день", "календарных дня", "календарных дней")
    due = calendar.add(base, n, code)
    how = f"{base:%d.%m.%Y} + {plural(n, *words)} = {due:%d.%m.%Y}"
    if code == "work":
        how += f", счёт с {base + dt.timedelta(calendar.start):%d.%m.%Y} без выходных и праздников"
    elif code == "day" and not kind:
        how += ", слова «рабочих» в тексте нет"
    return Deadline(due, how, spans=(span,))


def _period_ends(flat: str, base) -> list[Deadline]:
    result = []
    for pattern in PERIOD_END:
        for m in pattern.finditer(flat):
            parts, words = m.groupdict(), " ".join(m.group().split())
            year = int(parts.get("y") or parts.get("y2") or 0)
            if not year and not base:
                result.append(Deadline(problem=f"срок «{words}» не посчитать: дата протокола неизвестна"))
                continue
            unit = (parts["unit"] or "").lower()
            if parts["mon"]:
                month = _month(parts["mon"])
                year = year or base.year + (month < base.month)
            elif unit in ("месяца", "ай"):
                year, month = base.year, base.month
            elif unit in ("квартала", "тоқсан"):
                year, month = base.year, (base.month + 2) // 3 * 3
            else:
                year, month = year or base.year, 12
            day = dt.date(year, month, months.monthrange(year, month)[1])
            result.append(Deadline(day, f"«{words}» — последний день периода, {day:%d.%m.%Y}", spans=(m.span(),)))
    return result


def _unclear(flat: str, weak: list[str], field: bool) -> Deadline:
    """Даты нет. Различаем: не читается, постоянное поручение, слова вместо даты, срок не указан вовсе."""
    if m := CONSTANT.search(flat):
        return Deadline(problem=f"поручение постоянное («{m.group().strip()}»), нужна дата ближайшего отчёта")
    for pattern in BROKEN:
        if m := pattern.search(flat):
            return Deadline(problem=f"дата не читается: {m.group().strip()}")
    if m := NO_DATE.search(flat) or MONTH_ONLY.search(flat):
        return Deadline(problem=f"вместо даты указано «{' '.join(m.group().split())}»")
    if weak:
        return Deadline(problem=f"дата «{weak[0]}» есть, но не сказано, что это срок")
    if field and flat.strip(" .-–—"):
        return Deadline(problem=f"срок не читается: {flat.strip()}")
    return Deadline()
