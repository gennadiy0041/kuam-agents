"""Проверка банка заданий: ключи, варианты, повторы, распределение ключей, темы. Файлов здесь нет."""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher

from kuam_core.tables import ROW, norm, to_decimal, to_text

LETTERS = "ABCDE"
LATIN = {letter: i for i, letter in enumerate(LETTERS)}
LOOKALIKE = {"А": 0, "В": 1, "С": 2, "Е": 4}                     # кириллица, набранная вместо латиницы
RUSSIAN = {"А": 0, "A": 0, "Б": 1, "В": 2, "Г": 3, "Д": 4}
KAZAKH = {"А": 0, "A": 0, "Ә": 1, "Б": 2, "В": 3, "Г": 4}
TEXT = "текст"
PLACES = {str(i + 1): i for i in range(5)}                       # ключ записан номером варианта
LETTER = re.compile(r"\W*(?:(?:вариант|ответ|нұсқа|жауап)\s+)?([A-Za-zА-Яа-яЁёӘә])\W*", re.I)
PLACE = re.compile(r"\W*(?:(?:вариант|ответ|нұсқа|жауап)\s+)?([1-5])\s*[).]?\s*", re.I)
TOTAL = re.compile(r"(?:итого|всего|барлығы|жиыны|среднее|средний|орташа)\b")
YES_NO = ({"верно", "неверно"}, {"да", "нет"}, {"правда", "ложь"}, {"дұрыс", "бұрыс"}, {"дұрыс", "дұрыс емес"}, {"иә", "жоқ"},
          {"true", "false"}, {"правильно", "неправильно"})
SECTION = re.compile(r"(?:раздел|тема|модуль|глава|бөлім|тақырып)(?!\w)|\d+\s*-?\s*(?:бөлім|тақырып)", re.I)
TOPIC_NUMBER = re.compile(r"(?:(?:тема|раздел|модуль|глава|тақырып|бөлім)\s)?(\d+(?:\s\d+)*)(?:\s(?=\D)|$)")
NO_TOPIC = "Тема не указана"
NEGATIONS = {"не", "нет", "ни", "кроме", "исключением", "емес", "жоқ", "басқа"}
PLAIN_NUMBER = re.compile(r"[-+]?\d+(?:[.,]\d+)?")


@dataclass
class Item:
    row: int
    label: str                    # номер, как в файле
    id: str                       # номер для сопоставления с ответами
    text: str
    options: list[str]
    key: int | None
    key_text: str                 # ключ, как в файле
    topic: str = ""
    outcome: str = ""
    level: str = ""
    key_state: str = "ok"         # ok | none | empty | bad | several

    @property
    def filled(self) -> list[int]:
        return [i for i, option in enumerate(self.options) if option]


@dataclass(frozen=True)
class Kind:
    severity: str
    title: str
    action: str
    why: str
    blocks: bool = False          # вопрос нельзя выдавать на экзамене, пока его не исправят
    hidden: bool = False          # номер вопроса сам подсказывает ключ: он есть только в закрытом файле


