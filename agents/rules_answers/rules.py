"""Поиск пункта под вопрос (BM25), три исхода, расхождения между документами и повторы. Без файлов и сети."""

from __future__ import annotations

import datetime as dt
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache

from kuam_core.tables import number, plural

from .clauses import Clause
from .words import Dictionary, closest, fold, is_kazakh, stems, verbs

K1, B = 1.2, 0.4                                # обычные настройки BM25; B мал: длинный пункт не хуже короткого
NEAREST = 30                                    # среди скольких ближайших пунктов искать прямой ответ
SECTION = 0.6                                   # слово из названия главы весит меньше, чем слово самого пункта
UNKNOWN = 0.8                                   # слова, которых нет ни в одном документе, снижают уверенность
VERB = 0.5                                      # незнакомый глагол снижает её вдвое слабее
ALIKE = 0.55                                    # насколько похожи пункты двух документов, чтобы сравнивать их числа
TWIN = 0.2                                      # на столько пункт положения может отстать от такой же строки памятки
PARTS = 0.7                                     # «запись … на учебные дисциплины»: слова понятия есть, но стоят врозь
OFF_TOPIC = 0.85                                # пункт о том же, но без срока, суммы, места или определения, о которых спросили
PRICE, PAID = "#стоимость", {"#оплата", "#платное обучение"}
FOUND, CHECK, CONFLICT, NONE = "ответ найден", "похоже, проверьте", "документы расходятся", "ответ не найден"
OUTCOMES = (FOUND, CONFLICT, CHECK, NONE)


# ---------- сроки, числа и суммы ----------
_GPA = re.compile(r"(?:\bgpa\b|\bгпа\b|средн\w+ балл\w*|орташа ба\w+)[^\d.;]{0,60}(\d)[.,](\d{1,2})(?!\d)")
_MONTH = {name: i for i, names in enumerate((
    ("января", "кантар"), ("февраля", "акпан"), ("марта", "наурыз"), ("апреля", "сауир"), ("мая", "мамыр"),
    ("июня", "маусым"), ("июля", "шилде"), ("августа", "тамыз"), ("сентября", "кыркуйек"), ("октября", "казан"),
    ("ноября", "караша"), ("декабря", "желтоксан")), start=1) for name in names}
MONTHS = tuple(_MONTH)[::2]
_FORMS = {"рабочих дней": ("рабочий день", "рабочих дня", "рабочих дней"),
          "календарных дней": ("календарный день", "календарных дня", "календарных дней"),
          "месяцев": ("месяц", "месяца", "месяцев"), "лет": ("год", "года", "лет"), "часов": ("час", "часа", "часов"),
          "минут": ("минута", "минуты", "минут"), "баллов": ("балл", "балла", "баллов"), "раз": ("раз", "раза", "раз"),
          "дисциплин": ("дисциплина", "дисциплины", "дисциплин"), "кредитов": ("кредит", "кредита", "кредитов")}
_WORDS = {w: str(n) for n, names in {1: "одного один одной бир", 2: "двух два две еки", 3: "трех три уш", 4: "четырех четыре торт",
                                     5: "пяти пять бес", 6: "шести шесть алты", 7: "семи семь жети", 10: "десяти десять он",
                                     12: "двенадцати", 14: "четырнадцати", 15: "пятнадцати он бес",
                                     20: "двадцати жиырма", 30: "тридцати отыз"}.items() for w in names.split()}
