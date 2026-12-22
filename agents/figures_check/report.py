"""Что видит сотрудник: замечания, таблица «показатель × документ», лист исправлений и черновики поручений."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from pathlib import Path

from kuam_core.contract import Bar, Chart, Draft, Finding, Metric, Table
from kuam_core.export import save_docx, save_xlsx
from kuam_core.tables import plural

from .passport import SCALES, Doubt, Indicator, plain
from .rules import DIFF, DOUBT, OK, Found, Skipped, Sum
from .text import stem

OWNER = "Отдел стратегии"
AUTHOR = "Исполнитель документа"
SUMS = {"total": "Итог таблицы не равен сумме строк", "share": "Доля не равна части от целого"}
MAX_DOUBTS, MAX_DRAFTS = 10, 6


@dataclass
class Doc:
    name: str
    file: str
    found: list[Found] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)
    sums: list[Sum] = field(default_factory=list)

    def of(self, status: str) -> list[Found]:
        return [x for x in self.found if x.status == status]


@dataclass
class Picture:
    today: dt.date
    passport: str
    items: list[Indicator]
    doubts: list[Doubt]
    stale: list[Indicator]
    months: int
    docs: list[Doc]
    failed: list[str]
    sheets: dict[str, list[str]] = field(default_factory=dict)  # файл → листы, которые не прочитаны

    def count(self, status: str) -> int:
        return sum(len(d.of(status)) for d in self.docs)

    @property
    def checked(self) -> int:
        return sum(len(d.found) for d in self.docs)

    @property
    def sums(self) -> int:
        return sum(len(d.sums) for d in self.docs)


# ---------- слова ----------
def dated(x: Found) -> str:
    """« на 01.10.2025», если значение не последнее."""
    return f" {x.value.when}" if x.value is not x.item.now and x.value.when else ""


def base(x: Found) -> str:
    """Значение паспорта, при старой дате — вместе с датой."""
    return x.item.show(x.value.amount) + dated(x)


def written(x: Found) -> str:
    """Число документа с единицей: «4,85 млрд тенге»."""
    word = {3: "тыс.", 6: "млн", 9: "млрд"}.get(len(str(int(x.scale))) - 1, "")
    unit = [w for w in x.item.unit.split() if stem(w.strip(".")) not in SCALES]
    return "\u00a0".join(filter(None, (plain(x.amount / x.scale), word, *unit)))


def rows_text(rows) -> str:
    rows = sorted(set(rows))
    return ("строка " if len(rows) == 1 else "строки ") + ", ".join(map(str, rows[:20]))


def cut(text: str, at: int, size: int = 110) -> str:
    """Цитата вокруг числа: длинный абзац целиком в таблице не нужен."""
    left, right = max(at - size, 0), at + size
    left = left and (text.find(" ", left, at) + 1 or left)              # пробелов рядом может и не быть
    right = max(text.rfind(" ", at, right), 0) or right if right < len(text) else len(text)
    return ("…" if left else "") + text[left:right].strip() + ("…" if right < len(text) else "")


def place_of(x: Found) -> int:
    return x.at if x.at >= 0 else x.quote.rfind(x.text)


def quote(x: Found) -> str:
    return cut(x.quote, place_of(x))


def fixed(x: Found) -> str:
    """Та же фраза с числом из паспорта, записанным в тех же единицах."""
    at = place_of(x)
    new = x.item.digits(x.value.amount) if x.scale == x.item.scale else plain(x.value.amount / x.scale)
    return cut(x.quote[:at] + new + x.quote[at + len(x.text):], at)


def sum_quote(s: Sum) -> str:
    return cut(s.quote, s.at) if s.kind == "share" else s.quote


def fixed_sum(s: Sum) -> str:
    if s.kind == "share":
        old, new = s.written.removesuffix("\u00a0%"), s.real.removesuffix("\u00a0%")
        return cut(s.quote[:s.at] + new + s.quote[s.at + len(old):], s.at)
    return f"Проверить строки и итог: сумма строк {s.real}, в итоге {s.written}"


def sentence(text: str) -> str:
    return text[:1].upper() + text[1:].rstrip(".") + "." if text else ""


def _lower(text: str) -> str:
    return text[:1].lower() + text[1:]


# ---------- экран ----------
def summary(p: Picture) -> str:
    where = f"{plural(len(p.docs), 'документе', 'документах', 'документах')}"
    text = f"Сверено {plural(p.checked, 'упоминание', 'упоминания', 'упоминаний')} показателей в {where}: сошлось " \
           f"{p.count(OK)}, не сходится {p.count(DIFF)}"
    text += f", проверить человеку {p.count(DOUBT)}." if p.count(DOUBT) else "."
    more = []
    if p.sums:
        more.append(f"{plural(p.sums, 'сумма или доля', 'суммы или доли', 'сумм или долей')} внутри документов не сходится"
                    if p.sums == 1 else f"не сходятся {plural(p.sums, 'сумма или доля', 'суммы или доли', 'сумм или долей')} "
                                        "внутри документов")
    if p.stale:
        more.append(f"в паспорте пора обновить {plural(len(p.stale), 'показатель', 'показателя', 'показателей')}")
    text += f" Кроме того, {', '.join(more)}." if more else ""
    return text + (f" Не прочитано документов: {len(p.failed)}." if p.failed else "")


def metrics(p: Picture) -> list[Metric]:
    fix = p.count(DIFF) + p.sums
    share = f"{plain(p.count(OK) * 100 / p.checked if p.checked else 0, 0)}\u00a0% упоминаний"
    return [Metric("Сверено упоминаний", str(p.checked), f"{plural(len(p.items), 'показатель', 'показателя', 'показателей')}, "
                   f"{plural(len(p.docs), 'документ', 'документа', 'документов')}"),
            Metric("Сошлось", str(p.count(OK)), share, "good" if p.checked else "neutral"),
            Metric("Исправить", str(fix), f"с паспортом: {p.count(DIFF)}, суммы и доли: {p.sums}", "bad" if fix else "good"),
            Metric("Проверить человеку", str(p.count(DOUBT)), "агент не уверен, тот ли это показатель",
                   "warn" if p.count(DOUBT) else "good")]


def chart(p: Picture) -> Chart:
    bars = []
    for d in p.docs:
        good, total = len(d.of(OK)), len(d.found)
        tone = "bad" if d.of(DIFF) else "warn" if d.of(DOUBT) else "good" if total else "neutral"
        bars.append(Bar(d.name, good * 100 / total if total else 0, f"{good} из {total}" if total else "упоминаний нет", tone))
    return Chart("Сколько упоминаний сошлось с паспортом", bars, 100, "Доля сошедшихся упоминаний в каждом документе, %")


def findings(p: Picture) -> list[Finding]:
    result = [_differs(p, d, x) for d in p.docs for x in d.of(DIFF)]
    result += [Finding("medium", f"{d.name}: {_lower(SUMS[s.kind])}",
                       f"Написано {s.written}, получается {s.real}." + _total_is_right(d, s), f"{s.how}. В тексте: «{sum_quote(s)}»",
                       f"«{d.file}», {s.place}", "Проверить исходные числа и исправить строку, итог или долю.", AUTHOR)
               for d in p.docs for s in d.sums]
    if rows := conflicts(p):
        result.append(Finding(
            "medium", f"Разные числа об одном и том же: {plural(len(rows), 'показатель', 'показателя', 'показателей')}",
            "На одну и ту же дату написаны разные числа. Привести к одному числу до отправки.",
            "; ".join(f"{name}: {text}" for name, text in rows), "Все загруженные документы, места указаны в таблице сверки",
            "Исправить документы по листу исправлений.", OWNER))
    if p.stale:
        result.append(Finding(
            "medium", f"Паспорт: пора обновить {plural(len(p.stale), 'показатель', 'показателя', 'показателей')}",
            f"Дата значения старше {plural(p.months, 'месяца', 'месяцев', 'месяцев')}. Документы могут сойтись с паспортом "
            "и всё равно содержать старое число.",
            "; ".join(f"{i.name}: {i.show()} {i.now.when}" for i in p.stale),
            f"«{p.passport}», {rows_text(i.now.row for i in p.stale)}",
            "Запросить свежее значение у ответственных.", ", ".join(dict.fromkeys(i.now.owner or OWNER for i in p.stale))))
    if p.doubts:
        result.append(Finding(
            "medium", f"Паспорт: уточнить {plural(len(p.doubts), 'запись', 'записи', 'записей')}",
            "Пока запись не исправлена, сверка по ней неполная.",
            "; ".join(f"строка {d.row}, {d.name}: {d.what}" for d in p.doubts[:6])
            + ("; остальные в файле сверки" if len(p.doubts) > 6 else ""),
            f"«{p.passport}», {rows_text(d.row for d in p.doubts)}", "Исправить паспорт и повторить сверку.", OWNER))
    result += [Finding("medium", "Документ не прочитан", text, text, "Загруженные документы",
                       "Сохранить файл заново и повторить сверку.", AUTHOR) for text in p.failed]
    result += [Finding("low", f"Прочитан только первый лист: «{file}»", "Показатели на остальных листах не сверялись.",
                       f"Не прочитаны листы: {', '.join(sheets[:10])}", f"«{file}»",
                       "Если на этих листах есть показатели, сохранить каждый отдельным файлом и повторить сверку.", AUTHOR)
               for file, sheets in p.sheets.items()]
    doubts = [(d, x) for d in p.docs for x in d.of(DOUBT)]
    result += [Finding("low", f"{d.name}: проверить, относится ли {written(x)} к показателю «{x.item.name}»",
                       f"{sentence(x.reason)} {sentence('в паспорте ' + base(x))}", f"«{quote(x)}»",
                       f"«{d.file}», {x.place}; «{p.passport}», строка {x.value.row}",
                       "Прочитать фразу. Если речь о другом показателе, ничего не менять.", AUTHOR)
               for d, x in doubts[:MAX_DOUBTS]]
    return result


def _differs(p: Picture, d: Doc, x: Found) -> Finding:
    return Finding("high", f"{d.name}: {x.item.name} — {written(x)}, в паспорте {base(x)}",
                   sentence(x.reason) or "Число отличается от утверждённого больше допуска.",
                   f"«{quote(x)}»", f"«{d.file}», {x.place}; «{p.passport}», строка {x.value.row}",
                   f"Заменить: «{fixed(x)}»" + _other_way(x),
                   AUTHOR + (f", за значение отвечает {x.value.owner}" if x.value.owner else ""))


def _total_is_right(d: Doc, s: Sum) -> str:
    """Итог совпал с паспортом — значит, искать ошибку нужно в строках."""
    same = s.kind == "total" and any(x.quote == s.quote and x.status == OK for x in d.found)
    return " Итог совпадает с паспортом, поэтому ошибка, скорее всего, в одной из строк." if same else ""


def _other_way(x: Found) -> str:
    """Старая дата при новом числе: ошибка может быть и в дате."""
    now = x.item.now
    if x.value is now or x.amount != now.amount or not now.when:
        return ""
    return f" Или исправить дату на {now.day:%d.%m.%Y}." if now.since == now.day else f" Или исправить дату: это значение {now.when}."


def conflicts(p: Picture) -> list[tuple[str, str]]:
    """Показатели, у которых на одну дату в документах стоят разные числа: число и где оно написано."""
    groups: dict[tuple, dict[str, dict]] = {}
    for d in p.docs:
        for x in d.found:
            if x.status != DOUBT:
                number = written(x) if x.status == DIFF else x.item.show(x.value.amount)
                groups.setdefault(x.item.name + dated(x), {}).setdefault(number, {})[d.name] = None
    return [(name, "; ".join(f"{number} — {', '.join(docs)}" for number, docs in numbers.items()))
            for name, numbers in groups.items() if len(numbers) > 1]


# ---------- таблицы ----------
def matrix(p: Picture) -> Table:
    rows = []
    for item in p.items:
        now = item.now
        row = [item.name, item.show(), (now.day if now.since == now.day else now.when.removeprefix("за ")) or "—"]
        for d in p.docs:
            cells: dict[str, dict] = {DIFF: {}, DOUBT: {}, OK: {}}
            for x in d.found:
                if x.item is item:
                    cells[x.status][plain(x.amount / item.scale) + dated(x)] = None
            row.append("; ".join(f"{status}: {', '.join(texts)}" for status, texts in cells.items() if texts) or "не найден")
        rows.append(row)
    return Table("Показатель × документ", ["Показатель", "В паспорте", "На дату", *(d.name for d in p.docs)], rows,
                 "«Не найден» — не ошибка: показатель может быть не нужен в этом документе")


def fix_table(p: Picture) -> Table | None:
    rows = [[d.name, x.place, x.item.name, written(x), base(x), x.reason or "отличается больше допуска"]
            for d in p.docs for x in d.of(DIFF)]
    rows += [[d.name, s.place, SUMS[s.kind], s.written, s.real if s.kind == "share" else f"проверить строки: в сумме {s.real}",
              sentence(s.how) + _total_is_right(d, s)] for d in p.docs for s in d.sums]
    return Table("Что исправить", ["Документ", "Место", "Показатель", "В документе", "Должно быть", "Пояснение"], rows) \
        if rows else None


def doubt_table(p: Picture) -> Table | None:
    rows = [[d.name, x.place, x.item.name, written(x), base(x), sentence(x.reason), quote(x)]
            for d in p.docs for x in d.of(DOUBT)]
    return Table("Проверить человеку", ["Документ", "Место", "Показатель", "В документе", "В паспорте", "Почему", "Цитата"],
                 rows) if rows else None


def passport_table(p: Picture) -> Table | None:
    rows = [[i.now.row, i.name, f"{i.show()} {i.now.when}: пора обновить", i.now.owner] for i in p.stale]
    rows += [[d.row, d.name, sentence(d.what), ""] for d in p.doubts]
    return Table("Паспорт уточнить", ["Строка", "Показатель", "Что уточнить", "Ответственный"], rows) if rows else None


# ---------- файлы ----------
def book(path: Path, p: Picture) -> Path:
    every = Table("Все упоминания", ["Документ", "Место", "Показатель", "В документе", "В паспорте", "Итог", "Пояснение", "Цитата"],
                  [[d.name, x.place, x.item.name, written(x), base(x), x.status, x.reason, quote(x)]
                   for d in p.docs for x in d.found])
    left = Table("Не взято в сверку", ["Документ", "Место", "Число", "Рядом с показателем", "Почему не взято", "Цитата"],
                 [[d.name, x.place, x.text, x.name, x.reason, x.quote[:300]] for d in p.docs for x in d.skipped],
                 "Числа рядом с названиями показателей. Просмотрите список, если показатель не найден там, где он должен быть")
    tables = [matrix(p), fix_table(p), doubt_table(p), passport_table(p), every, left if left.rows else None]
    return save_xlsx(path, [t for t in tables if t], "Сверка показателей")


def sheet(path: Path, p: Picture) -> Path:
    """Лист исправлений: по каждому документу фраза, как она написана, и готовая замена."""
    columns = ["№", "Место", "Сейчас", "Заменить на", "Основание"]
    sections: list[tuple[str, list]] = [("", [f"Дата сверки: {p.today:%d.%m.%Y}. Основа: «{p.passport}».", summary(p)])]
    for d in p.docs:
        rows = [[x.place, quote(x), fixed(x), sentence(f"паспорт, строка {x.value.row}: {base(x)}")
                 + (f" {sentence(x.reason)}" if x.reason else "") + _other_way(x)] for x in d.of(DIFF)]
        rows += [[s.place, sum_quote(s), fixed_sum(s), f"{SUMS[s.kind]}: {s.how}." + _total_is_right(d, s)] for s in d.sums]
        body: list = [Table("", columns, [[n, *row] for n, row in enumerate(rows, start=1)])] if rows else []
        if questions := d.of(DOUBT):
            body += ["Проверить человеку:", *(f"{x.place[:1].upper()}{x.place[1:]}: «{quote(x)}» {sentence(x.reason)} {sentence('в паспорте ' + base(x))}"
                                              for x in questions)]
        if not body:
            body = ["Расхождений не найдено." if d.found else "Показатели паспорта в документе не найдены."]
        sections.append((d.name, body))
    if table := passport_table(p):
        sections.append(("Паспорт показателей: уточнить", [table]))
    return save_docx(path, "Лист исправлений", sections, "Агент документы не меняет. Исправления вносит исполнитель после "
                     "проверки, спорные места решает отдел стратегии.")


# ---------- черновики ----------
def drafts(p: Picture) -> list[Draft]:
    result = []
    for d in sorted(p.docs, key=lambda d: -len(d.of(DIFF)) - len(d.sums)):
        fixes = [sentence(f"{x.place}: {x.item.name} — написано {written(x)}, в паспорте {base(x)}")
                 + (f" {sentence(x.reason)}" if x.reason else "") + _other_way(x) for x in d.of(DIFF)]
        fixes += [f"{sentence(f'{s.place}: {_lower(SUMS[s.kind])}')} {s.how}, написано {s.written}." + _total_is_right(d, s)
                  for s in d.sums]
        asks = [f"{x.place}: «{quote(x)}» {sentence(x.reason)}" for x in d.of(DOUBT)]
        if not fixes and not asks:
            continue
        text = [f"Добрый день! Числа в документе «{d.name}» сверены с паспортом показателей."]
        text += ["Просим исправить:", *(f"{n}. {f}" for n, f in enumerate(fixes, 1))] if fixes else []
        text += ["Просим проверить, о каком показателе идёт речь:", *(f"— {a}" for a in asks[:5])] if asks else []
        text.append("Если в документе верное число, а в паспорте устаревшее, сообщите в отдел стратегии. Готовые замены — в "
                    "листе исправлений.")
        result.append(Draft("task", f"Исправить числа: {d.name}" if fixes else f"Уточнить числа: {d.name}", "\n".join(text),
                            f"{AUTHOR} «{d.name}»", f"Сверка с паспортом: исправить {len(fixes)}, уточнить {len(asks)}"))
    limit = MAX_DRAFTS - bool(p.stale)
    result = result[:limit]
    if p.stale:
        owners = ", ".join(dict.fromkeys(i.now.owner or OWNER for i in p.stale))
        lines = [f"— {i.name}: {i.show()} {i.now.when}, источник: {i.now.source or 'не указан'}" for i in p.stale]
        result.append(Draft("message", "Обновить показатели в паспорте", "\n".join([
            "Добрый день! Просим подтвердить или обновить значения в паспорте показателей:", *lines,
            "Укажите новое значение, дату и документ-источник."]), owners,
            f"Дата значения старше {plural(p.months, 'месяца', 'месяцев', 'месяцев')}"))
    if not result and p.checked:
        result.append(Draft("document", "Справка о сверке", f"Числа сверены с паспортом показателей {p.today:%d.%m.%Y}. "
                            f"{summary(p)}", OWNER, f"Сошлись все {p.checked} упоминаний"))
    return result
