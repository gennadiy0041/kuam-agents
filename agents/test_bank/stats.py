"""Ответы прошлого экзамена: доля верных, связь с остальным тестом, выбор вариантов в сильных и слабых работах."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from kuam_core.contract import InputError
from kuam_core.privacy import PATTERNS
from kuam_core.tables import ROW, norm, to_text

from .rules import LETTERS, TEXT, TOTAL, Issue, Item, alphabet, choice, question_id

PRIVATE_HEAD = re.compile(r"\b(?:фио|ф и о|фамилия|имя|отчество|иин|жсн|тегі|аты жөні|аты|почта|электронной почты|e ?mail|"
                          r"телефон|surname|first name|last name)\b")
PRIVATE = [pattern for kind, pattern in PATTERNS if kind in ("ИИН", "ФИО", "ПОЧТА")]
FULL_NAME = re.compile(r"[А-ЯЁӘҒҚҢӨҰҮҺІ][а-яёәғқңөұүһі]+(?:[ -][А-ЯЁӘҒҚҢӨҰҮҺІ][а-яёәғқңөұүһі]+){1,2}")
KEY_ROWS = {"ключ", "ключи", "key", "правильный ответ", "верный ответ", "дұрыс жауап", "кілт"}
UNREAD = 20                       # %: если столько ответов не читается, выводы по остальным ненадёжны
BLANKS = {"", "нет ответа", "без ответа", "н о", "жауап жоқ", "no answer"}
MARKS = {"0", "1", "+", "верно", "неверно", "true", "false", "правильно", "неправильно"}      # проверено, а не выбрано
FLAGGED = ("suspect", "reverse", "hard", "weak", "easy")


@dataclass
class Answers:
    """Работы без имён: в каждой — номер вопроса и выбранный вариант."""
    works: list[dict[str, int]] = field(default_factory=list)
    blanks: Counter = field(default_factory=Counter)
    unknown: Counter = field(default_factory=Counter)      # ответы, которых нет среди вариантов вопроса
    doubts: list[tuple[int, str]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    @property
    def unread(self) -> float:
        """Доля ответов, которые не удалось отнести к варианту, %."""
        lost, read = sum(self.unknown.values()), sum(map(len, self.works))
        return 100 * lost / (lost + read) if lost else 0


@dataclass(frozen=True)
class Limits:
    works: int                    # сколько ответов на вопрос нужно, чтобы считать статистику
    firm: int                     # с какого числа ответов вывод уже не предварительный
    others: int                   # сколько других вопросов должно быть в работе
    group: Decimal                # доля сильных и слабых работ, %
    weak: float
    good: float
    rival: float                  # с какой связи с тестом другой вариант похож на верный
    rival_share: float            # и сколько сильных работ должны его выбрать, %
    unused: float                 # вариант выбирают реже — он не работает, %
    easy: float                   # %
    mismatch: float               # у скольких вопросов связь обратная, если не подходит сам файл, %


@dataclass
class Stat:
    item: Item
    n: int
    blanks: int
    counts: list[int]
    share: float | None = None                             # доля верных, %
    link: float | None = None                              # связь ответа с результатом по остальным вопросам
    links: list[float | None] = field(default_factory=list)
    upper: list[float] = field(default_factory=list)       # доля выбравших вариант, %
    lower: list[float] = field(default_factory=list)
    upper_n: int = 0
    lower_n: int = 0
    verdict: str = "few"          # few | unread | nokey | flat | suspect | reverse | hard | easy | weak | fair | good
    rival: int | None = None
    unused: list[int] = field(default_factory=list)


# ---------- чтение ----------
def check_private(heads: list, values: list) -> None:
    for head in heads:
        if PRIVATE_HEAD.search(norm(head)):
            raise InputError(f"Файл с ответами не принят: в нём есть колонка «{to_text(head)}». Удалите ФИО, ИИН и почту, "
                             "оставьте номер попытки: проверяются вопросы, а не студенты.")
    for value in values:
        text = to_text(value)
        if FULL_NAME.fullmatch(text) or any(p.search(text) for p in PRIVATE):
            raise InputError("Файл с ответами не принят: рядом с номером попытки есть запись, похожая на ФИО, ИИН или "
                             "почту. Замените её номером попытки: проверяются вопросы, а не студенты.")


def read_long(rows: list[dict], items: list[Item], bank_letters: dict[str, int]) -> Answers:
    """Одна строка — один ответ."""
    check_private([], [r["attempt"] for r in rows])
    check_marks((r["answer"] for r in rows), items)
    known, letters, result = known_items(items), _letters((r["answer"] for r in rows), bank_letters), Answers()
    works: dict[str, dict[str, int]] = {}
    seen: dict[tuple[str, str], str] = {}
    for r in rows:
        attempt, question, raw = to_text(r["attempt"]), question_id(r["question"]), to_text(r["answer"])
        if not attempt:
            result.doubts.append((r[ROW], "нет номера попытки"))
        elif question not in known:
            result.doubts.append((r[ROW], f"вопроса «{to_text(r['question'])}» нет в банке или его номер повторяется"))
        elif (attempt, question) in seen:
            if seen[attempt, question] != raw:
                works.get(attempt, {}).pop(question, None)
                result.doubts.append((r[ROW], f"попытка {attempt}, вопрос {question}: разные ответы, не учтён ни один"))
        else:
            seen[attempt, question] = raw
            _put(result, works.setdefault(attempt, {}), known[question], raw, letters, r[ROW])
    result.works = [w for w in works.values() if w]
    result.doubts = _fold(result.doubts)
    return result


def _fold(doubts: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """Одна причина в сотне строк — одна запись."""
    times, first = Counter(text for _, text in doubts), {}
    for row, text in doubts:
        first.setdefault(text, row)
    return [(row, f"{text}; таких строк: {times[text]}" if times[text] > 1 else text) for text, row in first.items()]


def check_marks(values, items: list[Item]) -> None:
    """Вместо выбранных вариантов выгрузили «верно» и «неверно»: 1 нельзя читать как первый вариант."""
    seen = {norm(to_text(v)) for v in values} - BLANKS
    if seen and seen <= MARKS and not any(norm(o) in seen for i in items for o in i.options if not norm(o).isdigit()):
        raise InputError("Файл с ответами не принят: в нём отметки «верно» и «неверно» (0 и 1), а нужны выбранные варианты, "
                         "например A, C, B. По отметкам нельзя найти неверный ключ. Возьмите выгрузку ответов, а не баллов.")


def read_wide(raw: list[tuple[int, list]], items: list[Item], bank_letters: dict[str, int], name: str) -> Answers:
    """Одна строка — одна работа, в заголовках номера вопросов."""
    known = known_items(items)
    top = max(range(min(len(raw), 20)), key=lambda n: (len(_columns(raw[n][1], known)), -n))
    head, body = raw[top][1], raw[top + 1:]
    asked = _columns(head, known)
    if len(asked) < 2:
        raise InputError(f"В файле «{name}» не найдены ответы. Подходит одна из двух таблиц: «Попытка, Вопрос, Ответ» "
                         "или одна строка на попытку, где заголовки колонок — номера вопросов из банка.")
    others = [i for i in range(len(head)) if i not in asked]
    check_private([head[i] for i in others], [cells[i] for _, cells in body for i in others if i < len(cells)])
    check_marks((cells[i] for _, cells in body for i in asked if i < len(cells)), items)
    letters = _letters((cells[i] for _, cells in body for i in asked if i < len(cells)), bank_letters)
    result, seen = Answers(), {}
    if extra := [to_text(head[i]) for i in others[1:] if to_text(head[i])]:
        result.skipped.append("колонки, которых нет в банке или их номер повторяется: " + ", ".join(extra[:8]))
    for number, cells in body:
        code = to_text(cells[others[0]]) if others and others[0] < len(cells) else ""
        picked = {i: to_text(cells[i]) if i < len(cells) else "" for i in asked}
        if norm(code) in KEY_ROWS:
            result.skipped.append(f"строка {number}: это ключи, а не ответы")
        elif TOTAL.match(norm(code)):
            result.skipped.append(f"строка {number}: это итог, а не ответы")
        elif all(question_id(v) == asked[i].id for i, v in picked.items() if v) and any(picked.values()):
            continue                                       # шапка, повторённая на новой странице
        elif code and seen.get(code) == picked:
            result.skipped.append(f"строка {number}: полный повтор попытки {code}")
        else:
            seen[code], work, before = picked, {}, len(result.doubts)
            for i, item in asked.items():
                _put(result, work, item, picked[i], letters, number)
            if work:
                result.works.append(work)
            elif len(result.doubts) - before != 1:         # десятки одинаковых записей об одной строке не нужны
                result.doubts[before:] = [(number, "нет ни одного распознанного ответа")]
    result.doubts = _fold(result.doubts)
    return result


def _columns(cells: list, known: dict[str, Item]) -> dict[int, Item]:
    """Номер колонки → вопрос банка. Повторённый заголовок берём один раз."""
    found: dict[int, Item] = {}
    used: set[str] = set()
    for i, cell in enumerate(cells):
        number = question_id(cell)
        if number in known and number not in used:
            found[i] = known[number]
            used.add(number)
    return found


def known_items(items: list[Item]) -> dict[str, Item]:
    """Вопросы, номер которых в банке один: только к ним можно отнести ответы."""
    numbers = Counter(i.id for i in items)
    return {i.id: i for i in items if i.id and numbers[i.id] == 1}


def _letters(values, bank_letters: dict[str, int]) -> dict[str, int]:
    """Буквы ответов читаем по самому файлу ответов; если там только «А» и «В» — как в банке."""
    seen = {text for v in values if (text := to_text(v).upper())}
    own = alphabet(seen)
    return own if TEXT in own or seen & set("BCDEСЕӘБГД2345") else bank_letters


def _put(result: Answers, work: dict[str, int], item: Item, raw: str, letters: dict[str, int], row: int) -> None:
    if norm(raw) in BLANKS:
        result.blanks[item.id] += 1
        return
    picked = choice(raw, item.options, letters)
    if picked is None or not item.options[picked]:
        result.unknown[item.id] += 1
        result.doubts.append((row, f"вопрос {item.label}: ответ «{raw[:40]}» не совпадает ни с одним вариантом"))
    else:
        work[item.id] = picked


# ---------- расчёт ----------
def correlation(xs: list[float], ys: list[float]) -> float | None:
    mx, my = math.fsum(xs) / len(xs), math.fsum(ys) / len(ys)
    sx, sy = math.fsum((x - mx) ** 2 for x in xs), math.fsum((y - my) ** 2 for y in ys)
    if sx < 1e-12 or sy < 1e-12:
        return None
    return round(math.fsum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(sx * sy), 6)


def count(items: list[Item], answers: Answers, limits: Limits) -> list[Stat]:
    known = known_items(items)
    keys = {i.id: i.key for i in known.values() if i.key is not None}
    totals = [(sum(keys.get(q) == a for q, a in w.items()), sum(q in keys for q in w)) for w in answers.works]
    return [_stat(item, answers, totals, limits) for item in known.values() if any(item.id in w for w in answers.works)]


def _stat(item: Item, answers: Answers, totals: list[tuple[int, int]], limits: Limits) -> Stat:
    picked = [(w[item.id], *total) for w, total in zip(answers.works, totals) if item.id in w]
    s = Stat(item, len(picked), answers.blanks[item.id], [sum(a == i for a, _, _ in picked) for i in range(5)])
    if item.key is not None:
        s.share = 100 * s.counts[item.key] / s.n
    if answers.unknown[item.id] * 10 > s.n:                # доля верных среди оставшихся ответов ничего не значит
        s.verdict = "unread"
        return s
    own = int(item.key is not None)                        # сам вопрос из результата работы исключаем
    pairs = [(a, (right - (a == item.key)) / (scored - own)) for a, right, scored in picked
             if scored - own >= limits.others]
    if len(pairs) < limits.works:
        return s
    rest = [r for _, r in pairs]
    s.links = [correlation([float(a == i) for a, _ in pairs], rest) for i in range(5)]
    size = int((len(pairs) * limits.group / 100).to_integral_value(ROUND_HALF_UP))
    ranked = sorted(rest)
    low, high = ranked[size - 1], ranked[-size]
    if low >= high:
        s.verdict = "flat"
        return s
    upper, lower = [a for a, r in pairs if r >= high], [a for a, r in pairs if r <= low]      # на границе берём всех
    s.upper_n, s.lower_n = len(upper), len(lower)
    s.upper, s.lower = ([100 * group.count(i) / len(group) for i in range(5)] for group in (upper, lower))
    s.rival, s.verdict = _judge(s, limits)
    # если ошиблись немногие, на каждый неверный вариант и при равном выборе придётся меньше порога
    if s.share is not None and 100 - s.share >= limits.unused * (len(item.filled) - 1):
        s.unused = [i for i in item.filled if i != item.key and 100 * s.counts[i] / s.n < limits.unused]
    return s


def _judge(s: Stat, limits: Limits) -> tuple[int | None, str]:
    """Вариант, который ведёт себя как верный, и вывод по вопросу."""
    key = s.item.key
    ahead = [i for i in range(5) if i != key and (s.links[i] or 0) >= limits.rival
             and s.upper[i] >= limits.rival_share and (key is None or s.upper[i] > s.upper[key])]
    rival = max(ahead, key=lambda i: s.upper[i], default=None)
    if key is None:
        return rival, "nokey"
    s.link = s.links[key]
    if rival is not None and (s.link is None or s.link < limits.weak):
        return rival, "suspect"
    if s.share >= limits.easy:                             # ошиблись единицы: связь по ним ничего не говорит
        return None, "easy"
    if s.link is not None and s.link <= -limits.weak:      # значение около нуля — это «не различает», а не «наоборот»
        return None, "reverse"
    if s.share <= 100 / len(s.item.filled):
        return None, "hard"
    return None, "weak" if s.link is None or s.link < limits.weak else "good" if s.link > limits.good else "fair"


def mismatched(stats: list[Stat], answers: Answers, limits: Limits) -> str:
    """Почему ответы не подходят к банку. Обратная связь у многих вопросов сразу или слабая у большинства — признак
    чужого файла или перемешанных вариантов, а не плохих вопросов. Пусто — подходят."""
    if answers.unread > UNREAD:
        return "unread"
    rated = [s for s in stats if s.link is not None]
    return "links" if len(rated) >= 8 and (100 * sum(s.link < 0 for s in rated) > limits.mismatch * len(rated)
                                           or 2 * sum(s.link < limits.weak for s in rated) > len(rated)) else ""


def issues(stats: list[Stat], limits: Limits, file: str) -> list[Issue]:
    result = []
    for s in (s for s in stats if s.verdict in FLAGGED):
        key, share = s.item.key, f"верно {s.counts[s.item.key]} из {s.n} ({pct(s.share)})"
        tail = f"; связь с остальным тестом {signed(s.link)}"
        tail += f"; предварительно: ответов меньше {limits.firm}" if s.n < limits.firm else ""
        if s.verdict == "suspect":
            def groups(mine: str, other: str) -> str:
                return "; ".join(f"{name} работы ({n}): {other} — {pct(g[s.rival])}, {mine} — {pct(g[key])}" for name, n, g
                                 in (("сильные", s.upper_n, s.upper), ("слабые", s.lower_n, s.lower)))
            public = f"{share}; {groups('ключ', 'другой вариант')}{tail}"
            inner = (f"сейчас ключ {LETTERS[key]}, проверить {LETTERS[s.rival]}; {share}; "
                     f"{groups(LETTERS[key], LETTERS[s.rival])}{tail}")
        else:
            public = inner = (f"{share}; сильные работы ({s.upper_n}): верно {pct(s.upper[key])}; слабые ({s.lower_n}): "
                              f"верно {pct(s.lower[key])}{tail}"
                              + (f"; угадать можно в {pct(100 / len(s.item.filled))}" if s.verdict == "hard" else ""))
        result.append(Issue(s.verdict, [s.item], inner, public, file))
    return result


def whole(value: float | None) -> int | str:
    return "—" if value is None else int(Decimal(str(value)).quantize(Decimal(1), ROUND_HALF_UP))


def pct(value: float) -> str:
    return f"{whole(value)}\u00a0%"


def signed(value: float | None) -> str:
    if value is None:
        return "не считается"
    return "0,00" if abs(value) < 0.005 else f"{value:+.2f}".replace(".", ",").replace("-", "−")
