"""Записи реестра: состояние на дату, сверка протокола с реестром, вопросы. Без файлов и сети."""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from dataclasses import dataclass, field

from kuam_core.tables import norm

from .dates import WorkCalendar

WORK, DONE, OFF = "в работе", "исполнено", "снято"
STATUSES = {"": WORK, **dict.fromkeys((WORK, "на исполнении", "на контроле", "исполняется", "выполняется", "в процессе",
                                       "не исполнено", "не выполнено", "исполнено частично", "выполнено частично",
                                       "частично исполнено", "частично выполнено", "просрочено", "орындалуда",
                                       "орындалмады"), WORK),
            **dict.fromkeys((DONE, "выполнено", "завершено", "исполнено в срок", "выполнено в срок", "орындалды",
                             "мерзімінде орындалды"), DONE),
            **dict.fromkeys((OFF, "снято с контроля", "снят с контроля", "отменено", "бақылаудан алынды"), OFF)}
LATE, SOON, NO_DATE, ACTIVE = "срок прошёл", "срок близко", "без срока", "в работе"
PROVED, UNPROVED = "исполнено, подтверждено", "исполнено, нет подтверждения"
STATES = (LATE, SOON, NO_DATE, ACTIVE, UNPROVED, PROVED, OFF)
ON_CONTROL = STATES[:4]
NO_DUE, BAD_DUE, NO_OWNER = "нет срока", "срок неясен", "нет ответственного"
NO_MAIN, NO_RESULT = "несколько ответственных без главного", "нет проверяемого результата"
BAD_STATUS = "статус не распознан"
EMPTY = {"", "нет", "жоқ"}


@dataclass
class Record:
    task: str
    owner: str = ""
    due: dt.date | None = None
    protocol: str = ""
    date: dt.date | None = None
    point: str = ""
    status: str = WORK
    mark: str = ""                                   # статус словами реестра
    done: dt.date | None = None
    proof: str = ""
    new_due: dt.date | None = None
    reason: str = ""
    number: str = ""
    how: str = ""                                    # расчёт срока
    quote: str = ""                                  # строка протокола или реестра
    source: str = ""
    doubts: dict[str, str] = field(default_factory=dict)      # что неясно → подробность
    fresh: bool = False                              # новая запись из протокола
    hint: str = ""                                   # формулировка, предложенная ИИ

    @property
    def deadline(self) -> dt.date | None:
        """Перенос действует только с основанием: срок меняет руководитель."""
        return self.new_due if self.new_due and self.reason else self.due

    @property
    def place(self) -> str:
        parts = [f"№ {self.protocol}" if self.protocol else "", f"п. {self.point}" if self.point else ""]
        return ", ".join(p for p in parts if p) or "без номера"

    @property
    def full_place(self) -> str:
        when = f" от {self.date:%d.%m.%Y}" if self.date and self.protocol else ""
        return f"протокол № {self.protocol}{when}, п. {self.point or '—'}" if self.protocol else "протокол не указан"

    def key(self) -> tuple[str, str]:
        return norm(self.protocol), norm(re.sub(r"^\s*(?:п|пункт|т|тармақ)\b\.?", "", self.point, flags=re.I))


def read_status(text: str) -> str | None:
    """«Исполнено [ФИО] 14.01.2027» → «исполнено». None — слова незнакомые, решает секретарь."""
    return STATUSES.get(norm(re.sub(r"\[[^\]]*\]|\d{1,2}\.\d{1,2}\.\d{2,4}(?:\s*г\b)?", " ", text)))


def state(rec: Record, today: dt.date, soon: int, calendar: WorkCalendar, by_workdays: bool) -> str:
    if rec.status == OFF:
        return OFF
    if rec.status == DONE:
        return UNPROVED if norm(rec.proof) in EMPTY else PROVED
    if rec.deadline is None:
        return NO_DATE
    if rec.deadline < today:
        return LATE
    return SOON if calendar.left(today, rec.deadline, by_workdays) <= soon else ACTIVE


def same(a: Record, b: Record) -> bool:
    """Номера протоколов каждый год начинаются заново, поэтому при известных датах сверяются и они."""
    return bool(a.protocol and a.point) and a.key() == b.key() and (not a.date or not b.date or a.date == b.date)


def _find(index: dict[tuple[str, str], list[Record]], rec: Record) -> Record | None:
    return next((r for r in index[rec.key()] if same(r, rec)), None) if rec.protocol and rec.point else None