KINDS = {
    "suspect": Kind("high", "вероятно, неверный ключ", "Предметной комиссии подтвердить верный ответ до экзамена.",
                    "Сильные работы чаще выбирают другой вариант, а не ключ. Так бывает, когда ключ указан неверно "
                    "или верных ответов два.", True),
    "conflict": Kind("high", "повтор вопроса с другим ключом", "Выяснить, какой ключ верный, лишний вопрос убрать.",
                     "На один и тот же вопрос в банке засчитываются разные ответы.", True),
    "none": Kind("high", "не указан ключ", "Вписать верный ответ.", "Такой вопрос нельзя проверить автоматически.", True),
    "empty": Kind("high", "ключ указывает на пустой вариант", "Дописать вариант или исправить ключ.",
                  "Выбрать верный ответ в таком вопросе невозможно.", True),
    "bad": Kind("high", "ключ не распознан", "Указать букву варианта.",
                "Система тестирования тоже может не понять такой ключ.", True),
    "few": Kind("high", "меньше двух вариантов ответа", "Дописать варианты ответа.", "Выбирать не из чего.", True),
    "same": Kind("high", "варианты ответа совпадают", "Заменить один из одинаковых вариантов.",
                 "Одинаковые варианты дают повод для апелляции.", True),
    "repeat": Kind("medium", "повтор вопроса", "Оставить один вопрос, второй заменить.",
                   "Оба вопроса могут попасть в один билет.", True),
    "number": Kind("medium", "номер вопроса повторяется", "Дать вопросам разные номера.",
                   "Ответы по такому номеру нельзя отнести к одному вопросу, статистика по нему не считается. Если это "
                   "номера вида 1.1 и 1.10, ноль убрал Excel: задайте колонке текстовый формат."),
    "text": Kind("medium", "нет текста вопроса", "Проверить: возможно, вопрос был картинкой.",
                 "Варианты есть, а вопроса в ячейке нет."),
    "reverse": Kind("medium", "обратная связь с остальным тестом",
                    "Перечитать вопрос: возможны двусмысленность или второй верный ответ.",
                    "На вопрос чаще отвечают верно там, где остальной тест написан слабее."),
    "hard": Kind("medium", "верных ответов не больше, чем при угадывании",
                 "Проверить ключ и формулировку, сверить с пройденными темами.",
                 "Вопрос не измеряет знания: выбор близок к случайному."),
    "weak": Kind("low", "почти не различает уровень подготовки", "Уточнить формулировку и варианты.",
                 "Сильные и слабые работы отвечают на вопрос почти одинаково."),
    "similar": Kind("low", "почти совпадает с другим вопросом", "Проверить человеку: оставить оба или один.",
                    "Формулировка, варианты и верный ответ почти те же."),
    "fewer": Kind("low", "вариантов меньше, чем в других вопросах", "Проверить, не пропущен ли вариант.",
                  "Чем меньше вариантов, тем легче угадать."),
    "long": Kind("low", "верный ответ заметно длиннее остальных", "Сократить верный ответ или дополнить остальные.",
                 "Самый длинный вариант выбирают, не зная ответа.", False, True),
    "cyrillic": Kind("low", "буква ключа набрана другим алфавитом", "Набрать букву ключа латиницей, как в остальных.",
                     "Русские «А», «В», «С», «Е» выглядят как латинские, но система тестирования может их не узнать.",
                     False, True),
    "several": Kind("info", "указано несколько верных ответов", "Проверить, что это задумано.",
                    "Статистику по таким вопросам агент не считает."),
    "easy": Kind("info", "почти все отвечают верно", "Решить, нужен ли вопрос такой лёгкости.",
                 "Лёгкий вопрос допустим, но уровень подготовки он не показывает."),
}


@dataclass
class Issue:
    kind: str
    items: list[Item]
    inner: str                    # с буквами вариантов: только для закрытого файла
    public: str                   # без сведений о ключе
    file: str = ""                # откуда вывод, если не только из банка

    @property
    def rule(self) -> Kind:
        return KINDS[self.kind]


@dataclass(frozen=True)
class Balance:
    counts: list[int]
    total: int
    chi: float
    p: float

    @property
    def expected(self) -> float:
        return self.total / len(self.counts)


@dataclass
class TopicRow:
    name: str
    total: int
    ready: int
    need: int | None              # None — темы нет в плане
    unseen: bool = False          # в банке темы нет, но есть темы вне плана: возможно, она названа иначе

    @property
    def lack(self) -> int:
        return 0 if self.unseen else max((self.need or 0) - self.total, 0)

    @property
    def lack_ready(self) -> int:
        return 0 if self.unseen else max((self.need or 0) - self.ready, 0)


