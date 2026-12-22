"""Чтение выгрузок: таблицы превращаются в заявки, отметки и касания, спорные строки — в список для исправления."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, fields, replace
from pathlib import Path

from kuam_core.contract import Column, InputError
from kuam_core.privacy import mask
from kuam_core.tables import ROW, norm, read_rows, read_table, to_date, to_decimal, to_text

from .rules import FINISHED, LEVELS, Application, Mark, Step, Touch, day_month

ID = Column("id", "ID заявки", ("id", "номер заявки", "№ заявки", "код заявки", "заявка", "номер заявления",
                                "id сделки", "өтінім нөмірі", "өтініш нөмірі"))
APPLICATIONS = (
    ID,
    Column("level", "Уровень", ("уровень обучения", "уровень образования", "степень", "деңгейі", "оқу деңгейі")),
    Column("language", "Язык общения", ("язык", "язык обучения", "тілі", "оқу тілі")),
    Column("applied", "Дата заявки", ("дата подачи", "дата подачи заявления", "дата создания", "дата создания сделки",
                                      "создана", "өтінім күні", "өтініш күні")),
    Column("stage", "Текущий этап", ("этап", "этап сделки", "стадия", "кезең", "ағымдағы кезең")),
    Column("status", "Статус", ("статус заявки", "состояние", "мәртебесі", "мәртебе"), required=False),
    Column("program", "Программа", ("образовательная программа", "группа образовательных программ", "оп", "направление",
                                    "білім беру бағдарламасы"), required=False),
    # «Дата изменения» сюда не подходит: CRM меняет её при любой правке карточки, и простой не был бы виден
    Column("moved", "Дата этапа", ("дата смены этапа", "дата изменения этапа", "кезең күні"), required=False),
)
MARKS = (ID, Column("step", "Шаг", ("документ", "название шага", "қадам", "құжат")),
         Column("done", "Выполнен", ("выполнено", "отметка", "орындалды")),
         Column("date", "Дата", ("дата выполнения", "дата отметки", "дата сдачи", "күні"), required=False))
CONTACTS = (ID, Column("date", "Дата", ("дата касания", "дата звонка", "дата сообщения", "күні")),
            Column("step", "Шаг", ("тема", "о чём", "қадам"), required=False),
            Column("result", "Результат", ("итог", "ответ", "комментарий", "нәтиже", "нәтижесі"), required=False))
CHECKLIST = (
    Column("name", "Шаг", ("название шага", "документ")), Column("order", "Порядок", ("номер", "№")),
    Column("level", "Уровень"), Column("required", "Обязательный", ("обязателен",)),
    Column("deadline", "Крайний срок", ("срок",), required=False),
    Column("remind", "Напомнить через, дней", ("напомнить через", "через сколько дней напомнить")),
    Column("ru", "Текст на русском", ("текст рус",)), Column("kk", "Текст на казахском", ("текст каз",)),
)
WORDS = (Column("kind", "Вид"), Column("variant", "В выгрузке"), Column("value", "Значение"))
WORD_KINDS = ("статус", "уровень", "язык", "этап", "выполнен", "не писать")

# Колонки с личными данными: слово в заголовке, начало слова или заголовок целиком
PERSONAL_WORDS = {"иин", "жсн", "фио", "имя", "тегі", "есімі", "жөні", "туған", "тел"}
PERSONAL_STEMS = ("фамили", "отчеств", "телефон", "мобильн", "email", "mail", "почт", "пошта", "рожден", "паспорт")
PERSONAL_TITLES = {"ф и о", "контакт", "основной контакт", "контактное лицо", "абитуриент", "поступающий", "студент",
                   "заявитель", "клиент", "родитель", "талапкер", "адрес"}
PERSONAL_VALUES = {"ИИН": "ИИН", "ТЕЛЕФОН": "номер телефона", "ПОЧТА": "адрес почты", "ФИО": "ФИО"}
TITLES = {"program": "программа", "level": "уровень", "language": "язык", "applied": "дата заявки", "stage": "этап",
          "moved": "дата этапа", "status": "статус"}
TOTALS = {"итого", "всего", "жиыны", "барлығы"}
FIX_WORD = "исправьте значение или дополните словарь"


@dataclass(frozen=True)
class Problem:
    file: str
    row: int | None                     # None — замечание ко всему файлу
    id: str
    what: str
    effect: str                         # как агент поступил с этой строкой


class Words:
    """Словарь: как значение называется в выгрузке и что оно значит для агента."""

    def __init__(self, path: Path):
        self._map: dict[str, dict[str, str]] = {}
        for row in read_table(path, WORDS):
            self._map.setdefault(norm(row["kind"]), {})[norm(to_text(row["variant"]))] = to_text(row["value"])
        if missing := [k for k in WORD_KINDS if k not in self._map]:
            raise InputError(f"Словарь «{path.name}»: нет строк вида «{'», «'.join(missing)}». "
                             "Возьмите за образец words.csv из папки агента.")

    def find(self, kind: str, value) -> str:
        return self._map.get(kind, {}).get(norm(to_text(value)), "")

    def values(self, kind: str) -> list[str]:
        return list(dict.fromkeys(self._map[kind].values()))

    def silence(self, result) -> str:
        """Слова из словаря, которыми человек просит ему не писать. Сравниваем целыми словами."""
        text = " ".join(["", *re.findall(r"\w+", norm(result)), ""])
        return next((phrase for phrase in self._map["не писать"] if f" {phrase} " in text), "")


class Book:
    """Одна выгрузка: строки без личных данных и подписей, замечания копятся в общем списке."""

    def __init__(self, path: Path, columns: tuple[Column, ...], today: dt.date, problems: list[Problem]):
        self.path, self.today, self._problems, self._strangers = path, today, problems, set()
        self.rows = read_table(path, columns, merged_numbers=True)
        refuse_personal_data(path, first_row=self.rows[0][ROW])
        above = ""
        for row in self.rows:
            row["id"], row["above"] = to_text(row["id"]), above
            above = row["id"] or above

    def __iter__(self):
        return (row for row in self.rows if self._usable(row))

    def _usable(self, row: dict) -> bool:
        filled = any(to_text(value) for key, value in row.items() if key not in ("id", "above", ROW))
        if not row["id"]:
            self.note(row, "Не указан ID заявки",
                      "строка не учтена; если ячейки объединены, разъедините их и заполните ID")
        elif TOTALS & set(norm(row["id"]).split()[:1]):
            self.note({ROW: row[ROW]}, "Строка с итогом", "строка не учтена")
        elif not filled and not re.fullmatch(r"\S*\d\S*", row["id"]):
            self.note({ROW: row[ROW]}, "Подпись или пояснение, а не заявка", "строка не учтена")
        else:
            return True
        return False

    def note(self, row: dict, what: str, effect: str) -> None:
        self._problems.append(Problem(self.path.name, row.get(ROW), row.get("id", ""), what, effect))

    def unknown(self, row: dict, key: str, kind: str, effect: str) -> None:
        text = to_text(row[key])
        self.note(row, f"Непонятный {kind}: «{text}»" if text else f"{kind.capitalize()} не указан", effect)

    def date(self, row: dict, key: str, title: str, effect: str, required: bool = False) -> dt.date | None:
        """Дата не позже сегодняшней. Непонятную и будущую дату показываем сотруднику."""
        day, text = to_date(row[key]), to_text(row[key])
        if day and day <= self.today:
            return day
        if day:
            self.note(row, f"{title} в будущем: {day:%d.%m.%Y}", effect)
        elif text or required:
            self.note(row, f"{title} не читается: {text}" if text else f"{title} не указана", effect)
        return None

    def about(self, row: dict, apps: dict[str, Application]) -> Application | None:
        """Заявка, к которой относится строка. О чужом ID сообщаем один раз: строк с ним бывает много."""
        if row["id"] not in apps and row["id"] not in self._strangers:
            self._strangers.add(row["id"])
            self.note(row, "Такой заявки нет в выгрузке заявок", "все строки файла с этим ID не учтены")
        return apps.get(row["id"])


def refuse_personal_data(path: Path, first_row: int) -> None:
    """Агент работает с ID заявки. Файл с ИИН, ФИО, телефоном или почтой не принимаем.

    Читаем файл целиком через read_rows: read_table отдаёт только известные колонки, лишнюю он бы не показал.
    """
    for number, cells in read_rows(path):
        texts = [t for t in map(to_text, cells) if t]
        if number < first_row and len(texts) > 1:
            if found := [t for t in texts if _personal_title(t)]:
                raise InputError(f"Файл «{path.name}»: удалите колонку «{found[0]}» и загрузите файл снова. "
                                 "Агенту нужен только ID заявки, личные данные остаются в вашей системе.")
        for tag, value in mask(" | ".join(texts)).mapping.items():
            kind = tag[1:].split("-")[0]
            if kind in PERSONAL_VALUES and not (kind == "ФИО" and "." in value):    # «им. Ш. Уалиханова» — не ФИО
                raise InputError(f"Файл «{path.name}», строка {number}: похоже на {PERSONAL_VALUES[kind]}. "
                                 "Удалите личные данные из файла и загрузите его снова.")


def _personal_title(title: str) -> bool:
    words = norm(title).split()
    return norm(title) in PERSONAL_TITLES or any(w in PERSONAL_WORDS or w.startswith(PERSONAL_STEMS) for w in words)


def read_applications(path: Path, words: Words, today: dt.date, problems: list[Problem],
                      levels: set[str]) -> dict[str, Application]:
    """levels — уровни, для которых в списке шагов есть обязательные шаги."""
    book, found = Book(path, APPLICATIONS, today, problems), {}
    has_status = any(to_text(row["status"]) for row in book.rows)
    if not has_status:
        book.note({}, "Нет колонки «Статус» или она пустая", "завершённые заявки определены по этапу")
    for row in book:
        app = _application(row, book, words, levels, has_status)
        first = found.setdefault(app.id, app)
        if first is app:
            continue
        differ = [TITLES[f.name] for f in fields(app)
                  if f.name in TITLES and getattr(app, f.name) != getattr(first, f.name)]
        if differ:
            found[app.id] = replace(first, conflict=True)
            book.note(row, f"Повтор ID, в строке {first.row} другие данные: {', '.join(differ)}",
                      "заявка не попадёт в список, пока не останется одна строка")
        else:
            book.note(row, f"Повтор строки {first.row}", "заявка учтена один раз")
    if not found:
        raise InputError(f"В файле «{path.name}» нет ни одной заявки с ID.")
    return found


def _application(row: dict, book: Book, words: Words, levels: set[str], has_status: bool) -> Application:
    stage = words.find("этап", row["stage"])
    status = words.find("статус", row["status" if has_status else "stage"])
    if not status and stage and not has_status:
        status = "активна"                    # в CRM без статусов сделка открыта, пока не дошла до последнего этапа
    if not status:
        book.unknown(row, "status" if has_status else "stage", "статус" if has_status else "этап",
                     f"заявка не попадёт в список; {FIX_WORD}")
    level = words.find("уровень", row["level"])
    if level not in LEVELS:
        book.unknown(row, "level", "уровень", f"заявка не попадёт в список; {FIX_WORD}")
    elif level not in levels:
        book.note(row, f"В списке шагов нет обязательных шагов для уровня «{level}»",
                  "заявка не попадёт в список; дополните список шагов")
    language = words.find("язык", row["language"])
    if status and status not in FINISHED:     # у завершённых заявок этап и язык ни на что не влияют
        if not stage:
            book.unknown(row, "stage", "этап", "в воронке показан отдельной строкой")
        if not language:
            book.unknown(row, "language", "язык", f"сообщение не готовим; {FIX_WORD}")
    return Application(
        id=row["id"], row=row[ROW], program=to_text(row["program"]) or "Не указана",
        level=level if level in levels else "", language=language or norm(to_text(row["language"])),
        applied=book.date(row, "applied", "Дата заявки", "заявка не попадёт в список, пока дата не исправлена", True),
        stage=stage or to_text(row["stage"]) or "Этап не указан",
        moved=book.date(row, "moved", "Дата этапа", "дата этапа не учтена"), status=status)


def read_marks(path: Path, words: Words, today: dt.date, problems: list[Problem], apps: dict[str, Application],
               steps: list[Step]) -> dict[str, list[Mark]]:
    book, names, marks, known = Book(path, MARKS, today, problems), _step_names(steps), {}, False
    levels = {name: {level for s in steps if s.name == name for level in s.levels} for name in names.values()}
    for row in book:
        if not (app := book.about(row, apps)):
            continue
        name = _step_name(row["step"], names, words)
        if not name:
            book.note(row, f"Шага «{to_text(row['step']) or 'пусто'}» нет в списке шагов", "отметка не учтена")
            continue
        known = True
        if app.level and app.level not in levels[name]:
            book.note(row, f"Шаг «{name}» не относится к уровню «{app.level}»", "отметка не учтена")
            continue
        done = words.find("выполнен", row["done"]) if norm(to_text(row["done"])) else "нет"     # прочерк — тоже «нет»
        if not done:
            book.note(row, f"Непонятная отметка: «{to_text(row['done'])}»",
                      "шаг считаем незакрытым, сообщение о нём не готовим")
        date = book.date(row, "date", "Дата шага", "отметка учтена без даты")
        marks.setdefault(app.id, []).append(Mark(name, row[ROW], done == "да" if done else None, date))
    if not known:
        raise InputError(f"Файл «{path.name}» не подходит к заявкам: ни одна строка не совпала по ID и названию шага. "
                         "Проверьте, что обе выгрузки сделаны из одной системы.")
    for row in book.rows:       # строка без ID скорее всего о заявке выше: чей это шаг, решит человек, а не агент
        name = _step_name(row["step"], names, words)
        if not row["id"] and name and row["above"] in apps:
            marks.setdefault(row["above"], []).append(Mark(name, row[ROW], None, None))
    return marks


def read_contacts(path: Path, words: Words, today: dt.date, problems: list[Problem], apps: dict[str, Application],
                  steps: list[Step]) -> dict[str, list[Touch]]:
    """Непонятную дату касания считаем сегодняшней: лучше подождать, чем написать человеку лишний раз."""
    if _only_heading(path, CONTACTS):
        return {}
    book, names, touches = Book(path, CONTACTS, today, problems), _step_names(steps), {}
    for row in book:
        if not book.about(row, apps):
            continue
        name = _step_name(row["step"], names, words)
        if not name and to_text(row["step"]):
            book.note(row, f"Шага «{to_text(row['step'])}» нет в списке шагов", "касание учтено без шага")
        date = book.date(row, "date", "Дата касания", "касание считаем сегодняшним", True) or today
        touches.setdefault(row["id"], []).append(Touch(row[ROW], date, name, words.silence(row["result"])))
    return touches


def _only_heading(path: Path, columns: tuple[Column, ...]) -> bool:
    """Журнал завели, но записей ещё нет: последняя непустая строка файла — заголовки."""
    last = {norm(cell) for cell in read_rows(path)[-1][1]}
    return all(last & {norm(name) for name in (c.title, *c.aliases)} for c in columns if c.required)


def _step_names(steps: list[Step]) -> dict[str, str]:
    return {norm(s.name): s.name for s in steps}


def _step_name(value, names: dict[str, str], words: Words) -> str:
    return names.get(norm(value)) or names.get(norm(words.find("шаг", value)), "")


def read_checklist(path: Path, words: Words) -> list[Step]:
    """Список шагов ведёт вуз, поэтому ошибку в нём не обходим, а просим исправить."""
    steps: list[Step] = []
    for row in read_table(path, CHECKLIST):
        where = f"Список шагов «{path.name}», строка {row[ROW]}"
        order, remind = to_decimal(row["order"]), to_decimal(row["remind"])
        required = words.find("выполнен", row["required"])
        if not to_text(row["name"]) or order is None or remind is None or remind < 0 or not required:
            raise InputError(f"{where}: нужны название шага, порядок числом, «да» или «нет» в колонке "
                             "«Обязательный» и число дней до напоминания.")
        texts = {"русский": to_text(row["ru"]), "казахский": to_text(row["kk"])}
        for text in texts.values():
            if set(text.replace("{срок}", "")) & set("{}"):
                raise InputError(f"{where}: в тексте допустимо только поле {{срок}}. Имя обозначьте как [имя].")
        step = Step(to_text(row["name"]), row[ROW], int(order), _levels(row["level"], words, where),
                    required == "да", _deadline(row["deadline"], where), int(remind), texts)
        if any(s.name == step.name and set(s.levels) & set(step.levels) for s in steps):
            raise InputError(f"{where}: шаг «{step.name}» для этого уровня уже есть.")
        steps.append(step)
    return steps


def _levels(value, words: Words, where: str) -> tuple[str, ...]:
    if norm(value) in ("", "все"):
        return tuple(LEVELS)
    levels = tuple(words.find("уровень", part) or part.strip() for part in to_text(value).split(","))
    if unknown := [x for x in levels if x not in LEVELS]:
        raise InputError(f"{where}: уровень «{unknown[0]}» не распознан. Допустимо: все, {', '.join(LEVELS)}.")
    return levels


def _deadline(value, where: str):
    try:
        return day_month(to_text(value)) if to_text(value) else None
    except InputError as exc:
        raise InputError(f"{where}: {exc}") from exc
