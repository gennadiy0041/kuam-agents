"""Правила научного профиля: повторы, авторы, привязка к вузу. Чистые функции без файлов и сети."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from fractions import Fraction
from functools import lru_cache
from urllib.parse import unquote

OPENALEX = "OpenAlex"
OK, FIX, PUBLISHER, CHECK, UNKNOWN, PENDING, FOREIGN = STATES = (
    "привязана верно", "исправить в базе", "вуза нет в статье", "проверить вручную", "не проверено",
    "ждёт ответа автора", "не относится к вузу")

CYRILLIC = dict(zip("абвгдезийклмнопрстуфхцчшщъыьэюяәғқңөұүһіж", (
    "a b v g d e z i i k l m n o p r s t u f h ts ch sh sh - i - e iu ia a g k n o u u h i zh").split()))
# Одна фамилия латиницей пишется по-разному: Zhaqsybekov, Jaksibekov, Dzhaksybekov.
SPELLING = ((r"^j(?=[aeiou])", "zh"), ("shch", "sh"), ("dzh", "zh"), ("kh", "h"), ("gh", "g"), ("ph", "f"), ("q", "k"),
            ("x", "ks"), ("w", "v"), ("[yj]", "i"), ("^ie", "e"), (r"(.)\1+", r"\1"))
# После этих слов название продолжается: «Областной университет имени …», «Example University of …».
CONTINUED = {"of", "named", "имени", "им"}
# С этих слов начинается подразделение, а не чужое название: «Example University School of Medicine».
UNITS = {"school", "faculty", "department", "institute", "college", "center", "centre", "школа", "факультет", "кафедра",
         "институт", "колледж", "центр", "мектебі", "факультеті", "кафедрасы", "институты", "колледжі", "орталығы"}


@dataclass(eq=False)
class Record:
    """Строка одной выгрузки. raw — аффилиации как в статье; orgs — организации базы, None — такой колонки нет."""
    base: str
    title: str
    year: int | None
    place: str
    key: str = ""
    doi: str = ""
    names: list[tuple[str, str]] = field(default_factory=list)      # имя и ORCID, если он известен
    orcids: set[str] = field(default_factory=set)
    raw: list[str] = field(default_factory=list)
    orgs: list[str] | None = None
    journal: str = ""
    issn: str = ""
    kind: str = ""
    link: str = ""


@dataclass(frozen=True)
class OrgName:
    text: str
    language: str = ""
    active: bool = True
    official: bool = False


@dataclass(eq=False)
class Person:
    code: str
    name: str
    name_kk: str = ""
    latin: tuple[str, ...] = ()
    department: str = ""
    orcid: str = ""
    since: int | None = None
    until: int | None = None

    def worked_in(self, year: int | None) -> bool:
        return year is None or (self.since or year) <= year <= (self.until or year)


@dataclass(eq=False)
class Match:
    person: Person
    sure: bool                  # совпал ORCID или автор ответил «моя»
    refused: bool = False       # автор ответил «не моя»
    seen: str = ""              # как автор записан в базе
    why: str = ""


@dataclass
class Setup:
    """С чем сравнивать: написания вуза, порог сходства, подсказки ИИ, загружен ли список авторов."""
    names: list[OrgName]
    title_min: Fraction
    guesses: dict[str, str] = field(default_factory=dict)       # строка аффилиации → предполагаемое название
    has_people: bool = True
    others: list[set[str]] = field(default_factory=list)        # слова чужих организаций, в чьём имени есть имя вуза


@dataclass(eq=False)
class Fix:
    """Одна заявка: база, строка аффилиации из статьи и организации, которые база показывает сейчас."""
    record: Record
    text: str
    text_place: str
    now: tuple[str, ...]


@dataclass(eq=False)
class Work:
    records: list[Record] = field(default_factory=list)
    matches: list[Match] = field(default_factory=list)
    fixes: list[Fix] = field(default_factory=list)
    names: set[OrgName] = field(default_factory=set)            # написания вуза в строках аффилиации
    state: str = ""
    reason: str = ""
    ours: bool = False

    def first(self, name: str):
        return next((getattr(r, name) for r in self.records if getattr(r, name)), "")

    @property
    def title(self) -> str:
        return self.records[0].title

    @property
    def year(self) -> int | None:
        return self.first("year") or None

    @property
    def id(self) -> str:
        """Номер работы для реестра и ответов авторов: DOI, номер в базе или отпечаток названия, года и автора."""
        names = self.records[0].names
        author = max((word for word, _ in name_words(names[0][0])), key=len, default="") if names else ""
        mark = hashlib.sha256(f"{plain(self.title)}|{self.year}|{author}".encode()).hexdigest()[:10]
        return self.first("doi") or self.first("key") or f"T-{mark}"

    @property
    def ids(self) -> set[str]:
        return {work_key(v) for r in self.records for v in (r.doi, r.key) if v} | {work_key(self.id)}

    @property
    def link(self) -> str:
        doi = self.first("doi")
        return f"https://doi.org/{doi}" if doi else self.first("link")

    @property
    def places(self) -> str:
        return "; ".join(r.place for r in self.records)

    @property
    def asked(self) -> list[Match]:
        return [m for m in self.matches if not m.sure and not m.refused]


# ---------- сравнение текстов ----------
def clean_doi(value: str) -> str:
    """«https://doi.org/10.1/A», «doi:10.1/a» и «10.1/A» — один и тот же номер."""
    found = re.search(r"10\.\d{4,9}/[^\s\"']+", re.sub("[\u200b-\u200d\u2060\ufeff\u00ad]", "", unquote(value)))
    doi = found.group(0).rstrip(".,;").lower() if found else ""
    return doi.rstrip(")") if doi.count(")") > doi.count("(") else doi