# ---------- буквы и сравнение текста ----------
def clean(text: str) -> str:
    """Вид для сравнения вариантов. Знаки сохраняем: «-5» и «5», «Co» и «CO» — разные ответы."""
    text = re.sub(r"\s+", " ", text.replace("ё", "е").replace("Ё", "Е")).strip().rstrip(".;,").strip()
    text = re.sub("[«»“”„]", '"', re.sub("[–—−]", "-", text))
    if PLAIN_NUMBER.fullmatch(text):
        return f"{to_decimal(text).normalize():f}"
    return text[0].lower() + text[1:] if len(text) > 1 and text[1].islower() else text


def alphabet(values) -> dict[str, int]:
    """Чем в файле обозначены варианты: A B C D E, А Б В Г Д, А Ә Б В Г или 1–5. Русская «В» — второй вариант или третий."""
    texts = [text for v in values if (text := to_text(v))]
    if texts and sum(bool(PLACE.fullmatch(t)) for t in texts) >= 0.9 * len(texts):
        return LATIN | LOOKALIKE | PLACES
    letters = {m.group(1).upper() for t in texts if (m := LETTER.fullmatch(t))}
    if texts and 2 * sum(not LETTER.fullmatch(t) and not PLACE.fullmatch(t) for t in texts) > len(texts):
        return LATIN | LOOKALIKE | {TEXT: 1}               # в файле тексты вариантов: «4» здесь ответ, а не номер
    if "Ә" in letters:
        return KAZAKH
    latin, russian = letters & set("BCDEСЕ"), letters & set("БГД")
    if russian and not latin:
        return RUSSIAN
    both = LATIN | LOOKALIKE
    if russian == {"Д"} and "D" not in letters:                     # «А В С Д Е»: вместо латинской D набрана русская «Д»
        return both | {"Д": 3}
    if russian:                              # в файле обе системы: «В» прочитать однозначно нельзя
        both.pop("В")
    return both


def choice(value, options: list[str], letters: dict[str, int]) -> int | None:
    """Номер варианта по букве, по тексту или по цифре. None — однозначно прочитать нельзя."""
    text = to_text(value)
    if hit := LETTER.fullmatch(text):
        return letters.get(hit.group(1).upper())
    place = PLACE.fullmatch(text)
    if place and place.group(1) in letters:
        return letters[place.group(1)]
    same = [i for i, option in enumerate(options) if option and clean(option) == clean(text)]
    same = same or [i for i, option in enumerate(options) if option and clean(option).lower() == clean(text).lower()]
    digit = int(place.group(1)) - 1 if place and not (same and TEXT in letters) else None
    if len(same) == 1 and digit in (None, same[0]):
        return same[0]
    return digit if not same else None       # «3» — третий вариант или ответ «3»: решает человек


def question_id(value) -> str:
    """«Вопрос 7», «Q7», «№ 007», 7.0 → «7»."""
    text = norm(to_text(value))
    hit = re.fullmatch(r"(?:вопрос|задание|ответ|question|response|q|в|сұрақ|тапсырма|жауап)?\s?0*(\d+)"
                       r"(?:\s?(?:сұрақ|тапсырма))?", text)
    return hit.group(1) if hit else text


