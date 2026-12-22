"""Результат проверки договоров: замечания, календарь сроков, протокол DOCX, черновики писем."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from pathlib import Path

from kuam_core.contract import Bar, Chart, Draft, Finding, InputError, Metric, Result, Table
from kuam_core.export import save_docx, save_xlsx
from kuam_core.norms import Norms
from kuam_core.tables import plural

from .reading import Contract
from .rules import BLANKS, CHECKS, DATES, HIGH, HUMAN, REFUSAL, Event, Remark, contract_sum, tenge

OWNER = "Юридический отдел"
LEGAL = ("Агент показывает места для проверки и не даёт юридического заключения. "
         "Решение о согласовании договора принимает юрист.")
_ORDER = {"high": 0, "medium": 1, "low": 2, "info": 3}
_LEVEL = {"high": "важно", "medium": "исправить", "low": "проверить человеку"}
_LETTERS = 5                     # писем в очереди согласования; остальные тексты есть в протоколе


@dataclass
class Checked:
    contract: Contract
    remarks: list[Remark] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    statuses: dict[str, str] = field(default_factory=dict)
    later: list[str] = field(default_factory=list)              # заполняют в день подписи

    def __post_init__(self):
        self.remarks.sort(key=lambda r: _ORDER[r.severity])

    @property
    def contractors(self) -> str:
        """Все стороны, кроме университета: по ним юрист узнаёт договор."""
        parties = self.contract.parties
        names = [p.shown for p in parties if "университет" not in p.name] or [p.shown for p in parties if len(parties) > 1]
        return ", ".join(names) or "не выделен"                  # физическое лицо или название без кавычек

    def doubts(self, event: Event) -> bool:
        """К этому сроку есть замечание: пока его не исправят, в календарь отдела он не идёт."""
        return any(r.check == DATES and r.line == event.line for r in self.remarks)


@dataclass
class Report:
    today: dt.date
    remind: int
    norms: Norms
    checked: list[Checked] = field(default_factory=list)
    problems: list[Finding] = field(default_factory=list)       # файлы, которые не проверены
    notes: list[str] = field(default_factory=list)

    def result(self, out: Path) -> Result:
        remarks = [r for c in self.checked for r in c.remarks]
        bad, important = [c for c in self.checked if c.remarks], sum(r.severity == HIGH for r in remarks)
        ahead = [(c, e) for c, e in self._dated() if e.date >= self.today and not c.doubts(e)]
        clean, total = len(self.checked) - len(bad), len(self.checked)
        verb = "Проверен" if total % 10 == 1 and total % 100 != 11 else "Проверено"
        summary = f"{verb} {plural(total, 'проект договора', 'проекта договоров', 'проектов договоров')}: " + (
            f"{clean} без замечаний, в {len(bad)} есть что исправить или уточнить до подписи "
            f"({plural(len(remarks), 'замечание', 'замечания', 'замечаний')}, важных {important})." if bad else "замечаний нет.")
        if ahead:
            contract, event = ahead[0]
            summary += (f" В календаре {plural(len(ahead), 'срок', 'срока', 'сроков')}, ближайший "
                        f"{event.date:%d.%m.%Y}: {event.what.lower()}, «{contract.contract.label}».")
        per_check = {name: sum(r.check == name for r in remarks) for name in CHECKS}
        calendar, floating, matrix, card = self._calendar(), self._floating(), self._matrix(), self._card()
        files = [self._protocol(out / "Протокол замечаний.docx", summary),
                 save_xlsx(out / "Календарь сроков.xlsx", [calendar, floating, matrix], "Сроки по проектам договоров")]
        return Result(
            summary=summary,
            metrics=[Metric("Проектов договоров", str(total), f"без замечаний {clean}"),
                     Metric("Замечаний", str(len(remarks)), "до подписи", "warn" if remarks else "good"),
                     Metric("Важных", str(important), "суммы, даты, стороны, условия", "bad" if important else "good"),
                     Metric("Ближайший срок", f"{ahead[0][1].date:%d.%m.%Y}" if ahead else "—",
                            ahead[0][1].what if ahead else "дат в договорах нет")],
            charts=[Chart("Замечания по видам проверки",
                          [Bar(name, n, str(n), "warn" if n else "good") for name, n in per_check.items()],
                          max(*per_check.values(), 1), f"Проверено договоров: {total}")],
            findings=sorted([*self.problems, *(self._finding(c, r) for c in self.checked for r in c.remarks)],
                            key=lambda f: _ORDER[f.severity]),
            tables=[matrix, calendar, *([floating] if floating.rows else []), card],
            drafts=self._drafts(ahead), files=files,
            notes=[LEGAL, "Условие считается найденным по словам из списка юриста. Хорошо ли оно написано, "
                          "агент не оценивает.",
                   "Праздники и переносы в календаре не учтены.", *self.notes])

    def basis(self, key: str) -> str:
        """Ключ нормы или основание, которое юрист написал в своём списке словами."""
        try:
            norm = self.norms.get(key)
        except InputError:
            return key
        return f"{self.norms.ref(key)} ({norm.title[:1].lower()}{norm.title[1:]}: {norm.value})"

    def _finding(self, c: Checked, r: Remark) -> Finding:
        return Finding(r.severity, f"{'Проверить человеку: ' if r.severity == HUMAN else ''}{r.title}",
                       f"{c.contract.label}. {r.why}", f"{r.quote}. Основание: {self.basis(r.norm)}",
                       f"{c.contract.file}, {r.line.where}", r.fix, OWNER)

    def _dated(self) -> list[tuple[Checked, Event]]:
        return sorted(((c, e) for c in self.checked for e in c.events if e.date), key=lambda x: x[1].date)

    # ---------- таблицы ----------
    def _calendar(self) -> Table:
        rows = []
        for c, e in self._dated():
            left = (e.date - self.today).days
            early = max(e.date - dt.timedelta(self.remind), self.today)
            if c.doubts(e):
                left, early, how = "—", "—", "дата с замечанием, сначала исправить"
            elif left < 0:
                left, early, how = "прошёл", "—", e.how
            else:
                how = e.how
            rows.append([e.date, left, early, e.what, c.contract.label, c.contractors, how, e.line.where])
        return Table("Календарь сроков", ["Дата", "Осталось дней", "Напомнить", "Что наступает", "Договор",
                                          "Контрагент", "Как посчитано", "Где в договоре"], rows,
                     f"На {self.today:%d.%m.%Y}. Напоминание за {plural(self.remind, 'день', 'дня', 'дней')}")

    def _floating(self) -> Table:
        rows = [[e.what, e.how, e.line.quote(), c.contract.label, e.line.where]
                for c in self.checked for e in c.events if not e.date]
        return Table("Сроки от события", ["Что", "Срок", "Текст договора", "Договор", "Где в договоре"], rows,
                     "Дату можно поставить после подписания договора, акта или накладной")

    def _matrix(self) -> Table:
        rows = []
        for c in self.checked:
            counts = {name: sum(r.check == name for r in c.remarks) for name in CHECKS}
            rows.append([c.contract.label, *(plural(n, "замечание", "замечания", "замечаний") if (n := counts[name])
                                             else c.statuses[name] for name in CHECKS)])
        return Table("Проверки по договорам", ["Договор", *CHECKS], rows,
                     "После двоеточия — сколько чисел, дат, строк или условий сошлось")

    def _card(self) -> Table:
        rows = []
        for c in self.checked:
            amount = contract_sum(c.contract)
            rows.append([c.contract.label, c.contract.kind or "не определён", c.contractors,
                         tenge(amount[0]) if amount else "общая сумма не указана", "; ".join(c.later) or "—", c.contract.file])
        return Table("Как агент понял договоры", ["Договор", "Вид", "Контрагент", "Сумма", "Заполнить при подписании",
                                                  "Файл"], rows, "Если вид или сумма определены неверно, проверьте договор вручную")

    # ---------- документы и письма ----------
    def _protocol(self, path: Path, summary: str) -> Path:
        sections = [("", [f"Дата проверки: {self.today:%d.%m.%Y}. {summary}", LEGAL])]
        for c in sorted(self.checked, key=lambda x: min((_ORDER[r.severity] for r in x.remarks), default=9)):
            if not c.remarks:
                continue
            rows = [[i, r.line.where, r.quote, f"{r.title}. {r.why}", r.fix, _LEVEL[r.severity]]
                    for i, r in enumerate(c.remarks, start=1)]
            sections.append((c.contract.label, [
                f"Контрагент: {c.contractors}; файл «{c.contract.file}»",
                Table("", ["№", "Пункт", "Цитата", "Что проверить", "Предложение", "Важность"], rows)]))
        if clean := [c.contract.label for c in self.checked if not c.remarks]:
            sections.append(("Без замечаний", [f"{i}. {label}" for i, label in enumerate(clean, start=1)]))
        if self.problems:
            sections.append(("Не проверено", [f"{f.source}: {f.detail}" for f in self.problems]))
        used = dict.fromkeys(self.basis(r.norm) for c in self.checked for r in c.remarks)
        if used:
            sections.append(("Основания", [f"{i}. {text}" for i, text in enumerate(used, start=1)]))
        sections.append(("", ["Юрист ____________________        Дата ____________"]))
        return save_docx(path, "Протокол замечаний к проектам договоров", sections,
                         "«Правило вуза» — предложенное правило, его утверждает университет.")

    def _drafts(self, ahead: list[tuple[Checked, Event]]) -> list[Draft]:
        bad = sorted((c for c in self.checked if c.remarks), key=lambda c: -sum(r.severity == HIGH for r in c.remarks))
        drafts = [Draft("message", f"Замечания: {c.contract.label}", self._letter(c),
                        f"Инициатор договора{f', для передачи: {c.contractors}' if c.contract.parties[1:] else ''}",
                        f"Протокол замечаний, {plural(len(c.remarks), 'пункт', 'пункта', 'пунктов')}") for c in bad[:_LETTERS]]
        if len(bad) > _LETTERS:
            self.notes.append(f"Писем подготовлено {_LETTERS} из {len(bad)}, тексты остальных замечаний — в протоколе.")
        if ahead:
            lines = [f"{e.date:%d.%m.%Y} — {e.what.lower()}: {c.contract.label}" for c, e in ahead]
            refusals = sum(e.what == REFUSAL for _, e in ahead)
            drafts.append(Draft("record", "Внести сроки договоров в календарь отдела",
                                "После подписания внести в календарь:\n" + "\n".join(lines), OWNER,
                                f"Календарь сроков: {plural(len(ahead), 'дата', 'даты', 'дат')}, из них последних дней "
                                f"для отказа от продления — {refusals}"))
        return drafts

    def _letter(self, c: Checked) -> str:
        points = "\n".join(f"{i}. {_letter_place(r)}: {r.title[:1].lower()}{r.title[1:]}"
                           f"{f', {r.quote}' if r.check == BLANKS else ''}. {'' if r.check == BLANKS else r.why + ' '}"
                           f"Предложение: {r.fix[:1].lower()}{r.fix[1:].rstrip('.')}."
                           for i, r in enumerate(c.remarks, start=1))
        return (f"Здравствуйте!\n\nЮридический отдел прочитал проект «{c.contract.label}». До подписания просим "
                f"уточнить или исправить:\n{points}\n\nПросим прислать обновлённый проект в формате DOCX. "
                "Если условие согласовано намеренно, напишите об этом: юрист рассмотрит его отдельно.")


def _letter_place(r: Remark) -> str:
    """Контрагенту понятен номер пункта; место в файле нужно, только если пункта нет."""
    return f"Пункт {r.line.clause}" if r.line.clause else r.line.place[:1].upper() + r.line.place[1:]