_NUMBER = r"(?:\d[\d \u00a0]{0,14}(?:[.,]\d+)?|" + "|".join(sorted(_WORDS, key=len, reverse=True)) + ")"
_COUNT = rf"({_NUMBER})(?:\s*\([^)]{{0,80}}\))?(?:-[а-я]{{1,3}})?"
_UNITS = (
    ("срок", "рабочих дней", r"рабоч\w+ д(?:ень|ня|ней)|жумыс кун\w*"),
    ("срок", "календарных дней", r"календарн\w+ д(?:ень|ня|ней)|кунтизбелик кун\w*|д(?:ень|ня|ней)\b|кун(?!и\b)\w*|сут\w+"),
    ("срок", "недель", r"недел\w*|апта\w*"),
    ("срок", "месяцев", r"месяц\w*|ай(?:га|дан|ды|лык)?\b"),
    ("срок", "лет", r"(?:учебн\w+ )?(?:лет|год\w*)\b|жыл\w*"),
    ("срок", "часов", r"(?:академическ\w+ )?час\w*|(?:академиялык )?сагат\w*"),
    ("срок", "минут", r"минут\w*"),
    ("сумма", "тенге", r"тенге|тг\b|₸|kzt"),
    ("число", "%", r"%|процент\w*|пайыз\w*"),
    ("число", "баллов", r"балл\w*|балдык"),
    ("число", "раз", r"раз(?:а)?\b|рет\w*"),
    ("число", "дисциплин", r"дисциплин\w*|предмет\w*|пан\w*"),
    ("число", "кредитов", r"(?:академическ\w+ )?кредит\w*"),
)
_VALUES = [(kind, unit, re.compile(rf"(?<![\w.,:]){_COUNT}\s*(?:{names})")) for kind, unit, names in _UNITS]
_DAY = re.compile(rf"(?<!\d)(\d{{1,2}})(?:-?[а-я]{{1,3}})?\s+({'|'.join(_MONTH)})")
# «01.02» и «15.10.2026» — даты, а «2.10» и «3.12» — номера пунктов; «09.00» — время, а «2.50» — средний балл
_DAY_NUMBER = re.compile(r"(?<![\d.])(\d{1,2})\.(\d{2})\.\d{4}|(?<![\d.])(\d{1,2}\.0[1-9]|[0-3]\d\.1[0-2])(?![\d.]\d|\s*%)")
_CLOCK = re.compile(r"(?<![\d.])([01]?\d|2[0-4]):([0-5]\d)(?!\d)|(?<![\d.])(0?[7-9]|1\d|2[0-3])\.([0-5]0)(?!\d|\.\d|\s*(?:балл|%))")
_MONTHDAY = re.compile(r"(?<![\d.])(\d{1,2})(?:-?[а-я]{1,3})? числа|(?<![\d.])(\d{1,2})-кун\w*")          # «до 25 числа», «25-күнге дейін»
_REFERENCE = re.compile(r"^\s*(?:п\.\s*)?\d{1,3}(?:\.\d{1,3}){1,5}[.)]?(?=\s)|(?:\bп{1,2}\.|\bпункт\w*|\bглав\w+"
                        r"|\bстать\w+)\s*\d{1,3}(?:\.\d{1,3}){0,5}"
                        r"|\d{1,3}(?:\.\d{1,3}){1,5}\s*-?\s*тармак\w*")
_SOFT = re.compile(r"до начала|после окончания|до окончания|в период|каникул|календар\w+|в день|в любой день|числа|"
                   r"басталган|аякталган|айдын", re.I)
_WANTS = (
    ("сумма", re.compile(r"скольк\w+ (?:сто[ия]т|плат)|стоимост|\bцен[аыу]\b|какая плата|акысы|акы канша|куны|канша турады")),
    ("срок", re.compile(r"когда|(?:до|со|во) скольк\w+\b(?! (?:раз|балл|процент))|в котором часу|до какого|какого числа|\bсрок|за скольк|в течение|скольк\w+ (?:\w+ )?(?:дн|недел|месяц|лет|врем|час|"
                        r"минут|жд)|на скольк\w+(?: лет| дн| мес|$| дают)|как долго|кашан|нешеге дейин|неше (?:кун|апта|ай|сагат)|"
                        r"канша (?:кун|апта|ай|уакыт)|мерзим|нешеде|продолжительност|длительност|созыла|"
                        r"скольк\w+ (?:длит|длят|продолж|ид[уе]т|жд|рассм|дела|готов)")),
    ("число", re.compile(r"скольк|канша|неше|какой балл|каким балл|минимальн")),
    ("определение", re.compile(r"что такое|кто так(?:ой|ая|ие)|что значит|что означает|деген (?:не|ким)\b|дегенимиз")),
    ("место", re.compile(r"\bгде\b|\bкуда\b|\bадрес|как(?:ой|ом) кабинет|\bкайда|\bкай жер")),
    ("причина", re.compile(r"\bпочему\b|\bзачем\b|\bнеге\b|\bне себеп")),
)
_PLACE = re.compile(r"кабинет|\bкаб\.|\bокно\b|\bэтаж|аудитори|бухгалтери|\bархив|\bофис|\bцентр|деканат|портал|\bсайт|корпус|библиотек|\bотдел(?!ени)|канцеляри|по адресу|в системе|"
                    r"\bна кафедр|кенсе|орталык|\bбелим|гимарат|китапхана|мекенжай")