# ---------- чтение банка ----------
def parse_bank(rows: list[dict]) -> tuple[list[Item], list[tuple[int, str]], list[tuple[int, str]]]:
    """Вопросы, строки, которые не похожи на вопрос, и заголовки разделов: «Раздел 2. Сети» — тема вопросов под ним."""
    letters, numbered = alphabet(r["key"] for r in rows), any(r["number"] is not None for r in rows)
    items, doubts, sections = [], [], []
    for r in rows:
        options = [to_text(r[c]) for c in "abcde"]
        text, label, key_text = to_text(r["question"]), to_text(r["number"]), to_text(r["key"])
        filled = [k for k, v in r.items() if k != ROW and to_text(v)]
        if not any(options) and not key_text and "?" not in text:
            if TOTAL.match(norm(label) or norm(text)):
                continue
            title = to_text(r[filled[0]])
            if len(filled) == 1 and re.search(r"[^\W\d]{3}", title) and (numbered or SECTION.match(title)):
                sections.append((r[ROW], re.sub(r"^\w+\s*:\s*", "", title) if SECTION.match(title) else title))
                continue
        if not text and not any(options):                    # сам ключ не показываем: эту таблицу видят на экране
            line = "; ".join(to_text(r[k]) for k in filled if k != "key")
            doubts.append((r[ROW], f"нет ни вопроса, ни вариантов: «{line[:80]}»"))
            continue
        key, state = read_key(key_text, options, letters)
        topic = to_text(r["topic"]) or (sections[-1][1] if sections else "")
        items.append(Item(r[ROW], label or f"без номера, строка {r[ROW]}", question_id(label), text, options, key,
                          key_text, topic, to_text(r["outcome"]), to_text(r["level"]), state))
    if not numbered:
        for n, item in enumerate(items, start=1):
            item.label = item.id = str(n)
    return items, doubts, sections


def read_key(text: str, options: list[str], letters: dict[str, int]) -> tuple[int | None, str]:
    if not norm(text):
        return None, "none"
    key = choice(text, options, letters)
    if key is not None:
        return (key, "ok") if options[key] else (None, "empty")
    parts = [p for p in re.split(r"[\s,;/+и]+", text) if p]
    if len(parts) == 1 and len(text) <= 5:               # «AC» без разделителя
        parts = list(text)
    many = {choice(p, options, letters) for p in parts}
    return None, "several" if len(many) > 1 and None not in many else "bad"


# ---------- проверки ----------
def bank_issues(items: list[Item], similarity: float, ratio: float, longer: int) -> list[Issue]:
    usual, numbers = usual_options(items), Counter(i.id for i in items if i.id)
    keyed = [i for i in items if i.key is not None]
    latin = sum(i.key_text[:1].upper() in LATIN for i in keyed) * 2 > len(keyed)
    sizes = Counter(len(i.filled) for i in items)
    rare = {n for n, times in sizes.items() if n < usual and times <= max(2, 0.2 * len(items))}   # больше — так задумано
    issues = [Issue(kind, [item], inner, public) for item in items
              for kind, inner, public in _item_problems(item, usual, rare, numbers, latin, ratio, longer)]
    return issues + repeats(items, similarity)


def _item_problems(item: Item, usual: int, rare: set[int], numbers: Counter, latin: bool, ratio: float, longer: int):
    if not item.text:
        yield "text", "ячейка с вопросом пустая", "ячейка с вопросом пустая, варианты есть"
    if numbers[item.id] > 1:
        yield "number", *[f"этот номер стоит у {numbers[item.id]} вопросов"] * 2
    if item.key_state != "ok":
        seen = f"в ячейке ключа: «{item.key_text}»" if item.key_text else "ячейка ключа пустая"
        yield item.key_state, seen, {
            "none": "ячейка ключа пустая", "empty": "вариант, на который указывает ключ, не заполнен",
            "bad": "запись в ячейке ключа не совпадает ни с буквой, ни с текстом варианта",
            "several": "в ячейке ключа больше одного варианта"}[item.key_state]
    if len(item.filled) < 2:
        yield "few", *[f"заполнено вариантов: {len(item.filled)}"] * 2
    elif len(item.filled) in rare and item.key_state != "empty" and not yes_no(item):
        yield "fewer", *[f"заполнено вариантов: {len(item.filled)}, чаще всего в банке — {usual}"] * 2
    groups = defaultdict(list)
    for i in item.filled:
        groups[clean(item.options[i])].append(i)
    for group in (g for g in groups.values() if len(g) > 1):
        names = " и ".join(LETTERS[i] for i in group)
        inner = f"совпадают {names}: «{item.options[group[0]]}»"
        yield ("same", inner + (", один из них — ключ" if item.key in group else ""),
               f"одинаковых вариантов: {len(group)} из {len(item.filled)}")
    if item.key is None:
        return
    size = len(item.options[item.key])
    rest = max((len(item.options[i]) for i in item.filled if i != item.key), default=size)
    if size >= ratio * rest and size - rest >= longer:
        yield "long", f"ключ {LETTERS[item.key]} — {size} знаков, следующий по длине — {rest}", ""
    letter = LETTER.fullmatch(item.key_text)
    if latin and letter and letter.group(1).upper() in {*LOOKALIKE, "Д"}:
        yield "cyrillic", f"буква «{item.key_text}» набрана кириллицей, в остальных вопросах — латиница", ""


