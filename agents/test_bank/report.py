"""Таблицы, файлы и черновики. Буквы ключей есть только в листе правок: его скачает уполномоченный сотрудник."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from kuam_core.contract import Draft, Table
from kuam_core.export import save_docx, save_xlsx
from kuam_core.tables import plural

from .rules import KINDS, LETTERS, Balance, Issue, Item, TopicRow
from .stats import Answers, Limits, Stat, signed, whole

FIX_FILE, NOTE_FILE = "Лист правок — с ключами.xlsx", "Заключение по банку заданий.docx"
AUTHORS, CENTER, COMMISSION = "Кафедра, авторы заданий", "Центр тестирования", "Предметная комиссия"
VERDICTS = {
    "good": "различает хорошо", "fair": "различает удовлетворительно", "weak": "почти не различает",
    "easy": "почти все отвечают верно", "hard": "не больше, чем при угадывании", "reverse": "обратная связь",
    "suspect": "вероятно, неверный ключ", "nokey": "нет ключа, верные не посчитаны",
    "few": "мало ответов, статистика не считается",
    "unread": "часть ответов не распознана, статистика не считается", "flat": "работы не отличаются по результату"}
MAX_ROWS = 40


@dataclass
class Picture:
    """Всё, что найдено за один запуск."""
    subject: str
    file: str
    items: list[Item]
    issues: list[Issue]
    balance: Balance | None
    skewed: bool                                     # ключи распределены неравномерно
    topics: list[TopicRow]
    planned: bool
    blocked: set[int]                                # строки вопросов, которые нельзя выдавать до исправления
    answers_file: str = ""
    answers: Answers | None = None
    stats: list[Stat] = field(default_factory=list)
    limits: Limits | None = None
    foreign: str = ""                                # почему ответы не подходят к банку: links | unread
    sections: list[tuple[int, str]] = field(default_factory=list)         # строки-заголовки, принятые за темы
    doubts: list[tuple[str, int, str]] = field(default_factory=list)      # файл, строка, что не разобрано

    def of(self, kind: str) -> list[Issue]:
        return [i for i in self.issues if i.kind == kind]

    @property
    def fix(self) -> list[Item]:
        return [i for i in self.items if i.row in self.blocked]

    @property
    def lacking(self) -> list[TopicRow]:
        return [t for t in self.topics if t.lack]

    @property
    def rated(self) -> bool:
        return not self.foreign and any(s.verdict not in ("few", "unread") for s in self.stats)


# ---------- таблицы без ключей ----------
def to_fix(p: Picture, blocking: bool) -> list[list]:
    """Одна строка на вопрос. Признаки, которые подсказывают ключ, сюда не входят."""
    rows = []
    for item in p.items:
        if (item.row in p.blocked) != blocking:
            continue
        found = [i for i in p.issues if item in i.items and not i.rule.hidden]
        if found:
            rows.append([item.label, item.row, item.topic or "—", "; ".join(i.rule.title for i in found),
                         " ".join(dict.fromkeys(i.rule.action for i in found))])
    return rows


def fix_table(p: Picture, blocking: bool) -> Table:
    title = "Исправить до экзамена" if blocking else "Проверить при обновлении банка"
    return Table(title, ["№", "Строка в банке", "Тема", "Что найдено", "Что сделать"], to_fix(p, blocking),
                 "Ключей здесь нет, они в закрытом листе правок")


def topic_table(p: Picture) -> Table:
    if not p.planned:
        return Table("Темы банка", ["Тема", "Вопросов", "Готовы к экзамену"],
                     [[t.name, t.total, t.ready] for t in p.topics], "Готовы — без замечаний, которые мешают экзамену")
    return Table("Темы банка", ["Тема", "Нужно", "Есть", "Готовы к экзамену", "Не хватает готовых"],
                 [[t.name, "нет в плане" if t.need is None else t.need, t.total, t.ready,
                   "—" if t.need is None else "сверить название" if t.unseen else t.lack_ready] for t in p.topics],
                 "Готовые — без вопросов, которые нужно исправить до экзамена")


def stat_table(p: Picture) -> Table:
    return Table("Как вопросы сработали на прошлом экзамене",
                 ["№", "Тема", "Ответов", "Без ответа", "Верных, %", "Связь с остальным тестом", "Вывод"],
                 [[s.item.label, s.item.topic or "—", s.n, s.blanks, whole(s.share),
                   "—" if s.link is None else signed(s.link), VERDICTS[s.verdict]] for s in p.stats],
                 "Связь от −1 до +1: чем она выше, тем чаще на вопрос верно отвечают там, где хорошо написан остальной тест")


def doubt_table(p: Picture) -> Table:
    rest = len(p.doubts) - MAX_ROWS
    return Table("Не разобрано", ["Файл", "Строка", "Что не так"], [list(d) for d in p.doubts[:MAX_ROWS]],
                 f"Показаны первые {MAX_ROWS}, ещё {rest} — в листе правок" if rest > 0 else "")


# ---------- закрытый лист правок ----------
def fix_book(path: Path, p: Picture) -> Path:
    rows = []
    for item in p.items:
        if found := [i for i in p.issues if item in i.items]:
            rows.append([item.label, item.row, "до экзамена" if item.row in p.blocked else "при обновлении",
                         item.topic, item.outcome, item.level, item.text, item.key_text or "нет",
                         ". ".join(f"{i.rule.title[0].upper()}{i.rule.title[1:]}: {i.inner}" for i in found),
                         " ".join(dict.fromkeys(i.rule.action for i in found)), ""])
    tables = [Table("Правки", ["№", "Строка в банке", "Когда", "Тема", "Результат обучения", "Уровень", "Вопрос",
                               "Ключ сейчас", "Что найдено", "Что сделать", "Решение автора"], rows,
                    "Содержит ключи. Не пересылайте вместе с заключением")]
    if p.rated:
        tables += [rival_table(p), option_table(p)]
    if p.balance:
        tables.append(Table("Ключи по буквам", ["Вариант", "Сколько раз верный", "При равномерном распределении"],
                            [[LETTERS[i], n, round(p.balance.expected, 1)] for i, n in enumerate(p.balance.counts)],
                            chance_text(p.balance)))
    tables.append(topic_table(p))
    if p.doubts:
        tables.append(Table("Не разобрано", ["Файл", "Строка", "Что не так"], [list(d) for d in p.doubts]))
    return save_xlsx(path, [t for t in tables if t.rows], "Лист правок. Только для уполномоченных: внутри ключи")


def rival_table(p: Picture) -> Table:
    """Вопросы, где другой вариант ведёт себя как верный. Для вопроса без ключа это подсказка автору."""
    rows = []
    for s in (s for s in p.stats if s.rival is not None):
        key, other = s.item.key, s.rival
        now = ["—"] * 3 if key is None else [whole(s.upper[key]), whole(s.lower[key]), signed(s.links[key])]
        rows.append([s.item.label, s.item.text, s.item.key_text or "нет", *now,
                     f"{LETTERS[other]}: {s.item.options[other]}", whole(s.upper[other]), whole(s.lower[other]),
                     signed(s.links[other]), ""])
    return Table("Какой вариант проверить", [
        "№", "Вопрос", "Ключ сейчас", "Ключ: сильные работы, %", "Ключ: слабые работы, %", "Ключ: связь с тестом",
        "Проверить вариант", "Он же: сильные работы, %", "Он же: слабые работы, %", "Он же: связь с тестом",
        "Решение комиссии"], rows, "Это подсказка по ответам, а не доказательство: верный ответ подтверждает комиссия")


def option_table(p: Picture) -> Table:
    rows = []
    for s in p.stats:
        shares = [whole(100 * s.counts[i] / s.n) if i in s.item.filled else "—" for i in range(5)]
        rows.append([s.item.label, s.item.key_text or "нет", s.n, whole(s.share),
                     "—" if s.link is None else signed(s.link), *shares, ", ".join(LETTERS[i] for i in s.unused) or "—",
                     VERDICTS[s.verdict]])
    return Table("Выбор вариантов", ["№", "Ключ", "Ответов", "Верных, %", "Связь с остальным тестом",
                                     *(f"{letter}, %" for letter in LETTERS), "Почти не выбирают", "Вывод"], rows)


def chance_text(b: Balance) -> str:
    """Что значит результат проверки хи-квадрат, словами."""
    times = f"примерно в {round(b.p * 1000)} случаях из 1000" if b.p >= 0.001 else "реже чем в одном случае из 1000"
    return (f"Если бы ключи расставляли по вариантам равновероятно, такой или больший перекос возник бы {times} "
            f"(хи-квадрат {b.chi:.1f})".replace(".", ","))


# ---------- заключение ----------
def note(path: Path, p: Picture, summary: str) -> Path:
    first = [f"Дисциплина: {p.subject}."] if p.subject else []
    sections = [("", first + [summary]), ("Что проверено", _scope(p))]
    for blocking in (True, False):
        table = fix_table(p, blocking)
        if table.rows:
            rest = len(table.rows) - MAX_ROWS
            short = Table("", ["№", "Тема", "Что найдено", "Что сделать"], [[r[0], *r[2:]] for r in table.rows[:MAX_ROWS]])
            sections.append((table.title, [short] + ([f"Ещё вопросов в листе правок: {rest}."] if rest > 0 else [])))
    sections.append(("Темы", [topic_table(p)]))
    if p.rated:
        counts = Counter(s.verdict for s in p.stats)
        sections.append(("Как вопросы сработали на прошлом экзамене", [
            Table("", ["Вывод", "Вопросов"], [[VERDICTS[v], counts[v]] for v in VERDICTS if counts[v]])]))
    sections.append(("Предложение", [_advice(p)]))
    return save_docx(path, "Заключение по банку тестовых заданий", sections,
                     f"Проект. Подготовлено по файлу «{p.file}». Ключей в документе нет. Проверялись вопросы, "
                     "а не студенты и не преподаватели. Решение по каждому вопросу принимает кафедра.")


def _scope(p: Picture) -> list[str]:
    lines = [f"Вопросов в банке: {len(p.items)}. Проверены ключи, варианты ответа, повторы, распределение ключей и темы."]
    if p.rated:
        lines.append(f"Работ прошлого экзамена: {len(p.answers.works)}, без имён. По ним посчитаны доля верных ответов и "
                     "связь каждого вопроса с результатом по остальным вопросам.")
    hidden = sum(len(p.of(k)) for k, kind in KINDS.items() if kind.hidden)
    if hidden:
        lines.append(f"Ещё {plural(hidden, 'замечание касается', 'замечания касаются', 'замечаний касаются')} оформления "
                     "ключа. Номера этих вопросов — только в закрытом листе правок: они подсказывают верный ответ.")
    if p.skewed:
        lines.append("Верные ответы распределены по вариантам неравномерно. Если система не перемешивает варианты, их "
                     "порядок лучше изменить.")
    return lines


def _advice(p: Picture) -> str:
    text = "По проверенным признакам препятствий для экзамена не найдено." if not p.blocked else (
        f"До экзамена исправить {plural(len(p.blocked), 'вопрос', 'вопроса', 'вопросов')} из {len(p.items)}.")
    if p.doubts:
        text += " Уточнить записи, которые агент не разобрал: они в листе правок."
    if p.lacking:
        text += " Дополнить темы: " + "; ".join(f"«{t.name}» — {t.lack}" for t in p.lacking) + "."
    return text


# ---------- черновики ----------
def drafts(p: Picture) -> list[Draft]:
    result, base = [], f"проверка файла «{p.file}», вопросов: {len(p.items)}"
    about = f" по дисциплине «{p.subject}»" if p.subject else ""
    if suspects := p.of("suspect"):
        numbers = ", ".join(i.items[0].label for i in suspects)
        lines = "\n".join(f"— вопрос {i.items[0].label}: {i.public}." for i in suspects)
        result.append(Draft("document", "Вопросы предметной комиссии о ключах",
                            f"Просим подтвердить верный ответ в вопросах банка{about}: {numbers}.\n\n{lines}\n\n"
                            "Сильные работы чаще выбирают не ключ, а другой вариант. Возможны ошибка в ключе или два верных "
                            "ответа. Варианты для сравнения — в закрытом листе правок.\n\nЕсли ключ был неверным, просим "
                            "решить, нужно ли пересчитать результаты прошлого экзамена.", COMMISSION,
                            f"ответы прошлого экзамена, файл «{p.answers_file}», работ: {len(p.answers.works)}"))
    if rows := to_fix(p, True):
        lines = "\n".join(f"— вопрос {r[0]} (строка {r[1]}): {r[3]}." for r in rows[:MAX_ROWS])
        more = f"\n— и ещё {len(rows) - MAX_ROWS}, они в листе правок." if len(rows) > MAX_ROWS else ""
        later = len(to_fix(p, False))
        result.append(Draft("message", "Кафедре: что исправить в банке до экзамена",
                            f"Просим до экзамена исправить вопросы банка{about}:\n{lines}{more}\n\n"
                            + (f"Ещё {plural(later, 'вопрос', 'вопроса', 'вопросов')} стоит проверить при обновлении банка.\n"
                               if later else "") + "Подробный лист правок с ключами передаст центр тестирования.",
                            AUTHORS, base))
        result.append(Draft("task", "Не включать в билеты до исправления",
                            f"До исправления не включать в билеты вопросы{about}: {', '.join(r[0] for r in rows)}.\n"
                            "После правок загрузить банк ещё раз и повторить проверку.", CENTER, base))
    if short := [t for t in p.topics if t.lack_ready]:
        lines = "\n".join(f"— «{t.name}»: нужно {t.need}, есть {t.total}, готовы {t.ready}. " + (
            f"Написать новых: {t.lack}." if t.lack else "Новые не нужны, достаточно исправить имеющиеся.") for t in short)
        result.append(Draft("task", "Дополнить банк по темам", f"Просим довести число заданий{about} до плана:\n{lines}",
                            AUTHORS, f"{base}, сравнение с планом по темам"))
    return result