_REASON = re.compile(r"\bесли\b|\bпри\b|в связи|основани|из-за|\bза\b|себеп|байланысты")
_WHEN = re.compile(r"^(?!.*(?:пода[члтюв]|заявл|\bсрок|до как|отиниш|тапсыр|\bбер)).*(?:\bкогда|\bкашан)")
_LASTS = re.compile(r"скольк\w+ (?:\w+ )?(?:длит|длят|продолж|ид[уе]т|жд|рассм|дела|готов|времен)|как долго|"
                    r"продолжительност|длительност|созыла|канша уакыт")
_OPEN = re.compile(r"что (?:\w+ )?(?:делать|теперь|будет|дальше|грозит)|не (?:истеу|истейм|болады)|как быть")       # «Получил F, что теперь?»
_AWAY = re.compile(r"\bв (?:\w+ )?друг\w+ (?:вуз|универ|институт|колледж|учебн\w+ завед)|\bот вас\b|из вашего")
_BACK = re.compile(r"\bиз (?:\w+ )?друг\w+ (?:вуз|универ|институт|колледж|учебн\w+ завед|организац)")
_ASKED = [(unit, re.compile(rf"(?:скольк\w+|канша|неше)\s+(?:{names})")) for _, unit, names in _UNITS]
_COUNTED = re.compile(r"(?:скольк\w+|канша|неше)\s+(\w+)")
_VAGUE = set("можно нужно надо всего максимум минимум есть у в на за еще болады керек".split())     # «сколько можно …» — число любое
_NUMBERED = re.compile(rf"(?<![\w.,]){_NUMBER}\s+(\w+(?:\s+\w+)?)")
ASKS_VALUE = ("срок", "сумма", "число")
_CHAT = ((re.compile(r"\bско(?:к|ка|ко|лька)\b"), "сколько"), (re.compile(r"\b(?:когдо|када|кагда)\b"), "когда"))


def _asked(question: str) -> str:
    """Вопрос для разбора: «скока стоит» — это «сколько стоит»."""
    text = fold(question)
    for pattern, word in _CHAT:
        text = pattern.sub(word, text)
    return text


def wanted(question: str) -> str:
    """Чего ждёт вопрос: срок, сумму или число. Пусто — вопрос не о числе."""
    text = _asked(question)
    return next((kind for kind, pattern in _WANTS if pattern.search(text)), "")


@lru_cache(4096)
def values(text: str) -> dict[str, set[tuple[str, str]]]:
    """Сроки, даты, суммы и числа пункта: {«дата»: {(«09», «15»)}, «день»: {(«25», «числа»)}, «срок»: {(«3», «рабочих дней»)}}."""
    text, found = _REFERENCE.sub(" ", fold(text)), {}
    for whole, part in _GPA.findall(text):
        found.setdefault("число", set()).add((f"{whole},{part.rstrip('0') or '0'}", "GPA"))
    text = _GPA.sub(" ", text)
    for day, month in _DAY.findall(text):
        found.setdefault("дата", set()).add((f"{_MONTH[month]:02d}", f"{int(day):02d}"))
    for day, month, short in _DAY_NUMBER.findall(text):
        day, month = (day, month) if day else short.split(".")
        if 1 <= int(month) <= 12 and 1 <= int(day) <= 31:
            found.setdefault("дата", set()).add((f"{int(month):02d}", f"{int(day):02d}"))
    for hour, minute, dotted, tens in _CLOCK.findall(text):
        found.setdefault("время", set()).add((f"{int(hour or dotted):02d}", minute or tens))
    for russian, kazakh in _MONTHDAY.findall(text):
        found.setdefault("день", set()).add((str(int(russian or kazakh)), "числа"))
    taken: list[tuple[int, int]] = []
    for kind, unit, pattern in _VALUES:
        for hit in pattern.finditer(text):
            if any(a < hit.end() and hit.start() < b for a, b in taken):
                continue
            taken.append(hit.span())
            amount = _WORDS.get(hit[1], re.sub(r"[\s\u00a0]", "", hit[1]).replace(".", ","))
            weeks = unit == "недель" and amount.isdigit()                    # «2 недели» и «14 дней» — одно и то же
            found.setdefault(kind, set()).add((str(int(amount) * 7), "календарных дней") if weeks else (amount, unit))
    return found


