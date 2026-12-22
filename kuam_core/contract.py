"""Контракт агента: что он принимает, что возвращает и что остаётся решать человеку."""

from __future__ import annotations

import datetime as dt
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .ai import AI
    from .norms import Norms

SEVERITIES = ("high", "medium", "low", "info")
TONES = ("neutral", "good", "warn", "bad")
DATA_CLASSES = {
    "open": "открытые: уже опубликованы или предназначены для публикации",
    "internal": "внутренние: служебные документы вуза без общего доступа",
    "personal": "персональные данные студентов, сотрудников или абитуриентов",
}
DRAFT_KINDS = {"message": "Сообщение", "task": "Поручение", "document": "Документ", "record": "Запись в реестр"}


class InputError(ValueError):
    """Ошибка во входных файлах. Текст показывается пользователю как есть: что не так и что сделать."""


@dataclass(frozen=True)
class Column:
    key: str
    title: str
    aliases: tuple[str, ...] = ()
    required: bool = True


@dataclass(frozen=True)
class InputSpec:
    key: str
    title: str
    hint: str
    formats: tuple[str, ...]            # расширения с точкой: (".xlsx", ".csv")
    required: bool = True
    multiple: bool = False
    columns: tuple[Column, ...] = ()


@dataclass(frozen=True)
class Param:
    key: str
    title: str
    default: str
    hint: str = ""
    kind: str = "text"                  # text | number | date
    minimum: float | None = None
    maximum: float | None = None


@dataclass(frozen=True)
class Manifest:
    key: str
    order: int
    name_ru: str
    name_kk: str
    tagline: str                        # одна строка: что делает
    problem: str
    owner: str                          # подразделение-хозяин
    trigger: str                        # когда запускается, словами
    steps: tuple[str, ...]
    outputs: tuple[str, ...]
    ai_role: str
    human_decision: str
    analog: str
    analog_url: str
    analog_result: str = ""             # что вуз опубликовал о результате; пусто — «не опубликован»
    inputs: tuple[InputSpec, ...] = ()
    params: tuple[Param, ...] = ()
    data: str = "internal"              # ключ DATA_CLASSES; внешняя модель разрешена только для open, локальная — для всех
    schedule_hours: int | None = None   # перезапуск по расписанию на последних файлах


@dataclass
class Metric:
    label: str
    value: str
    note: str = ""
    tone: str = "neutral"


@dataclass
class Finding:
    severity: str                       # high | medium | low | info
    title: str
    detail: str
    evidence: str                       # на чём основано: значение, цитата, расчёт
    source: str                         # файл и строка/страница/адрес
    action: str                         # что предлагается сделать
    owner: str = ""


@dataclass
class Table:
    title: str
    columns: list[str]
    rows: list[list[Any]]
    note: str = ""


@dataclass
class Bar:
    label: str
    value: float
    text: str = ""
    tone: str = "neutral"


@dataclass
class Chart:
    title: str
    bars: list[Bar]
    maximum: float = 100.0
    note: str = ""


@dataclass
class Draft:
    """Черновик, который вступает в силу только после решения сотрудника."""
    kind: str
    title: str
    body: str
    addressee: str
    basis: str                          # основание: почему агент это предлагает


@dataclass
class Turn:
    who: str                            # user | agent
    text: str
    source: str = ""


@dataclass
class Dialog:
    title: str
    turns: list[Turn]


@dataclass
class Result:
    summary: str
    metrics: list[Metric] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    charts: list[Chart] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)
    dialogs: list[Dialog] = field(default_factory=list)
    drafts: list[Draft] = field(default_factory=list)
    files: list[Path] = field(default_factory=list)
    restricted: list[Path] = field(default_factory=list)   # из files: скачает только уполномоченный сотрудник
    notes: list[str] = field(default_factory=list)   # оговорки: что не проверено и почему

    def check(self) -> None:
        """Контракт проверяется перед сохранением: агент не может вернуть вывод без основания."""
        for f in self.findings:
            if f.severity not in SEVERITIES:
                raise ValueError(f"неизвестная важность «{f.severity}» у замечания «{f.title}»")
            if not f.evidence.strip() or not f.source.strip():
                raise ValueError(f"замечание «{f.title}» без основания или источника")
        for m in self.metrics:
            if m.tone not in TONES:
                raise ValueError(f"неизвестный тон «{m.tone}» у показателя «{m.label}»")
        for d in self.drafts:
            if d.kind not in DRAFT_KINDS:
                raise ValueError(f"неизвестный вид черновика «{d.kind}»")
            if not d.basis.strip():
                raise ValueError(f"черновик «{d.title}» без основания")
        if not {Path(p).name for p in self.restricted} <= {Path(p).name for p in self.files}:
            raise ValueError("закрытый файл не указан среди файлов результата")
        for t in self.tables:
            for row in t.rows:
                if len(row) != len(t.columns):
                    raise ValueError(f"таблица «{t.title}»: в строке {len(row)} значений вместо {len(t.columns)}")

    def to_dict(self) -> dict:
        data = asdict(self)
        data["files"] = [Path(p).name for p in self.files]
        data["restricted"] = [Path(p).name for p in self.restricted]
        return data


@dataclass
class Context:
    """Всё, что агент получает от ядра."""
    out_dir: Path
    today: dt.date
    ai: "AI"
    demo: bool = False
    state_dir: Path | None = None       # память агента между запусками; у демонстрации своя, пустая
    norms: "Norms | None" = None        # нормы и пороги из agents/<ключ>/norms.csv и data/norms


class Agent:
    """Базовый класс. Агент задаёт manifest, demo_inputs и run."""

    manifest: Manifest

    def demo_inputs(self, folder: Path) -> dict[str, list[Path]]:
        """Создать в папке вымышленные файлы для показа и вернуть их по ключам входов."""
        raise NotImplementedError

    def demo_params(self) -> dict[str, str]:
        return {}

    def demo_date(self) -> dt.date | None:
        """Дата показа, если демонстрационные данные привязаны к дате."""
        return None

    def run(self, inputs: dict[str, list[Path]], params: dict[str, str], ctx: Context) -> Result:
        raise NotImplementedError

    def router(self, services):
        """Необязательные собственные страницы агента (fastapi.APIRouter), адрес /agents/<ключ>/app.

        services — kuam_core.web.app.Services: проверка входа, хранилище, шаблоны.
        """
        return None