def merge(registry: list[Record], items: list[Record]) -> tuple[list[Record], list[tuple[Record, Record]]]:
    """Добавить новые пункты. Уже внесённые не меняются: пары (реестр, протокол) вернутся для сверки сроков."""
    result, known, index = list(registry), [], defaultdict(list)
    for rec in registry:
        index[rec.key()].append(rec)
    numbers = [int(r.number) for r in registry if r.number.isdigit()]
    following = max(numbers, default=0) + 1
    for item in items:
        if old := _find(index, item):
            known.append((old, item))
            continue
        item.number, following = str(following), following + 1
        result.append(item)
        index[item.key()].append(item)
    return result, known


def repeats(registry: list[Record]) -> list[tuple[Record, Record]]:
    pairs, index = [], defaultdict(list)
    for rec in registry:
        if old := _find(index, rec):
            pairs.append((old, rec))
        index[rec.key()].append(rec)
    return pairs


def add_gaps(rec: Record) -> None:
    """Пробелы, которые видны по самой записи. Закрытые записи не трогаем, заполненные поля снимают вопрос."""
    if rec.status != WORK:
        rec.doubts.clear()
        return
    if rec.due or rec.deadline:
        rec.doubts.pop(NO_DUE, None)
        rec.doubts.pop(BAD_DUE, None)
    elif BAD_DUE not in rec.doubts:
        rec.doubts[NO_DUE] = ""
    if ";" not in rec.owner:
        rec.doubts.pop(NO_MAIN, None)
    if rec.owner:
        rec.doubts.pop(NO_OWNER, None)
    else:
        rec.doubts.setdefault(NO_OWNER, "")


def question(label: str, detail: str, rec: Record) -> str:
    return {
        NO_DUE: "До какой даты нужно исполнить поручение?",
        BAD_DUE: f"Какая точная дата исполнения{f' ({detail})' if detail else ''}?",
        NO_OWNER: f"Какая должность отвечает за исполнение{f' ({detail})' if detail else ''}?",
        NO_MAIN: f"Кто из них главный ответственный: {rec.owner.replace('; ', ' или ')}?",
        NO_RESULT: "Что подтвердит исполнение: документ, список или показатель?",
        BAD_STATUS: f"Поручение в работе, исполнено или снято? В графе «Статус» записано {detail}.",
    }.get(label, f"{label}: {detail}" if detail else label)


def questions(rec: Record) -> str:
    return " ".join(question(label, detail, rec) for label, detail in rec.doubts.items())


def doubts_text(rec: Record) -> str:
    """Запись вопросов в ячейку реестра; parse_doubts читает её обратно при следующем запуске."""
    return "; ".join(f"{label}: {detail.replace(';', ',')}" if detail else label for label, detail in rec.doubts.items())


def parse_doubts(text: str) -> dict[str, str]:
    pairs = (part.partition(": ") for part in re.split(r";\s*", text) if part.strip())
    return {label.strip(): detail.strip() for label, _, detail in pairs}


def is_vague(task: str, vague: list[str]) -> bool:
    """«Усилить работу» без документа, показателя или другого действия проверить нельзя."""
    flat = task.lower().replace("ё", "е")
    rest = flat
    for phrase in vague:
        rest = re.sub(rf"(?<!\w){re.escape(phrase.replace('ё', 'е'))}(?!\w)", " ", rest)
    measurable = re.search(r"\d\s*(?:%|процент|балл|пайыз)", flat)
    return rest != flat and not measurable and not has_action(rest)


INFINITIVE = re.compile(r"\b(?!опять|пять|девять|десять|шесть|память|печать|сеть|мать|кровать|тетрадь|речь|ночь|путь)"
                        r"(?:\w+(?:[аяеиоуы]ть|зти|чь|йти|расти)|\w*[внплр]ести|учесть)(?:ся|сь)?\b", re.I)
KK_ACTION = re.compile(r"\b(?:дайында|әзірле|ұсын|өткіз|бекіт|жаса|жарияла|орналастыр|енгіз|құру\b|жібер|аяқта|тексер|"
                       r"жинақта|жөнде|сатып\s+ал)\w*", re.I)


def has_action(text: str) -> bool:
    return bool(INFINITIVE.search(text) or KK_ACTION.search(text))