def yes_no(item: Item) -> bool:
    """«Верно / неверно»: двух вариантов здесь и должно быть два."""
    return {norm(item.options[i]) for i in item.filled} in YES_NO


def usual_options(items: list[Item]) -> int:
    counts = Counter(len(i.filled) for i in items)
    return max(counts, key=lambda n: (counts[n], n)) if counts else 0


def repeats(items: list[Item], similarity: float) -> list[Issue]:
    """Повторы ищем среди вопросов с общими вариантами: «Выберите верное утверждение» само по себе не повтор."""
    index, issues = defaultdict(list), []
    sets = [{clean(item.options[i]) for i in item.filled} for item in items]
    texts = [clean(item.text).lower().rstrip("?:.! ") for item in items]
    answers = [clean(item.options[item.key]) if item.key is not None else "" for item in items]
    for n, item in enumerate(items):
        shared = Counter(m for option in sets[n] for m in index[option]) if texts[n] else Counter()
        kind, found = "", None
        for m in sorted(shared):
            same_text, both_keys = texts[m] == texts[n], bool(answers[m] and answers[n])
            if same_text and sets[m] == sets[n]:
                kind, found = "conflict" if both_keys and answers[m] != answers[n] else "repeat", items[m]
                break
            if found or (both_keys and answers[m] != answers[n]):
                continue                      # другой верный ответ — почти наверняка другой вопрос
            if len(sets[n]) < 3 or len(sets[m]) < 3:
                continue                      # «верно / неверно»: варианты у всех одни, смысл меняет одно слово
            enough = shared[m] * 2 >= min(len(sets[m]), len(sets[n])) or (same_text and both_keys)
            if enough and _close(texts[m], texts[n], similarity):
                kind, found = "similar", items[m]
        if found:
            what = {"conflict": "вопрос и варианты те же, ключи указывают на разные ответы",
                    "repeat": "вопрос и варианты те же", "similar": "формулировка и варианты почти те же"}[kind]
            text = f"повторяет вопрос {found.label} (строка {found.row}): {what}"
            keys = f"; ключи: {found.key_text or 'нет'} и {item.key_text or 'нет'}"
            issues.append(Issue(kind, [item, found] if kind == "conflict" else [item], text + keys, text))
        for option in sets[n]:
            index[option].append(n)
    return issues


def _close(a: str, b: str, similarity: float) -> bool:
    """Похожи по буквам, и разница не в числах, знаках и отрицаниях: «верно» и «неверно» — разные вопросы."""
    if a == b:
        return True
    matcher = SequenceMatcher(None, a, b, autojunk=False)
    if min(f() for f in (matcher.real_quick_ratio, matcher.quick_ratio)) < similarity or matcher.ratio() < similarity:
        return False
    left, right = (Counter(re.findall(r"\d+|\w+|[^\w\s]", t)) for t in (a, b))
    known = set(left) | set(right)
    return not any(t.isdigit() or t in NEGATIONS or t in "+-*/=<>^√" or (t.startswith("не") and t[2:] in known)
                   for t in (left - right) + (right - left))


