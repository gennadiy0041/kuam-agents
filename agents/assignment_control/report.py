"""Сборка результата: показатели, замечания, реестр, сводка на одну страницу и черновики."""

from __future__ import annotations

import datetime as dt
import textwrap
from pathlib import Path

import docx
from docx.shared import Mm, Pt

from kuam_core.contract import Bar, Chart, Draft, Finding, Metric, Result, Table
from kuam_core.export import save_docx, save_xlsx
from kuam_core.norms import Norms
from kuam_core.tables import plural

from .dates import WorkCalendar
from .rules import (BAD_STATUS, LATE, NO_DATE, NO_MAIN, NO_OWNER, ON_CONTROL, PROVED, SOON, STATES, UNPROVED, Record,
                    doubts_text, questions, repeats)

FINDINGS, SCREEN_ROWS, REMINDERS, LETTER_LINES = 15, 40, 4, 20
PAGE_WIDTHS, PAGE_CHARS, PAGE_LINES = (24, 57, 54, 35), (13, 31, 29, 17), 53  # графы: миллиметры, знаки, строки
SECRETARY = "Секретарь ректората"
TONES = {LATE: "bad", SOON: "warn", NO_DATE: "warn", UNPROVED: "warn", PROVED: "good"}
REGISTRY_FILE, SUMMARY_FILE = "Реестр поручений.xlsx", "Сводка для ректора.docx"
ORDER = ("high", "medium", "low", "info")