def say(kind: str, items: set[tuple[str, str]]) -> str:
    """Значения словами: «1 февраля, 15 сентября» или «3 рабочих дня»."""
    if kind == "дата":
        return ", ".join(f"{int(day)} {MONTHS[int(month) - 1]}" for month, day in sorted(items))
    if kind == "время":
        return ", ".join(":".join(x) for x in sorted(items))
    if kind == "день":
        return ", ".join(f"{day}-е число" for day in sorted((x[0] for x in items), key=int))
    result = []
    for amount, unit in sorted(items, key=lambda x: float(x[0].replace(",", "."))):
        if unit == "GPA":
            result.append(f"GPA {amount}")
        elif unit in _FORMS and amount.isdigit():
            result.append(plural(int(amount), *_FORMS[unit]))
        else:
            result.append(f"{number(amount) if amount.isdigit() else amount} {unit}")
    return ", ".join(result)


def answers(question: str, want: str, text: str) -> bool:
    """Есть ли в пункте то, о чём спрашивают: на «когда» нужен срок, на «сколько процентов» — проценты."""
    found = values(text)
    if unit := next((u for u, pattern in _ASKED if pattern.search(_asked(question))), ""):
        days = {"недель", "календарных дней", "рабочих дней", "месяцев", "лет"}
        units = {u for s in found.values() for _, u in s}
        return unit in units or (unit in days and bool(units & days))
    if want == "срок" and _LASTS.search(_asked(question)):                 # «сколько длится»: «в период каникул» — не ответ
        return bool({"срок", "время"} & found.keys())
    if want == "срок":
        return bool({"дата", "день", "время", "срок"} & found.keys()) or bool(_SOFT.search(fold(text)))
    if want == "сумма":
        return "сумма" in found
    if want == "причина":
        return bool(_REASON.search(fold(text)))
    return bool(found) or bool(re.search(r"\d", text)) or not want


def disagree(want: str, first: str, second: str) -> tuple[str, str] | None:
    """Разные значения по одному вопросу. Если одно множество входит в другое, документы не спорят."""
    a, b = values(first), values(second)
    kinds = {"срок": ("дата", "день", "время", "срок"), "сумма": ("сумма",), "число": ("число", "срок", "сумма")}
    for kind in kinds.get(want, ("дата", "день", "время", "сумма", "срок", "число")):
        left, right = a.get(kind, set()), b.get(kind, set())
        if kind == "число":                                   # «50 баллов» и «30 %» — о разном
            units = {u for _, u in left} & {u for _, u in right}
            left, right = ({v for v in s if v[1] in units} for s in (left, right))
        one, two = ({_same_unit(*v) for v in s} for s in (left, right))
        if one and two and not one <= two and not two <= one:
            return say(kind, left), say(kind, right)
    return None


