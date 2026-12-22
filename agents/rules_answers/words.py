"""Слова вопроса и пункта в одном виде: без окончаний, опечаток и разницы между «академка» и «академический отпуск»."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

KAZAKH = set("әғқңөұүһі")
_FOLD = str.maketrans("ёәғқңөұүһі", "еагкноуухи")          # в чатах часто пишут без казахских букв: «кашан», «отиниш»
_LATIN = str.maketrans("авсенкмортх", "abcehkmoptx")       # «FХ», где вторая буква набрана кириллицей
_KAZAKH_WORDS = set("ма ме ба бе па пе калай кашан канша кандай кайда неше нешеге керек болады болама ушин туралы "
                    "дейин кейин жане немесе бойынша емес менин бул осы деген кажет аламын".split())
_WORD = re.compile(r"[^\W_]+")
_VERB = re.compile(r"(?:ть|ться|тся|чь|[уюя]т|[еи]шь|[иая]ла?|[иая]ли|[аяу]ет|[джсчшвл]ит)$")
_VERB_KK = re.compile(r"(?:с[ае]м?|[ае]д[ыи]|йд[ыи]|[ыи]л[ае]|[гк][ае]н|[ыи]п|[ае]м[ыи]н)$")
IGNORE = "не учитывать"
LONGEST = 60                                     # длиннее слов не бывает: это мусор, а окончания снимаются по одному
_LIKE_NAMES = set("каков какова готов готова здоров здорова снова целевой годовой итоговой типовой столовой".split())   # но не имена
_MAYBE_NAMES = re.compile(r"рахмет|долгов|көктем|меня|менің|студент\w*")   # бывают именами, или с них начинают: «студент Нурлан»

_RU = set("иями ями ами иях ях ах иям ям ам ием ией ью ию ия ие ии ого его ому ему ыми ими ый ий ой ей ым им ых их ую юю "
          "ая яя ое ее ые ом ем ов ев а е и о у ы э ю я ь й ить ать ять еть уть ти ет ит ут ют ат ят енн ен ан ян ся сь ал "
          "ил ел ял ыл".split())
_KK = set("лар лер дар дер тар тер нын нин дын дин тын тин га ге ка ке на не ны ни ды ди ты ти да де та те нда нде дан ден "
          "тан тен нан нен мен бен пен сы си ы и ым им ын ин ымыз имиз ып ип ады еди ган ген кан кен атын етин у".split())


def fold(text: str) -> str:
    return text.lower().translate(_FOLD)


def is_kazakh(text: str) -> bool:
    words = _WORD.findall(text.lower())
    marked = sum(bool(set(w) & KAZAKH) or w.translate(_FOLD) in _KAZAKH_WORDS for w in words)
    return marked * 4 >= len(words) and marked > 0


def stem(word: str, kazakh: bool) -> str:
    """Основа слова. Окончания снимаем по одному, начиная с самого длинного."""
    kazakh = kazakh or bool(set(word) & KAZAKH)
    word = fold(word[:LONGEST])
    if re.search("[a-z]", word) and re.search("[а-я]", word):
        word = word.translate(_LATIN)
    if len(word) < 4 or not re.fullmatch("[а-я]+", word):
        return word
    endings, least = _KK if kazakh else _RU, 3 if len(word) < 6 else 4              # «часа» → «час», но не «запись» → «зап»
    while ending := next((e for n in (4, 3, 2, 1) if (e := word[-n:]) in endings
                          and len(word) - n >= least + (e in ("ся", "сь"))), ""):
        word = word[:-len(ending)]
        if not kazakh and len(word) > least:
            word = re.sub("(?<=[вбпмф])л$", "", word)                              # оформл-ение и оформ-ить
    if kazakh:
        return word
    word = re.sub("ост$", "ос", word)                                              # задолженност-ь и задолженнос-ти
    return re.sub("(?<=[^аеиоуыэюя])[ое]к$", "к", word) if len(word) > 5 else word    # справок и справк-а


def stems(text: str, kazakh: bool | None = None) -> list[str]:
    if kazakh is None:
        kazakh = is_kazakh(text)
    return [stem(w, kazakh) for w in _WORD.findall(text.lower())]


@dataclass
class Dictionary:
    """Словарь замен. Любой вариант записи превращается в одно понятие, служебные слова отбрасываются."""
    phrases: dict[tuple[str, ...], str] = field(default_factory=dict)
    ignored: set[tuple[str, ...]] = field(default_factory=set)               # как написано: «при» — не основа «приём»
    ignored_stems: set[str] = field(default_factory=set)
    parts: dict[str, set[str]] = field(default_factory=dict)                 # понятие из нескольких слов → сами слова
    longest: int = 1
    written: set[str] = field(default_factory=lambda: set(_LIKE_NAMES))      # все слова словаря, как написаны

    @classmethod
    def build(cls, rows: list[tuple[str, str]]) -> "Dictionary":
        book = cls()
        for concept, variants in rows:
            book.written.update(_WORD.findall(f"{concept} {variants}".lower()))
            if IGNORE in concept.lower():
                words = [tuple(_WORD.findall(fold(v))) for v in variants.split("|")]
                book.ignored.update(words)
                book.ignored_stems.update(s for w in words if len(w) == 1 and len(w[0]) > 5 for s in stems(w[0]))
                continue
            for variant in [*variants.split("|"), concept]:
                for kazakh in (False, True):               # язык короткого варианта не всегда понятен
                    key = tuple(stems(variant, kazakh))
                    foreign = kazakh and not set(variant.lower()) & KAZAKH and any(len(w) < 4 for w in key)
                    if key and not foreign:                # «долга» с казахским окончанием «-ға» стало бы «дол»
                        book.phrases[key] = "#" + concept.strip().lower()
        for concept in {c for c in book.phrases.values() if " " in c}:
            words = {t for w, raw in zip(stems(concept, False), _WORD.findall(fold(concept))) if (t := book._word(w, raw))}
            if len(words) > 1:
                book.parts[concept] = words
        book.longest = max(map(len, [*book.phrases, *book.ignored]), default=1)
        return book

    def terms(self, text: str, parts: bool = False, kazakh: bool | None = None) -> list[str]:
        """Слова и понятия текста по порядку. С parts=True понятие из нескольких слов даёт ещё и сами слова.

        Язык отрывка задают явно: в «модуль —» казахских букв нет, хотя весь пункт на казахском.
        """
        text = " ".join([re.sub(r"\([^()]*\)", " ", text), *re.findall(r"\(([^()]*)\)", text)])   # скобки рвут понятие
        words, raw, result, i = stems(text, kazakh), _WORD.findall(fold(text)), [], 0
        while i < len(words):
            for n in range(min(self.longest, len(words) - i), 0, -1):
                concept = self.phrases.get(tuple(words[i:i + n]))
                if concept and (n > 1 or (raw[i],) not in self.ignored):         # «более» — не «болею»
                    result.append(concept)
                    if parts and n > 1:
                        result += [t for k in range(i, i + n) if (t := self._word(words[k], raw[k]))]
                    break
                if tuple(raw[i:i + n]) in self.ignored:
                    break
            else:
                n = 1
                if word := self._word(words[i], raw[i]):
                    result.append(word)
            i += n
        return result

    def knows(self, word: str) -> bool:
        """Слово есть в словаре, значит, это не имя студента, даже если написано с большой буквы."""
        return word.lower() in self.written and not _MAYBE_NAMES.fullmatch(word.lower())

    def misspelled(self, word: str) -> str | None:
        """Понятие, в котором опечатались: «апеляция», «стипендя»."""
        if len(word) < 6:
            return None
        return next((c for key, c in self.phrases.items() if len(key) == 1 and len(key[0]) >= 6 and one_edit(word, key[0])), None)

    def _word(self, word: str, raw: str) -> str:
        if (raw,) in self.ignored or (raw in _KK and len(raw) > 1):                 # «ЖОО-ға», «23:00-ден»
            return ""
        if concept := self.phrases.get((word,)):
            return concept
        return "" if word in self.ignored_stems or (len(word) == 1 and not re.match("[a-z0-9]", word)) else word


def verbs(text: str) -> set[str]:
    """Основы слов, похожих на глаголы. Незнакомый глагол («появится») говорит о теме меньше, чем незнакомое слово."""
    kazakh = is_kazakh(text)
    pattern = _VERB_KK if kazakh else _VERB
    return {stem(w, kazakh) for w in _WORD.findall(text.lower()) if pattern.search(fold(w))}


def closest(word: str, vocabulary: set[str]) -> str | None:
    """Слово документа, которое отличается одной опечаткой или другим суффиксом: «опоздал» и «опоздавший»."""
    if len(word) < 4 or word.startswith("#") or not re.fullmatch("[а-я]+", word):
        return None
    best, score = None, 0.0
    for other in vocabulary:
        if other[:1] != word[0] or abs(len(other) - len(word)) > 6 or other.startswith("#"):
            continue
        same = next((i for i, (a, b) in enumerate(zip(word, other)) if a != b), min(len(word), len(other)))
        longer = max(len(word), len(other))
        value = same / longer if same >= 5 and same >= longer * 0.7 else 0.0
        if len(word) >= 6 and one_edit(word, other):
            value = max(value, 0.95)
        elif other.startswith(word):                            # «тест» и «тестирование»
            value = max(value, 0.5)
        if value > score:
            best, score = other, value
    return best


def one_edit(a: str, b: str) -> bool:
    """Одна лишняя, пропущенная, другая буква или две соседние, переставленные местами."""
    if len(a) > len(b):
        a, b = b, a
    if len(b) - len(a) > 1:
        return False
    i = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), len(a))
    if len(a) == len(b):
        return a[i + 1:] == b[i + 1:] or (a[i:i + 2] == b[i:i + 2][::-1] and a[i + 2:] == b[i + 2:])
    return a[i:] == b[i + 1:]