def key_balance(items: list[Item]) -> Balance | None:
    """Хи-квадрат для вопросов с обычным числом вариантов. None — вопросов мало для такой проверки."""
    size = usual_options(items)
    keys = [i.key for i in items if i.key is not None and i.filled == list(range(size))]
    if size < 2 or len(keys) < 5 * size:                 # ожидаемая частота должна быть не меньше 5
        return None
    counts, expected = [keys.count(i) for i in range(size)], len(keys) / size
    chi = sum((n - expected) ** 2 for n in counts) / expected
    return Balance(counts, len(keys), chi, chi_tail(chi, size - 1))


def chi_tail(x: float, df: int) -> float:
    """Вероятность получить такое же или большее значение хи-квадрат случайно."""
    half = x / 2
    tail, start = (math.exp(-half), 2) if df % 2 == 0 else (math.erfc(math.sqrt(half)), 1)
    return tail + sum(half ** (d / 2) * math.exp(-half) / math.gamma(d / 2 + 1) for d in range(start, df, 2))


# ---------- темы ----------
def parse_plan(rows: list[dict]) -> tuple[dict[str, tuple[str, int]], list[tuple[int, str]]]:
    """Тема → сколько заданий нужно. Тему, разбитую по уровням на несколько строк, складываем."""
    plan, doubts = {}, []
    for r in rows:
        name, need = to_text(r["topic"]), to_text(r["need"])
        amount = to_decimal(re.sub(r"(?<=\d)\s*[^\W\d]+\.?$", "", need))                  # «8 заданий»
        if TOTAL.match(norm(name)):
            continue
        if not name or amount is None or amount < 0 or amount % 1:
            doubts.append((r[ROW], f"тема «{name}», нужно заданий «{need}»: требуется название и целое число"))
            continue
        plan[norm(name)] = (name, plan.get(norm(name), ("", 0))[1] + int(amount))
    return plan, doubts


def match_topics(names: set[str], plan: dict[str, tuple[str, int]]) -> dict[str, str]:
    """Тема банка → тема плана. «Сети», «2. Сети», «Тема 2. Сети» и просто «2» — одна тема, если толкование одно."""
    def bare(name: str) -> str:
        return TOPIC_NUMBER.sub("", name, count=1).strip() if TOPIC_NUMBER.match(name) else name

    def number(name: str) -> str:
        return hit.group(1) if (hit := TOPIC_NUMBER.match(name)) else ""

    found = {name: name for name in names & set(plan)}
    free = [key for key in plan if key not in found]
    for name in names - set(found):
        same = [key for key in free if bare(key) == bare(name)] if bare(name) else [
            key for key in free if number(key) == number(name)]
        if len(same) == 1:
            found[name] = same[0]
    return found


def topic_rows(items: list[Item], blocked: set[int], plan: dict[str, tuple[str, int]] | None) -> list[TopicRow]:
    """blocked — строки вопросов, которые нельзя выдавать до исправления."""
    plan = plan or {}
    names, total, ready = {}, Counter(), Counter()
    same = match_topics({norm(item.topic) for item in items if item.topic}, plan)
    for item in items:
        key = same.get(norm(item.topic), norm(item.topic))
        names.setdefault(key, item.topic or NO_TOPIC)
        total[key] += 1
        ready[key] += item.row not in blocked
    alien = any(k and k not in plan for k in names)
    return [TopicRow(plan[k][0] if k in plan else names[k], total[k], ready[k], plan[k][1] if k in plan else None,
                     alien and k in plan and not total[k]) for k in [*plan, *(k for k in names if k not in plan)]]


def rows_text(numbers) -> str:
    """[2, 3, 4, 9] → «строки 2–4, 9»."""
    spans: list[list[int]] = []
    for n in sorted(set(numbers)):
        if spans and n == spans[-1][1] + 1:
            spans[-1][1] = n
        else:
            spans.append([n, n])
    word = "строка" if len(spans) == 1 and spans[0][0] == spans[0][1] else "строки"
    return f"{word} " + ", ".join(str(a) if a == b else f"{a}–{b}" for a, b in spans)