def clean_orcid(value: str) -> str:
    found = re.search(r"\d{4}-\d{4}-\d{4}-\d{3}[\dXx]", value)
    return found.group(0).upper() if found else ""


def work_key(value: str) -> str:
    return clean_doi(value) or value.strip().rstrip("/").rsplit("/", 1)[-1].casefold()


@lru_cache(maxsize=100_000)
def plain(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold().replace("ё", "е")))


@lru_cache(maxsize=200_000)
def likeness(a: str, b: str) -> Fraction:
    """Доля совпавших букв в процентах, без округления."""
    blocks = SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
    return Fraction(200 * sum(x.size for x in blocks), len(a) + len(b))


letter_set = lru_cache(maxsize=200_000)(frozenset)


def alike(a: str, b: str, threshold: Fraction) -> bool:
    """Порог включается. Точное сравнение медленное, поэтому сначала оценка сверху: сколько букв могло совпасть."""
    if a == b:
        return True
    need = threshold.numerator * (len(a) + len(b))
    share = 200 * threshold.denominator
    if share * min(len(a) - len(letter_set(a) - letter_set(b)), len(b) - len(letter_set(b) - letter_set(a))) < need:
        return False
    return share * sum((Counter(a) & Counter(b)).values()) >= need and likeness(a, b) >= threshold


def same_title(a: str, b: str, threshold: Fraction) -> bool:
    """Допустимы только опечатки: «азотных» и «калийных удобрений» или «часть 1» и «часть 2» — разные работы."""
    a, b = plain(a), plain(b)
    if not a or not alike(a, b, threshold):
        return False
    first, second = a.split(), b.split()
    changes = SequenceMatcher(None, first, second, autojunk=False).get_opcodes()
    return all(_typo("".join(first[a1:a2]), "".join(second[b1:b2])) for _, a1, a2, b1, b2 in changes)


def _typo(a: str, b: str) -> bool:
    return a == b or (a[:1] == b[:1] and not re.search(r"\d|^[ivx]+$", a + b) and likeness(a, b) >= 75)


# ---------- имена ----------
@lru_cache(maxsize=100_000)
def fold(word: str) -> str:
    """Привести слово к одной латинице: «Жақсыбеков», «Zhaksybekov» и «Jaqsybekov» становятся почти одинаковыми."""
    base = "".join(c for c in unicodedata.normalize("NFKD", word.casefold()) if not unicodedata.combining(c))
    text = "".join(CYRILLIC.get(c, c) for c in base).replace("-", "")
    for pattern, other in SPELLING:
        text = re.sub(pattern, other, text)
    return text


