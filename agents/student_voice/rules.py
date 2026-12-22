"""Правила разбора анкет: язык, темы, удаление имён, скрытие малых групп. Без файлов и сети."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, replace
from decimal import Decimal
from fractions import Fraction

from kuam_core.privacy import mask

HIDDEN = "[скрыто]"             # на месте имени в тексте
CLOSED = "скрыто"               # на месте числа в таблице
THREAT, COMPLAINT = "угроза безопасности", "жалоба на сотрудника"
NAMED, MAYBE, UNSURE = "названо имя", "слово похоже на имя", "имя не исключено"
CONTACT, STAFF = "телефон, почта или ссылка", "упомянут сотрудник"
NO_ACTION = "мера не нужна"

WORD = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)*")
LINK = re.compile(r"(?:https?://|www\.)\S+|\b[\w-]+(?:\.[\w-]+)*\.(?:kz|ru|com|org|net|me|example)\b\S*"
                  r"|\b(?:telegram|телеграм\w*|tg|тг|instagram|инстаграм\w*|инста)\W+(?=[\w.]*[\d_])[a-z][\w.]{3,}"
                  r"|(?<!\d)7\d{2}[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}(?!\d)", re.I)
_LABEL = re.compile(r"\[[А-ЯЁ]+-\d+\]")
_REPEATED = re.compile(r"\[скрыто\](?:[\s,.]*\[скрыто\])+")
_KAZAKH = set("әғқңөұүһі")
_KAZAKH_COMMON = {"жок", "жаксы", "жаман", "керек", "емес", "болса", "болады", "оте", "баяу", "кымбат", "сабак",
                  "кесте", "асхана", "тамак", "жатакхана", "китапхана"}
_SAME_LETTER = str.maketrans("ёәғқңөұүһі", "еагкноуухи")
_CASES = r"(?:тың|тің|ның|нің|дың|дің|ға|ге|қа|ке|пен|мен|бен|та|те|тан|тен|ты|ті|ды|ді)?"
_FAMILY = r"\w{2,}(?:(?:[ое]в|ин|цын)(?:а|у|ы|е|ой|ым|ом|ых)?|енко|ұлы|улы|қызы|кызы)" + _CASES
_SURNAME = re.compile(_FAMILY + r"|\w{2,}[сц]к(?:ий|ая|ого|ому|ой|ую|им|ом)")
_CERTAIN = re.compile(_FAMILY)              # «-ский» в названии вопроса обычно прилагательное
# падеж имени из списка; kk-окончания уже без казахских букв. «Болат» — имя, «болатын» — «был бы»
_ENDING = re.compile(r"(?:[аяуюеиыьй]|[оеы]й|[оеыи]м|[оеыи]х|[ое]го|[ое]му|ая|ую)?"
                     r"(?:[тнд][ыи]н|[гк][ае]|[пмб]ен|[тдн][ае]н?|[тнд][ыи])?|(?:[ое]вич|[ое]вн|улы|кызы)\w*")
_PLAIN_END = re.compile(r"\w+(?:те|ть|ся|сь|ые|ие|ше|ее)")   # «Поставьте», «Хотелось»: так имена не кончаются


def fold(text: str) -> str:
    """Нижний регистр и русские буквы вместо казахских: «кітапхана» часто набирают как «китапхана».

    Длина не меняется, поэтому найденное место совпадает с местом в исходном тексте.
    """
    return "".join(c.lower() if len(c.lower()) == 1 else c for c in text).translate(_SAME_LETTER)


def compile_words(text: str) -> re.Pattern:
    """«столов*» — начало слова, «еда» — слово целиком, «[нет]» — весь ответ целиком."""
    anywhere, whole = [], []
    for entry in (e.strip() for e in fold(text).split(",")):
        tokens = [re.escape(t).replace(r"\*", r"\w*") for t in re.split(r"[\s-]+", entry.strip("[]")) if t]
        if tokens:
            (whole if entry.startswith("[") else anywhere).append(r"[\s-]*".join(tokens))
    parts = [rf"(?<!\w)(?:{'|'.join(anywhere)})(?!\w)"] if anywhere else []
    if whole:
        parts.append(rf"^\W*(?:(?:{'|'.join(whole)})(?!\w)\W*)+$")
    return re.compile("|".join(parts) or "(?!)")


@dataclass(frozen=True)
class Theme:
    name: str
    name_kk: str
    words: re.Pattern
    unit: str

    @property
    def needs_action(self) -> bool:
        return self.unit != NO_ACTION


@dataclass(frozen=True)
class Guard:
    """Всё, что нужно для защиты ответов: признаки и известные имена."""
    threat: re.Pattern
    harmless: re.Pattern                    # «бьют по карману»: слова угрозы без угрозы
    complaint: re.Pattern
    staff: re.Pattern
    address: re.Pattern                     # «ағай», «апай»: имя стоит перед этим словом
    given: re.Pattern                       # распространённые имена
    ordinary: tuple[re.Pattern, ...]        # слова, которые точно не имена
    names: tuple[str, ...] = ()
    stems: frozenset[str] = frozenset()
    seen: frozenset[str] = frozenset()      # слова, которые в этой анкете пишут и с маленькой буквы

    def with_names(self, names: list[str]) -> "Guard":
        known = tuple(sorted({*self.names, *names}))
        stems = {re.sub(r"(?:ая|ий|ый|ой|[аяйь])$", "", w) if len(w) > 4 else w
                 for name in known for w in WORD.findall(fold(name)) if len(w) > 1}
        return replace(self, names=known, stems=frozenset(stems))

    def with_texts(self, texts: list[str]) -> "Guard":
        """Слова рядом с «преподаватель» не берём: там с маленькой буквы пишут и имена."""
        return replace(self, seen=frozenset(fold(w) for t in texts if not self.staff.search(fold(t))
                                            for w in WORD.findall(t) if w[0].islower()))

    def is_known(self, word: str) -> bool:
        """Имя из списка в любом падеже. Короткие — только с большой буквы: «кім» по-казахски «кто»."""
        low = fold(word)
        if self.given.search(low):
            return True
        return any(low[:n] in self.stems and (n > 4 or word[0].isupper()) and (n > 2 or n == len(low))
                   and _ENDING.fullmatch(low[n:]) for n in range(2, len(low) + 1))

    def is_ordinary(self, word: str) -> bool:
        low = fold(word)
        return len(word) == 1 or any(p.search(low) for p in self.ordinary)


@dataclass(frozen=True)
class Clean:
    text: str
    reasons: tuple[str, ...] = ()           # почему ответ нельзя цитировать, пока его не прочитал человек
    unsure: bool = False                    # имени не видно, но слово могло им быть: просто не цитируем

    @property
    def named(self) -> bool:
        return NAMED in self.reasons or CONTACT in self.reasons


def clean(text: str, guard: Guard, title: bool = False) -> Clean:
    """Убрать имена и контакты. title=True — название вопроса или факультета: большая буква там ещё не имя."""
    masked = mask(text)                     # сначала почта целиком, потом ссылки: иначе от адреса останется логин
    kinds = set(masked.counts())
    reasons = {CONTACT} if LINK.search(masked.text) or kinds - {"ФИО"} else set()
    if "ФИО" in kinds:
        reasons.add(NAMED)
    body = _LABEL.sub(HIDDEN, LINK.sub(HIDDEN, masked.text))
    words, spans, unsure = list(WORD.finditer(body)), [], False
    texts = ["", *(m.group() for m in words), ""]
    for i, m in enumerate(words):
        before = body[:m.start()].rstrip(" \t\"'«(—–-")
        starts = not before or before[-1] in ".!?…\n;:"
        reason = _name_reason(texts[i + 1], texts[i], texts[i + 2], starts, guard)
        if reason == MAYBE and title:
            reason = NAMED if _CERTAIN.fullmatch(_plain(texts[i + 1])) else ""
        if reason == UNSURE:
            unsure = True
        elif reason:
            reasons.add(reason)
            spans.append(m.span())
            if texts[i][:1].isupper() and words[i - 1].end() + 1 == m.start() and not guard.is_ordinary(texts[i]):
                spans.append(words[i - 1].span())    # «Данияр Выдумкин»: первое слово предложения тоже имя
    for start, end in sorted(set(spans), reverse=True):
        body = body[:start] + HIDDEN + body[end:]
    if not title and guard.staff.search(fold(text)):
        reasons.add(STAFF)
    return Clean(_REPEATED.sub(HIDDEN, body), tuple(sorted(reasons)), unsure)


def _plain(word: str) -> str:
    return word.lower().replace("ё", "е")


def _name_reason(word: str, previous: str, following: str, starts: bool, guard: Guard) -> str:
    if word == CLOSED:
        return ""
    if guard.is_known(word):
        return NAMED
    if guard.is_ordinary(word):
        return ""
    like_surname = bool(_SURNAME.fullmatch(_plain(word)))
    after_staff = bool(previous and guard.staff.search(fold(previous)))
    if not word[0].isupper():
        return (NAMED if after_staff else UNSURE) if like_surname else ""
    if after_staff:
        return NAMED
    if word.isupper() and len(word) <= 4 and not like_surname:      # сокращения: ЖОО, ЕНТ
        return ""
    if like_surname or not starts or (following and guard.address.search(fold(following))):
        return MAYBE
    return "" if fold(word) in guard.seen or _PLAIN_END.fullmatch(_plain(word)) else UNSURE


def signals(text: str, reasons: tuple[str, ...], guard: Guard) -> tuple[str, ...]:
    """Признаки, по которым ответ сначала читает уполномоченный сотрудник."""
    low, found = fold(text), []
    if guard.threat.search(guard.harmless.sub(" ", low)):
        found.append(THREAT)
    if guard.complaint.search(low) and {NAMED, MAYBE, STAFF} & set(reasons):
        found.append(COMPLAINT)
    return tuple(found)


def language(text: str) -> str:
    words = WORD.findall(text)
    kazakh = sum(bool(_KAZAKH & set(w.lower())) or fold(w) in _KAZAKH_COMMON for w in words)
    if not re.search("[а-яё]", text.lower()) and not kazakh:
        return "другой"
    return "казахский" if kazakh * 4 >= len(words) else "русский"


def find_themes(text: str, themes: list[Theme]) -> frozenset[str]:
    low = fold(text)
    return frozenset(t.name for t in themes if t.words.search(low))


def protect(counts: dict[str, int], minimum: int, hidden: frozenset[str] = frozenset()) -> frozenset[str]:
    """Какие группы скрыть, чтобы малую нельзя было вычислить вычитанием видимых из итога.

    Малые скрываются всегда. Затем к ним добавляются следующие по размеру, пока скрытых меньше двух
    или вместе их не больше, чем нужно, чтобы угадать каждую.
    """
    chosen = {g for g in hidden if g in counts} | {g for g, n in counts.items() if 0 < n < minimum}
    while chosen:
        together = sum(counts[g] for g in chosen)
        if len(chosen) > 1 and together >= minimum and together > len(chosen):
            break
        rest = sorted((n == 0, n, g) for g, n in counts.items() if g not in chosen)
        if not rest:
            break
        chosen.add(rest[0][2])
    return frozenset(chosen)


Cuts = dict[str, dict[str, set[int]]]        # разрез → группа → номера анкет
Cell = tuple[str, str]                      # (разрез, группа)


def sums(cuts: Cuts) -> list[tuple[str, list[str], Cell | None]]:
    """Все равенства, из которых малую группу можно вычесть: (разрез, его группы, чему равна их сумма).

    Группы разреза дают общий итог (None). Программы одного факультета дают ещё и размер факультета:
    если он показан в другом разрезе, скрывать нужно и внутри него. Такие равенства идут первыми.
    """
    nested = []
    for cut, groups in cuts.items():
        for other in (c for c in cuts if c != cut):
            for name, rows in cuts[other].items():
                inside = [g for g, own in groups.items() if own & rows]
                if inside and all(groups[g] <= rows for g in inside):
                    nested.append((cut, inside, (other, name)))
    return sorted(nested, key=lambda s: len(s[1])) + [(cut, list(groups), None) for cut, groups in cuts.items()]


def protect_all(cuts: Cuts, equal: list, counted: set[int], minimum: int,
                hidden: frozenset[Cell] = frozenset()) -> frozenset[Cell]:
    """protect для всех разрезов сразу. counted — анкеты, которые считают; equal — результат sums."""
    counts = {(cut, g): len(rows & counted) for cut, groups in cuts.items() for g, rows in groups.items()}
    chosen, before = set(hidden), -1
    while len(chosen) > before:
        before = len(chosen)
        for cut, groups, total in equal:
            closed = frozenset(g for g in groups if (cut, g) in chosen)
            if total not in chosen:
                closed = protect({g: counts[cut, g] for g in groups}, minimum, closed)
                if total and len(closed) == 1:          # та же группа под другим названием
                    chosen.add(total)
            elif not closed:                            # иначе скрытый итог — это сумма видимых групп
                closed = {min(groups, key=lambda g: (counts[cut, g] == 0, counts[cut, g], g))}
            chosen |= {(cut, g) for g in closed}
    return frozenset(chosen)


def average(values: list[int]) -> Fraction | None:
    return Fraction(sum(values), len(values)) if values else None


def decimal(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / Decimal(value.denominator)


def tally(groups: list[frozenset[str]]) -> Counter:
    """Сколько студентов назвали каждую тему. Один студент считается по теме один раз."""
    return Counter(name for group in groups for name in group)


def checked_suggestions(answer: dict | None, texts: list[str], themes: list[Theme], guard: Guard
                        ) -> list[tuple[str, str, int]]:
    """Слова для словаря, предложенные ИИ: (слова, тема, сколько нераспознанных ответов их содержат).

    Берём только слова, которые есть в указанном ответе, и темы из словаря. Число ответов считает код.
    Локальная модель может нарушить схему, поэтому типы проверяются и здесь.
    """
    known, result, seen = {t.name for t in themes}, [], set()
    items = answer.get("items") if isinstance(answer, dict) else None
    for item in items if isinstance(items, list) else []:
        number, words, theme = (item.get(k) if isinstance(item, dict) else None for k in ("answer", "words", "theme"))
        if type(number) is not int or not isinstance(words, str) or not isinstance(theme, str):
            continue
        words, theme = " ".join(words.split()), theme.strip()
        low = fold(words)
        found = [bool(re.search(rf"(?<!\w){re.escape(low)}", fold(t))) for t in texts]
        fits = 1 <= number <= len(texts) and len(low) > 3 and found[number - 1]
        if theme not in known:
            fresh = 3 < len(theme) <= 40 and not re.search(r"\d", theme) and not clean(theme, guard).reasons
            theme = f"новая: {theme}" if fresh else ""
        if fits and theme and low not in seen:
            seen.add(low)
            result.append((words, theme, sum(found)))
    return result