class Report:
    def __init__(self, today: dt.date, soon: int, by_workdays: bool, calendar: WorkCalendar, days: int, norms: Norms):
        self.today, self.soon, self.by_workdays, self.calendar = today, soon, by_workdays, calendar
        self.day_words = ("рабочий день", "рабочих дня", "рабочих дней") if by_workdays else \
            ("календарный день", "календарных дня", "календарных дней")
        self.days, self.norms = days, norms
        self.records: list[Record] = []
        self.known: list[tuple[Record, Record]] = []
        self.states: dict[int, str] = {}
        self.decisions: list[Record] = []
        self.lost: list[tuple[str, str, str]] = []
        self.findings: list[Finding] = []            # замечания, найденные при чтении реестра
        self.unknown: list[str] = []                 # ответственные, которых нет в справочнике
        self.protocols: list[tuple[str, str, dt.date | None, int]] = []
        self.old_name = ""

    def of(self, *names: str) -> list[Record]:
        found = [r for r in self.records if self.states[id(r)] in names]
        return sorted(found, key=lambda r: (STATES.index(self.states[id(r)]), r.deadline or dt.date.max))

    def result(self, out: Path) -> Result:
        findings = sorted(self.findings + self._findings(), key=lambda f: ORDER.index(f.severity))
        reminders = self._reminders()
        return Result(
            summary=self._summary(), metrics=self._metrics(), findings=findings[:FINDINGS], charts=self._charts(),
            tables=self._screen_tables(), drafts=self._drafts(reminders[:REMINDERS]),
            files=[save_xlsx(out / REGISTRY_FILE, self._sheets(findings, reminders)),
                   self._one_page(out / SUMMARY_FILE)],
            notes=self._notes(len(findings), len(reminders)))

    # ---------- экран ----------
    def _summary(self) -> str:
        control, late, soon = len(self.of(*ON_CONTROL)), len(self.of(LATE)), len(self.of(SOON))
        now = f"На контроле {_items(control)}: срок прошёл у {late}, срок близко у {soon}."
        if not self.protocols:
            return now
        total, new = sum(n for *_, n in self.protocols), [r for r in self.records if r.fresh]
        unclear = sum(bool(r.doubts) for r in new)
        source = f"протокола № {self.protocols[0][1]}" if len(self.protocols) == 1 else \
            plural(len(self.protocols), "протокола", "протоколов", "протоколов")
        text = f"Из {source} извлечено {_items(total)}: "
        if not new:
            return f"{text}все уже есть в реестре. {now}"
        old = f", уже были в реестре: {total - len(new)}" if total > len(new) else ""
        return f"{text}полных {len(new) - unclear}, нужно уточнить {unclear}{old}. {now}"

    def _metrics(self) -> list[Metric]:
        late, soon, unclear = len(self.of(LATE)), len(self.of(SOON)), sum(bool(r.doubts) for r in self.records)
        return [Metric("На контроле", str(len(self.of(*ON_CONTROL))), f"всего в реестре {len(self.records)}"),
                Metric("Срок прошёл", str(late), f"на {self.today:%d.%m.%Y}", "bad" if late else "good"),
                Metric("Срок близко", str(soon), self._threshold(), "warn" if soon else "good"),
                Metric("Нужно уточнить", str(unclear), "вопросы готовы", "warn" if unclear else "good")]

    def _threshold(self) -> str:
        return f"осталось {plural(self.soon, *self.day_words)} или меньше" if self.soon else "срок сегодня"

    def _charts(self) -> list[Chart]:
        counts = [(name, len(self.of(name))) for name in STATES]
        bars = [Bar(name[:1].upper() + name[1:], n, str(n), TONES.get(name, "neutral")) for name, n in counts if n]
        return [Chart("Состояние поручений", bars, max(b.value for b in bars))] if bars else []

    def _screen_tables(self) -> list[Table]:
        new = [r for r in self.records if r.fresh]
        old = [r for r in self.of(*STATES) if not r.fresh]
        tables = []
        if new:
            tables.append(Table("Новые поручения из протокола",
                                ["Пункт", "Поручение", "Ответственный", "Срок", "Как получен срок", "Состояние",
                                 "Что уточнить"],
                                [[r.place, r.task, r.owner or "—", r.deadline or "—", r.how or "—", self.states[id(r)],
                                  ", ".join(r.doubts) or "—"] for r in new[:SCREEN_ROWS]],
                                "Новые записи действуют после подтверждения секретарём" + self._more(new)))
        if old:
            tables.append(Table("Поручения из прошлого реестра",
                                ["Пункт", "Поручение", "Ответственный", "Срок", "Состояние", "Подтверждение"],
                                [[r.place, r.task, r.owner or "—", r.deadline or "—", self.states[id(r)],
                                  r.proof or "—"] for r in old[:SCREEN_ROWS]],
                                f"Состояние на {self.today:%d.%m.%Y}" + self._more(old)))
        return tables + self._rest_tables()

    @staticmethod
    def _more(rows: list) -> str:
        if len(rows) <= SCREEN_ROWS:
            return ""
        return f". Показаны первые {SCREEN_ROWS}, все {len(rows)} — в файле «{REGISTRY_FILE}»"

    def _rest_tables(self) -> list[Table]:
        tables = []
        if self.decisions:
            tables.append(Table("Решения без поручения", ["Пункт", "Текст", "Откуда"],
                                [[r.place, r.quote, r.source] for r in self.decisions],
                                "В реестр не внесены. Перенос срока и снятие с контроля отметьте в реестре сами"))
        if self.lost:
            tables.append(Table("Строки, которые агент не разобрал", ["Откуда", "Текст", "Почему"],
                                [list(row) for row in self.lost], "Проверьте вручную"))
        return tables

    # ---------- замечания ----------
    def _findings(self) -> list[Finding]:
        found = [self._late(r) for r in self.of(LATE)]
        found += [Finding("medium", f"Уточнить {r.place}: {', '.join(r.doubts)}", _hinted(r),
                          f"«{_clip(r.quote or r.task, 400)}»", r.source,
                          "Задать вопрос и вписать ответ в реестр", r.owner)
                  for r in self.records if r.doubts]
        found += [Finding("medium", f"Исполнено, но нет подтверждения: {_clip(r.task)}", f"{_capital(r.full_place)}.",
                          "Статус «исполнено», графа «Подтверждение» пустая", r.source,
                          "Попросить документ и вписать его в реестр. До этого поручение не считается подтверждённым",
                          r.owner) for r in self.of(UNPROVED)]
        found += [Finding("medium", f"Новый срок без основания: {_clip(r.task)}",
                          f"{_capital(r.full_place)}. Пока основания нет, действует прежний срок.",
                          f"Срок {_date(r.due)}, новый срок {_date(r.new_due)}, графа «Основание переноса» пустая",
                          r.source, "Вписать, каким решением руководитель перенёс срок", r.owner)
                  for r in self.of(*ON_CONTROL) if r.new_due and not r.reason]
        found += [Finding("medium", f"Срок в реестре и протоколе расходится: {_clip(old.task)}",
                          f"{_capital(old.full_place)}. Агент не менял запись реестра.",
                          f"В реестре: {_date(old.due)}. В протоколе: {_date(item.due)} ({item.how})",
                          f"{old.source}; {item.source}", "Сверить с подписанным протоколом и исправить реестр",
                          old.owner)
                  for old, item in self.known if item.due and item.due != old.due]
        found += [Finding("low", f"Пункт записан дважды: {b.place}", f"{_clip(a.task)} / {_clip(b.task)}",
                          "Совпадают номер протокола, дата и пункт", f"{a.source}; {b.source}", "Оставить одну запись")
                  for a, b in repeats([r for r in self.records if not r.fresh])]
        return found + [self._soon(r) for r in self.of(SOON)]

    def _late(self, r: Record) -> Finding:
        return Finding("high", f"Срок прошёл: {_clip(r.task)}", f"{_capital(r.full_place)}.",
                       f"Срок {_date(r.deadline)}, сегодня {_date(self.today)}, статус «{r.mark or r.status}»{_moved(r)}"
                       + self.calendar.remark(r.deadline), r.source,
                       "Узнать, что сделано: отметить исполнение и документ либо согласовать новый срок "
                       "с руководителем", r.owner)

    def _soon(self, r: Record) -> Finding:
        left = self.calendar.left(self.today, r.deadline, self.by_workdays)
        when = f"осталось {plural(left, *self.day_words)}" if left else "срок сегодня"
        return Finding("low", f"Срок близко: {_clip(r.task)}", f"{_capital(r.full_place)}.",
                       f"Срок {_date(r.deadline)}, {when}{_moved(r)}. Порог: {self._threshold()}", r.source,
                       "Отправить напоминание", r.owner)

    # ---------- черновики ----------
    def _drafts(self, reminders: list[Draft]) -> list[Draft]:
        new = [r for r in self.records if r.fresh]
        ready, unclear = [r for r in new if not r.doubts], [r for r in self.records if r.doubts]
        drafts = []
        if ready:
            body = "\n".join(f"{r.place}. {r.task}. Ответственный: {r.owner}. Срок: {_date(r.due)} ({r.how})."
                             for r in ready)
            drafts.append(Draft("record", f"Внести в реестр {_items(len(ready))}", body, SECRETARY,
                                "Полные пункты: " + "; ".join(p[0] for p in self.protocols)))
        if unclear:
            body = "\n\n".join(f"{r.place}. «{_clip(r.task, 200)}»\n{_hinted(r)}" for r in unclear[:LETTER_LINES])
            if len(unclear) > LETTER_LINES:
                body += f"\n\nПоказаны первые {LETTER_LINES}. Все вопросы — на листе «Уточнить» файла «{REGISTRY_FILE}»."
            drafts.append(Draft("message", f"Уточнить {_items(len(unclear))}", body, SECRETARY,
                                "Неполные пункты: " + "; ".join(r.place for r in unclear[:LETTER_LINES])))
        return drafts + reminders

    def _reminders(self) -> list[Draft]:
        """Одно письмо на должность: только сроки, которые прошли или подходят. Без подсчётов по исполнителям."""
        groups: dict[str, list[Record]] = {}
        for r in self.of(LATE, SOON):
            if r.owner and not r.doubts.keys() & {NO_OWNER, NO_MAIN, BAD_STATUS}:
                groups.setdefault(r.owner, []).append(r)
        drafts = []
        for owner, records in groups.items():
            lines = [f"– {self.states[id(r)]}: {r.task} ({r.full_place}, срок {_date(r.deadline)})"
                     for r in records[:LETTER_LINES]]
            if len(records) > LETTER_LINES:
                lines.append(f"– и ещё {_items(len(records) - LETTER_LINES)}, полный перечень — в канцелярии")
            body = ("Добрый день! Напоминаем о поручениях ректората.\n\n" + "\n".join(lines) +
                    "\n\nСообщите, пожалуйста, в канцелярию, что сделано, и пришлите подтверждающий документ. "
                    "Если нужен другой срок, его согласует руководитель, который дал поручение.\n\n"
                    "Қайырлы күн! Ректорат тапсырмаларының мерзімін еске саламыз, тізім жоғарыда. Не істелгенін "
                    "канцелярияға хабарлап, растайтын құжатты жіберуіңізді сұраймыз. "
                    "Мерзімді тек тапсырма берген басшы өзгертеді.")
            drafts.append(Draft("message", f"Напоминание: {_clip(records[0].task, 60)}", body, owner,
                                "; ".join(f"{r.source}: срок {_date(r.deadline)}" for r in records[:LETTER_LINES])))
        return drafts

    # ---------- файлы ----------
    def _sheets(self, findings: list[Finding], reminders: list[Draft]) -> list[Table]:
        columns = ["№", "Протокол", "Дата протокола", "Пункт", "Поручение", "Ответственный", "Срок", "Статус",
                   "Дата исполнения", "Подтверждение", "Новый срок", "Основание переноса", "Что уточнить",
                   f"Состояние на {self.today:%d.%m.%Y}", "Как получен срок"]
        rows = [[r.number, r.protocol, r.date, r.point, r.task, r.owner, r.due, r.mark or r.status, r.done, r.proof,
                 r.new_due, r.reason, doubts_text(r), self.states[id(r)] + (", новая запись" if r.fresh else ""), r.how]
                for r in self.records]
        sheets = [Table("Реестр поручений", columns, rows, "Новые записи действуют после подтверждения секретарём. "
                        "Этот файл загружают в агента в следующий раз"),
                  Table("Уточнить", ["Пункт", "Поручение", "Что неясно", "Вопрос", "Откуда"],
                        [[r.place, r.task, doubts_text(r), _hinted(r), r.source] for r in self.records if r.doubts])]
        others = [[f.title, f.detail, f.evidence, f.source, f.action] for f in findings
                  if not f.title.startswith("Уточнить ")]
        sheets.append(Table("Замечания", ["Что найдено", "Подробности", "Основание", "Откуда", "Что сделать"], others))
        sheets.append(Table("Напоминания", ["Кому", "Текст"], [[d.addressee, d.body] for d in reminders],
                            "Черновики: секретарь проверяет и отправляет сам"))
        return [s for s in sheets if s.rows] + self._rest_tables()

    def _one_page(self, path: Path) -> Path:
        since, unproved = self.today - dt.timedelta(self.days), len(self.of(UNPROVED))
        done = sorted((r for r in self.of(PROVED) if r.done and since <= r.done <= self.today),
                      key=lambda r: r.done, reverse=True)
        parts = (("Срок прошёл", self.of(LATE), "Срок", lambda r: _date(r.deadline)),
                 ("Срок близко", self.of(SOON), "Срок", lambda r: _date(r.deadline)),
                 ("Нужно уточнить", [r for r in self.records if r.doubts], "Что неясно", lambda r: ", ".join(r.doubts)),
                 (f"Исполнено и подтверждено с {since:%d.%m.%Y}", done, "Подтверждение", lambda r: r.proof))
        cells = [(title, head, [[r.place, _clip(r.task, 80), _clip(r.owner, 60) or "—", _clip(last(r), 45)]
                                for r in records])
                 for title, records, head, last in parts]
        limit = next((n for n in (6, 5, 4, 3) if sum(_lines(rows[:n]) for *_, rows in cells) <= PAGE_LINES), 2)
        sections = [("", [self._summary() + (f" Исполнено, но нет подтверждения: {unproved}." if unproved else "")])]
        for title, head, rows in cells:
            more = f", показаны {limit}" if len(rows) > limit else ""
            sections.append((f"{title}: {len(rows)}{more}",
                             [Table("", ["Пункт", "Поручение", "Ответственный", head], rows[:limit])] if rows else []))
        save_docx(path, f"Сводка по поручениям ректората на {self.today:%d.%m.%Y}", sections,
                  "Черновик: секретарь проверяет сводку до передачи ректору. "
                  f"Все поручения — в файле «{REGISTRY_FILE}».")
        return _fit_one_page(path)

    def _notes(self, findings: int, reminders: int) -> list[str]:
        closing = self.norms.get("closing")
        notes = ["Реестр и напоминания — черновики. Агент ничего не отправляет и не закрывает поручения.",
                 f"С контроля поручение снимает {closing.value} ({self.norms.ref('closing')})."]
        if findings > FINDINGS:
            notes.insert(0, f"На экране {FINDINGS} замечаний из {findings}. Все они — в файле «{REGISTRY_FILE}».")
        if reminders > REMINDERS:
            notes.insert(0, f"На экране {REMINDERS} напоминания из {reminders}. Все они — на листе «Напоминания» "
                            f"файла «{REGISTRY_FILE}».")
        if self.protocols and not self.old_name:
            notes.append("Действующий реестр не загружен: начат новый, повторы и прошлые сроки не проверены.")
        if not self.protocols:
            notes.append("Протокол не загружен: проверен только реестр.")
        notes += [f"В файле «{name}» нет даты протокола: сроки вида «в течение 5 дней» не посчитаны."
                  for name, _, date, _ in self.protocols if not date]
        if any(not (r.protocol and r.point) for r in self.records if not r.fresh):
            notes.append("В реестре есть строки без номера протокола или пункта: на повторы они не проверены.")
        if self.unknown:
            notes.append("Нет в справочнике должностей, записано как в протоколе: " + "; ".join(self.unknown) + ".")
        if not self.calendar.extra:
            notes.append("Курбан-айт и переносы выходных не учтены: впишите их в «Дополнительные нерабочие даты».")
        return notes