@lru_cache(maxsize=100_000)
def name_words(name: str) -> tuple[tuple[str, bool], ...]:
    """«Primerov, I.O.» → (primerov, слово), (i, инициал), (o, инициал)."""
    name = re.sub(r"\(.*?\)|['’ʹʼ`]", "", name)
    words = []
    for raw in re.findall(r"[^\W\d_]+\.?", name):
        letters = raw.rstrip(".")
        # «Primerov IO» — инициалы, а «КИМ Алексей» — фамилия.
        if words and letters.isupper() and 1 < len(letters) <= (2 if name.isupper() else 3):
            words += [(fold(c), True) for c in letters]
        else:
            words.append((fold(letters), raw != letters or len(letters) == 1))
    return tuple(word for word in words if word[0])             # от «ъ» и «ь» после замены ничего не остаётся


def _same_word(a: tuple[str, bool], b: tuple[str, bool], threshold: Fraction) -> bool:
    if a[1] or b[1]:
        return a[0].startswith(b[0]) or b[0].startswith(a[0])
    if a[0] + "a" == b[0] or b[0] + "a" == a[0]:                # Примеров и Примерова — разные люди
        return False
    return alike(a[0], b[0], threshold)


def fits(seen: tuple, variant: tuple, surname: int, threshold: Fraction) -> bool:
    """Все слова имени из базы нашлись в варианте, и среди них есть фамилия целиком."""
    left, found = list(range(len(variant))), False
    for word in sorted(seen, key=lambda w: w[1]):
        # Слово ищет сначала слово, а инициал — инициал: иначе в «A. Abayev» фамилия совпадёт с «A.».
        order = sorted(left, key=lambda i: variant[i][1] != word[1])
        hit = next((i for i in order if _same_word(word, variant[i], threshold)), None)
        if hit is None:
            return False
        left.remove(hit)
        found |= hit == surname and not word[1] and not variant[hit][1]
    return found and len(seen) > 1


def same_author(a: str, b: str, threshold: Fraction) -> bool:
    short, long = sorted((name_words(a), name_words(b)), key=len)
    return any(fits(short, long, i, threshold) for i in range(len(long)))


class Finder:
    """Поиск автора вуза по имени из базы: порядок слов, алфавит и сокращения могут отличаться."""

    def __init__(self, people: list[Person], threshold: Fraction):
        self.people, self.threshold = {p.code: p for p in people}, threshold
        self.by_orcid = {p.orcid: p for p in people if p.orcid}
        self._index, self._cache = defaultdict(lambda: defaultdict(list)), {}      # первая буква → фамилия → варианты
        for person in people:
            for words, surname in self._variants(person):
                self._index[words[surname][0][:1]][words[surname][0]].append((words, surname, person))

    @staticmethod
    def _variants(person: Person):
        cyrillic = [w for w in (name_words(person.name), name_words(person.name_kk)) if w]
        yield from ((words, 0) for words in cyrillic)
        for words in filter(None, map(name_words, person.latin)):
            # Латиницей пишут и «Ilya Primerov», и «Primerov Ilya»: фамилия — слово, похожее на русскую.
            surname = cyrillic[0][0][0] if cyrillic else words[0][0]
            yield words, max(range(len(words)), key=lambda i: likeness(words[i][0], surname))

    def find(self, name: str) -> list[Person]:
        if name not in self._cache:
            seen, found = name_words(name), []
            for word in (w for w, initial in seen if not initial):
                same = (v for surname, v in self._index[word[:1]].items() if alike(word, surname, self.threshold))
                for words, place, person in (variant for variants in same for variant in variants):
                    if person not in found and fits(seen, words, place, self.threshold):
                        found.append(person)
            self._cache[name] = found
        return self._cache[name]


# ---------- повторы, авторы, привязка ----------
def merge(records: list[Record], title_min: Fraction, name_min: Fraction) -> list[Work]:
    """Убрать повторы: по DOI, а без него — по названию, году и первому автору."""
    by_doi: dict[str, Work] = {}
    for r in records:
        if r.doi:
            by_doi.setdefault(r.doi, Work()).records.append(r)
    works, index = list(by_doi.values()), defaultdict(list)
    for work in works:
        for key in {key for r in work.records for key in _merge_keys(r)}:
            index[key].append(work)
    for r in (r for r in records if not r.doi):
        near = (w for key in _merge_keys(r) for w in index[key])
        twin = next((w for w in near if _same_work(r, w.records[0], title_min, name_min)), None)
        if twin is None:
            twin = Work()
            works.append(twin)
            for key in _merge_keys(r):
                index[key].append(twin)
        twin.records.append(r)
    return sorted(works, key=lambda w: (-(w.year or 0), plain(w.title)))


