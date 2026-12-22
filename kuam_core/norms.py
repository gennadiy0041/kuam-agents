"""Нормы и пороги отдельно от кода: изменился приказ — правят строку таблицы, а не программу.

У агента лежит norms.csv со значениями по умолчанию. Вуз меняет их, положив свою таблицу
data/norms/<агент>.xlsx или .csv: строки с тем же ключом заменяются, остальные остаются.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .contract import Column, InputError, Table
from .tables import norm as simplify
from .tables import read_table, to_decimal, to_text

COLUMNS = (
    Column("key", "Ключ"),
    Column("title", "Правило"),
    Column("value", "Значение"),
    Column("source", "Источник", ("основание", "документ")),
    Column("edition", "Редакция", ("дата редакции",), required=False),
    Column("url", "Ссылка", required=False),
    Column("confirmed", "Сверено с текстом", ("сверено",), required=False),
)


@dataclass(frozen=True)
class Norm:
    key: str
    title: str
    value: str
    source: str
    edition: str = ""
    url: str = ""
    confirmed: bool = False

    @property
    def own(self) -> bool:
        """Предложенное значение, за которым нет приказа: его утверждает сам университет."""
        return simplify(self.source).startswith("правило вуза")


class Norms:
    """Таблица норм одного агента. Помнит, какие нормы понадобились: они попадут в результат."""

    def __init__(self, items: list[Norm] | None = None):
        self._items = {n.key: n for n in items or []}
        self._used: list[str] = []

    @classmethod
    def load(cls, agent_folder: Path, override_folder: Path | None = None) -> "Norms":
        items: dict[str, Norm] = {}
        paths = [agent_folder / "norms.csv"]
        if override_folder:
            paths += [override_folder / f"{agent_folder.name}{suffix}" for suffix in (".csv", ".xlsx")]
        for path in paths:
            if path.is_file():
                for row in read_table(path, COLUMNS):
                    item = Norm(*(to_text(row[c.key]) for c in COLUMNS[:-1]), simplify(row["confirmed"]) == "да")
                    if not item.key or not item.value or not item.source:
                        raise InputError(f"Нормы «{path.name}», строка {row['_row']}: нужны ключ, значение и источник.")
                    items[item.key] = item
        return cls(list(items.values()))

    def get(self, key: str) -> Norm:
        if key not in self._items:
            raise InputError(f"В таблице норм нет строки «{key}». Верните её в data/norms или удалите свою таблицу.")
        if key not in self._used:
            self._used.append(key)
        return self._items[key]

    def number(self, key: str) -> Decimal:
        item = self.get(key)
        value = to_decimal(item.value)
        if value is None:
            raise InputError(f"Норма «{item.title}»: нужно число, а указано «{item.value}».")
        return value

    def text(self, key: str) -> str:
        return self.get(key).value

    def ref(self, key: str) -> str:
        """Ссылка на основание для замечания: «п. 12 приказа № 2, ред. 05.05.2026»."""
        item = self.get(key)
        return item.source + (f", ред. {item.edition}" if item.edition else "")

    def table(self) -> Table | None:
        rows = [[n.title, n.value, n.source, n.edition or "—",
                 "да" if n.confirmed else "утверждает вуз" if n.own else "нет"]
                for n in (self._items[k] for k in self._used)]
        if not rows:
            return None
        return Table("Правила, по которым проверял агент",
                     ["Правило", "Значение", "Источник", "Редакция", "Сверено с текстом"], rows,
                     "Если приказ изменится, сотрудник правит строку в этой таблице. Программист не нужен")

    def notes(self) -> list[str]:
        """Оговорки к результату: какие нормы не сверены и какие правила вуз ещё не утвердил."""
        doubtful = [n for n in (self._items[k] for k in self._used) if not n.confirmed]
        groups = (("Не сверено с официальным текстом, проверьте до использования", [n for n in doubtful if not n.own]),
                  ("Предложенные правила, их утверждает университет", [n for n in doubtful if n.own]))
        return [f"{title}: {'; '.join(n.title for n in items)}." for title, items in groups if items]