def _items(n: int) -> str:
    return plural(n, "поручение", "поручения", "поручений")


def _lines(rows: list[list[str]]) -> int:
    """Сколько строк листа займёт раздел сводки: заголовок с шапкой таблицы и самая высокая графа каждой записи."""
    return 4 + sum(max(len(textwrap.wrap(cell, width)) for cell, width in zip(row, PAGE_CHARS)) for row in rows)


def _fit_one_page(path: Path) -> Path:
    """Ширина граф по содержанию и плотные строки: иначе таблицы сводки уходят на вторую страницу."""
    document = docx.Document(str(path))
    for table in document.tables:
        table.autofit = False
        for row in table.rows:
            for cell, width in zip(row.cells, PAGE_WIDTHS):
                cell.width = Mm(width)
                cell.paragraphs[0].paragraph_format.space_after = Pt(0)
    for paragraph in document.paragraphs:
        paragraph.paragraph_format.space_after = Pt(2)
        if not paragraph.text:
            paragraph.paragraph_format.line_spacing = Pt(4)
    document.save(str(path))
    return path


def _hinted(rec: Record) -> str:
    text = questions(rec)
    return f"{text} Возможная формулировка (предложил ИИ, проверьте): «{rec.hint}»." if rec.hint else text


def _moved(rec: Record) -> str:
    return f"; перенесён с {_date(rec.due)}, основание: {rec.reason}" if rec.new_due and rec.reason else ""


def _date(day: dt.date | None) -> str:
    return f"{day:%d.%m.%Y}" if day else "не указан"


def _clip(text: str, limit: int = 90) -> str:
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0].rstrip(" ,.;:") + "…"


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]