def _merge_keys(r: Record) -> set[tuple]:
    """Год и первые буквы имени первого автора: сравнивать каждую работу с каждой слишком долго."""
    return {(r.year, word[:1]) for word, initial in name_words(r.names[0][0]) if not initial} if r.names else set()


def _same_work(a: Record, b: Record, title_min: Fraction, name_min: Fraction) -> bool:
    return bool(a.names and b.names) and same_author(a.names[0][0], b.names[0][0], name_min) \
        and same_title(a.title, b.title, title_min)


def link_people(work: Work, finder: Finder, decisions: dict[str, list[tuple[int, str, bool]]]) -> None:
    """Ответ автора важнее ORCID, ORCID важнее имени. Совпадение только по имени — всегда вопрос автору."""
    given = sorted(answer for key in work.ids for answer in decisions.get(key, []))     # поздний ответ — последний
    answers = {code: mine for _, code, mine in given}
    for code, mine in answers.items():
        if code in finder.people:
            work.matches.append(Match(finder.people[code], mine, not mine))
    for orcid in sorted({o for r in work.records for o in r.orcids}):
        person = finder.by_orcid.get(orcid)
        if person and person.code not in answers:
            work.matches.append(Match(person, True))
    known = {m.person.code: m for m in work.matches}
    for name, orcid in (pair for r in work.records for pair in r.names):
        found = finder.find(name)
        if any(p.code in known and known[p.code].sure for p in found):
            continue
        for person in (p for p in found if p.code not in known):
            known[person.code] = Match(person, False, seen=name, why=_doubt(person, orcid, len(found)))
            work.matches.append(known[person.code])


def _doubt(person: Person, orcid: str, candidates: int) -> str:
    if orcid:
        return f"совпало только имя, в базе другой ORCID: {orcid}" if person.orcid else \
            f"совпало только имя, в базе указан ORCID {orcid}, а в списке вуза его нет"
    if candidates > 1:
        return "имя подходит нескольким авторам из списка"
    return "совпало только имя, ORCID в базе нет"


def find_name(text: str, names: list[OrgName]) -> OrgName | None:
    """Самое длинное из известных написаний, которое целиком стоит в строке аффилиации."""
    line = f" {plain(text)} "
    return max((n for n in names if f" {plain(n.text)} " in line), key=lambda n: len(n.text), default=None)


def is_ours(org: str, names: list[OrgName]) -> bool:
    """Название в базе сравнивается целиком: «Example University Hospital» — другая организация."""
    known = {plain(n.text) for n in names}
    return plain(org) in known or any(plain(part) in known for part in re.split(r"[;,(]", org))


def namesakes(works: list[Work], names: list[OrgName]) -> list[set[str]]:
    """Чужие организации из выгрузок, в чьё название входит название вуза."""
    orgs = {o for w in works for r in w.records for o in r.orgs or [] if o and not is_ours(o, names)}
    return [set(plain(o).split()) for o in orgs if find_name(o, names)]


def longer_name(text: str, name: OrgName, orgs: list[str], others: list[set[str]]) -> str:
    """Часть строки, где имя вуза стоит внутри более длинного: «George Washington University» — другой вуз."""
    inside = plain(name.text)
    part = next((p for p in re.split(r"[,;()|]", text) if f" {inside} " in f" {plain(p)} "), "")
    before, _, after = f" {plain(part)} ".partition(f" {inside} ")
    left, right = before.split()[-1:], after.split()[:1]
    if left == ["атындағы"] or CONTINUED & set(right):
        return part.strip()
    near, own = {w for w in left + right if len(w) > 3} - UNITS, set(inside.split())     # без «the», «of» и «и»
    shown = [set(plain(org).split()) for org in orgs]
    if near and any(own <= words or near & words and {w for w in own & words if len(w) > 3} for words in shown):
        return part.strip()
    return part.strip() if any(near & words for words in others) else ""