def _same_unit(amount: str, unit: str) -> tuple[str, str]:
    """«1 год» и «12 месяцев», «2 часа» и «120 минут», «24 часа» и «1 день» — одно и то же."""
    if amount.isdigit() and unit in ("лет", "часов"):
        n = int(amount)
        if unit == "лет":
            return str(n * 12), "месяцев"
        return (str(n // 24), "календарных дней") if n % 24 == 0 else (str(n * 60), "минут")
    return amount, unit


# ---------- поиск ----------
@dataclass
class Hit:
    clause: Clause
    share: float                                # какая доля смысла вопроса есть в пункте, от 0 до 1
    direct: bool = True                         # есть ли в пункте срок, сумма или определение, о которых спросили


@dataclass
class Answer:
    question: str
    row: int
    outcome: str
    hits: list[Hit]                             # лучшие пункты; для «ответ не найден» — ближайший
    terms: list[str]
    unknown: list[str]                          # слова вопроса, которых нет ни в одном документе
    reason: str = ""
    missing: list[str] = field(default_factory=list)      # слова вопроса, которых нет в лучшем пункте
    conflict: tuple[Hit, Hit, str, str] | None = None
    day: dt.date | None = None
    kazakh: bool = False

    @property
    def best(self) -> Hit | None:
        return self.hits[0] if self.hits else None


class Index:
    def __init__(self, clauses: list[Clause], book: Dictionary):
        self.clauses, self.book = clauses, book
        self.counts: list[dict[str, float]] = []
        self.guessed: set[Clause] = set()
        for c in clauses:
            count: Counter = Counter(book.terms(c.text, parts=True))
            for term in set(book.terms(c.section, parts=True)):
                count[term] += SECTION
            if PRICE not in count and "сумма" in values(c.text):          # «оплата составляет 18 500 тенге» — это о стоимости
                count[PRICE] = SECTION
                if not PAID & count.keys():
                    self.guessed.add(c)                                    # «пеня 50 тенге» — может быть и нет
            self.counts.append(count)
        self.lengths = [sum(c.values()) for c in self.counts]
        self.average = sum(self.lengths) / max(len(self.lengths), 1) or 1
        self.frequency = Counter(t for c in self.counts for t in c)
        self.vocabulary = set(self.frequency)
        self.place = {c: i for i, c in enumerate(clauses)}
        self.names = {name: set(book.terms(re.sub(r"\.\w+$", "", name), parts=True)) for name in {c.document for c in clauses}}

    def weight(self, term: str) -> float:
        n = self.frequency.get(term, 0)
        rarest = math.log(1 + (len(self.clauses) + 0.5) / 1.5)
        return math.log(1 + (len(self.clauses) - n + 0.5) / (n + 0.5)) if n else rarest * UNKNOWN

    def query(self, question: str) -> tuple[list[str], list[str], dict[str, str]]:
        """Слова вопроса, приведённые к словам документов; слова, которых там нет; что на что заменено из-за опечатки."""
        known, unknown, changed = [], [], {}
        for term in dict.fromkeys(self.book.terms(question)):
            if term.isdigit():                              # «средний балл 1,9»: ищем по теме, а не по числу
                continue
            if term in self.vocabulary:
                known.append(term)
            elif (near := self.book.misspelled(term)) in self.vocabulary or (near := closest(term, self.vocabulary)):
                known.append(near)
                changed[near] = term
            else:
                unknown.append(term)
        return list(dict.fromkeys(known)), unknown, changed

    def spelled(self, question: str, terms: list[str]) -> list[str]:
        """Слова вопроса в том виде, в каком их написал студент. Для выражений из нескольких слов — название понятия."""
        words = {tuple(self.book.terms(w)): w if w.isupper() else w.lower() for w in re.findall(r"[^\W_]+", question)}
        return [words.get((t,), t.lstrip("#")) for t in terms]

    def search(self, known: list[str], unknown: list[str], question: str) -> list[Hit]:
        """Ближайшие пункты по убыванию. Доля = BM25 пункта / BM25 пункта средней длины, где есть каждое слово вопроса."""
        action = verbs(question)
        total = sum(self.weight(t) * (VERB if t in action and t in unknown else 1) for t in [*known, *unknown])
        if not known or not total:
            return []
        hits, want = [], wanted(question)
        for clause, count, length in zip(self.clauses, self.counts, self.lengths):
            score = full = 0.0
            for term in known:
                parts = self.book.parts.get(term)
                if n := count.get(term) or (PARTS if parts and parts <= count.keys() else 0):
                    value = self.weight(term) * n * (K1 + 1) / (n + K1 * (1 - B + B * length / self.average))
                    full += value
                    score += min(value, self.weight(term) * 1.15)      # повтор одного слова не заменяет другое
            if score:
                hits.append((min(score / total, 1.0), full, clause))
        best = []
        for share, full, clause in sorted(hits, key=lambda h: (-h[0], -h[1]))[:NEAREST]:
            direct = self._answers(question, want, known, clause)
            best.append((share if direct else share * OFF_TOPIC, full, direct, clause))
        return [Hit(clause, share, direct) for share, _, direct, clause in sorted(best, key=lambda h: (-h[0], -h[1]))]

    def alike(self, a: Clause, b: Clause) -> float:
        """Какая доля смысла более короткого пункта есть в другом. Ноль, если у каждого своя тема: перевод и апелляция."""
        first, second = (self._topic(c) for c in (a, b))
        if first - second and second - first:
            return 0.0
        x, y = ({t for t in self.counts[self.place[c]] if not t.isdigit()} for c in (a, b))
        total = lambda terms: sum(map(self.weight, terms))
        return total(x & y) / (min(total(x), total(y)) or 1)

    def _topic(self, clause: Clause) -> set[str]:
        sentence = re.split(r"(?<=[^\W\d]{2}[.!?])\s+", clause.text, maxsplit=1)[0]
        return {t for t in self.book.terms(sentence, kazakh=is_kazakh(clause.text)) if t.startswith("#")}

    def _answers(self, question: str, want: str, known: list[str], clause: Clause) -> bool:
        if want == "определение":
            return self._defines(clause, known)
        asked, said = _asked(question), fold(clause.text)
        if _AWAY.search(asked) and _BACK.search(said) and not _AWAY.search(said):       # ушёл в другой вуз, а пункт — о приёме
            return False
        if want == "место" or (want == "срок" and _WHEN.search(asked)):                 # «когда летний семестр», а срок — у записи на него
            about = next((t for t in self.book.terms(clause.text, kazakh=is_kazakh(clause.text)) if not t.isdigit()), None)
            if about and about not in known:
                return False
        if want == "место":                                    # «где библиотека»: само слово «библиотека» — ещё не адрес
            return any(not set(known) & set(self.book.terms(re.match(r"\w*", said[hit.start():])[0]))
                       for hit in _PLACE.finditer(said))
        counted = _COUNTED.search(asked)
        if want != "число" or not counted or any(p.search(asked) for _, p in _ASKED):
            return answers(question, want, clause.text)
        if counted[1] in _VAGUE or verbs(counted[1]):
            return answers(question, want, clause.text)
        noun = {*self.book.terms(counted[1]), *stems(counted[1])}   # «сколько дипломов» → «два диплома», а не «30 дней»
        return any(noun & {*self.book.terms(hit[1]), *stems(hit[1])} for hit in _NUMBERED.finditer(said))

    def missing(self, clause: Clause, terms: list[str]) -> list[str]:
        """Слова вопроса, которых нет ни в пункте, ни в названиях главы и документа. «Стипендия магистрантам» — не «стипендия»."""
        count = self.counts[self.place[clause]].keys() | self.names[clause.document]
        if clause in self.guessed:
            count = count - {PRICE}
        return [t for t in terms if t not in count and not (t in self.book.parts and self.book.parts[t] <= count)]

    def _defines(self, clause: Clause, known: list[str]) -> bool:
        """Пункт начинается с самого понятия: «26) транскрипт — документ, …»."""
        opening, dash, _ = re.sub(r"\s[-–—]\s?|\)[-–—]\s", "|", clause.text, count=1).partition("|")
        whole, short = ({t for t in self.book.terms(text, kazakh=is_kazakh(clause.text)) if not t.isdigit()}
                        for text in (opening, re.sub(r"\([^()]*\)", "", opening)))
        return bool(dash) and set(known) <= whole and len(short) <= len(known) + 2


@dataclass(frozen=True)
class Limits:
    found: float                                # с этой доли показываем ответ
    check: float                                # с этой доли показываем варианты
    gap: float                                  # второй пункт ближе этого — выбирает человек


def answer(question: str, row: int, index: Index, limits: Limits) -> Answer:
    """Готовый ответ — только когда в пункте есть все важные слова вопроса и то, о чём спросили. Иначе выбирает человек."""
    known, unknown, changed = index.query(question)
    hits = _without_copies(index.search(known, unknown, question))
    result = Answer(question, row, NONE, hits[:1], known + unknown, unknown)
    if not hits or hits[0].share < limits.check:
        return result
    want, best = wanted(question), hits[0]
    result.missing = index.missing(best.clause, result.terms)
    sure = best.share >= limits.found and not result.missing
    if sure and best.direct and want in ASKS_VALUE and (clash := _clash(want, hits, index, limits)):
        result.outcome, result.hits, result.conflict = CONFLICT, list(clash[:2]), clash
        return result
    twins = [h for h in hits[1:] if h.clause.document != best.clause.document
             and (index.alike(h.clause, best.clause) >= ALIKE or _translation(h.clause, best.clause))]
    rival = next((h for h in hits[1:] if h not in twins), None)              # то же самое в другой бумаге — не второй ответ
    if not best.clause.place.startswith("п. "):                              # пункт положения важнее строки в памятке
        official = next((h for h in twins if h.clause.place.startswith("п. ") and h.direct
                         and not index.missing(h.clause, result.terms) and h.share >= max(limits.found, best.share - TWIN)), None)
        if official and sure and best.direct:
            best = official
    if native := next((h for h in twins if _translation(h.clause, best.clause) and h.direct and h.share >= limits.found
                       and is_kazakh(h.clause.text) == is_kazakh(question) and not index.missing(h.clause, result.terms)), None):
        best = native                                                        # у документа две версии: цитата на языке вопроса
    result.hits = [best]
    if result.missing:
        words = [f"«{w}»" for w in index.spelled(question, [changed.get(t, t) for t in result.missing])[:3]]
        result.reason = f"в пункте нет {'слова' if len(words) == 1 else 'слов'} {', '.join(words)}"
    elif not best.direct:
        result.reason = "пункт о том же, но прямого ответа в нём не видно"
    elif best.share < limits.found:
        result.reason = f"совпадение {best.share * 100:.0f}\u00a0% при пороге {limits.found * 100:.0f}\u00a0%"
    elif len(result.terms) == 1 and not want and not _OPEN.search(_asked(question)):
        result.reason = "совпала только тема вопроса"
    elif rival and hits[0].share - rival.share < limits.gap:
        result.reason = "подходят два пункта"
    elif clash := _clash("", hits, index, limits):                           # о сроке не спросили, но в цитате он спорный
        result.outcome, result.hits, result.conflict = CONFLICT, list(clash[:2]), clash
        return result
    else:
        result.outcome = FOUND
        return result
    result.outcome, result.hits = CHECK, hits[:2]
    return result


def _clash(want: str, hits: list[Hit], index: Index, limits: Limits) -> tuple[Hit, Hit, str, str] | None:
    """Два пункта из разных документов почти об одном и том же, а сроки, суммы или числа в них разные."""
    near = [h for h in hits[:8] if h.share >= max(limits.check, hits[0].share * 0.6)]
    pairs = [(index.alike(a.clause, b.clause), -i, a, b) for i, a in enumerate(near) for b in near[i + 1:]
             if a.clause.document != b.clause.document and hits[0].share - a.share < limits.gap]
    for alike, _, a, b in sorted(pairs, key=lambda p: p[:2], reverse=True):         # третий документ тоже может спорить
        if alike >= ALIKE and (differ := disagree(want, a.clause.text, b.clause.text)):
            return a, b, *differ
    return None


def _translation(a: Clause, b: Clause) -> bool:
    """Русская и казахская версии одного документа: тот же номер пункта и те же сроки и числа."""
    if a.document == b.document or a.place != b.place or not a.place.startswith("п. ") or is_kazakh(a.text) == is_kazakh(b.text):
        return False
    return values(a.text).keys() == values(b.text).keys() and disagree("", a.text, b.text) is None


def _without_copies(hits: list[Hit]) -> list[Hit]:
    """Один и тот же текст в двух файлах — не два варианта."""
    seen, result = set(), []
    for h in hits:
        key = re.sub(r"\W+", "", re.sub(r"^\D{0,3}[\d.]+", "", h.clause.text.lower()))
        if key not in seen:
            seen.add(key)
            result.append(h)
    return result


def spread(answers: list[Answer]) -> None:
    """Если пункт спорит с другим документом в одном вопросе, осторожность нужна и в остальных ответах из него."""
    known = {h.clause: a.conflict for a in answers if a.conflict for h in a.conflict[:2]}
    for a in answers:
        if a.outcome == FOUND and a.best.clause in known:
            a.outcome, a.conflict = CONFLICT, known[a.best.clause]
            a.hits = list(a.conflict[:2])


# ---------- повторы ----------
@dataclass
class Group:
    answers: list[Answer] = field(default_factory=list)

    @property
    def first(self) -> Answer:
        return self.answers[0]

    @property
    def size(self) -> int:
        return len(self.answers)


def group(items: list[Answer]) -> list[Group]:
    """Собрать вопросы об одном: тот же пункт или те же слова. Чаще спрашивают — выше."""
    groups: list[Group] = []
    for item in items:
        place = next((g for g in groups if _same(g.first, item)), None)
        if place is None:
            groups.append(place := Group())
        place.answers.append(item)
    return sorted(groups, key=lambda g: -g.size)


def _same(a: Answer, b: Answer) -> bool:
    if a.outcome != b.outcome:
        return False
    if a.outcome in (FOUND, CONFLICT) and a.best.clause == b.best.clause:
        return True
    if any(t.startswith("#") for t in {*a.unknown} & {*b.unknown}):          # одна и та же тема, которой нет в правилах
        return True
    x, y = set(a.terms), set(b.terms)
    return bool(x & y) and len(x & y) / len(x | y) >= 0.5