def similar_part(text: str, names: list[OrgName], threshold: Fraction) -> str:
    """Часть строки, похожая на название вуза: опечатка или написание, которого нет в списке."""
    known = [plain(n.text) for n in names if len(plain(n.text)) > 6]        # сокращения похожи на что угодно
    return next((part.strip() for part in re.split(r"[,;()|]", text)
                 if part.strip() and any(alike(plain(part), k, threshold) for k in known)), "")


def judge(work: Work, setup: Setup) -> None:
    """Определить состояние привязки и записать его вместе с причиной."""
    found = [(r, s, n) for r in work.records for s in r.raw if (n := find_name(s, setup.names))]
    orgs = [o for r in work.records for o in r.orgs or [] if not is_ours(o, setup.names)]
    longer = {s: longer_name(s, n, orgs, setup.others) for _, s, n in found}
    named = [(r, s) for r, s, _ in found if not longer[s]]
    linked = [r for r in work.records if any(is_ours(o, setup.names) for o in r.orgs or [])]
    work.names = {n for _, s, n in found if not longer[s]}
    if named:
        work.state, work.reason = _judge_named(work, named, linked)
    elif found:
        work.state = CHECK
        work.reason = f"название «{next(iter(longer.values()))}» длиннее, чем в списке: возможно, это другой вуз"
    else:
        work.state, work.reason = _judge_unnamed(work, setup, bool(linked))
    sure = any(m.sure for m in work.matches)
    work.ours = bool(named) or work.state == PUBLISHER or (work.state == UNKNOWN and (sure or bool(linked)))


def _judge_named(work: Work, named: list[tuple[Record, str]], linked: list[Record]) -> tuple[str, str]:
    good = {r.base for r in linked}
    wrong = {r.base: r for r in work.records if r.orgs is not None and r.base not in good}
    if wrong and work.matches and all(m.refused for m in work.matches):
        return CHECK, "в статье указан вуз, но автор ответил «не моя»"
    if wrong:
        work.fixes = [_fix(r, named) for r in wrong.values()]
        return FIX, "; ".join(f"{f.record.base}: {shown_now(f.now)}" for f in work.fixes)
    if linked:
        return OK, "вуз указан в статье и в базе"
    return UNKNOWN, f"вуз в статье указан, но в выгрузке {work.records[0].base} нет организации из базы"


def _fix(record: Record, named: list[tuple[Record, str]]) -> Fix:
    """Строка берётся из той же записи; если её там нет — из повтора этой работы в другой выгрузке."""
    source, text = next(((r, s) for r, s in named if r is record), named[0])
    orgs = record.orgs
    # Организацию именно этого автора можно узнать, только если у каждого автора своё место в ячейке.
    if source is record and record.base == OPENALEX and len(record.raw) == len(orgs) == len(record.names):
        orgs = [orgs[record.raw.index(text)]]
    now = dict.fromkeys(o.strip() for org in orgs for o in org.split(";") if o.strip())
    return Fix(record, text, source.place, tuple(now))


def shown_now(orgs: tuple[str, ...], limit: int = 3) -> str:
    if not orgs:
        return "организация не указана"
    listed = ", ".join(f"«{o}»" for o in orgs[:limit]) + (f" и ещё {len(orgs) - limit}" if len(orgs) > limit else "")
    return f"указана {listed}" if len(orgs) == 1 else f"вуза нет среди организаций работы: {listed}"


def _judge_unnamed(work: Work, setup: Setup, linked: bool) -> tuple[str, str]:
    strings = [s for r in work.records for s in r.raw if s]
    sure = [m.person for m in work.matches if m.sure]
    for text in strings:
        if part := similar_part(text, setup.names, setup.title_min):
            return CHECK, f"«{part}» похоже на название вуза, но такого написания нет в списке"
        if text in setup.guesses:
            return CHECK, f"ИИ предположил, что «{setup.guesses[text]}» — название вуза"
    if strings and linked:
        return CHECK, "в базе работа числится за вузом, а в строке из статьи вуза нет"
    if work.asked and not sure:
        return PENDING, "автор совпал только по имени"
    if not strings:
        return UNKNOWN, "в выгрузке нет строки аффилиации"
    if any(p.worked_in(work.year) for p in sure):
        return PUBLISHER, "автор из списка вуза, но вуз в статье не указан"
    if sure:
        return FOREIGN, f"вышла в {work.year} году, когда автор по списку не работал в вузе"
    if work.matches:
        return FOREIGN, "автор ответил «не моя»"
    if not setup.has_people:
        return UNKNOWN, "названия вуза в статье нет, а список авторов не загружен"
    return FOREIGN, "нет ни названия вуза, ни авторов из списка"


def checked_guesses(answer: dict | None, strings: list[str]) -> dict[str, str]:
    """Принять от ИИ только те подсказки, где номер строки существует, а цитата в ней действительно есть."""
    found = {}
    items = answer.get("matches") if isinstance(answer, dict) else None
    for item in items if isinstance(items, list) else []:
        number, quote = (item.get("id"), str(item.get("quote", "")).strip()) if isinstance(item, dict) else (None, "")
        if type(number) is int and 1 <= number <= len(strings) and len(quote) > 3 and quote in strings[number - 1]:
            found[strings[number - 1]] = quote
    return found


# ---------- сводки ----------
def same_titles(works: list[Work]) -> list[list[Work]]:
    """Одинаковые названия с разными DOI: препринт и статья или повтор, решает сотрудник."""
    groups = defaultdict(list)
    for work in works:
        groups[plain(work.title)].append(work)
    return [g for g in groups.values() if len(g) > 1]


def compare(works: list[Work], rows: list[Record], threshold: Fraction
            ) -> tuple[list[Work], list[Record], list[tuple[Record, Work]]]:
    """Сверка с реестром вуза: чего нет в реестре, чего нет в выгрузках, у каких работ другой год."""
    by_doi = {r.doi: w for w in works for r in w.records if r.doi}
    by_title = {plain(w.title): w for w in works}
    by_year, seen, absent, shifted = defaultdict(list), set(), [], []
    for work in works:
        by_year[work.year].append(work)
    for row in rows:
        pool = by_year[row.year] if row.year else works
        found = by_doi.get(row.doi) or next((w for w in pool if same_title(w.title, row.title, threshold)), None)
        if not found and (found := by_title.get(plain(row.title))):
            shifted.append((row, found))
        if found:
            seen.add(id(found))
        else:
            absent.append(row)
    return [w for w in works if w.ours and id(w) not in seen], absent, shifted


def doubtful_merges(works: list[Work]) -> list[tuple[Record, Record]]:
    """Объединённые записи, которые стоит проверить: названия не одинаковы, а при общем DOI — совсем разные."""
    pairs = [(w.records[0], r) for w in works for r in w.records[1:] if plain(r.title) != plain(w.title)]
    return [(first, r) for first, r in pairs
            if not (r.doi and r.doi == first.doi and alike(plain(r.title), plain(first.title), Fraction(50)))]


def by_departments(works: list[Work], people: list[Person], minimum: int) -> dict[str, list[Work] | None]:
    """Работы кафедр по подтверждённым авторам. Малые кафедры объединяются: их строка раскрыла бы одного человека."""
    staff = defaultdict(set)
    for p in people:
        staff[p.department or "кафедра не указана"].add(p.code)
    small = {name for name, codes in staff.items() if len(codes) < minimum}
    joint = f"Кафедры, где меньше {minimum} авторов"
    result = {name: [] for name in sorted(set(staff) - small)}
    if small:
        result[joint] = [] if sum(len(staff[n]) for n in small) >= minimum else None
    for work in works:
        names = {m.person.department or "кафедра не указана" for m in work.matches if m.sure}
        for name in {joint if n in small else n for n in names}:
            if result[name] is not None:
                result[name].append(work)
    return result


def spellings(works: list[Work], names: list[OrgName]) -> dict[OrgName, int]:
    """Сколько работ содержит каждое написание названия."""
    return {n: sum(n in w.names for w in works) for n in names}


def preferred(counts: dict[OrgName, int], language: str) -> OrgName | None:
    """Официальное написание, а если его нет — самое частое из действующих."""
    fit = [n for n in counts if n.language == language and (n.active or n.official)]
    return max(fit, key=lambda n: (n.official, counts[n]), default=None)
